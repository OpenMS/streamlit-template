"""Settings in .streamlit/config.toml that the app relies on."""

from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11
    import tomli as tomllib

CONFIG = Path(__file__).resolve().parents[1] / ".streamlit" / "config.toml"


def test_large_elements_outlive_self_refreshing_fragments():
    # With Streamlit's default of 2 runs, fragments that refresh themselves
    # make the browser forget elements a full rerun then names by hash only
    # ("Cached ForwardMsg MISS").
    config = tomllib.loads(CONFIG.read_text(encoding="utf-8"))
    assert config["global"]["maxCachedMessageAge"] >= 20
