"""Acquisition over retention time: per file, the mean total ion current of
the MS1 spectra and the number of MS2 spectra in each stretch of the gradient.
Two checks of the run itself, before any identification: a file whose ion
current is far below the others, drops or spikes points to a loading, spray
or column problem, and a file whose MS2 rate falls off while the ion current
holds to an acquisition that did not keep up (a full duty cycle, too long
injection times).

Insight components: two ``SeriesPlot`` line plots, one line per file, on the
same retention time bins.

Columns read (one row per spectrum): ``file``, ``rt`` (retention time in
seconds), ``ms_level`` and ``tic`` (the spectrum's total ion current; only
MS1 spectra are read for it).
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import polars as pl

from src.viz.identification.charge_cleavage import short_name
from src.viz.plumbing import as_polars, group_colors

COMPONENT = "SeriesPlot"
BINS = 100  # retention time bins over the whole gradient

COLUMNS = ["file", "rt", "rt_start", "rt_end", "ms1", "ms2", "tic"]


def summary(spectra, bins: int = BINS) -> pd.DataFrame:
    """One row per file and retention time bin (see the module docstring).

    ``rt`` is the bin's centre in minutes, ``rt_start``/``rt_end`` its edges,
    ``ms1``/``ms2`` the spectra of each level in it and ``tic`` the mean total
    ion current of its MS1 spectra, empty for a bin without MS1 spectra. Every
    file has every bin, so a stretch without MS2 spectra shows as 0. The bins
    are the same for all files, spread over the retention times of all of them.
    """
    frame = as_polars(spectra).to_pandas()
    frame = frame[np.isfinite(pd.to_numeric(frame["rt"], errors="coerce"))]
    if frame.empty:
        return pd.DataFrame(columns=COLUMNS)
    rt_min = frame["rt"].astype(float).to_numpy() / 60.0
    low, high = float(rt_min.min()), float(rt_min.max())
    edges = np.linspace(low, high if high > low else low + 1.0, bins + 1)
    tic = frame["tic"] if "tic" in frame else pd.Series(np.nan, index=frame.index)
    frame = frame.assign(
        bin=np.clip(np.searchsorted(edges, rt_min, side="right") - 1, 0, bins - 1),
        level=pd.to_numeric(frame["ms_level"], errors="coerce"),
        tic=pd.to_numeric(tic, errors="coerce"),
    )
    rows = []
    for file in sorted(frame["file"].unique()):
        part = frame[frame["file"] == file]
        ms1 = part[part["level"] == 1]
        ms1_counts = ms1["bin"].value_counts()
        ms2_counts = part[part["level"] == 2]["bin"].value_counts()
        tics = ms1.dropna(subset=["tic"]).groupby("bin")["tic"].mean()
        for b in range(bins):
            rows.append({
                "file": file, "rt": float((edges[b] + edges[b + 1]) / 2),
                "rt_start": float(edges[b]), "rt_end": float(edges[b + 1]),
                "ms1": int(ms1_counts.get(b, 0)), "ms2": int(ms2_counts.get(b, 0)),
                "tic": float(tics[b]) if b in tics.index else None,
            })
    return pd.DataFrame(rows, columns=COLUMNS)


def _names(files: list[str]) -> dict[str, str]:
    """Short file names for the legend, the full ones when short ones would collide."""
    names = {f: short_name(f) for f in files}
    return names if len(set(names.values())) == len(names) else {f: f for f in files}


def _lines(data, y: str, hover: pl.Expr, title: str, y_label: str, name: str, **overrides) -> dict:
    every = as_polars(data)
    colors = group_colors(every["file"].unique().to_list())  # the same colour per file in both plots
    frame = every.filter(pl.col(y).is_not_null())
    names = _names(sorted(frame["file"].unique().to_list()))
    frame = frame.with_columns(
        pl.format("{}<br>{}–{} min: {}", "file", pl.col("rt_start").round(1), pl.col("rt_end").round(1),
                  hover).alias("hover"),
    ).select("file", "rt", y, "hover")
    return dict(
        data=frame, x_column="rt", y_column=y, series_column="file", series_names=names, series_colors=colors,
        mode="lines", hover_column="hover", title=title, x_label="Retention time (min)", y_label=y_label,
        y_range_mode="nonnegative", show_legend=True, svg_filename=name,
    ) | overrides


def tic_settings(summary_frame, **overrides) -> dict:
    """Constructor arguments of the total ion current over retention time, with ``data``."""
    hover = pl.format("mean TIC {} ({} MS1 spectra)", pl.col("tic").round_sig_figs(3), "ms1")
    return _lines(summary_frame, "tic", hover, "Total ion current over retention time",
                  "Mean TIC of MS1 spectra", "tic-over-rt", **overrides)


def ms2_settings(summary_frame, **overrides) -> dict:
    """Constructor arguments of the MS2 spectra over retention time, with ``data``."""
    hover = pl.format("{} MS2 spectra", "ms2")
    return _lines(summary_frame, "ms2", hover, "MS2 spectra over retention time",
                  "MS2 spectra", "ms2-over-rt", **overrides)


def has_tic(summary_frame) -> bool:
    """Whether any bin has a total ion current to draw."""
    frame = as_polars(summary_frame)
    return frame.height > 0 and frame["tic"].drop_nulls().len() > 0
