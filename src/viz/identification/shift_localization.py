"""Shift localization: how many fragmentation spectra end in an
identification that carries a mass shift the search could not place, and how
many of those shifts a single observed fragment ion holds whole.

A search that explains a precursor mass difference by an unknown shift often
places it only on a stretch of residues (a window). When one observed fragment
ion covers that whole window, the shift lies on that fragment, and a further
fragmentation of it (an MS3 scan) could place the shift on a residue. The plot
shows, per run or per group of runs, the steps from the fragmentation spectra
to those shifts:

1. identified: spectra whose best hit passes the FDR cut-off (% of MS2),
2. carry a mass shift: identified spectra whose hit has a shift the search
   placed on a window without naming it (% of identified),
3. shift held by a fragment ion: of those, the spectra where an observed
   fragment ion holds a whole window (% of identified).

Insight component: ``SeriesPlot`` (horizontal bars for one value per step and
group, boxes over the runs of a group otherwise). ``step_table`` turns counts
per run into its table; columns of ``counts``: ``group``, ``run``, ``ms2``,
``identified``, ``shifted``, ``held``.
"""

from __future__ import annotations

import polars as pl

COMPONENT = "SeriesPlot"

# Step: (label, numerator column, denominator column)
STEPS = (
    ("Identified (% of MS2)", "identified", "ms2"),
    ("Carry a mass shift (% of identified)", "shifted", "identified"),
    ("Shift held by a fragment ion (% of identified)", "held", "identified"),
)
COUNT_COLUMNS = ("ms2", "identified", "shifted", "held")
TABLE_SCHEMA = {
    "step": pl.String, "group": pl.String, "run": pl.String, "percent": pl.Float64,
    "count": pl.Int64, "total": pl.Int64, "hover": pl.String,
}


def step_table(counts: pl.DataFrame) -> pl.DataFrame:
    """One row per run and step: ``percent`` of the step's reference
    (``total``), with a hover text naming both counts. Runs without
    fragmentation spectra, and steps whose reference is zero, are left out."""
    rows = []
    for record in counts.iter_rows(named=True):
        values = {c: int(record.get(c) or 0) for c in COUNT_COLUMNS}
        if not values["ms2"]:
            continue
        for label, part, whole in STEPS:
            total = values[whole]
            if not total:
                continue
            count = values[part]
            percent = 100.0 * count / total
            rows.append({
                "step": label, "group": str(record["group"]), "run": str(record["run"]),
                "percent": percent, "count": count, "total": total,
                "hover": f"{record['run']}: {count} of {total} {'identified' if whole == 'identified' else 'MS2'}"
                         f" spectra ({percent:.1f} %)",
            })
    return pl.DataFrame(rows, schema=TABLE_SCHEMA)


def settings(table: pl.DataFrame, colors: dict | None = None, **overrides) -> dict:
    """Constructor arguments with the plot's table as ``data``: bars when every
    group has one run, else a box per step and group over its runs (the line
    in the box is the median of the runs, the whiskers their range)."""
    groups = table["group"].unique(maintain_order=True).to_list() if table.height else []
    runs = table["run"].n_unique() if table.height else 0
    per_group = table.group_by("group").agg(pl.col("run").n_unique()).get_column("run").max() if table.height else 0
    several = bool(per_group and per_group > 1)
    ms2 = table.filter(pl.col("step") == STEPS[0][0])["total"].sum() if table.height else 0
    title = (f"Mass shifts held by a fragment ion ({ms2} MS2 spectra)" if runs <= 1
             else f"Mass shifts held by a fragment ion ({runs} runs)")
    return dict(
        data=table.lazy(), x_column="step", y_column="percent", series_column="group",
        series_names={g: g for g in groups}, series_colors=colors,
        mode="box" if several else "bars", orientation="h", hover_column="hover",
        title=title, x_label="", y_label="% of MS2 / of identified MS2 (1 % FDR)",
        y_range_mode="nonnegative", show_legend=len(groups) > 1, bar_height=36 * max(len(groups), 1),
        svg_filename="shift_localization",
    ) | overrides
