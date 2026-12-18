"""Identifications over retention time: per file, how many target PSMs (after
the FDR filter) fall into each stretch of the gradient, and their median
precursor mass error there. Two checks of the chromatography and the
calibration: a file whose identifications drop off early, start late or dip
in the middle points to a gradient, spray or column problem, and a mass error
that drifts over the run to a calibration that did not hold.

Insight components: two ``SeriesPlot`` line plots, one line per file, on the
same retention time bins.

Columns read (one row per target PSM after the FDR filter): ``file``, ``rt``
(retention time in seconds) and, optionally, ``precursor_error_ppm`` (missing
values are left out of the error plot).
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import polars as pl

from src.viz.identification.charge_cleavage import short_name
from src.viz.plumbing import as_polars

COMPONENT = "SeriesPlot"
BINS = 40  # retention time bins over the whole gradient
MIN_PSMS = 5  # PSMs a bin needs before its median error is drawn

COLUMNS = ["file", "rt", "rt_start", "rt_end", "psms", "error_ppm"]


def _edges(rt_min: np.ndarray, bins: int) -> np.ndarray:
    low, high = float(np.nanmin(rt_min)), float(np.nanmax(rt_min))
    if high <= low:
        high = low + 1.0
    return np.linspace(low, high, bins + 1)


def summary(psms, bins: int = BINS, min_psms: int = MIN_PSMS) -> pd.DataFrame:
    """One row per file and retention time bin (see the module docstring).

    ``rt`` is the bin's centre in minutes, ``rt_start``/``rt_end`` its edges,
    ``psms`` the target PSMs in it and ``error_ppm`` their median precursor
    error, empty for a bin with fewer than ``min_psms`` PSMs with an error.
    Every file has every bin, so a stretch without identifications shows as 0.
    The bins are the same for all files, spread over the retention times of
    all of them.
    """
    frame = as_polars(psms).to_pandas()
    frame = frame[np.isfinite(pd.to_numeric(frame["rt"], errors="coerce"))]
    if frame.empty:
        return pd.DataFrame(columns=COLUMNS)
    rt_min = frame["rt"].astype(float).to_numpy() / 60.0
    edges = _edges(rt_min, bins)
    frame = frame.assign(bin=np.clip(np.searchsorted(edges, rt_min, side="right") - 1, 0, bins - 1))
    errors = frame["precursor_error_ppm"] if "precursor_error_ppm" in frame else pd.Series(np.nan, index=frame.index)
    frame = frame.assign(error=pd.to_numeric(errors, errors="coerce"))
    rows = []
    for file in sorted(frame["file"].unique()):
        part = frame[frame["file"] == file]
        counts = part["bin"].value_counts()
        valid = part.dropna(subset=["error"])
        medians = valid.groupby("bin")["error"].median()
        sizes = valid["bin"].value_counts()
        for b in range(bins):
            enough = sizes.get(b, 0) >= min_psms
            rows.append({
                "file": file, "rt": float((edges[b] + edges[b + 1]) / 2),
                "rt_start": float(edges[b]), "rt_end": float(edges[b + 1]),
                "psms": int(counts.get(b, 0)),
                "error_ppm": float(medians[b]) if enough else None,
            })
    return pd.DataFrame(rows, columns=COLUMNS)


def _names(files: list[str]) -> dict[str, str]:
    """Short file names for the legend, the full ones when short ones would collide."""
    names = {f: short_name(f) for f in files}
    return names if len(set(names.values())) == len(names) else {f: f for f in files}


def _lines(data, y: str, hover: pl.Expr, title: str, y_label: str, name: str, **overrides) -> dict:
    frame = as_polars(data).filter(pl.col(y).is_not_null())
    names = _names(sorted(frame["file"].unique().to_list()))
    frame = frame.with_columns(
        pl.format("{}<br>{}–{} min: {}", "file", pl.col("rt_start").round(1), pl.col("rt_end").round(1),
                  hover).alias("hover"),
    ).select("file", "rt", y, "hover")
    return dict(
        data=frame, x_column="rt", y_column=y, series_column="file", series_names=names,
        mode="lines", hover_column="hover", title=title, x_label="Retention time (min)", y_label=y_label,
        show_legend=True, svg_filename=name,
    ) | overrides


def count_settings(summary_frame, **overrides) -> dict:
    """Constructor arguments of the identifications over retention time, with ``data``."""
    hover = pl.format("{} target PSMs", "psms")
    return _lines(summary_frame, "psms", hover, "Identifications over retention time", "Target PSMs",
                  "identifications-over-rt", **overrides)


def error_settings(summary_frame, **overrides) -> dict:
    """Constructor arguments of the median precursor error over retention time, with ``data``."""
    hover = pl.format("median {} ppm ({} PSMs)", pl.col("error_ppm").round(2), "psms")
    return _lines(summary_frame, "error_ppm", hover, "Precursor mass error over retention time",
                  "Median precursor error (ppm)", "precursor-error-over-rt", y_range_mode="normal", **overrides)


def has_errors(summary_frame) -> bool:
    """Whether any bin has a median error to draw."""
    frame = as_polars(summary_frame)
    return frame.height > 0 and frame["error_ppm"].drop_nulls().len() > 0
