"""Tick the files of a result set to download or export.

``pick_files(files, key)`` draws the files in a table with a tick box per row,
all ticked at first, and returns the ticked ones. Above the table, **All**,
**None** and one button per file type (``Only .mzTab (3)``) set the ticks at
once. The table is openms-insight's ``Table`` with row ticks when the app has
openms-insight, else an editable Streamlit table, so the template works without
it. The ticks are kept per key and per list of files: picking another run or
experiment starts again with all of its files ticked.

``zip_files(files, zip_path)`` packs the picked files; ``download_label`` words
the button that downloads them.
"""

from __future__ import annotations

import hashlib
import zipfile
from pathlib import Path
from typing import Iterable, Optional

import streamlit as st

NO_TYPE = "(no extension)"


def format_size(n_bytes: float) -> str:
    for unit in ["B", "KB", "MB", "GB"]:
        if n_bytes < 1024 or unit == "GB":
            return f"{n_bytes:.0f} {unit}" if unit == "B" else f"{n_bytes:.1f} {unit}"
        n_bytes /= 1024
    return f"{n_bytes:.1f} TB"


def file_type(rel: Path) -> str:
    """The file's extension as users know it (``.mzML``, ``.tsv``, ``.d`` …)."""
    suffix = Path(rel).suffix
    if suffix in (".gz", ".zip", ".bz2", ".xz") and Path(Path(rel).stem).suffix:
        suffix = Path(Path(rel).stem).suffix + suffix  # ".mzML.gz"
    return suffix or NO_TYPE


def _size(path: Path) -> int:
    try:
        return Path(path).stat().st_size
    except OSError:
        return 0


def _fingerprint(files: list[tuple[Path, Path]]) -> str:
    text = "\n".join(Path(rel).as_posix() for _, rel in files)
    return hashlib.sha1(text.encode()).hexdigest()[:12]


def _insight_table():
    """openms-insight's Table and StateManager when installed with row ticks,
    else None: it is a dependency of the apps, not of the template."""
    try:
        from openms_insight import StateManager, Table
    except Exception:
        return None
    from src.viz.plumbing import accepts

    return (Table, StateManager) if accepts(Table, "multi_select") else None


def _folder_of(rel: Path) -> str:
    return Path(rel).parent.as_posix() if len(Path(rel).parts) > 1 else "."


def _quick_buttons(files, key: str) -> Optional[set[int]]:
    """All / None / one button per file type. Returns the rows to tick when one
    was clicked, else None."""
    types: dict[str, list[int]] = {}
    for i, (_, rel) in enumerate(files):
        types.setdefault(file_type(rel), []).append(i)
    buttons = [("All", set(range(len(files))), "Tick every file"),
               ("None", set(), "Untick every file")]
    if len(types) > 1:
        for name, rows in sorted(types.items(), key=lambda t: (-len(t[1]), t[0].lower())):
            buttons.append((f"Only {name} ({len(rows)})", set(rows),
                            f"Tick only the {name} files"))
    shown = buttons[:8]  # a long list of types would only crowd the row
    picked = None
    with st.container(horizontal=True, gap="small"):
        for i, (label, rows, help_) in enumerate(shown):
            if st.button(label, key=f"{key}-quick-{i}", help=help_, type="tertiary"):
                picked = rows
    return picked


def pick_files(
    files: Iterable[tuple[Path, Path]],
    key: str,
    cache_path: Optional[Path] = None,
    default: Optional[Iterable[Path]] = None,
    height: int = 440,
) -> list[tuple[Path, Path]]:
    """
    Let the user tick which of ``files`` to download or export.

    Args:
        files: Pairs of (file on disk, path shown and kept in the download).
        key: A key unique on the page; the ticks are kept under it.
        cache_path: Folder for the openms-insight table's cache (a temporary
            folder of the workspace, for example). Without one, or without
            openms-insight, the files are shown in an editable Streamlit table.
        default: The relative paths ticked at first. Default: every file.
        height: Highest the table grows, in pixels.

    Returns:
        The ticked pairs, in the order of ``files``.
    """
    files = [(Path(src), Path(rel)) for src, rel in files]
    if not files:
        return []
    fp = _fingerprint(files)
    if default is None:
        first = set(range(len(files)))
    else:
        wanted = {Path(d).as_posix() for d in default}
        first = {i for i, (_, rel) in enumerate(files) if rel.as_posix() in wanted}
    sizes = [_size(src) for src, _ in files]

    quick = _quick_buttons(files, f"{key}-{fp}")
    insight = _insight_table() if cache_path is not None else None
    if insight is not None:
        ticked = _insight_picker(files, sizes, insight, key, fp, first, quick, cache_path, height)
    else:
        ticked = _editor_picker(files, sizes, key, fp, first, quick)
    picked = [files[i] for i in sorted(ticked) if 0 <= i < len(files)]
    total = sum(sizes[i] for i in ticked if 0 <= i < len(files))
    st.caption(f"{len(picked)} of {len(files)} files ticked, {format_size(total)}")
    return picked


