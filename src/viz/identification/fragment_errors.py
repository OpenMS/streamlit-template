"""Fragment mass errors: the error of each matched fragment of the picked
spectrum match (PrSM or PSM) over its mass or m/z, coloured by ion type, with
the fragment tolerance as two lines; a click picks the residue next to the
fragment's bond. Errors spread evenly around 0 are what a correct match looks
like; a trend over the mass points to a calibration issue.
``tolerance_findings`` says, over the matched fragments of a whole run, whether
the fragment tolerance searched fits their errors.

Insight component: ``SeriesPlot``. Columns: ``proteoform_index`` (the match
the fragments belong to, when they are filtered by a selection),
``theoretical_mass``, ``ppm_error``, ``ion_type``, ``fragment``, ``residue``;
other position and error columns are named with ``x`` and ``y``.
"""

from __future__ import annotations

import math

COMPONENT = "SeriesPlot"

# Prefix ions blue, suffix ions red, internal fragments purple
ION_COLORS = {
    "a": "#9ecae1", "b": "#4292c6", "c": "#08519c",
    "x": "#fcbba1", "y": "#ef3b2c", "z": "#a50f15", "z+1": "#cb181d", "z+2": "#67000d",
    "internal": "#8E44AD",
}


TOLERANCE = "tolerance"


def tolerance_rows(tolerance: float, low: float, high: float, x: str = "theoretical_mass",
                   y: str = "ppm_error") -> list[dict]:
    """Rows drawing the fragment tolerance (±``tolerance``) from ``low`` to
    ``high`` as two series, ``tolerance +`` and ``tolerance -``, to append to
    the fragments."""
    return [{x: pos, y: sign * tolerance, "ion_type": f"{TOLERANCE} {'+' if sign > 0 else '-'}",
             "fragment": f"{'+' if sign > 0 else '-'}{tolerance:g}"}
            for sign in (1, -1) for pos in (low, high)]


def settings(prsm: str | None = "protein", residue: str | None = "aa",
             x: tuple = ("theoretical_mass", "Fragment mass (Da)"), y: tuple = ("ppm_error", "Error (ppm)"),
             **overrides) -> dict:
    """Constructor arguments: the fragments of the match in ``prsm`` (None:
    every row given), picking the residue in ``residue`` (None: no picking).
    ``x`` and ``y`` are the (column, axis title) of the position and error."""
    tolerance = "#a1a1aa"
    return dict(
        **({"filters": {prsm: "proteoform_index"}} if prsm else {}),
        **({"interactivity": {residue: "residue"}} if residue else {}),
        x_column=x[0], y_column=y[0], series_column="ion_type",
        series_colors=ION_COLORS | {f"{TOLERANCE} +": tolerance, f"{TOLERANCE} -": tolerance},
        series_modes={f"{TOLERANCE} +": "lines", f"{TOLERANCE} -": "lines"},
        mode="markers", y_range_mode="normal", hover_column="fragment",
        title="Fragment Mass Errors", x_label=x[1], y_label=y[1],
        svg_filename="fragment-errors",
    ) | overrides


# What the fragment errors of a run say about the tolerance searched. Only
# fragments inside the tolerance are matched, and peaks matched by chance
# spread evenly over it, so the spread is measured robustly (median and median
# absolute deviation) rather than from the largest errors.

#: An offset: the median error is more than this share of the tolerance.
OFFSET_SHARE = 1 / 3
#: Offsets below this (ppm) are noise on high-accuracy instruments.
MIN_OFFSET_PPM = 1.0
#: The tolerance the errors need: the offset plus this many robust SDs.
SPREAD_SDS = 4.0
#: The errors fill the tolerance when what they need reaches this share of it.
FILL_RATIO = 0.9
#: The tolerance is wider than needed when what they need is under this share.
TOO_WIDE_RATIO = 0.5
#: Fewer matched fragments in a file than this say nothing about it.
MIN_FRAGMENTS = 100


def _clean(errors) -> list[float]:
    out = []
    for e in errors:
        try:
            value = float(e)
        except (TypeError, ValueError):
            continue
        if math.isfinite(value):
            out.append(value)
    return out


