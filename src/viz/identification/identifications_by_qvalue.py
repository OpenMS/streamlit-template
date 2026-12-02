"""Identifications by q-value cutoff: how many target matches (PSMs) and
distinct peptides pass each q-value cutoff from 0 up to a limit, with the
run's FDR marked. It shows what a stricter cutoff would cost, and, when the
matches before the FDR filter are given, what a looser one would gain. A curve
that is still steep at the run's FDR means many matches sit just above it.

Insight component: ``SeriesPlot``. Columns read (one row per match): ``q_value``,
optionally ``decoy`` (decoys are left out) and ``sequence`` (the peptide; its
q-value is that of its best match, not a peptide-level FDR). Columns drawn:
``x`` (cutoff, %), ``y`` (count), ``series`` (``psms``, ``peptides`` and
``cutoff``, a vertical line at the run's FDR).
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from src.viz.plumbing import as_polars

COMPONENT = "SeriesPlot"
STEPS = 100  # cutoffs between 0 and the limit
SERIES = {"psms": "PSMs", "peptides": "Peptides", "cutoff": "FDR of the run"}
COLORS = {"psms": "#2171b5", "peptides": "#6baed6", "cutoff": "#999999"}


def default_limit(fdr: float) -> float:
    """Twice the run's FDR, at least 5 % and at most 100 %."""
    return min(1.0, max(0.05, 2.0 * fdr))


def _counts(q: np.ndarray, grid: np.ndarray) -> np.ndarray:
    return np.searchsorted(np.sort(q), grid, side="right")


def curve(matches, fdr: float, limit: float | None = None, steps: int = STEPS) -> pd.DataFrame:
    """The curve of a match table (see the module docstring).

    The cutoffs run from 0 to ``limit`` (``default_limit(fdr)`` when None); a
    table holding only the matches after the FDR filter ends its curves at
    the run's FDR, so its limit is the FDR. Empty without q-values.
    """
    df = matches if isinstance(matches, pd.DataFrame) else as_polars(matches).to_pandas()
    if "q_value" not in df.columns:
        return pd.DataFrame(columns=["x", "y", "series"])
    keep = pd.to_numeric(df["q_value"], errors="coerce").notna()
    if "decoy" in df.columns:
        keep &= ~df["decoy"].fillna(False).astype(bool)
    df = df.loc[keep]
    if df.empty:
        return pd.DataFrame(columns=["x", "y", "series"])
    q = pd.to_numeric(df["q_value"]).to_numpy(dtype=float)
    limit = default_limit(fdr) if limit is None else float(limit)
    grid = np.linspace(0.0, limit, steps + 1)
    parts = [pd.DataFrame({"x": grid * 100.0, "y": _counts(q, grid), "series": "psms"})]
    if "sequence" in df.columns and df["sequence"].notna().any():
        best = pd.to_numeric(df.dropna(subset=["sequence"]).groupby("sequence")["q_value"].min()).to_numpy(dtype=float)
        parts.append(pd.DataFrame({"x": grid * 100.0, "y": _counts(best, grid), "series": "peptides"}))
    if 0.0 < fdr <= limit:
        top = max(int(part["y"].max()) for part in parts)
        parts.append(pd.DataFrame({"x": [fdr * 100.0] * 2, "y": [0, top], "series": "cutoff"}))
    out = pd.concat(parts, ignore_index=True)
    out["y"] = out["y"].astype(int)
    return out


def at(data: pd.DataFrame, series: str, cutoff_percent: float) -> int | None:
    """Count of ``series`` at the largest drawn cutoff not above ``cutoff_percent``."""
    part = data[(data["series"] == series) & (data["x"] <= cutoff_percent + 1e-9)]
    return int(part["y"].iloc[-1]) if len(part) else None


def settings(noun: str = "PSMs", **overrides) -> dict:
    return dict(
        x_column="x", y_column="y", series_column="series",
        series_names=SERIES | {"psms": noun}, series_colors=COLORS, mode="lines",
        title="Identifications by q-value cutoff", x_label="q-value cutoff (%)", y_label="Identifications",
        show_legend=True, y_range_mode="nonnegative", svg_filename="identifications-by-q-value",
    ) | overrides
