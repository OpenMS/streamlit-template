"""Acquisition over retention time: bins per file and the components' settings."""
import pandas as pd
import pytest

pl = pytest.importorskip("polars")

from src.viz.ms_data import acquisition_over_rt as acq


def _spectra():
    # File a: MS1 every minute from 1 to 10 (TIC 100), 3 MS2 after each;
    # file b: MS1 from 6 to 10 (TIC 50), no MS2
    rows = []
    for minute in range(1, 11):
        rows.append({"file": "a", "rt": 60.0 * minute, "ms_level": 1, "tic": 100.0})
        rows += [{"file": "a", "rt": 60.0 * minute + 1 + k, "ms_level": 2, "tic": None} for k in range(3)]
        if minute >= 6:
            rows.append({"file": "b", "rt": 60.0 * minute, "ms_level": 1, "tic": 50.0})
    return pd.DataFrame(rows)


def test_bins_are_shared_and_filled():
    frame = acq.summary(_spectra(), bins=2)
    a, b = frame[frame["file"] == "a"], frame[frame["file"] == "b"]
    assert list(a["rt"]) == list(b["rt"])
    assert a["ms1"].tolist() == [5, 5] and a["ms2"].tolist() == [15, 15]
    assert b["ms1"].tolist() == [0, 5] and b["ms2"].tolist() == [0, 0]
    assert a["tic"].tolist() == [100.0, 100.0]
    assert pd.isna(b["tic"].iloc[0]) and b["tic"].iloc[1] == 50.0


def test_without_tic_or_rows():
    frame = acq.summary(_spectra().drop(columns="tic"), bins=3)
    assert frame["ms2"].sum() == 30
    assert not acq.has_tic(frame)
    assert acq.summary(pd.DataFrame({"file": [], "rt": [], "ms_level": []})).empty


def test_settings_draw_one_line_per_file():
    frame = acq.summary(pl.from_pandas(_spectra()), bins=2)
    tic = acq.tic_settings(frame)
    assert tic["series_column"] == "file" and tic["mode"] == "lines" and tic["y_column"] == "tic"
    assert tic["data"].height == 3  # b's first bin has no MS1 spectrum
    assert "5 MS1 spectra" in tic["data"]["hover"][0]
    ms2 = acq.ms2_settings(frame)
    assert ms2["data"].height == 4 and ms2["y_range_mode"] == "nonnegative"
    assert acq.has_tic(frame)


def test_a_file_keeps_its_colour_when_it_has_no_ion_current():
    spectra = _spectra()
    spectra.loc[spectra["file"] == "a", "tic"] = None
    frame = acq.summary(spectra, bins=2)
    tic, ms2 = acq.tic_settings(frame), acq.ms2_settings(frame)
    assert set(tic["data"]["file"]) == {"b"}
    assert tic["series_colors"]["b"] == ms2["series_colors"]["b"] != ms2["series_colors"]["a"]
