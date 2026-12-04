import pytest

from mirrordash_tesla.units import (
    convert_km,
    format_distance,
    format_rate,
    resolve_unit,
    unit_label,
)

NNBSP = " "


@pytest.mark.parametrize("setting,globals_,expected", [
    ("mirror", {"distance_unit": "miles"}, "miles"),
    ("mirror", {"distance_unit": "km"}, "km"),
    ("mirror", {}, "km"),
    ("mirror", None, "km"),
    ("km", {"distance_unit": "miles"}, "km"),
    ("miles", {"distance_unit": "km"}, "miles"),
    ("mil", {"distance_unit": "km"}, "mil"),
    (None, {"distance_unit": "miles"}, "miles"),
])
def test_resolve_unit(setting, globals_, expected):
    assert resolve_unit(setting, globals_) == expected


def test_convert_and_labels():
    assert convert_km(100, "km") == 100
    assert convert_km(160.9344, "miles") == pytest.approx(100)
    assert convert_km(310, "mil") == 31
    assert [unit_label(u) for u in ("km", "miles", "mil")] == ["km", "mi", "mil"]


def test_distance_swedish_uses_narrow_space_for_thousands():
    assert format_distance(12345.4, "km", "sv") == f"12{NNBSP}345 km"
    assert format_distance(999, "km", "sv") == "999 km"


def test_distance_english_uses_comma():
    assert format_distance(12345.4, "km", "en") == "12,345 km"


def test_distance_rounds_half_up_and_to_whole_numbers():
    assert format_distance(2.5, "km", "en") == "3 km"
    assert format_distance(312, "mil", "sv") == "31 mil"
    assert format_distance(1000, "miles", "en") == "621 mi"
    assert format_distance(15000, "mil", "en") == "1,500 mil"


def test_rate():
    assert format_rate(38, "km", "sv") == "+ 38 km/h"
    assert format_rate(38.6, "km", "en") == "+ 39 km/h"
    assert format_rate(38.6, "miles", "sv") == "+ 24 mi/h"
    assert format_rate(38, "mil", "sv") == "+ 3,8 mil/h"
    assert format_rate(38, "mil", "en") == "+ 3.8 mil/h"
