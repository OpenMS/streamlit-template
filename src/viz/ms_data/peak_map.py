"""Peak map: the peaks of one MS level by retention time and m/z, coloured by
log intensity, which the toolbar also draws in 3D as stems as high as their
intensity. Zoom, selection and colours are the same in both drawings, so a
zoom or a click in one is there in the other. A click selects the spectrum.

Insight component: ``PeakMap``. Columns: the raw heatmap's, ``rt``, ``mass``
(m/z), ``intensity``, ``scan_idx``, so a source of that component draws this
one too.
"""

from __future__ import annotations

from src.viz.ms_data.raw_heatmap import MIN_POINTS
from src.viz.ms_data.raw_heatmap import settings as _heatmap_settings

COMPONENT = "PeakMap"

VIEWS = ("2d", "3d")


def settings(title: str = "Peak map", y_label: str = "m/z", spectrum: str = "scan",
             view: str = "2d", min_points: int = MIN_POINTS, **overrides) -> dict:
    """Constructor arguments; ``view`` is the drawing shown first, ``"2d"``
    or ``"3d"``. Options of a newer openms-insight are left out by the caller."""
    if view not in VIEWS:
        raise ValueError(f"view must be one of {VIEWS}, not {view!r}")
    return _heatmap_settings(
        title=title, y_label=y_label, spectrum=spectrum, min_points=min_points,
        view=view, z_label="Intensity", svg_filename="peak-map",
    ) | overrides
