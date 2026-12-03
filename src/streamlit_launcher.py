"""Start ``streamlit run`` after importing the app's heavy libraries.

The container (``docker/entrypoint.sh``, ``k8s/base``) and the desktop app
start Streamlit with ``python -m src.streamlit_launcher run app.py ...``
instead of ``streamlit run app.py ...``.

Preloading. Streamlit runs every page in the server process, so a library a
page imports stays imported for every later session. Without a preload the
first visitor after a restart waits for it: the daily first-load check measured
pandas at 4 to 10 s and pyopenms at 4 to 12 s on a cold disk, most of it reading
the files. The launcher imports them before the server starts, so a pod
becomes ready a few seconds later and the first page is drawn without that
wait. What is preloaded is the list ``"preload": ["module", ...]`` in
``settings.json``, nothing else; the template lists pandas and pyopenms, and an
app lists its own. A module that is not installed, or fails to import, is
skipped: the page that needs it imports it as before.

polars first, on the main thread. Streamlit runs ``app.py`` in a script thread
that ends after each rerun, so the first ``import polars`` of a plain
``streamlit run`` happens on a thread that later exits. On Windows, polars'
bundled allocator (mimalloc before 3.4.1) can then read the exited thread's
allocator state, and a later polars call on another thread dies with an access
violation (polars issues #29883 and #30362). Importing polars here, on the main
thread, which lives as long as the server, avoids that, so an app that uses
polars lists it in ``"preload"`` (a test checks this against requirements.txt)
and the launcher imports it before the other modules. Every module is imported
on the main thread for the same reason.

Component files kept by the browser. Every custom component, each Insight
plot and table among them, is an iframe of its own that loads its scripts and
stylesheet. Streamlit serves those files with ``Cache-Control: public`` and no
lifetime, so the browser asks the server again for every file in every frame,
each time a view is opened. openms-insight's build puts every script,
stylesheet and font in a ``hashed/`` folder under a name that carries a hash of
its content (``hashed/index-6VIVes81.js``), so such a file cannot change behind
its name, and the launcher lets browsers keep those for a year
(``cache_hashed_component_files``). The page of a component, and every file of
other components, keep Streamlit's headers.
"""

from __future__ import annotations

import importlib
import json
import sys
import time
from pathlib import Path

# Imported before every other preloaded module (see the module docstring).
FIRST = ("polars",)


def settings_preload(path: Path | str = "settings.json") -> list:
    """The modules ``settings.json`` adds to the preload (``"preload"``)."""
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8")).get("preload", [])
    except (OSError, ValueError, AttributeError):
        return []
    if not isinstance(value, list):
        return []
    return [m for m in value if isinstance(m, str) and m.strip()]


def preload_modules(path: Path | str = "settings.json") -> tuple:
    """The modules of ``settings.json``'s ``"preload"``, each once, polars first."""
    modules = list(dict.fromkeys(settings_preload(path)))
    return tuple(sorted(modules, key=lambda m: m not in FIRST))


def preload(modules=None, log=None) -> list:
    """Import ``modules`` and return the names that imported.

    A module that is not installed, or raises while importing, is skipped and
    named in the log, so the server starts as it would without it.
    """
    if modules is None:
        modules = preload_modules()
    log = log or (lambda msg: print(msg, file=sys.stderr, flush=True))
    loaded = []
    for name in modules:
        start = time.perf_counter()
        try:
            importlib.import_module(name)
        except ImportError:
            continue
        except Exception as e:  # pylint: disable=broad-except
            log(f"preload: {name} failed to import, skipped ({type(e).__name__}: {e})")
            continue
        loaded.append(name)
        log(f"preload: {name} in {time.perf_counter() - start:.1f} s")
    return loaded


# Components whose builds guarantee that every file in a hashed/ folder is
# named by a hash of its content. Streamlit names a component by the module
# that declares it, and that name is the first part of a file's path. Only
# openms-insight's build makes that promise (its vite.config.ts), so another
# component's hashed/ folder keeps Streamlit's headers.
HASHED_COMPONENTS = ("openms_insight.",)
# Folder of such a build that holds only files named by a hash of their
# content. The path alone decides, so a file whose name merely looks hashed is
# never kept.
HASHED_FOLDER = "hashed"
IMMUTABLE = "public, max-age=31536000, immutable"


def is_hashed_file(path: str) -> bool:
    """Whether a file sits in a ``hashed/`` folder of a component that promises it.

    ``path`` is the component handler's: the component's name, then the path
    of the file in its build.
    """
    parts = path.replace("\\", "/").split("/")
    if len(parts) < 3 or not parts[0].startswith(HASHED_COMPONENTS):
        return False
    return HASHED_FOLDER in parts[1:-1] and not parts[-1].endswith(".html")


def cache_hashed_component_files() -> list:
    """Let browsers keep component files whose names carry a content hash.

    Wraps ``set_extra_headers`` of Streamlit's component file handlers, so a
    hashed file is sent with a one-year ``immutable`` lifetime; everything else
    keeps Streamlit's own headers. Returns the handlers it changed (none when a
    Streamlit version has neither).
    """
    changed = []
    for module_name, class_name in (
        ("streamlit.web.server.component_request_handler", "ComponentRequestHandler"),
        ("streamlit.web.server.bidi_component_request_handler", "BidiComponentRequestHandler"),
    ):
        try:
            handler = getattr(importlib.import_module(module_name), class_name)
        except (ImportError, AttributeError):
            continue
        original = handler.set_extra_headers
        if getattr(original, "_keeps_hashed_files", False):
            changed.append(handler)
            continue

        def set_extra_headers(self, path, _original=original):
            _original(self, path)
            if is_hashed_file(path):
                self.set_header("Cache-Control", IMMUTABLE)

        set_extra_headers._keeps_hashed_files = True
        handler.set_extra_headers = set_extra_headers
        changed.append(handler)
    return changed


def main(argv=None) -> int:
    preload()
    cache_hashed_component_files()
    from streamlit.web import cli

    sys.argv = ["streamlit", *(sys.argv[1:] if argv is None else argv)]
    return cli.main()


if __name__ == "__main__":
    sys.exit(main())
