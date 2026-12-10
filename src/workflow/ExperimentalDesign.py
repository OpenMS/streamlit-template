"""Experimental design: which condition, biological replicate and fraction each MS file belongs to.

The design is a table with one row per file and the columns ``file`` (the
file name), ``condition``, ``replicate`` (biological replicate, 1-based) and
``fraction`` (1-based). Two rows with the same condition, replicate and
fraction are technical replicates of one sample.

It is read from and written to the OpenMS experimental design format
(``design.tsv``, which ProteomicsLFQ, ProteinQuantifier and MSstatsConverter
take via ``-design``), and read from SDRF and from plain tables such as
MaxQuant's experimental design template. This module has no Streamlit
dependency, so ``execution()`` can call ``load_design()`` inside a queue
worker.
"""
import io
import re
from pathlib import Path
from typing import List, Union

import pandas as pd

DESIGN_FILE = "experimental-design.tsv"
COLUMNS = ["file", "condition", "replicate", "fraction"]

_FILE_SECTION = ["Fraction_Group", "Fraction", "Spectra_Filepath", "Label", "Sample"]
_SAMPLE_SECTION = ["Sample", "MSstats_Condition", "MSstats_BioReplicate"]


def _file_name(path: str) -> str:
    """The last component of a path, splitting on / and \\ so Windows paths work on any host."""
    return re.split(r"[\\/]", path)[-1]


def default_design(files: List[str]) -> pd.DataFrame:
    """A design for ``files`` with no conditions set, one biological replicate per file and no fractions.

    Conditions are left empty rather than guessed from file names.
    """
    names = [_file_name(str(f)) for f in files]
    return pd.DataFrame({
        # Empty selections must retain the same join-key type as saved designs.
        "file": pd.Series(names, dtype="object"),
        "condition": pd.Series([""] * len(names), dtype="object"),
        "replicate": pd.Series(range(1, len(names) + 1), dtype="int64"),
        "fraction": pd.Series([1] * len(names), dtype="int64"),
    })


def _normalize(design: pd.DataFrame) -> pd.DataFrame:
    """Coerce a design to COLUMNS with string conditions and positive integer replicates and fractions."""
    out = design.reindex(columns=COLUMNS).copy()
    out["file"] = out["file"].fillna("").astype(str).map(lambda f: _file_name(f) if f else f)
    out["condition"] = out["condition"].fillna("").astype(str).str.strip()
    for col in ("replicate", "fraction"):
        out[col] = pd.to_numeric(out[col], errors="coerce").fillna(1).astype(int).clip(lower=1)
    return out.reset_index(drop=True)


def _stem(name: str) -> str:
    """A file name without its extension, lower case: ``Run_01.raw``, ``run_01.mzML.gz`` and ``run_01`` are one stem."""
    name = _file_name(name).lower()
    for _ in range(2):
        head, dot, ext = name.rpartition(".")
        if not dot or not head or ext not in _EXTENSIONS:
            break
        name = head
    return name


# Extensions a design may name a file by: the converted mzML of a vendor file
# keeps the vendor file's stem, and MaxQuant lists raw files without any.
_EXTENSIONS = {"mzml", "mzxml", "mgf", "raw", "d", "wiff", "wiff2", "gz", "zip", "tdf", "baf"}


def match_files(names: List[str], files: List[str]) -> List[int]:
    """For each of ``names``, the index of the file of ``files`` it names, or -1.

    A name matches the file of the same name, else the file of the same stem in
    any case (a design that lists ``run.raw`` applies to ``run.mzML``, one from
    MaxQuant that lists ``run`` too). Folders are ignored, and each file is
    taken by one name only, in order.
    """
    file_names = [_file_name(str(f)) for f in files]
    taken = set()
    out = []
    for name in names:
        name = _file_name(str(name))
        hit = next((i for i, f in enumerate(file_names) if i not in taken and f == name), -1)
        out.append(hit)
        if hit >= 0:
            taken.add(hit)
    for k, name in enumerate(names):
        if out[k] >= 0:
            continue
        stem = _stem(str(name))
        hit = next((i for i, f in enumerate(file_names) if i not in taken and _stem(f) == stem), -1)
        out[k] = hit
        if hit >= 0:
            taken.add(hit)
    return out


def align_design(design: pd.DataFrame, files: List[str]) -> pd.DataFrame:
    """The design restricted to ``files``, in their order, with default rows for files it does not list.

    Files are matched by name, so a design written on another machine (other
    directories) still applies, and by stem when no name is the same
    (``match_files``).
    """
    design = _normalize(design).drop_duplicates("file", keep="first").reset_index(drop=True)
    names = [_file_name(str(f)) for f in files]
    targets = match_files(list(design["file"]), names)
    design = design.loc[pd.Series([t >= 0 for t in targets], index=design.index, dtype=bool)].copy()
    design["file"] = pd.Series([names[t] for t in targets if t >= 0], index=design.index, dtype="object")
    out = default_design(files).merge(design, on="file", how="left", suffixes=("_default", ""))
    for col in COLUMNS[1:]:
        out[col] = out[col].where(out[col].notna(), out[f"{col}_default"])
    return _normalize(out)


