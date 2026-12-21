"""Oligomer table: the candidate compositions of a protein complex in one
spectrum, one row each, with the copies of every subunit, the charge, where the
composition sits in the isolation window (and the adducts that would explain
its mass offset, one of which can be picked), its charge states in the full
scan, how likely a wrong composition fits this well, and the structures that
hold the composition. Clicking a structure reports it to the page.

Insight component: ``OligomerTable``. It keeps no cache: the rows of the shown
spectrum are passed with each render (``set_oligomers(payload(...))``) and
clicks reach ``on_action``. Columns of a row: ``group``, ``copies``
([[subunit, copies, colour], ...]), ``charge``, ``chance``, ``inside``,
``in_window``, ``mz``, ``window_charge``, ``delta``, ``fits``
([{'label', 'mass', 'error'}]), ``pick``, ``spectrum`` ({'low', 'high', 'top',
'peaks', 'states'}) and ``chips`` ([{'id', 'label', 'kind', 'title'}]).
"""

from __future__ import annotations

import math

COMPONENT = "OligomerTable"

ROW_COLUMNS = (
    "group", "copies", "charge", "chance", "inside", "in_window", "mz",
    "window_charge", "delta", "fits", "pick", "spectrum", "chips",
)


def _json_value(value):
    """``value`` with every NaN or infinite float (a missing cell of a
    DataFrame) replaced by None, inside lists and dicts too, so the payload
    stays valid JSON."""
    if isinstance(value, float):
        return None if math.isnan(value) or math.isinf(value) else value
    if isinstance(value, dict):
        return {k: _json_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(v) for v in value]
    return value


def settings(title: str | None = "Oligomeric state", settings_label: str | None = None,
             **overrides) -> dict:
    """Constructor arguments; ``settings_label`` adds a button whose click
    reaches the ``on_action`` handler as ``{'op': 'settings'}``."""
    return dict(title=title, settings_label=settings_label) | overrides


def payload(rows, headline: str | None = None, headline_color: str | None = None,
            caption: str | None = None, window: dict | None = None,
            has_ms1: bool = True, selected: list | None = None) -> dict:
    """The data of one spectrum for ``set_oligomers``.

    ``rows`` is a list of dicts or a DataFrame with the columns above (those
    missing are left out, others dropped; ``copies`` is always there, empty
    when not given, since the table draws it for every row); ``window`` is ``{'low', 'high',
    'peak'}`` in m/z, ``selected`` the ``[row, chip id]`` of the structure shown.
    """
    if hasattr(rows, "to_dicts"):
        rows = rows.to_dicts()
    elif hasattr(rows, "to_dict"):
        rows = rows.to_dict("records")
    kept = []
    for row in rows:
        item = {k: _json_value(row[k]) for k in ROW_COLUMNS if k in row}
        if not item.get("copies"):
            item["copies"] = []
        kept.append(item)
    data = {"rows": kept, "has_ms1": has_ms1, "selected": selected}
    for key, value in (("headline", headline), ("headline_color", headline_color),
                       ("caption", caption), ("window", window)):
        if value is not None:
            data[key] = value
    return data
