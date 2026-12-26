"""Search checks: each finding, nothing when all is well, and the table settings."""
import pandas as pd
import pytest

pytest.importorskip("polars")

from src.viz.identification import search_checks as sc


def _psms(file="a", n=100, decoys=10, q=None):
    return pd.DataFrame({
        "file": [file] * n,
        "decoy": [i < decoys for i in range(n)],
        "q_value": q if q is not None else [i / (10 * n) for i in range(n)],
    })


def _passing(file="a", n=200, isotope=0, rt=3000.0):
    return pd.DataFrame({
        "file": [file] * n,
        "isotope_error": [1 if i < isotope else 0 for i in range(n)],
        "rt": [rt * (i + 1) / n for i in range(n)],
    })


def _checks(frame):
    return list(zip(frame["File"], frame["Check"]))


def test_nothing_off_gives_no_rows():
    out = sc.checks(_psms(), _passing(), searched=["a"], target_proteins=1000, decoy_proteins=1000)
    assert out.empty
    assert list(out.columns) == ["RowIndex", *sc.COLUMNS]


def test_file_without_results():
    out = sc.checks(_psms(), _passing(), searched=["a", "b"])
    assert _checks(out) == [("b", "No results")]
    # the file table lists every searched file, with or without results
    files = pd.DataFrame({"file": ["a", "b"], "ms2_spectra": [5000, 4000]})
    assert _checks(sc.checks(_psms(), _passing(), files=files, searched=["a", "b"])) == [("b", "No results")]


def test_database_decoys():
    assert _checks(sc.checks(target_proteins=500, decoy_proteins=0)) == [(sc.ALL_FILES, "No decoys")]
    assert _checks(sc.checks(target_proteins=500, decoy_proteins=5000)) == [(sc.ALL_FILES, "Decoy ratio")]
    assert sc.checks(target_proteins=500, decoy_proteins=520).empty


def test_no_decoy_psms_and_q_values_all_zero():
    assert _checks(sc.checks(_psms(decoys=0))) == [("a", "No decoy PSMs")]
    assert _checks(sc.checks(_psms(q=[0.0] * 100))) == [("a", "q-values all 0")]
    # too few PSMs to judge
    assert sc.checks(_psms(n=20, decoys=0)).empty


def test_isotope_peaks():
    out = sc.checks(passing=_passing(isotope=80))
    assert _checks(out) == [("a", "Isotope peaks")]
    assert "40 %" in out["Finding"].iloc[0]
    assert sc.checks(passing=_passing(isotope=20)).empty
    assert sc.checks(passing=_passing(n=50, isotope=40)).empty


def test_retention_time_unit():
    assert _checks(sc.checks(passing=_passing(rt=180_000))) == [("a", "Retention time")]
    files = pd.DataFrame({"file": ["a"], "ms2_spectra": [20_000]})
    out = sc.checks(passing=_passing(rt=50), files=files)
    assert _checks(out) == [("a", "Retention time")]
    assert "20,000 MS2 spectra" in out["Finding"].iloc[0]
    # a short run without many spectra is fine
    few = pd.DataFrame({"file": ["a"], "ms2_spectra": [500]})
    assert sc.checks(passing=_passing(rt=50), files=few).empty


def test_polars_input_and_settings():
    import polars as pl

    out = sc.checks(pl.from_pandas(_psms(decoys=0)))
    assert _checks(out) == [("a", "No decoy PSMs")]
    settings = sc.settings(title="Checks")
    assert settings["index_field"] == "RowIndex" and settings["title"] == "Checks"
    assert [c["field"] for c in settings["column_definitions"]] == sc.COLUMNS