def apply_design(current: pd.DataFrame, imported: pd.DataFrame, files: List[str]):
    """An imported design laid over the current one of ``files``.

    Each file the import names (by name or stem, see ``match_files``) takes its
    row; the others keep theirs.

    Returns:
        (design, matched, unknown): the new design aligned to ``files``, the
        number of files the import set, and the names it lists that are none
        of ``files``.
    """
    imported = _normalize(imported).drop_duplicates("file", keep="first").reset_index(drop=True)
    names = [_file_name(str(f)) for f in files]
    targets = match_files(list(imported["file"]), names)
    unknown = [f for f, t in zip(imported["file"], targets) if t < 0]
    hits = imported.loc[pd.Series([t >= 0 for t in targets], index=imported.index, dtype=bool)].copy()
    hits["file"] = pd.Series([names[t] for t in targets if t >= 0], index=hits.index, dtype="object")
    current = align_design(current, files)
    kept = current[~current["file"].isin(set(hits["file"]))]
    return align_design(pd.concat([hits, kept]), files), len(hits), unknown


def _is_sdrf(header: List[str]) -> bool:
    lowered = [h.strip().lower() for h in header]
    return "source name" in lowered or any(h.startswith("comment[data file") for h in lowered)


def _from_sdrf(df: pd.DataFrame) -> pd.DataFrame:
    """Design rows from an SDRF table (one row per file and label)."""
    cols = {c.strip().lower(): c for c in df.columns}

    def first(*names):
        for name in names:
            if name in cols:
                return df[cols[name]]
        return None

    files = first("comment[data file]")
    if files is None:
        raise ValueError("SDRF has no 'comment[data file]' column.")
    factors = [cols[c] for c in cols if c.startswith("factor value[")]
    if factors:
        condition = df[factors].astype(str).agg(" | ".join, axis=1)
    else:
        condition = pd.Series([""] * len(df))
    replicate = first("characteristics[biological replicate]", "comment[biological replicate]")
    fraction = first("comment[fraction identifier]")
    design = pd.DataFrame({
        "file": files,
        "condition": condition,
        "replicate": replicate if replicate is not None else 1,
        "fraction": fraction if fraction is not None else 1,
    })
    # Multiplexed SDRFs list a file once per label; the design is per file.
    return design.drop_duplicates("file", keep="first")


def _from_openms(text: str) -> pd.DataFrame:
    """Design rows from an OpenMS design (one-table, or file and sample tables separated by a blank line)."""
    blocks = [b for b in text.replace("\r\n", "\n").split("\n\n") if b.strip()]
    if not blocks:
        raise ValueError("The file is empty.")
    files = pd.read_csv(io.StringIO(blocks[0]), sep="\t", dtype=str)
    if "Spectra_Filepath" not in files.columns:
        raise ValueError("Not an OpenMS design: no 'Spectra_Filepath' column.")
    if len(blocks) > 1:
        samples = pd.read_csv(io.StringIO(blocks[1]), sep="\t", dtype=str)
        files = files.merge(samples, on="Sample", how="left", suffixes=("", "_sample"))
    condition = files["MSstats_Condition"] if "MSstats_Condition" in files.columns else files.get("Sample", "")
    replicate = files["MSstats_BioReplicate"] if "MSstats_BioReplicate" in files.columns else 1
    design = pd.DataFrame({
        "file": files["Spectra_Filepath"],
        # to_openms_design writes an unset condition as NA, MSstats' missing value
        "condition": pd.Series(condition).replace("NA", ""),
        "replicate": replicate,
        "fraction": files["Fraction"] if "Fraction" in files.columns else 1,
    })
    return design.drop_duplicates("file", keep="first")


# Column titles of a plain table (a spreadsheet's rows, MaxQuant's
# experimentalDesignTemplate.txt: Name, Fraction, Experiment, PTM), in the
# order they are tried; the first column that fits a field is taken.
_TABLE_HEADERS = [
    ("file", re.compile(r"^(file|file ?name|raw ?file|data ?file|spectra_filepath|run|raw|name)$", re.I)),
    ("condition", re.compile(r"^(condition|group|experiment|msstats_condition|factor value.*)$", re.I)),
    ("replicate", re.compile(r"^(bio(logical)?[ _]?)?(replicate|rep\.?)$|^msstats_bioreplicate$", re.I)),
    ("fraction", re.compile(r"^fraction$", re.I)),
]

