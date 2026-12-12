"""The fragment tolerance findings of the visualization library."""
import random

from src.viz.identification.fragment_errors import (
    MIN_FRAGMENTS, error_spread, tolerance_findings,
)


def _errors(n=2000, mid=0.0, sd=3.0, tolerance=20.0, noise=0.1, seed=1):
    """Matched fragment errors: true matches around ``mid``, noise peaks spread
    evenly over the tolerance, nothing outside it."""
    rng = random.Random(seed)
    out = []
    while len(out) < n:
        e = rng.uniform(-tolerance, tolerance) if rng.random() < noise else rng.gauss(mid, sd)
        if abs(e) <= tolerance:
            out.append(e)
    return out


def test_centred_errors_that_fit_give_nothing():
    files = {"a": _errors(seed=1), "b": _errors(seed=2)}
    assert tolerance_findings(files, 20) == []


def test_too_few_fragments_give_nothing():
    assert error_spread(list(range(MIN_FRAGMENTS - 1))) is None
    assert tolerance_findings({"a": _errors(n=MIN_FRAGMENTS - 1, mid=12)}, 20) == []


def test_offset_offers_a_wider_tolerance_and_names_the_files():
    files = {"a": _errors(mid=9, seed=1), "b": _errors(seed=2)}
    findings = tolerance_findings(files, 20)
    off = [f for f in findings if f["check"] == "Off-centre"]
    assert off and off[0]["files"] == ["a"] and off[0]["tolerance"] == 40
    assert "1 of 2 files" in off[0]["finding"] and "calibration" in off[0]["finding"]
    assert all(f["tolerance"] > 20 for f in findings)


def test_calibrated_offset_does_not_offer_calibration():
    findings = tolerance_findings({"a": _errors(mid=9)}, 20, calibrated=True)
    assert findings and "calibration" not in findings[0]["finding"]


def test_errors_that_fill_the_tolerance():
    findings = tolerance_findings({"a": _errors(sd=9)}, 20)
    assert [f["check"] for f in findings] == ["Fills the tolerance"]
    assert findings[0]["tolerance"] == 40 and "the file" in findings[0]["finding"]


def test_wider_than_needed_only_when_every_file_needs_less():
    tight = {"a": _errors(sd=1.0, noise=0.02, seed=1), "b": _errors(sd=1.2, noise=0.02, seed=2)}
    findings = tolerance_findings(tight, 20)
    assert [f["check"] for f in findings] == ["Wider than needed"]
    assert 4 <= findings[0]["tolerance"] < 10
    assert "every file" in findings[0]["finding"]
    tight["c"] = _errors(sd=3.0, seed=3)
    assert tolerance_findings(tight, 20) == []


def test_wider_than_needed_not_for_a_calibrated_search():
    assert tolerance_findings({"a": _errors(sd=1.0, noise=0.02)}, 20, calibrated=True) == []


def test_bad_values_and_tolerance_are_ignored():
    errors = _errors(sd=1.0, noise=0.02) + [None, "x", float("nan")]
    assert tolerance_findings({"a": errors}, 20)[0]["check"] == "Wider than needed"
    assert tolerance_findings({"a": errors}, 0) == []
    assert tolerance_findings({}, 20) == []


def test_narrower_only_when_rounding_keeps_it_below_the_tolerance():
    tiny = [-0.01, 0.01] * 50
    assert tolerance_findings({"a.mzML": tiny}, 0.5) == []
    assert tolerance_findings({"a.mzML": [0.0] * 100}, 20.0) == []


def test_files_with_too_few_errors_still_count():
    ok = _errors(mid=8.0, sd=1.0)
    findings = tolerance_findings({"a.mzML": ok, "b.mzML": ok, "c.mzML": ok[:99]}, 20.0)
    assert "2 of 3 files" in findings[0]["finding"]