def _median(values: list[float]) -> float:
    ordered = sorted(values)
    n = len(ordered)
    return ordered[n // 2] if n % 2 else (ordered[n // 2 - 1] + ordered[n // 2]) / 2


def error_spread(errors_ppm) -> dict | None:
    """``{"median", "sd", "needed"}`` of one file's fragment errors (ppm):
    ``sd`` is the robust standard deviation (1.4826 × the median absolute
    deviation) and ``needed`` the tolerance they need, ``|median| + 4 sd``.
    None for fewer than ``MIN_FRAGMENTS`` errors."""
    errors = _clean(errors_ppm)
    if len(errors) < MIN_FRAGMENTS:
        return None
    mid = _median(errors)
    sd = 1.4826 * _median([abs(e - mid) for e in errors])
    return {"median": mid, "sd": sd, "needed": abs(mid) + SPREAD_SDS * sd}


def _files(names: list[str], total: int) -> str:
    if len(names) == total:
        return "every file" if total > 1 else "the file"
    return f"{len(names)} of {total} files"


def tolerance_findings(errors_by_file: dict, tolerance: float, calibrated: bool = False) -> list[dict]:
    """What the fragment errors of a run say about the tolerance searched.

    ``errors_by_file`` maps each file to the errors (ppm) of the fragments
    matched in its identified spectra, ``tolerance`` is the fragment tolerance
    searched (±ppm). ``calibrated`` says the search measured its tolerance
    itself, so a wide tolerance set is not reported.

    Returns a list of ``{"check", "finding", "files", "tolerance", "label"}``:
    ``files`` the files it concerns, ``tolerance`` the one to search again
    with and ``label`` the words for that. Off-centre errors or errors that
    fill the tolerance get a wider one, never a narrower one, since only
    fragments inside it were matched; a narrower one is offered only when every
    file needs less than half of it. Empty when nothing is off.
    """
    tolerance = float(tolerance)
    if tolerance <= 0:
        return []
    spreads = {name: s for name, s in ((n, error_spread(e)) for n, e in errors_by_file.items()) if s}
    if not spreads:
        return []
    total = len(errors_by_file)
    wider = 2 * tolerance
    again = {"tolerance": wider, "label": f"Search again with ±{wider:g} ppm fragments"}
    off = [n for n, s in spreads.items()
           if abs(s["median"]) > OFFSET_SHARE * tolerance and abs(s["median"]) >= MIN_OFFSET_PPM]
    full = [n for n, s in spreads.items() if s["needed"] >= FILL_RATIO * tolerance]
    findings = []
    if off:
        largest = max(abs(spreads[n]["median"]) for n in off)
        findings.append({
            "check": "Off-centre",
            "finding": (
                f"The fragment errors are off-centre in {_files(off, total)} (median up to {largest:.3g} ppm "
                f"of a ±{tolerance:g} ppm tolerance), so fragments with larger errors were not matched. "
                + ("Search again with a wider fragment tolerance." if calibrated
                   else "Search again with calibration on or a wider fragment tolerance.")
            ),
            "files": off, **again,
        })
    if full:
        findings.append({
            "check": "Fills the tolerance",
            "finding": (
                f"The fragment errors fill the ±{tolerance:g} ppm tolerance in {_files(full, total)}: only "
                "fragments inside it are matched, so the true spread may be wider. Search again with a wider "
                "fragment tolerance."
            ),
            "files": full, **again,
        })
    if not off and not full and not calibrated:
        needed = max(s["needed"] for s in spreads.values())
        narrower = float(math.ceil(needed))
        if needed < TOO_WIDE_RATIO * tolerance and 0 < narrower < tolerance:
            findings.append({
                "check": "Wider than needed",
                "finding": (
                    f"The fragment tolerance (±{tolerance:g} ppm) is more than twice what the errors need "
                    f"in {_files(list(spreads), total)}, about ±{narrower:g} ppm. A narrower tolerance matches "
                    "fewer noise peaks by chance, which separates right from wrong matches better."
                ),
                "files": list(spreads), "tolerance": narrower,
                "label": f"Search again with ±{narrower:g} ppm fragments",
            })
    return findings