# ctrl_1, ctrl_rep2, ratio01_3 (a separator before the number) or liver2, A1
# (none: the number alone, so no letter of the condition is taken for a marker)
_TRAILING_REPLICATE = (
    re.compile(r"^(.+?)[_\-. ]+(?:r|rep|br|replicate)?[_\-. ]?0*(\d+)$", re.I),
    re.compile(r"^(.*[^\d_\-. ])0*(\d+)$", re.I),
)


def _split_replicates(design: pd.DataFrame) -> pd.DataFrame:
    """Conditions like ``ctrl_1``, ``ctrl_2``, ``drug_1`` as condition and replicate.

    MaxQuant's Experiment names a sample, so replicates often differ only by a
    trailing number. They are split only when every condition ends in one and
    some condition then has more than one replicate; otherwise the names stay
    as they are.
    """
    matches = [
        next((m for m in (p.match(str(c)) for p in _TRAILING_REPLICATE) if m), None)
        for c in design["condition"]
    ]
    if not matches or not all(matches):
        return design
    split = pd.DataFrame({"condition": [m.group(1) for m in matches], "replicate": [int(m.group(2)) for m in matches]})
    if split.groupby("condition")["replicate"].nunique().max() < 2:
        return design
    out = design.copy()
    out["condition"] = split["condition"].to_numpy()
    out["replicate"] = split["replicate"].to_numpy()
    return out


def _from_table(text: str) -> pd.DataFrame:
    """Design rows from a plain table whose header names a file column and a condition column.

    Tab- or comma-separated. MaxQuant's experimental design template is read
    this way: Name is the file (without extension), Experiment the condition
    (split into condition and replicate when it ends in a replicate number).
    """
    first = text.lstrip().split("\n", 1)[0]
    sep = "\t" if "\t" in first else ","
    table = pd.read_csv(io.StringIO(text), sep=sep, dtype=str, skipinitialspace=True)
    found = {}
    for field, pattern in _TABLE_HEADERS:
        for column in table.columns:
            if column not in found.values() and pattern.match(str(column).strip()):
                found[field] = column
                break
    if "file" not in found:
        raise ValueError("Not a design: no column of file names (File, Name, Raw file …).")
    if "condition" not in found:
        raise ValueError("Not a design: no Condition, Group or Experiment column.")
    design = pd.DataFrame({
        "file": table[found["file"]].fillna("").str.strip(),
        "condition": table[found["condition"]].fillna("").str.strip(),
        "replicate": table[found["replicate"]] if "replicate" in found else 1,
        "fraction": table[found["fraction"]] if "fraction" in found else 1,
    })
    design = design[design["file"] != ""].drop_duplicates("file", keep="first").reset_index(drop=True)
    if "replicate" in found:
        return design
    if str(found["condition"]).strip().lower() == "experiment":
        # MaxQuant's Experiment names a sample: its files are fractions of it
        return _split_replicates(design)
    # A Condition or Group column names the condition as the user meant it.
    fraction = pd.to_numeric(design["fraction"], errors="coerce").fillna(1)
    if fraction.nunique() < 2:
        # no fractions: each file is a sample of its own (as in default_design)
        design["replicate"] = design.groupby("condition").cumcount() + 1
        return design
    # Fractions: one sample per condition is unambiguous. With several, which
    # fractions belong together cannot be told from the rows, so it must be said.
    per_fraction = design.assign(_f=fraction).groupby(["condition", "_f"]).size()
    if per_fraction.max() > 1:
        raise ValueError(
            "This table has fractions and several samples per condition, but no Replicate column "
            "saying which fractions belong to one sample. Add a Replicate column and import it again."
        )
    design["replicate"] = 1
    return design


def read_design(source: Union[str, Path, bytes]) -> pd.DataFrame:
    """Parse a design into a design table: an OpenMS design (one- or two-table),
    an SDRF file, or a plain table with a file and a condition column (MaxQuant's
    experimental design template, a spreadsheet saved as TSV or CSV).

    Args:
        source: a path, or the file's content as text or bytes.

    Raises:
        ValueError: if the content is none of these.
    """
    if isinstance(source, bytes):
        text = source.decode("utf-8-sig")
    elif isinstance(source, Path) or (isinstance(source, str) and "\n" not in source and Path(source).is_file()):
        text = Path(source).read_text(encoding="utf-8-sig")
    else:
        text = source
    header = text.lstrip().split("\n", 1)[0].rstrip("\r").split("\t")
    if _is_sdrf(header):
        design = _from_sdrf(pd.read_csv(io.StringIO(text), sep="\t", dtype=str))
    elif ("Spectra_Filepath" in header and "Fraction_Group" in header) or not text.strip():
        design = _from_openms(text)
    else:
        design = _from_table(text)
    return _normalize(design)


