"""Tests for sparkline SVG builder."""

import pytest

from address_validator.routers.admin._sparkline import SPARKLINE_CONFIG, build_sparkline_svg

LIGHT_CARD = "#ffffff"
DARK_CARD = "#1f2937"  # gray-800


def test_build_sparkline_normal_data() -> None:
    """Normal data produces an SVG with a polyline and trend label."""
    points = [3.0, 7.0, 2.0, 9.0, 5.0]
    svg = build_sparkline_svg(points, color="#6d4488", label="Test sparkline")
    assert "<svg" in svg
    assert 'role="img"' in svg
    assert "Test sparkline" in svg
    assert "<polyline" in svg
    assert "#6d4488" in svg
    # Trend descriptor appended to label.
    assert "trending" in svg or "stable" in svg


def test_build_sparkline_empty_data() -> None:
    """Empty data shows flat line and 'No data' text."""
    svg = build_sparkline_svg([], color="#6d4488", label="Empty")
    assert "<svg" in svg
    assert "No data" in svg
    assert "<line" in svg


def test_build_sparkline_all_zeros() -> None:
    """All-zero data shows flat line and 'No data' text."""
    svg = build_sparkline_svg([0, 0, 0, 0], color="#6d4488", label="Zeros")
    assert "No data" in svg
    assert "<line" in svg


def test_build_sparkline_single_point() -> None:
    """Single data point renders without error."""
    svg = build_sparkline_svg([5.0], color="#6d4488", label="Single")
    assert "<svg" in svg
    assert "#6d4488" in svg
    assert "steady" in svg  # constant (single point) → flat line with "steady"


def test_build_sparkline_constant_nonzero() -> None:
    """Constant non-zero data shows flat line with 'steady' (no 'No data')."""
    svg = build_sparkline_svg([5, 5, 5], color="#2d9f9f", label="Constant")
    assert "No data" not in svg
    assert "steady" in svg
    assert "<line" in svg


def test_build_sparkline_label_escaped() -> None:
    """Labels with special characters are HTML-escaped in aria-label."""
    svg = build_sparkline_svg([1, 2, 3], color="#6d4488", label='Rate "high" & rising')
    assert "Rate &quot;high&quot; &amp; rising" in svg


def test_sparkline_config_has_all_keys() -> None:
    """SPARKLINE_CONFIG has entries for all 5 dashboard cards."""
    expected = {"requests_all", "requests_7d", "requests_24h", "cache_hit_rate", "error_rate"}
    assert set(SPARKLINE_CONFIG.keys()) == expected


def test_sparkline_carries_a_color_per_theme() -> None:
    svg = build_sparkline_svg([1, 2, 3], color="#6d4488", dark_color="#a77fc2")
    assert 'style="--sparkline-light:#6d4488;--sparkline-dark:#a77fc2"' in svg
    assert 'stroke="currentColor"' in svg


def _luminance(color: str) -> float:
    channels = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    red, green, blue = (
        c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels
    )
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _contrast(a: str, b: str) -> float:
    low, high = sorted((_luminance(a), _luminance(b)))
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize("key", SPARKLINE_CONFIG)
def test_sparkline_strokes_stand_out_from_their_card(key: str) -> None:
    """WCAG 1.4.11: the trend is drawn only in this line, so it needs 3:1."""
    light, dark, _ = SPARKLINE_CONFIG[key]
    assert _contrast(light, LIGHT_CARD) >= 3
    assert _contrast(dark, DARK_CARD) >= 3
