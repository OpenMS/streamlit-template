"""The sample chemistry table of the visualization library."""

import pandas as pd

from src.viz.identification import sample_chemistry as sc

PROTEIN = "MKACDEFGHKLMNPQRSTVWYKAAAAAAAACRGGGGGGGGKPEPTIDEKSLLLLLLLLR"


def _peptides(file, n, with_c=0, missed=0, labelled=None):
    rows = []
    for i in range(n):
        seq = ("PEPCIDE" if i < with_c else "PEPTIDE") + "A" * (i % 10) + "G" * (i // 10)
        seq += "KR" if i < missed else "R"
        rows.append({"file": file, "sequence": seq,
                     "k_labelled": None if labelled is None else (i < labelled)})
    return pd.DataFrame(rows)


def test_tryptic_cysteine_and_missed_cleavages():
    peptides, with_c = sc.tryptic_cysteine("AAAAAAACK" + "GGGGGGGR" + "PKAAAAAAAK")
    # No cut before P: GGGGGGGRPK is one peptide
    assert peptides == 3 and with_c == 1
    assert sc.missed_cleavages("PEPKTIDER") == 1
    assert sc.missed_cleavages("PEPKPTIDER") == 0


def test_low_cysteine_share_is_named():
    peptides = _peptides("a.mzML", 200, with_c=2)
    proteins = pd.DataFrame({"file": ["a.mzML"], "sequence": ["AAAAAAACK" * 20]})
    out = sc.table(peptides, proteins, cysteine_mod="Carbamidomethyl (C)")
    row = out.iloc[0]
    assert row["Peptides"] == 200 and row["With cysteine (%)"] == 1.0 and row["Expected (%)"] == 100.0
    assert "Carbamidomethyl (C)" in row["Notes"]
    assert sc.table(peptides, proteins).iloc[0]["Notes"].count("no fixed modification on C") == 1


def test_missed_cleavages_and_label():
    out = sc.table(_peptides("a.mzML", 200, missed=100, labelled=150), label="TMT6plex")
    row = out.iloc[0]
    assert row["Missed cleavages (%)"] == 50.0 and "missed cleavage" in row["Notes"]
    assert row["Label on K (%)"] == 75.0 and "TMT6plex is on K in 75 %" in row["Notes"]
    assert pd.isna(row["Expected (%)"])
    names = [c["field"] for c in sc.columns(out)]
    assert "Expected (%)" not in names and "Label on K (%)" in names


def test_few_peptides_and_no_columns():
    out = sc.table(_peptides("a.mzML", 10))
    assert out.iloc[0]["Notes"].startswith("Fewer than 100") and pd.isna(out.iloc[0]["With cysteine (%)"])
    assert sc.table(pd.DataFrame({"x": [1]})).empty
    assert sc.settings(out)["title"] == "Sample chemistry"
