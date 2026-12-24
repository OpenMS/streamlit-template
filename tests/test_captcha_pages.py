"""Online, the captcha guards the workflow pages only: pages that explain the
app (Quick Start, Documentation) open without it."""
import json
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest


def _online(page, monkeypatch, tmp_path):
    monkeypatch.setenv("WORKSPACES_DIR", str(tmp_path))
    # AppTest resolves a relative path against the calling file, not the
    # working directory, so pass the page's absolute path.
    app = AppTest.from_file(Path(page).resolve())
    settings = json.loads(Path("settings.json").read_text())
    settings["online_deployment"] = True
    for tracker in settings["analytics"].values():
        tracker["enabled"] = False
    app.session_state.settings = settings
    return app


@pytest.mark.parametrize("page", ["content/documentation.py"])
def test_explaining_pages_open_without_captcha(page, monkeypatch, tmp_path):
    app = _online(page, monkeypatch, tmp_path)
    app.run(timeout=30)
    assert not app.exception
    assert app.title and app.title[0].value == "Documentation"
    assert "controllo" not in app.session_state  # never asked


def test_quickstart_and_documentation_skip_captcha():
    for page in ("content/quickstart.py", "content/documentation.py"):
        assert "captcha=False" in Path(page).read_text(), page


def test_workflow_page_still_asks(monkeypatch, tmp_path):
    monkeypatch.delenv("CAPTCHA_ENABLED", raising=False)
    app = _online("content/topp_workflow_parameter.py", monkeypatch, tmp_path)
    app.run(timeout=30)
    assert not app.exception
    # the captcha was asked and is not solved yet
    assert app.session_state["controllo"] is False


def test_captcha_setting_and_environment():
    from src.common.captcha_ import captcha_enabled

    assert captcha_enabled({}, environ={})
    assert not captcha_enabled({"captcha": {"enabled": False}}, environ={})
    # the environment variable decides per deployment
    for off in ("false", "0", "no", "OFF"):
        assert not captcha_enabled({}, environ={"CAPTCHA_ENABLED": off})
    assert captcha_enabled(
        {"captcha": {"enabled": False}}, environ={"CAPTCHA_ENABLED": "true"}
    )
    # empty means unset
    assert not captcha_enabled(
        {"captcha": {"enabled": False}}, environ={"CAPTCHA_ENABLED": ""}
    )


def test_workflow_page_without_captcha(monkeypatch, tmp_path):
    monkeypatch.setenv("CAPTCHA_ENABLED", "false")
    app = _online("content/topp_workflow_parameter.py", monkeypatch, tmp_path)
    app.run(timeout=30)
    assert not app.exception
    assert app.session_state["controllo"] is True
    assert not any("robot" in t.value for t in app.title)


def _with_matomo(page, monkeypatch, tmp_path, online=True):
    app = _online(page, monkeypatch, tmp_path)
    app.session_state.settings["online_deployment"] = online
    app.session_state.settings["analytics"]["matomo"]["enabled"] = True
    return app


# Quick Start cannot run on its own in AppTest (its page links need the
# navigation of app.py), so Documentation stands for the pages without captcha.
@pytest.mark.parametrize("page", ["content/documentation.py"])
def test_consent_is_asked_on_pages_without_captcha(page, monkeypatch, tmp_path):
    """The tracking consent does not wait for the captcha: the first page a
    visitor opens asks for it. A page that only explains the app is drawn
    below the banner, so it opens even when the banner cannot load."""
    app = _with_matomo(page, monkeypatch, tmp_path)
    app.run(timeout=30)
    assert not app.exception
    assert app.session_state["tracking_consent"] is None  # asked, not answered
    assert app.title  # drawn below the banner, without waiting
    assert "controllo" not in app.session_state  # no captcha on this page


def test_analysis_page_waits_for_consent(monkeypatch, tmp_path):
    """A page with the captcha shows nothing, not even the captcha, until the
    visitor answered the consent banner."""
    app = _with_matomo("content/topp_workflow_parameter.py", monkeypatch, tmp_path)
    app.run(timeout=30)
    assert not app.exception
    assert app.session_state["tracking_consent"] is None
    assert not app.title
    assert "controllo" not in app.session_state


def test_consent_answered_opens_page_and_tracks(monkeypatch, tmp_path):
    app = _with_matomo("content/documentation.py", monkeypatch, tmp_path)
    app.session_state.tracking_consent = {"matomo": True}
    app.run(timeout=30)
    assert not app.exception
    assert app.title and app.title[0].value == "Documentation"
    assert app.session_state["tracking_consent"] == {"matomo": True}


def test_local_app_never_asks_for_consent(monkeypatch, tmp_path):
    app = _with_matomo("content/documentation.py", monkeypatch, tmp_path, online=False)
    monkeypatch.setattr(
        "src.common.common.local_workspaces_dir", lambda settings: tmp_path, raising=False
    )
    app.run(timeout=30)
    assert not app.exception
    assert app.title and app.title[0].value == "Documentation"


def test_tracking_services():
    from src.common.captcha_ import tracking_services

    settings = {
        "online_deployment": True,
        "analytics": {
            "google-analytics": {"enabled": False},
            "piwik-pro": {"enabled": False},
            "matomo": {"enabled": True},
        },
    }
    assert tracking_services(settings) == {
        "google_analytics": False, "piwik_pro": False, "matomo": True,
    }
    settings["online_deployment"] = False
    assert not any(tracking_services(settings).values())
    assert not any(tracking_services({}).values())
