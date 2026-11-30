"""Identifications over retention time: bins per file and the components' settings."""
import numpy as np
import pandas as pd
import pytest

pl = pytest.importorskip("polars")

from src.viz.identification import identifications_over_rt as rt


def _psms():
    # File a: 10 PSMs early (error ~ +2 ppm), 1 late; file b: 6 PSMs late (error ~ -1 ppm)
    return pd.DataFrame({
        "file": ["a"] * 11 + ["b"] * 6,
        "rt": [60.0 + i for i in range(10)] + [1200.0] + [1190.0 + i for i in range(6)],
        "precursor_error_ppm": [2.0] * 10 + [np.nan] + [-1.0] * 6,
    })


def test_bins_are_shared_and_filled():
    frame = rt.summary(_psms(), bins=4)
    assert len(frame) == 8  # every file has every bin
    a, b = frame[frame["file"] == "a"], frame[frame["file"] == "b"]
    assert list(a["rt"]) == list(b["rt"])
    assert a["psms"].tolist() == [10, 0, 0, 1]
    assert b["psms"].tolist() == [0, 0, 0, 6]
    assert a["rt_start"].iloc[0] == pytest.approx(1.0) and a["rt_end"].iloc[-1] == pytest.approx(20.0)


def test_median_error_needs_enough_psms():
    frame = rt.summary(_psms(), bins=4, min_psms=5)
    a = frame[frame["file"] == "a"]
    assert a["error_ppm"].iloc[0] == pytest.approx(2.0)
    assert pd.isna(a["error_ppm"].iloc[3])  # one PSM, and without an error
    b = frame[frame["file"] == "b"]
    assert b["error_ppm"].iloc[3] == pytest.approx(-1.0)
    assert rt.has_errors(frame)


def test_without_errors_or_rows():
    frame = rt.summary(_psms().drop(columns="precursor_error_ppm"), bins=3)
    assert frame["psms"].sum() == 17
    assert not rt.has_errors(frame)
    assert rt.summary(pd.DataFrame({"file": [], "rt": []})).empty


def test_settings_draw_one_line_per_file():
    frame = rt.summary(pl.from_pandas(_psms()), bins=4)
    counts = rt.count_settings(frame)
    assert counts["series_column"] == "file" and counts["mode"] == "lines"
    assert counts["x_column"] == "rt" and counts["y_column"] == "psms"
    assert counts["data"].height == 8
    assert "10 target PSMs" in counts["data"]["hover"][0]
    errors = rt.error_settings(frame)
    assert errors["y_range_mode"] == "normal"
    assert errors["data"]["error_ppm"].null_count() == 0
    assert errors["data"].height == 2


def test_long_file_names_are_shortened_in_the_legend():
    long = "B000248_Ap_6883_EXT-765_DIA_Yeast_UPS2_ratio01_DDA.mzML"
    frame = rt.summary(pd.DataFrame({"file": [long], "rt": [10.0], "precursor_error_ppm": [0.5]}), bins=2)
    names = rt.count_settings(frame)["series_names"]
    assert len(names[long]) == 28 and names[long].startswith("B000248_Ap")
