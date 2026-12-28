"""The peak map library component: PeakMap arguments on the raw heatmap's columns."""

import pytest

from src.viz import catalog
from src.viz.ms_data import peak_map, raw_heatmap


def test_same_columns_as_raw_heatmap():
    args = peak_map.settings()
    base = raw_heatmap.settings()
    for key in ("x_column", "y_column", "intensity_column", "interactivity"):
        assert args[key] == base[key]
    assert args["view"] == "2d"
    assert args["z_label"] == "Intensity"
    assert args["title"] == "Peak map"


def test_view_and_overrides():
    args = peak_map.settings(view="3d", spectrum="spec", title="MS2 peaks")
    assert args["view"] == "3d"
    assert args["interactivity"] == {"spec": "scan_idx"}
    assert args["title"] == "MS2 peaks"
    assert peak_map.settings(colorscale="Viridis")["colorscale"] == "Viridis"


def test_unknown_view_refused():
    with pytest.raises(ValueError):
        peak_map.settings(view="4d")


def test_listed_in_catalog():
    assert catalog.draw_function("peak_map") is peak_map.settings
    assert peak_map.COMPONENT == "PeakMap"


def test_arguments_fit_insight():
    insight = pytest.importorskip("openms_insight")
    if not hasattr(insight, "PeakMap"):
        pytest.skip("openms-insight without PeakMap")
    import inspect

    accepted = set(inspect.signature(insight.PeakMap.__init__).parameters)
    assert set(peak_map.settings()) <= accepted
