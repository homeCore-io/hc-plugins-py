"""What a board asks of homeCore, as it would ask Home Assistant.

A board's YAML can reach its home system three ways, and homeCore answers all
of them here, in the board's own terms:

- ``homeassistant.event`` fires an event. It becomes an ``esphome_board_event``
  in homeCore, for automations.
- ``homeassistant.action`` asks for something to be done: turn a device on or
  off, or any command (``homecore.command``). Only a board allowed to on the
  plugin's page may; homeCore carries it out like any other command.
- ``homeassistant`` sensors (and text and binary sensors) read a value from
  the home system and follow it. The ``entity_id`` is a homeCore device id,
  the ``attribute`` one of its attributes.

Pure functions apart from :class:`HomeApi`, the few REST calls made with the
key homeCore gives the plugin.
"""

from __future__ import annotations

import json
import math
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

from homecore_plugin_sdk.device_id import split

#: The homeCore event a board's ``homeassistant.event`` becomes.
BOARD_EVENT = "esphome_board_event"

#: An attribute name that is a whole template: ``{{ x }}``.
_WHOLE_VAR = re.compile(r"^\s*\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}\s*$")


class AskError(ValueError):
    """Something a board asked for that homeCore won't or can't do; the message
    says why, for the log and the board."""


# ── values the board sends ─────────────────────────────────────────────────


def merged_data(
    data: dict[str, str], data_template: dict[str, str], variables: dict[str, str]
) -> dict[str, str]:
    """A call's data, its templates filled in. Only the plainest template is
    understood, a whole ``{{ name }}`` naming one of the call's variables
    (which is what ESPHome sends a lambda's value as); anything more is left
    as written. homeCore has no Jinja."""
    out = dict(data)
    for k, tpl in data_template.items():
        m = _WHOLE_VAR.match(tpl)
        out[k] = variables[m.group(1)] if m and m.group(1) in variables else tpl
    return out


def as_value(text: Any) -> Any:
    """A value the board sent as text, as what it says: true/false, a number,
    JSON, or the text itself."""
    if not isinstance(text, str):
        return text
    t = text.strip()
    low = t.lower()
    if low in ("true", "on"):
        return True
    if low in ("false", "off"):
        return False
    if re.fullmatch(r"-?\d+", t):
        return int(t)
    try:
        f = float(t)
        if math.isfinite(f):
            return f
    except ValueError:
        pass
    if t[:1] in "{[":
        try:
            return json.loads(t)
        except ValueError:
            pass
    return text


@dataclass
class Command:
    """One homeCore command a board asked for."""

    device_id: str
    payload: dict
    #: Flip ``on``: the payload is filled in from the device's state first.
    toggle: bool = False


def _device_ids(raw: Any) -> list[str]:
    ids = [x.strip() for x in str(raw or "").split(",") if x.strip()]
    if not ids:
        raise AskError("it names no device: give entity_id, a homeCore device id")
    for d in ids:
        if split(d) is None:
            raise AskError(f"{d} isn't a homeCore device id (such as hue.kitchen)")
    return ids


def commands_for(action: str, data: dict[str, str]) -> list[Command]:
    """The homeCore commands a ``homeassistant.action`` stands for.

    - ``homecore.command``: ``device_id`` (or ``entity_id``) and the command's
      fields, such as ``on: "true"`` or ``action: lock``.
    - ``<anything>.turn_on`` / ``turn_off`` / ``toggle``: ``entity_id``, one
      device or several separated by commas. ``turn_on`` takes the device's
      other fields too (``brightness_pct``; Home Assistant's 0–255
      ``brightness`` is converted).
    """
    data = {k: as_value(v) for k, v in data.items()}
    domain, _, verb = action.partition(".")
    if action == "homecore.command":
        target = data.pop("device_id", None) or data.pop("entity_id", None)
        if not data:
            raise AskError("homecore.command has nothing to send: give the command's fields as data")
        return [Command(d, dict(data)) for d in _device_ids(target)]
    if domain and verb in ("turn_on", "turn_off", "toggle"):
        ids = _device_ids(data.pop("entity_id", None))
        if verb == "toggle":
            return [Command(d, {}, toggle=True) for d in ids]
        payload: dict[str, Any] = {"on": verb == "turn_on"}
        if verb == "turn_on":
            if "brightness" in data and "brightness_pct" not in data:
                b = data.pop("brightness")
                if isinstance(b, (int, float)) and not isinstance(b, bool):
                    data["brightness_pct"] = round(max(0, min(255, b)) * 100 / 255)
            payload.update(data)
        return [Command(d, dict(payload)) for d in ids]
    raise AskError(
        f"homeCore doesn't know the action {action}; use homecore.command, or turn_on, turn_off or toggle"
    )


# ── values sent to the board ───────────────────────────────────────────────


def as_text(value: Any) -> str:
    """An attribute's value as the board reads it: on/off for true/false (as a
    binary sensor wants), plain numbers, ``unavailable`` for no value."""
    if value is None:
        return "unavailable"
    if isinstance(value, bool):
        return "on" if value else "off"
    if isinstance(value, float):
        return "unavailable" if not math.isfinite(value) else repr(value).removesuffix(".0")
    if isinstance(value, (dict, list)):
        return json.dumps(value, separators=(",", ":"))
    return str(value)


def pick(attributes: dict, attribute: str | None) -> Any:
    """The value a board asked for: *attribute*, or with none named the
    device's ``on``."""
    return attributes.get(attribute if attribute else "on")


def apply_partial(attributes: dict, patch: dict) -> dict:
    """A device's attributes after a partial update (removed names gone)."""
    out = dict(attributes)
    hc = patch.get("_hc")
    for k, v in patch.items():
        if k != "_hc":
            out[k] = v
    if isinstance(hc, dict):
        for k in hc.get("remove") or []:
            out.pop(k, None)
    return out


# ── homeCore's API ─────────────────────────────────────────────────────────


class HomeApi:
    """The REST calls the plugin makes with the key homeCore gave it."""

    TIMEOUT = 8.0

    def __init__(self, url: str, key: str) -> None:
        self.url, self._key = url.rstrip("/"), key

    def _call(self, method: str, path: str, body: dict | None = None) -> Any:
        req = urllib.request.Request(
            f"{self.url}{path}",
            method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={
                "Authorization": f"Bearer {self._key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=self.TIMEOUT) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as err:
            said = ""
            try:
                said = json.loads(err.read(500) or b"{}").get("error", "")
            except (ValueError, AttributeError):
                pass
            if err.code == 404:
                raise AskError(said or "homeCore has no such device") from err
            if err.code == 403:
                raise AskError("homeCore didn't give the plugin access to that") from err
            raise AskError(f"homeCore answered {err.code}{': ' + said if said else ''}") from err
        except (urllib.error.URLError, TimeoutError, OSError) as err:
            raise AskError(f"couldn't reach homeCore: {getattr(err, 'reason', err)}") from err
        return json.loads(raw) if raw else None

    def attributes(self, device_id: str) -> dict:
        """A device's attributes now."""
        dev = self._call("GET", f"/devices/{urllib.parse.quote(device_id, safe='')}")
        attrs = dev.get("attributes") if isinstance(dev, dict) else None
        return attrs if isinstance(attrs, dict) else {}

    def command(self, device_id: str, payload: dict) -> None:
        self._call("PATCH", f"/devices/{urllib.parse.quote(device_id, safe='')}/state", payload)
