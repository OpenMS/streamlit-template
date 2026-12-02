"""OpenMS-Insight image downloads follow the sidebar's "image export format".

page_setup() hands the selectbox value to openms_insight.set_image_format().
The installed openms-insight is replaced
here by a fake module in ``sys.modules`` (restored by monkeypatch after each
test), and the call must be a no-op when the package is missing or is a
release without set_image_format.
"""

import json
import sys
import types

import pytest
from pathlib import Path

from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[1]  # AppTest resolves relative paths against the caller from Streamlit 1.55 on

PAGE = str(ROOT / "content" / "file_upload.py")

# The example app's upload page. An app that replaced the example has no such
# page and gets this test through the template sync, so it is skipped there.
pytestmark = pytest.mark.skipif(
    not Path(PAGE).exists(), reason="the example app's upload page is not part of this app"
)


@pytest.fixture
def app(tmp_path):
    at = AppTest.from_file(PAGE)
    with open("settings.json", "r", encoding="utf-8") as f:
        at.session_state.settings = json.load(f)
    at.session_state.settings["test"] = True
    # Keep the workspace this test writes out of the real workspaces folder.
    at.session_state.settings["workspaces_dir"] = str(tmp_path)
    at.secrets["workspace"] = "test"
    return at


def test_sidebar_format_reaches_insight(app, monkeypatch):
    calls = []
    fake = types.ModuleType("openms_insight")
    fake.set_image_format = calls.append
    monkeypatch.setitem(sys.modules, "openms_insight", fake)

    app.run(timeout=60)
    assert not app.exception
    assert calls and calls[-1] == app.session_state["image-format"] == "svg"

    app.selectbox(key="image-format").set_value("png").run(timeout=60)
    assert not app.exception
    assert calls[-1] == "png"


def test_insight_release_without_setting(app, monkeypatch):
    # An older release: the package imports, the function does not exist
    monkeypatch.setitem(sys.modules, "openms_insight", types.ModuleType("openms_insight"))
    app.run(timeout=60)
    assert not app.exception


def test_insight_not_installed(app, monkeypatch):
    # None in sys.modules makes any import of the name raise ImportError
    monkeypatch.setitem(sys.modules, "openms_insight", None)
    app.run(timeout=60)
    assert not app.exception


def test_options_follow_insight_list(app, monkeypatch):
    # The sidebar offers exactly the formats Insight lists, in its order
    fake = types.ModuleType("openms_insight")
    fake.IMAGE_FORMATS = ("png", "svg")
    fake.set_image_format = lambda fmt: None
    monkeypatch.setitem(sys.modules, "openms_insight", fake)
    app.run(timeout=60)
    assert not app.exception
    box = app.selectbox(key="image-format")
    assert box.options == ["png", "svg"]
    assert box.value == "svg"


def test_saved_format_insight_dropped(app, monkeypatch):
    # A saved format Insight no longer lists falls back to its first one
    fake = types.ModuleType("openms_insight")
    fake.IMAGE_FORMATS = ("png",)
    fake.set_image_format = lambda fmt: None
    monkeypatch.setitem(sys.modules, "openms_insight", fake)
    app.run(timeout=60)
    assert not app.exception
    assert app.selectbox(key="image-format").value == "png"
