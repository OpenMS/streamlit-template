"""The shift localization plot: counts per run become percentages per step."""

import polars as pl

from src.viz.identification import shift_localization as sl


def _counts(*rows):
    return pl.DataFrame(rows, schema=["group", "run", "ms2", "identified", "shifted", "held"], orient="row")


def test_steps_are_shares_of_their_reference():
    table = sl.step_table(_counts(("A", "r1", 200, 50, 20, 5)))
    assert table["step"].to_list() == [label for label, _, _ in sl.STEPS]
    assert table["percent"].to_list() == [25.0, 40.0, 10.0]
    assert table["total"].to_list() == [200, 50, 50]
    assert "20 of 50 identified" in table["hover"][1]


def test_runs_without_spectra_or_identifications_are_left_out():
    table = sl.step_table(_counts(("A", "r1", 0, 0, 0, 0), ("A", "r2", 10, 0, 0, 0)))
    assert table["run"].to_list() == ["r2"]
    assert table["percent"].to_list() == [0.0]


def test_one_run_draws_bars_several_draw_boxes():
    one = sl.settings(sl.step_table(_counts(("A", "r1", 100, 40, 10, 2))))
    assert one["mode"] == "bars" and one["orientation"] == "h"
    assert "100 MS2 spectra" in one["title"]
    several = sl.settings(sl.step_table(_counts(
        ("A", "r1", 100, 40, 10, 2), ("A", "r2", 90, 30, 9, 3), ("B", "r3", 80, 20, 5, 1))))
    assert several["mode"] == "box" and several["show_legend"]
    assert "3 runs" in several["title"]


def test_empty_counts():
    table = sl.step_table(_counts())
    assert table.is_empty()
    assert sl.settings(table)["mode"] == "bars"
