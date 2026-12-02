"""The Auto-merge workflow closes an app's Dependabot PR on template-owned files.

It decides that with the same `sync.app_owned` default as the template sync,
so both must agree on what an app owns when app.yaml does not say.
"""
import ast
import re
from pathlib import Path

import yaml

WORKFLOWS = Path(".github/workflows")


def _default(path):
    text = path.read_text(encoding="utf-8")
    m = re.search(r"default = (\[.*?\])\n", text, re.S)
    assert m, f"no app_owned default in {path}"
    return ast.literal_eval(re.sub(r"\s+", " ", m.group(1)))


def test_scope_default_matches_template_sync():
    assert _default(WORKFLOWS / "auto-merge.yml") == _default(WORKFLOWS / "template-sync.yml")


def test_actions_majors_grouped_apart():
    spec = yaml.safe_load(Path(".github/dependabot.yml").read_text(encoding="utf-8"))
    actions = next(u for u in spec["updates"] if u["package-ecosystem"] == "github-actions")
    types = [g.get("update-types") for g in actions["groups"].values()]
    assert ["minor", "patch"] in types and ["major"] in types


def test_merge_waits_for_scope():
    wf = yaml.safe_load((WORKFLOWS / "auto-merge.yml").read_text(encoding="utf-8"))
    merge = wf["jobs"]["merge"]
    assert merge["needs"] == "scope"
    assert "owner == 'app'" in merge["if"]
