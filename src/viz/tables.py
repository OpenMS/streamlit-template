"""Tables of any size, read from their cache instead of from the app's memory.

An Insight ``Table`` keeps its rows on disk and sends the browser one page at a
time, so drawing it costs the same for a thousand rows as for millions. What
can still cost seconds on every rerun is the app holding the whole table in
memory to give it to the ``Table``. ``cached_table`` takes a function that
makes the table instead of the table: it runs only when the cache is missing,
and the cache is named after the files the table is made from, so a new result
makes a new cache. ``selected_rows`` reads the rows a selection points at from
the same cache, so a panel that shows the picked row needs no table either.

openms_insight is imported where a table is built, never at module level.
"""

from __future__ import annotations

import hashlib
import re
import shutil
from pathlib import Path
from typing import Callable

import pandas as pd
import polars as pl

from src.viz.plumbing import component

# The row number each table adds, the index a selection of a row points at
ROW_FIELD = "row"


def source_key(paths, *settings) -> str:
    """A short hash of files (their name, size and modification time) and of ``settings``.

    A cache named by it is made again when a file is rewritten (a new run) or
    a setting changes; a file that is missing counts as empty.
    """
    digest = hashlib.sha1(repr(settings).encode())
    for path in paths:
        path = Path(path)
        try:
            stat = path.stat()
            digest.update(f"{path.name}:{stat.st_size}:{stat.st_mtime_ns}|".encode())
        except OSError:
            digest.update(f"{path.name}:-|".encode())
    return digest.hexdigest()[:12]


def table_frame(data, column_overrides: dict | None = None) -> tuple[pl.DataFrame, list[dict]]:
    """``data`` (pandas or polars) as the polars frame and column definitions a ``Table`` reads.

    Every column keeps its name as its title. Tabulator reads a "." in a field
    name as a nested lookup, so such a field is renamed; numbers sort as numbers
    and align right; a named pandas index becomes a column; a ``row`` column
    numbers the rows. ``column_overrides`` adds Tabulator settings per column
    name (a formatter, ``visible: False``).
    """
    if isinstance(data, pl.LazyFrame):
        data = data.collect()
    if isinstance(data, pd.DataFrame):
        # A named index usually holds the ids, so it stays as a column
        data = data.reset_index(drop=all(n is None for n in data.index.names))
        for column in data.columns:
            if data[column].dtype == object:
                data[column] = data[column].map(lambda v: None if v is None or v != v else str(v))
        data = pl.from_pandas(data)
    renames, definitions, used = {}, [], {ROW_FIELD}
    for column in data.columns:
        field = str(column).replace(".", "_")
        while field in used:
            field = f"{field}_"
        used.add(field)
        renames[column] = field
        definition = {"field": field, "title": str(column), "headerTooltip": True}
        if data.schema[column].is_numeric():
            definition.update(sorter="number", hozAlign="right")
        definition.update((column_overrides or {}).get(column, {}))
        definitions.append(definition)
    return data.rename(renames).with_row_index(ROW_FIELD), definitions


def _remove_stale(cache_path: Path, name: str, keep: str) -> None:
    """Remove the caches of table ``name`` other than ``keep`` (those of earlier results)."""
    pattern = re.compile(rf"{re.escape(name)}-[0-9a-f]{{12}}")
    if not cache_path.is_dir():
        return
    for folder in cache_path.iterdir():
        if folder.name != keep and pattern.fullmatch(folder.name) and folder.is_dir():
            shutil.rmtree(folder, ignore_errors=True)


def cached_table(
    name: str,
    *,
    cache_path,
    source: str,
    frame: Callable[[], object],
    column_overrides: dict | None = None,
    display: dict | None = None,
    **settings,
):
    """The Insight ``Table`` ``name``, loaded from its cache or built from ``frame()``.

    ``source`` names what the table is made from (``source_key`` of its files
    and settings); ``frame`` returns the table (pandas, polars or a LazyFrame)
    and is called only when no cache of that ``source`` and of these
    ``settings`` exists. ``settings`` go to the ``Table`` when it is built
    (``title``, ``interactivity``, ``filters``, ``column_definitions`` to set
    the columns yourself, ...); the caches of earlier results of the same
    ``name`` are removed then. ``display`` are options the ``Table`` takes
    every time, loaded or built, and keeps out of its cache
    (``collapse_columns``). The returned table is drawn as usual,
    ``table(key=..., state_manager=...)``.
    """
    from openms_insight import Table

    cache_path = Path(cache_path)
    cache_id = f"{name}-{hashlib.sha1(repr((source, sorted(settings.items(), key=lambda kv: kv[0]), column_overrides)).encode()).hexdigest()[:12]}"

    def build() -> dict:
        _remove_stale(cache_path, name, cache_id)
        cache_path.mkdir(parents=True, exist_ok=True)
        data, definitions = table_frame(frame(), column_overrides)
        return {
            "data": data.lazy(),
            "column_definitions": definitions,
            "index_field": ROW_FIELD,
            **settings,
        }

    return component(Table, cache_path, cache_id, build, **(display or {}))


def selected_rows(table, state: dict, identifier: str | None = None, fallback: Callable[[], object] | None = None):
    """The rows of ``table`` its current selection in ``state`` points at, as polars.

    Read from the table's cache (``Table.selected_rows``); with an openms-insight
    that has no such method, ``fallback()`` (rows the app finds itself), else None.
    """
    if hasattr(table, "selected_rows"):
        return table.selected_rows(state, identifier)
    if fallback is None:
        return None
    rows = fallback()
    return pl.from_pandas(rows) if isinstance(rows, pd.DataFrame) else rows
