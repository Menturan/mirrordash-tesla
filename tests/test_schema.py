"""config_schema.json and the field catalog say the same, and the schema follows the SDK's rules we rely on."""

import json
from pathlib import Path

from mirrordash_tesla import fields, plugin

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


def test_the_odometer_at_start_has_no_default_so_empty_means_not_set():
    assert "default" not in PROPS["insurance_odometer"]


def test_the_charging_speed_title_is_unit_neutral_and_the_swedish_inside_label_is_inne():
    assert "Charging speed (distance added per hour)" in PROPS["fields"]["items"]["enum_titles"]
    sv = json.loads((PACKAGE / "translations" / "sv.json").read_text())
    assert sv["label_inside"] == "Inne"


def test_every_month_has_an_abbreviation_in_both_languages():
    for language in ("en", "sv"):
        texts = json.loads((PACKAGE / "translations" / f"{language}.json").read_text())
        assert all(f"month_{n}" in texts for n in range(1, 13)), language
