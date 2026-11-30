"""Proteins: the identified proteins of a run with their coverage, peptides,
PSMs, replicates and contaminant mark; contaminants hidden by a switch, a
search over accession, gene and name. A click picks the protein, which
narrows the peptides and PSMs.

Insight component: ``Table`` (columns generated from the frame). Columns:
``accession``, ``gene``, ``description``, ``coverage (%)``, ``contaminant``,
``not_contaminant``, ``replicates`` and counts, with one ``PSMs <sample>``
count per file or sample. More than ``SAMPLE_COLUMNS_SHOWN`` of those start
hidden, so a study of many files opens on the protein columns; the table's
column menu shows any of them again.
"""

from __future__ import annotations

COMPONENT = "Table"

HIDDEN = {"visible": False}

#: Per-sample count columns shown at first; above this they start hidden
SAMPLE_COLUMNS_SHOWN = 8

SAMPLE_PREFIX = "PSMs "


def sample_columns(fields: list[str]) -> list[str]:
    """The per-file or per-sample count columns among ``fields``."""
    return [f for f in fields if f.startswith(SAMPLE_PREFIX)]


def decimals(n: int) -> dict:
    return {"formatter": "money", "formatterParams": {"thousand": False, "precision": n}}


def settings(fields: list[str], numeric_filters=None, protein: str = "protein", title: str = "Proteins",
             sample_columns_shown: int = SAMPLE_COLUMNS_SHOWN, **overrides) -> dict:
    """Arguments of a generated-columns Table over a frame with ``fields``;
    ``column_overrides`` amends the generated columns. With more per-sample
    count columns than ``sample_columns_shown``, those start hidden (the
    column menu turns them on)."""
    per_sample = sample_columns(fields)
    hidden_samples = (
        {c: {**HIDDEN, "headerTooltip": "PSMs of this protein in this sample"} for c in per_sample}
        if len(per_sample) > sample_columns_shown else {}
    )
    replicates = (
        {"replicates": {"headerTooltip": "Most files of one condition with a PSM of this protein"}}
        if "replicates" in fields else {}
    )
    return dict(
        title=title, interactivity={protein: "accession"},
        column_overrides={
            "coverage (%)": decimals(1),
            "contaminant": {"formatter": "tickCross", "sorter": "boolean", "visible": False},
            "not_contaminant": HIDDEN, **replicates, **hidden_samples,
        },
        toggle_filters=[{"label": "Hide contaminants", "column": "not_contaminant", "default": True}],
        search=[c for c in ("accession", "gene", "description") if c in fields],
        search_placeholder="Accession, gene or name",
        **({"numeric_filters": numeric_filters} if numeric_filters is not None else {}),
    ) | overrides
