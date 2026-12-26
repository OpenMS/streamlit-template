"""Identifications by q-value cutoff: counts per cutoff and the components' settings."""
import pandas as pd
import pytest

pytest.importorskip("polars")

from src.viz.identification import identifications_by_qvalue as iq


def _matches():
    return pd.DataFrame({
        "q_value": [0.0, 0.004, 0.009, 0.02, 0.03, 0.001, None],
        "decoy": [False, False, False, False, False, True, False],
        "sequence": ["PEPK", "PEPK", "AAK", "KRAAK", "AAK", "DECOYK", "X"],
    })


def test_counts_psms_and_peptides_by_cutoff():
    data = iq.curve(_matches(), fdr=0.01, limit=0.04, steps=4)
    psms = data[data["series"] == "psms"].set_index("x")["y"]
    # cutoffs 0, 1, 2, 3, 4 %; the decoy and the PSM without a q-value are left out
    assert list(psms) == [1, 3, 4, 5, 5]
    peptides = data[data["series"] == "peptides"].set_index("x")["y"]
    # PEPK at 0, AAK at its best 0.009, KRAAK at 0.02
    assert list(peptides) == [1, 2, 3, 3, 3]
    assert iq.at(data, "psms", 1.0) == 3
    assert iq.at(data, "peptides", 2.5) == 3


def test_marks_the_run_fdr():
    data = iq.curve(_matches(), fdr=0.01, limit=0.04, steps=4)
    line = data[data["series"] == "cutoff"]
    assert list(line["x"]) == [1.0, 1.0]
    assert list(line["y"]) == [0, 5]
    # A limit below the FDR draws no line
    assert "cutoff" not in set(iq.curve(_matches(), fdr=0.05, limit=0.04)["series"])


def test_default_limit_and_missing_columns():
    assert iq.default_limit(0.01) == 0.05
    assert iq.default_limit(0.05) == pytest.approx(0.1)
    assert iq.default_limit(0.8) == 1.0
    data = iq.curve(_matches().drop(columns=["sequence"]), fdr=0.01)
    assert set(data["series"]) == {"psms", "cutoff"}
    assert data["x"].max() == pytest.approx(5.0)
    assert iq.curve(pd.DataFrame({"score": [1.0]}), fdr=0.01).empty


def test_settings():
    s = iq.settings(noun="Target PSMs", title="Other")
    assert s["series_column"] == "series" and s["mode"] == "lines"
    assert s["series_names"]["psms"] == "Target PSMs"
    assert s["series_names"]["peptides"] == "Peptides"
    assert s["title"] == "Other"
