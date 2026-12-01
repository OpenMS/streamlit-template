"""Scores and q-values that reach 1e-16 are shown readably, and the shift table
is tall enough for its rows."""

from src.viz.identification import mass_shift_matches, mass_shift_table, protein_psms


def _score(settings):
    return next(c for c in settings["column_definitions"] if c["field"] == "score")


def test_error_probability_score_is_scientific():
    assert _score(mass_shift_matches.settings())["formatter"] == "scientific"


def test_higher_is_better_score_keeps_decimals():
    score = _score(mass_shift_matches.settings(ascending=False))
    assert score["formatter"] == "fixed" and score["formatterParams"]["precision"] == 2


def test_psm_score_and_qvalue_are_scientific():
    overrides = protein_psms.settings()["column_overrides"]
    assert overrides["score"]["formatter"] == "scientific"
    assert overrides["q-value"]["formatter"] == "scientific"


def test_shift_table_fits_three_rows():
    # toolbar, header and footer (124 px) plus 34 px per row; three rows were cut to two
    assert mass_shift_table.height(3) == 226
    assert mass_shift_table.height(100) == 376
