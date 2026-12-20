"""Why a run was started, and why its settings were chosen.

An AI assistant that changes settings or starts a run says why
(``update_settings``/``start_run`` of ``src/agent_access``). The reasons are
kept in the workflow's params.json under ``REASONS_KEY`` until the next start,
which takes them into the run (``start.prepare``), so the run's processing
report can name them beside the settings. A setting's reason is shown only
while the setting still has the value it was given for, so a person who
changes it afterwards is not reported as following the assistant's reason.

Streamlit-free.
"""

from typing import Any, Dict, List, Optional, Tuple

REASONS_KEY = "_reasons"
MAX_TEXT = 2000


def _text(value) -> str:
    return str(value or "").strip()[:MAX_TEXT]


def setting_value(params: dict, key: str) -> Any:
    """The value of a setting as params.json keeps it: a general setting by
    name, a tool's parameter as ``<Tool>:<path>``."""
    tool, sep, path = key.partition(":")
    if sep and isinstance(params.get(tool), dict):
        path = path[2:] if path.startswith("1:") else path
        return params[tool].get(path)
    return params.get(key)


def normalize_key(key: str) -> str:
    tool, sep, path = key.partition(":")
    if sep and path.startswith("1:"):
        return f"{tool}:{path[2:]}"
    return key


def record(params: dict, why: Optional[str] = None,
           settings: Optional[Dict[str, str]] = None, by: str = "assistant") -> dict:
    """Return ``params`` with the reasons added for the next start.

    ``settings`` maps a setting (as passed to ``update_settings``) to its
    reason; its current value in ``params`` is kept with it. Earlier reasons
    for other settings stay."""
    stored = params.get(REASONS_KEY)
    reasons = dict(stored) if isinstance(stored, dict) and stored.get("pending") else {}
    chosen = dict(reasons.get("settings") or {})
    for key, reason in (settings or {}).items():
        if not isinstance(key, str) or not _text(reason):
            continue
        key = normalize_key(key)
        chosen[key] = {"value": setting_value(params, key), "why": _text(reason)}
    reasons["settings"] = chosen
    if _text(why):
        reasons["why"] = _text(why)
    reasons["by"] = by
    reasons["pending"] = True
    return {**params, REASONS_KEY: reasons}


def take(params: dict) -> Optional[dict]:
    """Remove the reasons from ``params`` (in place) and return those meant
    for this start, without the pending mark; None for none or stale ones."""
    reasons = params.pop(REASONS_KEY, None)
    if not isinstance(reasons, dict) or not reasons.get("pending"):
        return None
    return {k: v for k, v in reasons.items() if k != "pending"}


def for_report(params: Optional[dict], labels: Optional[Dict[str, str]] = None
               ) -> Tuple[str, str, List[List[str]]]:
    """(why the run was started, by whom, [[setting, value, reason]]) for the
    processing report, from the parameters a run started with."""
    params = params or {}
    reasons = params.get(REASONS_KEY)
    if not isinstance(reasons, dict) or reasons.get("pending"):
        return "", "", []
    labels = labels or {}
    rows = []
    for key, entry in (reasons.get("settings") or {}).items():
        if not isinstance(entry, dict) or not entry.get("why"):
            continue
        value = setting_value(params, key)
        if value != entry.get("value"):
            continue
        shown = ", ".join(map(str, value)) if isinstance(value, list) else value
        rows.append([labels.get(key, key), "" if shown is None else str(shown), entry["why"]])
    return _text(reasons.get("why")), str(reasons.get("by") or ""), rows
