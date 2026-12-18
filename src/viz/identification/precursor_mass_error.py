"""Precursor mass error: how many target matches (PSMs) after the FDR filter
have each precursor mass error, isotope errors removed. A peak off 0 points to
a calibration offset; a wide one to a precursor tolerance wider than needed.

Insight component: ``SeriesPlot``. Columns: ``x`` (error, ppm), ``y`` (count).

``window_findings`` compares those errors with the precursor window the search
used and says whether the window was off-centre, cut the error distribution
(matches pile up at its edge) or was much wider than the errors need, each with
the window to search again with.
"""

from __future__ import annotations

import math

COMPONENT = "SeriesPlot"

# The median error is off-centre when it is more than this share of the window
# on its side: a third of the window lost to an offset leaves true matches with
# larger errors outside it.
OFFSET_SHARE = 1 / 3
# Offsets below this (ppm) are noise on high-accuracy instruments.
MIN_OFFSET_PPM = 1.0
# The outer part of the window (share of each side) watched for a pile-up.
EDGE_ZONE = 0.1
# A pile-up: more than this share of the matches in the outer tenth. A normal
# error with the window at 2.5 standard deviations puts about 1 % there.
EDGE_SHARE = 0.02
# The window is wider than needed when the errors need less than this share of it.
TOO_WIDE_RATIO = 0.5
# A window wide enough for the errors: this share of them lie inside it ...
NEEDED_SHARE = 0.995
# ... with this much room to spare. Taken from the errors rather than their
# spread, so a heavy tail of correct matches is not cut off.
NEEDED_MARGIN = 1.1
# The wider window offered while an offset or a pile-up is suspected (ppm).
WIDE_PROBE_PPM = 50.0
# Fewer matches than this give no reliable median or edge share.
MIN_MATCHES = 30


def settings(noun: str = "PSMs", **overrides) -> dict:
    return dict(
        x_column="x", y_column="y", mode="lines", series_colors=None, show_legend=False,
        y_range_mode="nonnegative", title="Precursor mass error",
        x_label="Precursor error (ppm)", y_label=noun, svg_filename="precursor-mass-error",
    ) | overrides


def _median(values: list[float]) -> float:
    s = sorted(values)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


def _ppm(value: float) -> str:
    return f"{value:.3g} ppm"


def needed_window(errors_ppm) -> float | None:
    """The symmetric window (ppm, rounded up) the errors need, None for too few."""
    errors = [float(e) for e in errors_ppm if e is not None and math.isfinite(float(e))]
    if len(errors) < MIN_MATCHES:
        return None
    size = sorted(abs(e) for e in errors)
    inside = size[min(len(size) - 1, math.ceil(NEEDED_SHARE * len(size)) - 1)]
    return float(math.ceil(NEEDED_MARGIN * inside))


def window_findings(errors_ppm, lower: float, upper: float, calibrated: bool = False) -> list[dict]:
    """What the precursor errors say about the window the search used.

    ``errors_ppm`` are the precursor errors (ppm, isotope errors removed) of
    the target matches that passed the FDR filter, ``lower`` and ``upper`` the
    window below and above the precursor (ppm). ``calibrated`` says the search
    tightened its windows itself, so a wide window set is not reported.

    Returns a list of ``{"check", "finding", "window", "label"}``: ``window``
    is the ``(lower, upper)`` window to search again with (None when there is
    none to offer) and ``label`` the words for that. A wider window is offered
    for an offset or a pile-up at the edge, never a narrower one, since the
    errors seen are only those the window let through. Empty when nothing is
    off or there are fewer than ``MIN_MATCHES`` errors.
    """
    errors = [float(e) for e in errors_ppm if e is not None and math.isfinite(float(e))]
    lower, upper = float(lower), float(upper)
    if len(errors) < MIN_MATCHES or lower <= 0 or upper <= 0:
        return []
    mid = _median(errors)
    position = [e / (lower if e < 0 else upper) for e in errors]
    offset = abs(_median(position)) > OFFSET_SHARE and abs(mid) >= MIN_OFFSET_PPM
    edge = sum(abs(p) > 1 - EDGE_ZONE for p in position) / len(position)
    clipped = edge > EDGE_SHARE

    widest = max(lower, upper)
    wide = 2 * widest if widest >= WIDE_PROBE_PPM else WIDE_PROBE_PPM
    wider = {"window": (wide, wide), "label": f"Search again with ±{wide:g} ppm"}
    findings = []
    if offset:
        findings.append({
            "check": "Off-centre",
            "finding": (
                f"The median precursor error is {mid:+.3g} ppm, more than a third of the window on that "
                f"side (−{lower:g} / +{upper:g} ppm). Matches with larger errors may have fallen outside "
                "it. Search again with a wider window; a narrower one would lose more."
            ),
            **wider,
        })
    if clipped:
        findings.append({
            "check": "Cut off at the edge",
            "finding": (
                f"{edge * 100:.1f} % of the matches lie in the outer tenth of the precursor window "
                f"(−{lower:g} / +{upper:g} ppm): the window cuts the error distribution. "
                "Search again with a wider window."
            ),
            **wider,
        })
    if not offset and not clipped and not calibrated:
        needed = needed_window(errors)
        if needed is not None and needed < TOO_WIDE_RATIO * min(lower, upper):
            findings.append({
                "check": "Wider than needed",
                "finding": (
                    f"The precursor window (−{lower:g} / +{upper:g} ppm) is more than twice what the "
                    f"errors need, about ±{_ppm(needed)}. A narrower window lets fewer wrong matches "
                    "compete, which separates targets from decoys better."
                ),
                "window": (needed, needed),
                "label": f"Search again with ±{needed:g} ppm",
            })
    return findings
