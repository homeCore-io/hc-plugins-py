"""The plugin's settings: the ``[esphome]`` table of its config file.

homeCore owns the file and draws the form from :data:`CONFIG_SCHEMA` and
:data:`CONFIG_DESCRIPTOR` (format: core/crates/hc-types/src/config_descriptor.rs),
then restarts the plugin when it changes. :func:`read` is the only reader, and
``tests/test_settings.py`` checks every setting it reads is in the form.

Boards, discovery and the Device Builder's address are not here: they are
kept in boards.json and changed from the plugin's own page.
"""

from __future__ import annotations

from dataclasses import dataclass

#: How often a connected board is pinged, in seconds. aioesphomeapi gives up
#: after 4.5x this without an answer: 10 s finds an unplugged board in about
#: 45 s, where its own 20 s default took two minutes. A board that asks for a
#: longer interval (a sleepy one) still gets it.
KEEPALIVE_DEFAULT = 10
KEEPALIVE_MIN = 5
KEEPALIVE_MAX = 60


@dataclass(frozen=True)
class Settings:
    keepalive_secs: int = KEEPALIVE_DEFAULT


def read(config: dict) -> Settings:
    """The settings in a parsed config file. Raises :class:`ValueError` for one
    that is wrong, naming it, rather than running on a value nobody chose."""
    table = config.get("esphome", {})
    if not isinstance(table, dict):
        raise ValueError("[esphome] must be a table")  # noqa: TRY004  # a wrong file, like any other value
    v = table.get("keepalive_secs", KEEPALIVE_DEFAULT)
    if isinstance(v, bool) or not isinstance(v, int) or not KEEPALIVE_MIN <= v <= KEEPALIVE_MAX:
        raise ValueError(
            f"[esphome] keepalive_secs must be a whole number of seconds, "
            f"{KEEPALIVE_MIN} to {KEEPALIVE_MAX}; it is {v!r}"
        )
    return Settings(keepalive_secs=v)


CONFIG_SCHEMA = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "title": "hc-esphome",
    "type": "object",
    "properties": {
        "esphome": {
            "type": "object",
            "properties": {
                "keepalive_secs": {
                    "type": "integer",
                    "minimum": KEEPALIVE_MIN,
                    "maximum": KEEPALIVE_MAX,
                    "default": KEEPALIVE_DEFAULT,
                },
            },
        },
    },
}

CONFIG_DESCRIPTOR = {
    "plugin_id": "plugin.esphome",
    "descriptor_version": 1,
    "title": "ESPHome",
    "sections": [
        {
            "id": "connections",
            "title": "Connections",
            "fields": [
                {
                    "key": "esphome.keepalive_secs",
                    "kind": "number",
                    "label": "Check boards every",
                    "unit": "s",
                    "min": KEEPALIVE_MIN,
                    "max": KEEPALIVE_MAX,
                    "step": 1,
                    "default": KEEPALIVE_DEFAULT,
                    "help": (
                        "How often homeCore checks each board is still there. A board that stops "
                        "answering shows as offline after about four and a half times this: "
                        "45 seconds at 10."
                    ),
                },
            ],
        },
    ],
}
