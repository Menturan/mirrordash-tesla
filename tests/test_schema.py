"""config_schema.json and the field catalog say the same, and the schema follows the SDK's rules we rely on."""

import json
import re
from pathlib import Path

import pytest

from mirrordash_tesla import fields, plugin
from mirrordash_tesla.parse import parse_float

PACKAGE = Path(plugin.__file__).parent
SCHEMA = json.loads((PACKAGE / "config_schema.json").read_text())
PROPS = SCHEMA["properties"]


def test_the_fields_setting_lists_exactly_the_catalog_with_its_defaults():
    setting = PROPS["fields"]
    assert setting["items"]["enum"] == list(fields.KEYS)
    assert setting["items"]["enum_titles"] == [f.title for f in fields.CATALOG]
    assert setting["default"] == fields.DEFAULTS
    assert len(set(fields.KEYS)) == len(fields.KEYS)


def test_the_defaults_are_the_agreed_ones():
    off = {f.key for f in fields.CATALOG if not f.default}
    assert off == {"software", "open_parts"}


def test_every_catalog_field_has_its_label_in_both_languages_where_it_needs_one():
    for language in ("en", "sv"):
        texts = json.loads((PACKAGE / "translations" / f"{language}.json").read_text())
        for key in ("title", "charging", "parked", "driving", "asleep_since", "budget_exhausted", "low_battery",
                    "updated", "limit", "label_power", "label_full", "label_inside", "label_outside",
                    "label_odometer", "label_software", "label_tires", "label_insurance", "login_heading"):
            assert key in texts, (language, key)


def test_the_translations_have_the_same_keys():
    en, sv = (json.loads((PACKAGE / "translations" / f"{n}.json").read_text()) for n in ("en", "sv"))
    assert set(en) == set(sv)


def test_the_settings_defaults():
    assert PROPS["source"]["default"] == "fleet" and PROPS["unit"]["default"] == "mirror"
    assert PROPS["monthly_requests"]["default"] == 4500 and PROPS["interval"]["default"] == 30
    assert PROPS["region"]["default"] == "eu" and SCHEMA["preferred_width"] == "28rem"
    assert PROPS["client_secret"]["format"] == "password" and PROPS["token"]["format"] == "password"
    assert PROPS["auth_response"]["format"] == "password" and PROPS["url"]["format"] == "lan-url"


def test_the_login_needs_the_mirror_that_can_skip_the_fetch_cache():
    assert SCHEMA["requires_mirrordash"] == "0.21.5"


def test_the_odometer_at_start_defaults_to_empty_so_it_means_not_set():
    assert PROPS["insurance_odometer"]["default"] == "" and PROPS["insurance_allowed"]["default"] == ""


@pytest.mark.parametrize("name", ["insurance_odometer", "insurance_allowed"])
def test_the_insurance_numbers_are_text_that_may_be_empty(name):
    """The mirror casts an empty number input to "" and rejects it, so these are text with a pattern."""
    prop = PROPS[name]
    assert prop["type"] == "string" and "minimum" not in prop and prop["pattern_message"]
    pattern = re.compile(prop["pattern"])
    for good in ("", "0", "12345", "12345.5", "12345,5"):
        assert pattern.fullmatch(good), good
    for bad in ("-1", "1e5", "12 345", "abc", "1.", ".5", "1,2,3"):
        assert not pattern.fullmatch(bad), bad


@pytest.mark.parametrize("text, expected", [("", None), ("12345,5", 12345.5), ("12345.5", 12345.5), ("0", 0.0),
                                            (" 7 ", 7.0), (None, None), (12000, 12000.0), ("abc", None),
                                            ("inf", None), ("nan", None)])
def test_what_the_owner_typed_for_the_insurance_numbers_is_read(text, expected):
    assert parse_float(text) == expected


def test_the_insurance_start_must_be_a_real_looking_date_or_empty():
    pattern = re.compile(PROPS["insurance_start"]["pattern"])
    for good in ("", "2026-06-10", "2026-12-31"):
        assert pattern.fullmatch(good), good
    for bad in ("2026-13-01", "2026-00-10", "2026-06-00", "2026-06-32", "2026-6-1", "20260610"):
        assert not pattern.fullmatch(bad), bad


def test_the_charging_speed_title_is_unit_neutral_and_the_swedish_inside_label_is_inne():
    assert "Charging speed (distance added per hour)" in PROPS["fields"]["items"]["enum_titles"]
    sv = json.loads((PACKAGE / "translations" / "sv.json").read_text())
    assert sv["label_inside"] == "Inne"


def test_every_month_has_an_abbreviation_in_both_languages():
    for language in ("en", "sv"):
        texts = json.loads((PACKAGE / "translations" / f"{language}.json").read_text())
        assert all(f"month_{n}" in texts for n in range(1, 13)), language


def test_pattern_messages_read_after_the_title_with_no_final_period():
    """The core writes "<title> <message>." and uses it as the browser's tooltip."""
    for name in ("insurance_start", "insurance_odometer", "insurance_allowed"):
        message = PROPS[name]["pattern_message"]
        assert message.startswith("must be ") and not message.endswith("."), message