def to_openms_design(design: pd.DataFrame, paths: Union[List[str], None] = None) -> str:
    """The design as an OpenMS two-table ``design.tsv`` (label-free, so Label is 1).

    Each condition and biological replicate is one Sample. Each technical
    replicate of a sample is its own Fraction_Group, whose files are its fractions.

    Args:
        design: the design table.
        paths: full paths to write as Spectra_Filepath. When they are the
            design's files in row order (as for the selected input files),
            each row keeps its own path, even if two share a file name;
            otherwise they are matched by file name, and the bare file name
            is written for files not among them.
    """
    design = _normalize(design)
    paths = [str(p) for p in (paths or [])]
    if [_file_name(p) for p in paths] == list(design["file"]):
        spectra = paths
    else:
        by_name = {_file_name(p): p for p in paths}
        spectra = [by_name.get(f, f) for f in design["file"]]
    design["condition"] = design["condition"].replace("", "NA")
    design["technical"] = design.groupby(["condition", "replicate", "fraction"]).cumcount()
    design["Sample"] = design.groupby(["condition", "replicate"], sort=False).ngroup() + 1
    design["Fraction_Group"] = design.groupby(["condition", "replicate", "technical"], sort=False).ngroup() + 1
    file_section = pd.DataFrame({
        "Fraction_Group": design["Fraction_Group"],
        "Fraction": design["fraction"],
        "Spectra_Filepath": spectra,
        "Label": 1,
        "Sample": design["Sample"],
    }).sort_values(["Fraction_Group", "Fraction"], kind="stable")
    sample_section = (
        design.drop_duplicates("Sample")
        .rename(columns={"condition": "MSstats_Condition", "replicate": "MSstats_BioReplicate"})
        [_SAMPLE_SECTION]
        .sort_values("Sample")
    )
    return (
        file_section[_FILE_SECTION].to_csv(sep="\t", index=False, lineterminator="\n")
        + "\n"
        + sample_section.to_csv(sep="\t", index=False, lineterminator="\n")
    )


def check_design(design: pd.DataFrame) -> List[str]:
    """Notices about a design that is valid but probably not what was meant.

    None of these stop a run: a design with them still writes a loadable file.
    """
    design = _normalize(design)
    notices = []
    if design.empty:
        return notices
    unset = design.loc[design["condition"] == "", "file"].tolist()
    if unset:
        notices.append(f"{len(unset)} file(s) have no condition: {', '.join(unset[:3])}{' …' if len(unset) > 3 else ''}.")
    dup = design.loc[design["file"].duplicated(), "file"].unique().tolist()
    if dup:
        notices.append(f"Listed more than once: {', '.join(dup)}.")
    conditions = design.loc[design["condition"] != "", "condition"].nunique()
    if conditions == 1 and not unset:
        notices.append("All files are in one condition, so there is nothing to compare.")
    tech = design.groupby(["condition", "replicate", "fraction"]).size()
    if (tech > 1).any():
        notices.append(
            f"{int((tech > 1).sum())} condition/replicate/fraction combination(s) have more than one file; "
            "they are treated as technical replicates."
        )
    if design["fraction"].max() > 1:
        counts = {}
        for (cond, rep), grp in design.groupby(["condition", "replicate"]):
            fractions = sorted(set(grp["fraction"]))
            if fractions != list(range(1, fractions[-1] + 1)):
                missing = sorted(set(range(1, fractions[-1] + 1)) - set(fractions))
                notices.append(f"{cond or 'No condition'} replicate {rep} is missing fraction(s) {', '.join(map(str, missing))}.")
            counts[(cond, rep)] = len(fractions)
        if len(set(counts.values())) > 1:
            notices.append("Samples have different numbers of fractions.")
    return notices


def design_path(workflow_dir: Union[str, Path]) -> Path:
    """Where a workflow's experimental design is stored (an OpenMS design.tsv)."""
    return Path(workflow_dir, DESIGN_FILE)


def save_design(workflow_dir: Union[str, Path], design: pd.DataFrame, paths: Union[List[str], None] = None) -> Path:
    """Write the design to the workflow directory as an OpenMS design.tsv and return its path."""
    path = design_path(workflow_dir)
    path.write_text(to_openms_design(design, paths), encoding="utf-8")
    return path


def load_design(workflow_dir: Union[str, Path], files: Union[List[str], None] = None) -> pd.DataFrame:
    """The workflow's stored design, aligned to ``files`` when given.

    Returns the default design for ``files`` (or an empty table) when none is stored.
    """
    path = design_path(workflow_dir)
    design = read_design(path) if path.is_file() else pd.DataFrame(columns=COLUMNS)
    if files is None:
        return _normalize(design)
    return align_design(design, files)
