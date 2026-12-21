"""The oligomer table library component: OligomerTable arguments and its data."""

import pytest

from src.viz import catalog
from src.viz.identification import oligomer_table


def _row(**extra):
    return {"group": "Isolated ion", "copies": [["A", 2, "#3157e9"]], "charge": 12,
            "chance": 0.01, "fits": [], "pick": -1, "chips": [], **extra}


def test_settings():
    assert oligomer_table.settings() == {"title": "Oligomeric state", "settings_label": None}
    args = oligomer_table.settings(settings_label="Adducts", help=None)
    assert args["settings_label"] == "Adducts" and args["help"] is None


def test_payload_keeps_row_columns_only():
    data = oligomer_table.payload([_row(extra_column=1)], headline="Dimer",
                                  window={"low": 1.0, "high": 2.0, "peak": 1.5})
    assert data["headline"] == "Dimer"
    assert "caption" not in data
    assert data["rows"][0]["charge"] == 12
    assert "extra_column" not in data["rows"][0]
    assert data["has_ms1"] is True and data["selected"] is None


def test_payload_from_dataframe():
    pd = pytest.importorskip("pandas")
    data = oligomer_table.payload(pd.DataFrame([{"group": "g", "charge": 3}]))
    assert data["rows"] == [{"group": "g", "charge": 3, "copies": []}]


def test_payload_missing_values_are_none():
    pd = pytest.importorskip("pandas")
    rows = pd.DataFrame([_row(mz=float("nan"), fits=[{"label": "Na", "error": float("inf")}]),
                         _row(mz=1.5)])
    data = oligomer_table.payload(rows)
    assert data["rows"][0]["mz"] is None and data["rows"][1]["mz"] == 1.5
    assert data["rows"][0]["fits"] == [{"label": "Na", "error": None}]
    import json
    json.dumps(data, allow_nan=False)


def test_listed_in_catalog():
    assert catalog.draw_function("oligomer_table") is oligomer_table.settings
    assert oligomer_table.COMPONENT == "OligomerTable"


def test_fits_insight():
    insight = pytest.importorskip("openms_insight")
    if not hasattr(insight, "OligomerTable"):
        pytest.skip("openms-insight without OligomerTable")
    table = insight.OligomerTable("olig", **oligomer_table.settings(settings_label="Adducts"))
    table.set_oligomers(oligomer_table.payload([_row()], headline="Dimer"))
    assert table._get_component_args()["settingsLabel"] == "Adducts"
