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
