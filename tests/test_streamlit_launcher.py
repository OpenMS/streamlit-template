"""The Streamlit launcher preloads heavy libraries on the main thread."""

import importlib.util
import re
import sys
import threading
import types
from pathlib import Path

from src import streamlit_launcher


def test_preload_imports_on_the_calling_thread(monkeypatch):
    seen = []
    module = types.ModuleType("fake_preloaded")
    monkeypatch.setitem(sys.modules, "fake_preloaded", module)
    real_import = streamlit_launcher.importlib.import_module

    def spy(name):
        seen.append((name, threading.current_thread() is threading.main_thread()))
        return real_import(name)

    monkeypatch.setattr(streamlit_launcher.importlib, "import_module", spy)
    assert streamlit_launcher.preload(("fake_preloaded",)) == ["fake_preloaded"]
    assert seen == [("fake_preloaded", True)]


def test_preload_skips_missing_modules():
    assert streamlit_launcher.preload(("no_such_module_xyz",)) == []


def test_main_preloads_then_runs_streamlit(monkeypatch):
    order = []
    monkeypatch.setattr(streamlit_launcher, "preload", lambda: order.append("preload"))
    from streamlit.web import cli

    def fake_main():
        order.append(("streamlit", list(sys.argv)))
        return 0

    monkeypatch.setattr(cli, "main", fake_main)
    monkeypatch.setattr(sys, "argv", list(sys.argv))
    assert streamlit_launcher.main(["run", "app.py", "local"]) == 0
    assert order == ["preload", ("streamlit", ["streamlit", "run", "app.py", "local"])]


def test_settings_preload_reads_the_list(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text('{"preload": ["scipy.stats", "", 3, "sklearn"]}')
    assert streamlit_launcher.settings_preload(path) == ["scipy.stats", "sklearn"]


def test_settings_preload_ignores_a_bad_file(tmp_path):
    assert streamlit_launcher.settings_preload(tmp_path / "missing.json") == []
    path = tmp_path / "settings.json"
    path.write_text("{not json")
    assert streamlit_launcher.settings_preload(path) == []
    path.write_text('{"preload": "scipy"}')
    assert streamlit_launcher.settings_preload(path) == []


def test_preload_modules_come_only_from_settings(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text('{"preload": ["pandas", "scipy.stats", "polars", "scipy.stats"]}')
    assert streamlit_launcher.preload_modules(path) == ("polars", "pandas", "scipy.stats")
    path.write_text("{}")
    assert streamlit_launcher.preload_modules(path) == ()


def test_preload_skips_a_module_that_fails_to_import(monkeypatch):
    real_import = streamlit_launcher.importlib.import_module

    def failing(name):
        if name == "broken_module":
            raise RuntimeError("boom")
        return real_import(name)

    monkeypatch.setattr(streamlit_launcher.importlib, "import_module", failing)
    lines = []
    loaded = streamlit_launcher.preload(("broken_module", "json"), log=lines.append)
    assert loaded == ["json"]
    assert any("broken_module failed to import" in line for line in lines)


def test_every_preload_in_settings_is_installed():
    """A module named in settings.json must be importable, or it is a typo."""
    for name in streamlit_launcher.settings_preload("settings.json"):
        assert importlib.util.find_spec(name) is not None, name


def test_polars_is_preloaded_when_the_app_depends_on_it():
    """polars imported first in a page's script thread can crash on Windows.

    openms-insight brings polars, so it counts too. settings.json is app-owned,
    so a template sync keeps an app's own preload list; this test runs in every
    app and catches a list that lost the entry.
    """
    names = {re.split(r"[<>=!~\[; ]", line.strip(), maxsplit=1)[0].lower()
             for req in ("requirements.txt", "requirements-app.txt", "requirements-nodeps.txt")
             if Path(req).exists()
             for line in Path(req).read_text(encoding="utf-8").splitlines()
             if line.strip() and not line.lstrip().startswith(("#", "-"))}
    if names & {"polars", "polars-lts-cpu", "openms-insight"}:
        assert "polars" in streamlit_launcher.settings_preload("settings.json")


def test_containers_start_streamlit_through_the_launcher():
    for path in ("docker/entrypoint.sh", "k8s/base/streamlit-deployment.yaml"):
        text = Path(path).read_text(encoding="utf-8")
        assert "python -m src.streamlit_launcher run app.py" in text, path
        assert "exec streamlit run" not in text, path


def test_hashed_component_files_are_kept_for_a_year(monkeypatch):
    from streamlit.web.server import component_request_handler

    # Put every handler back after the test, whichever ones the launcher wraps.
    for cls in vars(component_request_handler).values():
        if isinstance(cls, type) and "set_extra_headers" in vars(cls):
            monkeypatch.setattr(cls, "set_extra_headers", cls.set_extra_headers)
    try:
        from streamlit.web.server import bidi_component_request_handler as bidi
    except ImportError:
        bidi = None
    if bidi is not None:
        for cls in vars(bidi).values():
            if isinstance(cls, type) and "set_extra_headers" in vars(cls):
                monkeypatch.setattr(cls, "set_extra_headers", cls.set_extra_headers)

    handler = component_request_handler.ComponentRequestHandler
    assert handler in streamlit_launcher.cache_hashed_component_files()
    # A second call does not wrap the handler twice.
    streamlit_launcher.cache_hashed_component_files()

    class Fake:
        def __init__(self):
            self.headers = {}

        def set_header(self, name, value):
            self.headers[name] = value

    def headers(path):
        fake = Fake()
        handler.set_extra_headers(fake, path)
        return fake.headers.get("Cache-Control")

    insight = "openms_insight.rendering.bridge.streamlit_vue_component"
    assert headers(f"{insight}/hashed/index-6VIVes81.js") == streamlit_launcher.IMMUTABLE
    assert headers(f"{insight}/hashed/materialdesignicons-webfont-Dp5v-WZN.woff2") == streamlit_launcher.IMMUTABLE
    # Only the hashed/ folder counts, never a name that looks hashed.
    assert headers(f"{insight}/assets/index-6VIVes81.js") == "public"
    assert headers(f"{insight}/hashed/index.html") == "no-cache"
    assert headers(f"{insight}/index.html") == "no-cache"
    # Other components promise nothing about their hashed/ folders.
    assert headers("my_app.components.plot/hashed/index-6VIVes81.js") == "public"
    assert headers("my_app.components.plot/assets/my-ColorBar.js") == "public"
    assert headers("hashed/index-6VIVes81.js") == "public"
    assert headers("") == "no-cache"
