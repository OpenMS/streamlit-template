"""The protein table hides its per-sample count columns for a study of many files."""

from src.viz.identification import protein_table

BASE = ["accession", "gene", "coverage (%)", "peptides", "PSMs", "found in", "contaminant", "not_contaminant"]


def _fields(samples: int) -> list[str]:
    return BASE + [f"PSMs sample{i}" for i in range(samples)]


def test_few_samples_stay_shown():
    overrides = protein_table.settings(_fields(protein_table.SAMPLE_COLUMNS_SHOWN))["column_overrides"]
    assert not any(c.startswith("PSMs ") for c in overrides)


def test_many_samples_start_hidden_but_stay_in_the_column_menu():
    fields = _fields(protein_table.SAMPLE_COLUMNS_SHOWN + 1)
    overrides = protein_table.settings(fields)["column_overrides"]
    for column in protein_table.sample_columns(fields):
        assert overrides[column]["visible"] is False
    # the protein's total is not a per-sample column
    assert "PSMs" not in overrides
    assert overrides["not_contaminant"] == protein_table.HIDDEN


def test_threshold_is_an_option():
    overrides = protein_table.settings(_fields(3), sample_columns_shown=2)["column_overrides"]
    assert overrides["PSMs sample0"]["visible"] is False
