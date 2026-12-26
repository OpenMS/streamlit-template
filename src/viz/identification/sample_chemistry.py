"""Sample chemistry: per run, whether the identified peptides fit the chemistry
the search assumed. Three shares of the passing target peptides are compared
with what they should be:

- peptides with a cysteine, against the share of the identified proteins'
  tryptic peptides (7 to 40 residues) that have one: an alkylation other than
  the search's fixed modification on C (or none) loses most cysteine peptides;
- peptides with a missed cleavage: a high share means an incomplete digest, or
  another enzyme than the one searched;
- peptides with a K that carry an isobaric label on it: a low share means the
  labelling was incomplete, or the samples carry another label.

A sentence names each share that looks off. The cysteine and cleavage shares
are computed for tryptic searches only, since the expected share needs the
enzyme's rule.

Insight component: ``Table``. Columns read: ``peptides`` (one row per passing
target peptide of a run): ``file``, ``sequence`` (unmodified), optionally
``missed_cleavages`` (counted when absent) and ``k_labelled`` (True or False
for a peptide with a K, null otherwise); ``proteins``: ``file`` and
``sequence`` of each protein the run identified. Columns drawn: ``RowIndex``,
``File``, ``Peptides``, ``With cysteine (%)``, ``Expected (%)``,
``Missed cleavages (%)``, ``Label on K (%)``, ``Notes``.
"""

from __future__ import annotations

import pandas as pd

from src.viz.plumbing import as_polars

COMPONENT = "Table"

# Cysteine peptides below this fraction of the expected share: the alkylation may not be the search's
CYS_RATIO_LOW = 0.5
# Missed cleavages in more than this share of a tryptic run's peptides
MISSED_CLEAVAGE_HIGH = 0.3
# An isobaric label on fewer of the peptides with a K than this
LABEL_OCCUPANCY_LOW = 0.9
# Fewer peptides give no reliable shares
MIN_PEPTIDES = 100

COLUMNS = ["File", "Peptides", "With cysteine (%)", "Expected (%)", "Missed cleavages (%)",
           "Label on K (%)", "Notes"]


def _cleaves(sequence: str, i: int) -> bool:
    """Trypsin cuts after K or R, not before P."""
    return sequence[i] in "KR" and (i + 1 >= len(sequence) or sequence[i + 1] != "P")


def tryptic_cysteine(sequence: str) -> tuple[int, int]:
    """The tryptic peptides of 7 to 40 residues of a protein, and how many have a C."""
    peptides = with_c = start = 0
    for i in range(len(sequence)):
        if i < len(sequence) - 1 and not _cleaves(sequence, i):
            continue
        if 7 <= i + 1 - start <= 40:
            peptides += 1
            with_c += "C" in sequence[start:i + 1]
        start = i + 1
    return peptides, with_c


def missed_cleavages(sequence: str) -> int:
    """Tryptic cleavage sites inside a peptide."""
    return sum(_cleaves(sequence, i) for i in range(len(sequence) - 1))


def _pct(share: float) -> str:
    return f"{share * 100:.0f} %"


def _frame(data) -> pd.DataFrame:
    if data is None:
        return pd.DataFrame()
    return data if isinstance(data, pd.DataFrame) else as_polars(data).to_pandas()


