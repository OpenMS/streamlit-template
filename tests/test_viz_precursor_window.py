"""Findings on the precursor window from the precursor errors of the matches."""
import random

from src.viz.identification.precursor_mass_error import (
    MIN_MATCHES, needed_window, window_findings,
)


def _normal(n, mean, sd, seed=1):
    rng = random.Random(seed)
    return [rng.gauss(mean, sd) for _ in range(n)]


def _checks(findings):
    return [f["check"] for f in findings]


def test_well_centred_window_has_no_finding():
    assert window_findings(_normal(500, 0.2, 2.5), 10, 10) == []


def test_too_few_matches_say_nothing():
    assert window_findings(_normal(MIN_MATCHES - 1, 8, 1), 10, 10) == []


def test_offset_offers_a_wider_window():
    findings = window_findings(_normal(500, 5, 1), 10, 10)
    assert _checks(findings) == ["Off-centre"]
    assert findings[0]["window"] == (50.0, 50.0)
    assert "+5" in findings[0]["finding"]


def test_small_offset_on_narrow_window_is_noise():
    # half the window, but below 1 ppm
    assert window_findings(_normal(500, 0.8, 0.2), 1.5, 1.5) == []


def test_pile_up_at_the_edge():
    errors = [e for e in _normal(2000, 0, 8) if abs(e) <= 10]
    findings = window_findings(errors, 10, 10)
    assert "Cut off at the edge" in _checks(findings)
    assert all(f["window"][0] > 10 for f in findings)


def test_wide_window_is_reported_with_the_needed_one():
    errors = _normal(1000, 0, 1.5)
    findings = window_findings(errors, 20, 20)
    assert _checks(findings) == ["Wider than needed"]
    needed = needed_window(errors)
    assert findings[0]["window"] == (needed, needed)
    assert needed < 10


def test_wide_window_not_reported_when_the_search_calibrated():
    assert window_findings(_normal(1000, 0, 1.5), 20, 20, calibrated=True) == []


def test_asymmetric_window_uses_its_side():
    # +6 ppm is within a third of a +20 ppm upper side
    assert "Off-centre" not in _checks(window_findings(_normal(500, 6, 1), 5, 20))
    assert "Off-centre" in _checks(window_findings(_normal(500, 6, 1), 20, 5))


def test_wider_than_fifty_is_doubled():
    findings = window_findings(_normal(500, 30, 3), 60, 60)
    assert findings[0]["window"] == (120.0, 120.0)


def test_non_finite_errors_are_ignored():
    errors = _normal(500, 0.2, 2.5) + [float("nan"), None]
    assert window_findings(errors, 10, 10) == []


def test_needed_window_keeps_a_heavy_tail():
    # 99 % within ±2 ppm, but 1 % of correct matches out to 12 ppm
    errors = _normal(990, 0, 0.7) + [12.0 if i % 2 else -12.0 for i in range(10)]
    assert needed_window(errors) >= 12
