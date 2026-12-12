"""Search checks: what can go wrong in a database search without an error, one
row per finding, each naming the file (or "All files"), the check and what was
seen:

- an input file without results;
- no decoy proteins in the searched database, or far fewer or more decoys than
  targets, so the target-decoy FDR is not what it says;
- PSMs of a file that are all targets, or all at q-value 0: the decoys were
  probably not recognised;
- many passing PSMs matched to a 13C isotope peak instead of the monoisotopic
  one: the precursor m/z was picked on the wrong peak;
- identifications ending at a retention time no LC run has: the times are in
  the wrong unit.

Insight component: ``Table``. Columns read: ``psms`` (every PSM before the FDR
filter, top hit per spectrum): ``file``, ``decoy``, ``q_value``; ``passing``
(target PSMs after the filter): ``file``, ``isotope_error`` (13C peaks between
the precursor and the monoisotopic m/z) and ``rt`` (seconds); optionally
``files``: ``file`` and ``ms2_spectra``. Columns drawn: ``RowIndex``, ``File``,
``Check``, ``Finding``.
"""

from __future__ import annotations

import pandas as pd

from src.viz.plumbing import as_polars

COMPONENT = "Table"
ALL_FILES = "All files"
COLUMNS = ["File", "Check", "Finding"]

# Decoys per target outside this range: the FDR does not rest on one decoy per target
DECOY_RATIO = (0.5, 2.0)
# A file needs this many PSMs before its q-values or decoys are judged
MIN_PSMS = 50
# Passing PSMs on an isotope peak above this share point to wrong precursor picking
ISOTOPE_SHARE = 0.25
# ... judged with at least this many passing PSMs
ISOTOPE_MIN_PSMS = 100
# Identifications beyond 10 h fit no LC run; below 2 min with many spectra neither
RT_MAX_S = 36_000
RT_MIN_S = 120
RT_MIN_SPECTRA = 2_000


def _frame(data) -> pd.DataFrame:
    if data is None:
        return pd.DataFrame()
    return data if isinstance(data, pd.DataFrame) else as_polars(data).to_pandas()


def _has(frame: pd.DataFrame, columns) -> bool:
    return not frame.empty and set(columns) <= set(frame.columns)


def _n(value) -> str:
    return f"{int(value):,}"


def checks(psms=None, passing=None, files=None, searched=None, target_proteins: int | None = None,
           decoy_proteins: int | None = None) -> pd.DataFrame:
    """The findings of a run (see the module docstring); no row when nothing looks off.

    ``searched`` lists the input files by the names the tables use, and
    ``target_proteins`` / ``decoy_proteins`` count the searched database's entries.
    """
    psms, passing, files = _frame(psms), _frame(passing), _frame(files)
    rows = []

    def add(file, check, finding):
        rows.append({"File": file, "Check": check, "Finding": finding})

    # Only the PSM tables say a file has results: ``files`` lists every searched file
    seen = set()
    for frame in (psms, passing):
        if _has(frame, ["file"]):
            seen |= set(frame["file"].dropna().astype(str))
    if searched:
        for name in searched:
            if str(name) not in seen:
                add(str(name), "No results",
                    "The file was searched but has no identifications in the results: it failed, was left "
                    "out, or holds no MS2 spectra the search could read.")

    if target_proteins:
        if not decoy_proteins:
            add(ALL_FILES, "No decoys",
                f"The searched database has {_n(target_proteins)} proteins and no decoys, so the FDR rests on "
                "no decoys. Generate decoys, or check the decoy prefix of the database.")
        else:
            ratio = decoy_proteins / target_proteins
            if not DECOY_RATIO[0] <= ratio <= DECOY_RATIO[1]:
                add(ALL_FILES, "Decoy ratio",
                    f"The searched database has {_n(decoy_proteins)} decoys for {_n(target_proteins)} targets. "
                    "A target-decoy FDR needs about one decoy per target: generate the decoys instead.")

    if _has(psms, ["file", "decoy"]):
        for file, group in psms.groupby("file", sort=True):
            if len(group) < MIN_PSMS:
                continue
            decoys = group["decoy"].astype(bool)
            if not decoys.any():
                add(str(file), "No decoy PSMs",
                    f"None of the {_n(len(group))} PSMs before the FDR filter is a decoy: the decoys were "
                    "probably not recognised, so every PSM looks certain. Check the decoy prefix.")
                continue
            if "q_value" in group:
                q = pd.to_numeric(group["q_value"], errors="coerce").dropna()
                if len(q) >= MIN_PSMS and (q == 0).all():
                    add(str(file), "q-values all 0",
                        f"All {_n(len(q))} PSMs have q-value 0, so the FDR filter kept everything. Check the "
                        "decoys and the rescoring before trusting the FDR.")

    if _has(passing, ["file"]):
        ms2 = {}
        if _has(files, ["file", "ms2_spectra"]):
            ms2 = dict(zip(files["file"].astype(str), pd.to_numeric(files["ms2_spectra"], errors="coerce")))
        for file, group in passing.groupby("file", sort=True):
            if "isotope_error" in group:
                iso = pd.to_numeric(group["isotope_error"], errors="coerce").dropna()
                share = (iso != 0).mean() if len(iso) else 0.0
                if len(iso) >= ISOTOPE_MIN_PSMS and share > ISOTOPE_SHARE:
                    add(str(file), "Isotope peaks",
                        f"{share * 100:.0f} % of the passing PSMs match a 13C isotope peak, not the monoisotopic "
                        "one: the precursor m/z is often off by one isotope. Check the conversion (monoisotopic "
                        "peak correction) or the instrument's precursor picking.")
            if "rt" in group:
                rt = pd.to_numeric(group["rt"], errors="coerce").max()
                spectra = ms2.get(str(file))
                if pd.notna(rt) and (rt > RT_MAX_S or (rt < RT_MIN_S and spectra is not None
                                                       and spectra >= RT_MIN_SPECTRA)):
                    add(str(file), "Retention time",
                        f"The identifications end at {rt:.1f} s ({rt / 60:.1f} min), which fits no LC run"
                        + (f" of {_n(spectra)} MS2 spectra" if spectra is not None and pd.notna(spectra) else "")
                        + ". The file's retention times may be in the wrong unit.")

    out = pd.DataFrame(rows, columns=COLUMNS)
    out.insert(0, "RowIndex", range(len(out)))
    return out


def columns() -> list[dict]:
    """Column definitions: the finding is a sentence, wrapped in a wide column."""
    return [
        {"title": "File", "field": "File", "sorter": "string", "hozAlign": "left", "widthGrow": 2},
        {"title": "Check", "field": "Check", "sorter": "string", "hozAlign": "left", "widthGrow": 2},
        {"title": "Finding", "field": "Finding", "sorter": "string", "formatter": "textarea",
         "hozAlign": "left", "widthGrow": 6},
    ]


def settings(**overrides) -> dict:
    """Constructor arguments, the data left out."""
    return dict(
        column_definitions=columns(), index_field="RowIndex", title="Search checks",
        layout="fitColumns", default_row=-1,
    ) | overrides
