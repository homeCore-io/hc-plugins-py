import dataclasses

import pytest

from hc_esphome import settings
from hc_esphome.plugin import capabilities


def test_defaults_without_a_table():
    assert settings.read({}).keepalive_secs == 10
    assert settings.read({"homecore": {"plugin_id": "plugin.esphome"}}).keepalive_secs == 10


def test_keepalive_is_read():
    assert settings.read({"esphome": {"keepalive_secs": 30}}).keepalive_secs == 30


@pytest.mark.parametrize("bad", [0, 4, 61, 10.5, "10", True, None])
def test_a_wrong_keepalive_is_refused_and_named(bad):
    with pytest.raises(ValueError, match="keepalive_secs"):
        settings.read({"esphome": {"keepalive_secs": bad}})


def test_esphome_must_be_a_table():
    with pytest.raises(ValueError, match=r"\[esphome\]"):
        settings.read({"esphome": 10})


def test_every_setting_is_in_the_form_and_the_schema():
    read = {f"esphome.{f.name}" for f in dataclasses.fields(settings.Settings)}
    form = {f["key"] for s in settings.CONFIG_DESCRIPTOR["sections"] for f in s["fields"]}
    schema = {f"esphome.{k}" for k in settings.CONFIG_SCHEMA["properties"]["esphome"]["properties"]}
    assert read == form == schema


def test_the_form_rides_on_the_manifest():
    m = capabilities().to_dict()
    assert m["config_schema"] == settings.CONFIG_SCHEMA
    assert m["config_descriptor"] == settings.CONFIG_DESCRIPTOR