def table(peptides, proteins=None, tryptic: bool = True, cysteine_mod: str | None = None,
          label: str | None = None, enzyme: str = "Trypsin") -> pd.DataFrame:
    """One row per run (see the module docstring).

    ``cysteine_mod`` names the search's fixed modification on C (None: none),
    ``label`` the isobaric label searched on K (None: no label), ``enzyme`` the
    enzyme named in a note.
    """
    peptides = _frame(peptides)
    proteins = _frame(proteins)
    rows = []
    if peptides.empty or not {"file", "sequence"} <= set(peptides.columns):
        return pd.DataFrame(columns=["RowIndex", *COLUMNS])
    for file, group in peptides.groupby("file", sort=True):
        group = group.drop_duplicates("sequence")
        n = len(group)
        row = {"File": file, "Peptides": n}
        notes = []
        if n < MIN_PEPTIDES:
            notes.append(f"Fewer than {MIN_PEPTIDES} peptides: too few for reliable shares.")
            rows.append(row | {"Notes": " ".join(notes)})
            continue
        sequences = group["sequence"].astype(str)
        if tryptic:
            observed = sequences.str.contains("C", regex=False).mean()
            row["With cysteine (%)"] = round(observed * 100, 1)
            if not proteins.empty and {"file", "sequence"} <= set(proteins.columns):
                own = proteins.loc[proteins["file"] == file, "sequence"].dropna().astype(str).unique()
                counts = [tryptic_cysteine(s) for s in own]
                total = sum(c[0] for c in counts)
                if total:
                    expected = sum(c[1] for c in counts) / total
                    row["Expected (%)"] = round(expected * 100, 1)
                    if observed < CYS_RATIO_LOW * expected:
                        notes.append(
                            f"Only {_pct(observed)} of the peptides have a cysteine, where about "
                            f"{_pct(expected)} is expected from the proteins: "
                            + (f"the sample's alkylation may not be the search's {cysteine_mod}."
                               if cysteine_mod else
                               "the search has no fixed modification on C. If the sample was "
                               "alkylated, add it (for example Carbamidomethyl (C)).")
                        )
            if "missed_cleavages" in group.columns:
                missed = (pd.to_numeric(group["missed_cleavages"], errors="coerce").fillna(0) > 0).mean()
            else:
                missed = (sequences.map(missed_cleavages) > 0).mean()
            row["Missed cleavages (%)"] = round(missed * 100, 1)
            if missed > MISSED_CLEAVAGE_HIGH:
                notes.append(f"{_pct(missed)} of the peptides have a missed cleavage: the digestion was "
                             f"incomplete, or the sample was digested with another enzyme than {enzyme}.")
        if label and "k_labelled" in group.columns:
            with_k = group["k_labelled"].dropna()
            if len(with_k):
                occupancy = with_k.astype(bool).mean()
                row["Label on K (%)"] = round(occupancy * 100, 1)
                if occupancy < LABEL_OCCUPANCY_LOW:
                    notes.append(f"{label} is on K in {_pct(occupancy)} of the peptides with a K: the "
                                 "labelling was incomplete, or the samples carry another label.")
        rows.append(row | {"Notes": " ".join(notes)})
    out = pd.DataFrame(rows).reindex(columns=COLUMNS)
    out.insert(0, "RowIndex", range(len(out)))
    return out


def columns(frame: pd.DataFrame) -> list[dict]:
    """Column definitions; a share no run has is left out."""
    help_ = {
        "With cysteine (%)": "Passing target peptides with a cysteine.",
        "Expected (%)": "Tryptic peptides (7 to 40 residues) of the run's proteins with a cysteine.",
        "Missed cleavages (%)": "Passing target peptides with at least one missed cleavage.",
        "Label on K (%)": "Peptides with a K that carry the isobaric label on it.",
    }
    out = []
    for name in COLUMNS:
        if name in help_ and (name not in frame or frame[name].isna().all()):
            continue
        definition = {"title": name, "field": name, "sorter": "string" if name in ("File", "Notes") else "number"}
        if name in help_:
            definition |= {"headerTooltip": help_[name], "formatter": "fixed", "formatterParams": {"precision": 1}}
        if name == "File":
            definition["widthGrow"] = 3
        if name == "Notes":
            definition |= {"formatter": "textarea", "widthGrow": 5}
        out.append(definition)
    return out


def settings(frame: pd.DataFrame, **overrides) -> dict:
    """Constructor arguments, the data left out."""
    return dict(
        column_definitions=columns(frame), index_field="RowIndex", title="Sample chemistry",
        layout="fitColumns", default_row=-1,
    ) | overrides