def _insight_picker(files, sizes, insight, key, fp, first, quick, cache_path, height):
    Table, StateManager = insight
    import polars as pl
    from src.viz.plumbing import accepts

    frame = pl.DataFrame({
        "row": list(range(len(files))),
        "Folder": [_folder_of(rel) for _, rel in files],
        "File": [rel.name for _, rel in files],
        "Type": [file_type(rel) for _, rel in files],
        "Size": [format_size(s) for s in sizes],
        "bytes": sizes,
    })
    state = StateManager(session_key=f"{key}-state-{fp}")
    identifier = "download_rows"
    started = f"{key}-started-{fp}"
    if not st.session_state.get(started):
        st.session_state[started] = True
        state.set_selection(identifier, sorted(first) or None)
    if quick is not None:
        state.set_selection(identifier, sorted(quick) or None)
    many = len(files) > 15
    shown = {"multi_select_shown": True} if accepts(Table, "multi_select_shown") else {}
    table = Table(
        cache_id=f"download-{fp}",
        data=frame.lazy(),
        cache_path=str(cache_path),
        index_field="row",
        multi_select={identifier: "row"},
        default_row=-1,
        pagination=len(files) > 100,
        page_size=100,
        search=many,
        column_definitions=[
            {"field": "Folder", "title": "Folder", "hozAlign": "left", "widthGrow": 2},
            {"field": "File", "title": "File", "hozAlign": "left", "widthGrow": 4},
            {"field": "Type", "title": "Type", "hozAlign": "left", "width": 110},
            {"field": "Size", "title": "Size", "hozAlign": "right", "width": 100,
             "sorter": "number", "sorterParams": {"field": "bytes"}},
        ],
        **shown,
    )
    table(key=f"{key}-table-{fp}", state_manager=state,
          height=min(120 + 36 * len(files) + (48 if many else 0), height))
    return {int(r) for r in (state.get_selection(identifier) or [])}


def _editor_picker(files, sizes, key, fp, first, quick):
    import pandas as pd

    ticks_key = f"{key}-ticks-{fp}"
    version_key = f"{key}-version-{fp}"
    if ticks_key not in st.session_state:
        st.session_state[ticks_key] = set(first)
        st.session_state[version_key] = 0
    if quick is not None:
        st.session_state[ticks_key] = set(quick)
        # A new editor key draws the table again with the new ticks.
        st.session_state[version_key] += 1
    ticks = st.session_state[ticks_key]
    table = pd.DataFrame({
        "Download": [i in ticks for i in range(len(files))],
        "Folder": [_folder_of(rel) for _, rel in files],
        "File": [rel.name for _, rel in files],
        "Type": [file_type(rel) for _, rel in files],
        "Size": [format_size(s) for s in sizes],
    })
    edited = st.data_editor(
        table,
        hide_index=True,
        width="stretch",
        disabled=["Folder", "File", "Type", "Size"],
        key=f"{key}-editor-{fp}-{st.session_state[version_key]}",
        column_config={"Download": st.column_config.CheckboxColumn(width="small")},
    )
    ticked = {i for i, on in enumerate(edited["Download"].tolist()) if on}
    st.session_state[ticks_key] = ticked
    return ticked


def zip_files(files: Iterable[tuple[Path, Path]], zip_path: Path, prefix: str = "") -> Path:
    """Pack ``files`` (pairs of file on disk and path in the archive) into
    ``zip_path``, under ``prefix`` when given, and return the path. The archive
    is written beside the target and moved into place when complete."""
    zip_path = Path(zip_path)
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = zip_path.with_name(f".{zip_path.name}.part")
    try:
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as zf:
            for src, rel in files:
                zf.write(src, Path(prefix, rel) if prefix else rel)
        temporary.replace(zip_path)
    finally:
        temporary.unlink(missing_ok=True)
    return zip_path


def download_label(picked: int, total: int, verb: str = "Download") -> str:
    """``Download all 12 files`` / ``Download 3 of 12 files`` / ``Download 1 file``."""
    if picked == total and total > 1:
        return f"{verb} all {total} files"
    if picked == 1:
        return f"{verb} 1 file"
    return f"{verb} {picked} of {total} files"
