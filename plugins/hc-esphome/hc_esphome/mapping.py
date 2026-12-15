"""ESPHome entities as homeCore devices.

Pure functions, no network: a board's ``DeviceInfo`` and entity list in, the
homeCore devices out; a state in, attribute values out; a command in, the
calls to make on the board out. The plugin and the tests both use this.

**What becomes a device.** Each board is one device, named after the board.
It carries the board's readings (sensors, binary sensors, text sensors), its
settings (numbers, selects, texts), its buttons (as device actions) and its
events. Each thing you control on the board (a light, switch, fan, cover,
valve, lock or climate) is a device of its own, sitting behind the board.

**Names and units.** Readings use homeCore's shared names where the entity's
``device_class`` says what it is (``temperature`` in °C, ``humidity``,
``power_w``, ``open`` for a door …) and the entity's object id otherwise.
"""

from __future__ import annotations

import json
import logging
import math
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC
from typing import Any

from aioesphomeapi import (
    BinarySensorInfo,
    BinarySensorState,
    ButtonInfo,
    ClimateAction,
    ClimateFeature,
    ClimateInfo,
    ClimateMode,
    ClimateState,
    CoverInfo,
    CoverState,
    DeviceInfo,
    EntityCategory,
    EntityInfo,
    Event,
    EventInfo,
    FanInfo,
    FanState,
    LightColorCapability,
    LightInfo,
    LightState,
    LockCommand,
    LockEntityState,
    LockInfo,
    LockState,
    NumberInfo,
    NumberState,
    SelectInfo,
    SelectState,
    SensorInfo,
    SensorState,
    SupportsResponseType,
    SwitchInfo,
    SwitchState,
    TemperatureUnit,
    TextInfo,
    TextSensorInfo,
    TextSensorState,
    TextState,
    UpdateCommand,
    UpdateInfo,
    UpdateState,
    UserService,
    UserServiceArgType,
    ValveInfo,
    ValveState,
)
from homecore_plugin_sdk import local_id

logger = logging.getLogger(__name__)

#: An update entity's attributes on the board's device: name suffix, kind,
#: and what it says.
UPDATE_PARTS = (
    ("installed", "string", "installed"),
    ("newest", "string", "newest"),
    ("available", "bool", "update available"),
    ("progress", "float", "installing"),
)

#: The firmware attributes the plugin adds to a board the Device Builder
#: keeps (firmware.py), named as other plugins name them.
FIRMWARE_NAMES = ("firmware_latest", "firmware_update_available", "firmware_status", "firmware_changed")

#: ESPHome domains that become a device of their own.
CONTROLLABLE = ("light", "switch", "fan", "cover", "valve", "lock", "climate")

_DOMAIN_OF: dict[type, str] = {
    SensorInfo: "sensor",
    BinarySensorInfo: "binary_sensor",
    TextSensorInfo: "text_sensor",
    SwitchInfo: "switch",
    LightInfo: "light",
    FanInfo: "fan",
    CoverInfo: "cover",
    ValveInfo: "valve",
    LockInfo: "lock",
    ClimateInfo: "climate",
    ButtonInfo: "button",
    NumberInfo: "number",
    SelectInfo: "select",
    TextInfo: "text",
    EventInfo: "event",
    UpdateInfo: "update",
}

#: A state's type → the domain of the entity it is a state of.
_STATE_DOMAIN: dict[type, str] = {
    SensorState: "sensor",
    BinarySensorState: "binary_sensor",
    TextSensorState: "text_sensor",
    SwitchState: "switch",
    LightState: "light",
    FanState: "fan",
    CoverState: "cover",
    ValveState: "valve",
    LockEntityState: "lock",
    ClimateState: "climate",
    NumberState: "number",
    SelectState: "select",
    TextState: "text",
    Event: "event",
    UpdateState: "update",
}

#: A sensor's device_class → homeCore's shared name for it.
SENSOR_TERMS = {
    "temperature": "temperature",
    "humidity": "humidity",
    "illuminance": "illuminance",
    "pressure": "pressure",
    "atmospheric_pressure": "pressure",
    "power": "power_w",
    "energy": "energy_kwh",
    "voltage": "voltage",
    "current": "current_a",
    "battery": "battery_pct",
    "carbon_dioxide": "co2",
    "wind_speed": "wind_speed",
    # In dBm only (a signal_strength in % is something else): Z-Wave's name.
    "signal_strength": "rssi",
}

#: Shared names that are about the board itself, so a diagnostic reading
#: takes them too (unlike `temperature`, which is the temperature *here*).
HEALTH_TERMS = frozenset({"rssi", "battery_pct"})

#: A binary sensor's device_class → homeCore's shared name for it.
BINARY_TERMS = {
    "door": "open",
    "window": "open",
    "opening": "open",
    "garage_door": "open",
    "motion": "motion",
    "occupancy": "occupied",
    "presence": "occupied",
    "moisture": "water_detected",
    "smoke": "smoke",
    "battery": "battery_low",
}

#: The unit homeCore keeps each shared reading in, and how to get there.
_CONVERT: dict[str, dict[str, Callable[[float], float]]] = {
    "temperature": {
        "°C": lambda v: v,
        "°F": lambda v: (v - 32) * 5 / 9,
        "K": lambda v: v - 273.15,
    },
    "power_w": {"W": lambda v: v, "kW": lambda v: v * 1000},
    "energy_kwh": {"kWh": lambda v: v, "Wh": lambda v: v / 1000, "MWh": lambda v: v * 1000},
    "pressure": {"hPa": lambda v: v, "mbar": lambda v: v, "Pa": lambda v: v / 100,
                 "kPa": lambda v: v * 10, "cbar": lambda v: v * 10, "bar": lambda v: v * 1000,
                 "inHg": lambda v: v * 33.8639, "mmHg": lambda v: v * 1.333224,
                 "psi": lambda v: v * 68.94757},
    "current_a": {"A": lambda v: v, "mA": lambda v: v / 1000},
    "voltage": {"V": lambda v: v, "mV": lambda v: v / 1000},
    "wind_speed": {"m/s": lambda v: v, "km/h": lambda v: v / 3.6, "mph": lambda v: v * 0.44704,
                   "kn": lambda v: v * 0.514444, "ft/s": lambda v: v * 0.3048},
}  # fmt: skip

_TERM_UNIT = {
    "temperature": "°C",
    "humidity": "%",
    "illuminance": "lux",
    "pressure": "hPa",
    "power_w": "W",
    "energy_kwh": "kWh",
    "voltage": "V",
    "current_a": "A",
    "battery_pct": "%",
    "co2": "ppm",
    "wind_speed": "m/s",
}

#: Other spellings of a shared reading's own unit.
_SAME_UNIT = {"illuminance": {"lx"}}


def _unit_fits(term: str, unit: str | None) -> bool:
    """Whether a reading in *unit* can take *term*'s shared name: its unit is
    the term's own, or one :data:`_CONVERT` turns into it. Wind in Beaufort or
    a pressure in an unlisted unit keeps the entity's own name and unit rather
    than be labelled with the wrong one."""
    if term == "rssi":
        return unit == "dBm"  # a signal_strength in % is something else
    if not unit or unit == _TERM_UNIT.get(term) or unit in _SAME_UNIT.get(term, ()):
        return True
    return unit in _CONVERT.get(term, {})


_HVAC_MODE = {
    ClimateMode.OFF: "off",
    ClimateMode.HEAT: "heat",
    ClimateMode.COOL: "cool",
    ClimateMode.AUTO: "auto",
    ClimateMode.HEAT_COOL: "heat_cool",
    ClimateMode.FAN_ONLY: "fan_only",
    ClimateMode.DRY: "dry",
}
_HVAC_MODE_BACK = {v: k for k, v in _HVAC_MODE.items()}
_HVAC_ACTION = {
    ClimateAction.OFF: "off",
    ClimateAction.COOLING: "cooling",
    ClimateAction.HEATING: "heating",
    ClimateAction.IDLE: "idle",
    ClimateAction.DRYING: "drying",
    ClimateAction.FAN: "fan",
    ClimateAction.DEFROSTING: "defrosting",
}
_LOCK_STATE = {
    LockState.NONE: "unknown",
    LockState.LOCKED: "locked",
    LockState.UNLOCKED: "unlocked",
    LockState.JAMMED: "jammed",
    LockState.LOCKING: "locking",
    LockState.UNLOCKING: "unlocking",
    LockState.OPENING: "opening",
    LockState.OPEN: "open",
}
_MOVING = {1: "opening", 2: "closing"}


def domain_of(info: EntityInfo) -> str | None:
    """The entity's ESPHome domain, or None for one this plugin doesn't map yet."""
    return _DOMAIN_OF.get(type(info))


class CommandError(ValueError):
    """A command this device can't carry out; the message says why."""


@dataclass
class Call:
    """One call to make on the board's client: ``getattr(client, method)(**kwargs)``."""

    method: str
    kwargs: dict[str, Any]


#: Attributes a device takes in a command and never reports.
COMMAND_ONLY = frozenset({"transition_ms"})


@dataclass
class Device:
    """One homeCore device made from a board, or from one entity on it."""

    local: str
    name: str
    device_type: str
    attributes: dict[str, dict] = field(default_factory=dict)
    actions: list[dict] = field(default_factory=list)
    primary: list[str] = field(default_factory=list)
    #: The entity a controllable device is made from (None for the board).
    entity: EntityInfo | None = None
    domain: str | None = None
    #: On the board device: attribute name → the entity behind it.
    attr_entities: dict[str, tuple[str, EntityInfo]] = field(default_factory=dict)
    #: On the board device: action id → the button behind it.
    buttons: dict[str, ButtonInfo] = field(default_factory=dict)
    #: On the board device: action id → the action its YAML defines
    #: (``api: actions:``).
    services: dict[str, UserService] = field(default_factory=dict)
    #: On the board device: action id → the update entity (``update:``) it
    #: installs or checks, and which.
    updates: dict[str, tuple[UpdateInfo, UpdateCommand]] = field(default_factory=dict)

    @property
    def state_keys(self) -> list[str]:
        """The attributes its state carries: every one but :data:`COMMAND_ONLY`."""
        return [k for k in self.attributes if k not in COMMAND_ONLY]

    def schema(self) -> dict:
        out: dict[str, Any] = {"attributes": self.attributes}
        if self.actions:
            out["actions"] = self.actions
        if self.primary:
            out["primary"] = self.primary
        return out


@dataclass
class Board:
    """A board's devices, and where each entity's state goes."""

    node: str
    board: Device
    devices: list[Device]
    #: (domain, sub-device id, entity key) → (the device it feeds, its
    #: domain, its info, the attribute name on the board device, or None on a
    #: controllable device). ESPHome's key is a hash of the object id alone,
    #: so a switch and a fan both called "Fan", or a "Relay" on each of two
    #: sub-devices, share one: the state's type and device_id tell them apart.
    routes: dict[tuple[str, int, int], tuple[Device, str, EntityInfo, str | None]]
    skipped: list[str]

    def all_devices(self) -> list[Device]:
        return [self.board, *self.devices]

    def route(self, state: Any) -> tuple[Device, str, EntityInfo, str | None] | None:
        """Where a state goes, or None for an entity not mapped."""
        return self.routes.get((_STATE_DOMAIN.get(type(state), ""), state.device_id, state.key))


def _attr(kind: str, *, writable: bool = False, label: str | None = None,
          unit: str | None = None, min: float | None = None, max: float | None = None,
          step: float | None = None, options: list | None = None,
          category: EntityCategory | int | None = None) -> dict:  # fmt: skip
    out: dict[str, Any] = {"kind": kind, "writable": writable}
    if label:
        out["display_name"] = label
    if unit:
        out["unit"] = unit
    for k, v in (("min", min), ("max", max), ("step", step)):
        if v is not None and math.isfinite(v):
            out[k] = v
    if options is not None:
        out["options"] = options
    if category == EntityCategory.CONFIG:
        out["category"] = "config"
    elif category == EntityCategory.DIAGNOSTIC:
        out["category"] = "diagnostic"
    return out


def node_of(info: DeviceInfo) -> str:
    """The board's local id: its ESPHome node name, which is unique on the network."""
    node = local_id(info.name or info.mac_address)
    if not node:
        raise ValueError("the board reported no name")
    return node


def build_board(
    info: DeviceInfo,
    entities: list[EntityInfo],
    title: str | None = None,
    services: list[UserService] | None = None,
) -> Board:
    """Turn a board's entity list into homeCore devices, named *title* (the
    board's own friendly name when None). *services* are the actions its
    YAML defines (``api: actions:``): actions on the board's device."""
    node = node_of(info)
    title = title or info.friendly_name or info.name
    board = Device(local=node, name=title, device_type="sensor")
    devices: list[Device] = []
    routes: dict[tuple[str, int, int], tuple[Device, str, EntityInfo, str | None]] = {}
    skipped: list[str] = []
    # The names the plugin gives a board the Device Builder keeps (see
    # firmware.py), kept free of the board's own entities.
    taken: set[str] = set(FIRMWARE_NAMES)
    subs = {d.device_id: d.name for d in info.devices}

    def free(*names: str) -> str:
        # An attribute name is snake case: ESPHome's object ids keep the
        # hyphens of names like "Wi-Fi signal".
        names = tuple(n.replace("-", "_") if n else n for n in names)
        for n in names:
            if n and n not in taken:
                taken.add(n)
                return n
        n, i = names[-1], 2
        while f"{n}_{i}" in taken:
            i += 1
        taken.add(f"{n}_{i}")
        return f"{n}_{i}"

    for e in entities:
        domain = domain_of(e)
        oid = local_id(e.object_id) or str(e.key)
        # An entity on a sub-device: its id says which, its name says whose.
        owner = title
        if e.device_id:
            oid = f"{oid}_{e.device_id}"
            owner = subs.get(e.device_id) or title
        if domain is None:
            skipped.append(f"{type(e).__name__.removesuffix('Info').lower()} {e.name or oid}")
            continue
        if domain in CONTROLLABLE:
            dev = _controllable(node, owner, domain, e, oid)
            devices.append(dev)
            routes[(domain, e.device_id, e.key)] = (dev, domain, e, None)
            continue
        label = (f"{owner} {e.name}" if owner != title else e.name) or oid
        cat = e.entity_category
        if domain == "sensor":
            term = SENSOR_TERMS.get(e.device_class)
            if term is not None and not _unit_fits(term, e.unit_of_measurement):
                term = None
            # A diagnostic reading (the chip's own temperature) keeps its own
            # name: `temperature` is the temperature *here*. One about the
            # board itself (its signal, its battery) takes the shared name.
            shared = term if cat != EntityCategory.DIAGNOSTIC or term in HEALTH_TERMS else None
            name = free(shared, oid) if shared else free(oid, f"{oid}_{domain}")
            unit = _TERM_UNIT.get(term) or e.unit_of_measurement or None
            board.attributes[name] = _attr("float", label=label, unit=unit, category=cat)
        elif domain == "binary_sensor":
            term = BINARY_TERMS.get(e.device_class)
            name = free(term, oid) if term else free(oid, f"{oid}_{domain}")
            board.attributes[name] = _attr("bool", label=label, category=cat)
        elif domain == "text_sensor":
            name = free(oid, f"{oid}_{domain}")
            board.attributes[name] = _attr("string", label=label, category=cat)
        elif domain == "number":
            name = free(oid, f"{oid}_{domain}")
            board.attributes[name] = _attr(
                "float", writable=True, label=label, unit=e.unit_of_measurement or None,
                min=e.min_value, max=e.max_value, step=e.step, category=cat)  # fmt: skip
        elif domain == "select":
            name = free(oid, f"{oid}_{domain}")
            board.attributes[name] = _attr(
                "enum", writable=True, label=label, options=list(e.options), category=cat
            )
        elif domain == "text":
            name = free(oid, f"{oid}_{domain}")
            board.attributes[name] = _attr("string", writable=True, label=label, category=cat)
        elif domain == "event":
            name = free(oid, f"{oid}_{domain}")
            board.attributes[name] = _attr("enum", label=label, options=list(e.event_types), category=cat)
            board.attributes[f"{name}_at"] = _attr(
                "string", label=f"{label}: when", category=EntityCategory.DIAGNOSTIC
            )
            taken.add(f"{name}_at")
        elif domain == "update":
            # An update entity (update: in its YAML, such as http_request,
            # which installs firmware from a URL): what it runs and what is
            # out, and actions to install it and to look again.
            name = free(oid, f"{oid}_update")
            for suffix, kind, what in UPDATE_PARTS:
                board.attributes[f"{name}_{suffix}"] = _attr(
                    kind, label=f"{label}: {what}", unit="%" if suffix == "progress" else None,
                    category=EntityCategory.DIAGNOSTIC)  # fmt: skip
                taken.add(f"{name}_{suffix}")
            for verb, cmd, words in (("install", UpdateCommand.INSTALL, f"Install {label}"),
                                     ("check", UpdateCommand.CHECK, f"Check {label} for an update")):  # fmt: skip
                # Not install_firmware: that is the Device Builder's (firmware.py).
                action_id = f"{verb}_{name}_update"
                board.updates[action_id] = (e, cmd)
                act: dict[str, Any] = {"id": action_id, "label": words, "category": "Maintenance"}
                if verb == "install":
                    act["confirm"] = f"Install {label}? The board restarts when it's done."
                board.actions.append(act)
        elif domain == "button":
            action_id = f"press_{oid}"
            board.buttons[action_id] = e
            board.actions.append({"id": action_id, "label": label, "icon": "button"})
            continue
        board.attr_entities[name] = (domain, e)
        routes[(domain, e.device_id, e.key)] = (board, domain, e, name)

    for svc in services or []:
        action_id = f"run_{local_id(svc.name) or svc.key}"
        if action_id in board.services:
            continue
        board.services[action_id] = svc
        out: dict[str, Any] = {"id": action_id, "label": _sentence(svc.name), "category": "Board actions"}
        if svc.description:
            out["description"] = svc.description
        params = [_param(a) for a in svc.args]
        if params:
            out["params"] = params
        board.actions.append(out)

    board.device_type = _board_type(board)
    board.primary = [n for n, a in board.attributes.items() if "category" not in a][:3]
    return Board(node=node, board=board, devices=devices, routes=routes, skipped=skipped)


#: Words a name in snake case spells in small letters that are said in
#: capitals: ``flash_led`` is "Flash LED", not "Flash led".
ACRONYMS = {
    w: w.upper()
    for w in (
        "led", "rgb", "rgbw", "rgbww", "ir", "rf", "uv", "pir", "co2", "voc", "tvoc", "pm1",
        "pm10", "pm25", "nox", "aqi", "ip", "mac", "url", "api", "ota", "mqtt", "http", "https", "dns",
        "ntp", "sntp", "utc", "uart", "i2c", "i2s", "spi", "gpio", "pwm", "adc", "dac", "ble", "usb",
        "lcd", "oled", "tft", "rtttl", "hvac", "ac", "dc", "id", "rssi", "ssid", "sd", "rtc", "ups",
        "nfc", "rfid", "tts", "esp", "esp32", "esp8266",
    )
} | {"leds": "LEDs", "wifi": "Wi-Fi", "esphome": "ESPHome", "homecore": "homeCore", "ok": "OK"}  # fmt: skip


def _sentence(name: str) -> str:
    """``flash_led`` → ``Flash LED``: an action's name as a label. A word
    with capitals of its own is left as written."""
    words = [ACRONYMS.get(w, w) if w.islower() else w for w in re.sub(r"[_\-]+", " ", name).split()]
    if not words:
        return name
    words[0] = words[0][:1].upper() + words[0][1:]
    return " ".join(words)


_PARAM_KIND = {
    UserServiceArgType.BOOL: "bool",
    UserServiceArgType.INT: "int",
    UserServiceArgType.FLOAT: "float",
    UserServiceArgType.STRING: "string",
}
_ITEM = {
    UserServiceArgType.BOOL_ARRAY: UserServiceArgType.BOOL,
    UserServiceArgType.INT_ARRAY: UserServiceArgType.INT,
    UserServiceArgType.FLOAT_ARRAY: UserServiceArgType.FLOAT,
    UserServiceArgType.STRING_ARRAY: UserServiceArgType.STRING,
}


def _param(arg: Any) -> dict:
    """One argument of a board's action as a homeCore action parameter. A list
    has no typed control, so it is a JSON list."""
    out: dict[str, Any] = {"name": arg.name, "kind": _PARAM_KIND.get(arg.type, "json"),
                           "label": _sentence(arg.name), "required": not arg.optional}  # fmt: skip
    if arg.default_value:
        try:
            out["default"] = _arg_value(arg.type, arg.default_value, arg.name)
        except CommandError:
            pass
    return out


def _arg_value(kind: Any, v: Any, name: str) -> Any:
    """A value for one argument of a board's action, of the type it declares.
    Text is read as the type too: a value from a rule or a template comes as
    text as often as not."""
    if kind in _ITEM:
        if isinstance(v, str):
            try:
                v = json.loads(v)
            except ValueError:
                v = [x.strip() for x in v.split(",") if x.strip()]
        if not isinstance(v, list):
            raise CommandError(f"{name} is a list")
        return [_arg_value(_ITEM[kind], x, name) for x in v]
    if kind == UserServiceArgType.BOOL:
        if isinstance(v, str) and v.strip().lower() in ("true", "on", "yes", "1", "false", "off", "no", "0"):
            return v.strip().lower() in ("true", "on", "yes", "1")
        if isinstance(v, (bool, int)) and not isinstance(v, float):
            return bool(v)
        raise CommandError(f"{name} is true or false")
    if kind == UserServiceArgType.INT:
        try:
            f = float(v)
        except (TypeError, ValueError) as err:
            raise CommandError(f"{name} is a whole number") from err
        if isinstance(v, bool) or not math.isfinite(f) or f != int(f):
            raise CommandError(f"{name} is a whole number")
        return int(f)
    if kind == UserServiceArgType.FLOAT:
        if isinstance(v, bool):
            raise CommandError(f"{name} is a number")
        return _clamp(v, -math.inf, math.inf)
    if v is None or isinstance(v, (dict, list)):
        raise CommandError(f"{name} is text")
    return str(v)


def _board_type(board: Device) -> str:
    a = board.attributes
    if "open" in a and "category" not in a["open"]:
        return "contact_sensor"
    if "motion" in a or "occupied" in a:
        return "motion_sensor"
    if "temperature" in a:
        return "temperature_sensor"
    return "sensor"


def _controllable(node: str, title: str, domain: str, e: EntityInfo, oid: str) -> Device:
    local = local_id(node, domain, oid)
    if local is None:
        local = local_id(node, str(e.key))
    name = f"{title} {e.name}" if e.name else title
    dev = Device(local=local, name=name, device_type=domain, entity=e, domain=domain)
    a = dev.attributes
    if domain == "light":
        caps = _light_caps(e)
        a["on"] = _attr("bool", writable=True)
        if caps & LightColorCapability.BRIGHTNESS:
            a["brightness_pct"] = _attr("float", writable=True, unit="%", min=0, max=100, step=1)
        if caps & LightColorCapability.RGB:
            a["color_rgb"] = _attr("color_rgb", writable=True)
        if caps & LightColorCapability.COLOR_TEMPERATURE or caps & LightColorCapability.COLD_WARM_WHITE:
            lo = round(1e6 / e.max_mireds) if e.max_mireds else None
            hi = round(1e6 / e.min_mireds) if e.min_mireds else None
            a["color_temp"] = _attr("color_temp", writable=True, unit="K", min=lo, max=hi)
        if e.effects:
            a["effect"] = _attr("enum", writable=True, options=list(e.effects))
        a["transition_ms"] = _attr("integer", writable=True, unit="ms", min=0,
                                   category=EntityCategory.CONFIG)  # fmt: skip
    elif domain == "switch":
        a["on"] = _attr("bool", writable=True)
    elif domain == "fan":
        a["on"] = _attr("bool", writable=True)
        if e.supports_speed and e.supported_speed_count:
            a["speed_pct"] = _attr("float", writable=True, unit="%", min=0, max=100,
                                   step=100 / e.supported_speed_count)  # fmt: skip
        if e.supports_oscillation:
            a["oscillating"] = _attr("bool", writable=True)
        if e.supported_preset_modes:
            a["preset"] = _attr("enum", writable=True, options=list(e.supported_preset_modes))
    elif domain in ("cover", "valve"):
        a["position"] = _attr("float", writable=True, unit="%", min=0, max=100,
                              step=1 if e.supports_position else 100)  # fmt: skip
        a["moving"] = _attr("enum", options=["idle", "opening", "closing"])
        if domain == "cover" and e.supports_tilt:
            a["tilt_pct"] = _attr("float", writable=True, unit="%", min=0, max=100)
        dev.actions = [{"id": "open", "label": "Open"}, {"id": "close", "label": "Close"}]
        if e.supports_stop:
            dev.actions.append({"id": "stop", "label": "Stop"})
        dev.primary = ["position"]
    elif domain == "lock":
        a["locked"] = _attr("bool", writable=True)
        a["lock_state"] = _attr("enum", options=list(_LOCK_STATE.values()))
        dev.actions = [{"id": "lock", "label": "Lock"}, {"id": "unlock", "label": "Unlock"}]
        if e.supports_open:
            dev.actions.append({"id": "open", "label": "Open the door"})
    elif domain == "climate":
        dev.device_type = "thermostat"
        flags = _climate_flags(e)
        if flags & ClimateFeature.SUPPORTS_CURRENT_TEMPERATURE:
            a["temperature"] = _attr("float", unit="°C")
        lo, hi = _to_c(e, e.visual_min_temperature), _to_c(e, e.visual_max_temperature)
        step = _step_c(e, e.visual_target_temperature_step) or None
        if not flags & ClimateFeature.REQUIRES_TWO_POINT_TARGET_TEMPERATURE:
            a["setpoint"] = _attr("float", writable=True, unit="°C", min=lo, max=hi, step=step)
        if flags & (ClimateFeature.SUPPORTS_TWO_POINT_TARGET_TEMPERATURE
                    | ClimateFeature.REQUIRES_TWO_POINT_TARGET_TEMPERATURE):  # fmt: skip
            a["heat_setpoint"] = _attr("float", writable=True, unit="°C", min=lo, max=hi, step=step)
            a["cool_setpoint"] = _attr("float", writable=True, unit="°C", min=lo, max=hi, step=step)
        modes = [_HVAC_MODE[m] for m in e.supported_modes if m in _HVAC_MODE]
        if modes:
            a["hvac_mode"] = _attr("enum", writable=True, options=modes)
        if flags & ClimateFeature.SUPPORTS_ACTION:
            a["hvac_action"] = _attr("enum", options=list(_HVAC_ACTION.values()))
        if flags & ClimateFeature.SUPPORTS_CURRENT_HUMIDITY:
            a["humidity"] = _attr("float", unit="%")
        fans = [m.name.lower() for m in e.supported_fan_modes] + list(e.supported_custom_fan_modes)
        if fans:
            a["fan_mode"] = _attr("enum", writable=True, options=fans)
        dev.primary = [n for n in ("temperature", "setpoint", "hvac_mode") if n in a]
    return dev


def _to_c(e: Any, v: float | None) -> float | None:
    """A climate temperature in °C, from the unit the board says it uses."""
    unit = getattr(e, "temperature_unit", None)
    if v is None or unit is None or unit == TemperatureUnit.CELSIUS:
        return v
    if unit == TemperatureUnit.FAHRENHEIT:
        return (v - 32) * 5 / 9
    if unit == TemperatureUnit.KELVIN:
        return v - 273.15
    return v


def _from_c(e: Any, v: float) -> float:
    unit = getattr(e, "temperature_unit", None)
    if unit == TemperatureUnit.FAHRENHEIT:
        return v * 9 / 5 + 32
    if unit == TemperatureUnit.KELVIN:
        return v + 273.15
    return v


def _step_c(e: Any, step: float) -> float:
    unit = getattr(e, "temperature_unit", None)
    return step * 5 / 9 if unit == TemperatureUnit.FAHRENHEIT else step


def _climate_flags(e: ClimateInfo) -> int:
    """What a climate supports. Firmware on API 1.13+ says it in
    ``feature_flags`` (the ``supports_*`` booleans are deprecated there);
    older firmware only in the booleans, as aioesphomeapi's compat maps them."""
    flags = e.feature_flags
    if e.supports_current_temperature:
        flags |= ClimateFeature.SUPPORTS_CURRENT_TEMPERATURE
    if e.supports_two_point_target_temperature:
        flags |= ClimateFeature.REQUIRES_TWO_POINT_TARGET_TEMPERATURE
    if e.supports_current_humidity:
        flags |= ClimateFeature.SUPPORTS_CURRENT_HUMIDITY
    if e.supports_action:
        flags |= ClimateFeature.SUPPORTS_ACTION
    return flags


def _light_caps(e: LightInfo) -> int:
    caps = 0
    for m in e.supported_color_modes:
        caps |= int(m)
    if e.legacy_supports_brightness:
        caps |= LightColorCapability.BRIGHTNESS
    if e.legacy_supports_rgb:
        caps |= LightColorCapability.RGB
    if e.legacy_supports_color_temperature:
        caps |= LightColorCapability.COLOR_TEMPERATURE
    return caps


# ── states ──────────────────────────────────────────────────────────────────


def _num(v: float | None, places: int | None = None) -> float | None:
    if v is None or not math.isfinite(v):
        return None
    return round(v, places) if places is not None else v


def state_values(route: tuple[Device, str, EntityInfo, str | None], state: Any) -> dict:
    """The attribute values one entity state gives its device."""
    dev, domain, info, name = route
    if name is not None:
        return _board_value(dev, domain, info, name, state)
    return _controllable_values(dev, domain, info, state)


def _board_value(dev: Device, domain: str, info: EntityInfo, name: str, state: Any) -> dict:
    if getattr(state, "missing_state", False):
        if domain == "update":
            return {f"{name}_{suffix}": None for suffix, _, _ in UPDATE_PARTS}
        return {name: None}
    if domain == "sensor":
        places = info.accuracy_decimals if info.accuracy_decimals >= 0 else None
        v = _num(state.state)
        conv = _CONVERT.get(SENSOR_TERMS.get(info.device_class), {}).get(info.unit_of_measurement)
        if v is not None and conv is not None:
            v = conv(v)
            places = None if places is None else max(places, 1)
        return {name: _num(v, places)}
    if domain == "event":
        from datetime import datetime

        return {name: state.event_type, f"{name}_at": datetime.now(UTC).isoformat()}
    if domain == "number":
        return {name: _num(state.state)}
    if domain == "update":
        newest = state.latest_version or None
        return {
            f"{name}_installed": state.current_version or None,
            f"{name}_newest": newest,
            f"{name}_available": newest is not None and newest != state.current_version,
            f"{name}_progress": _num(state.progress, 0) if state.in_progress and state.has_progress else None,
        }
    return {name: state.state}


def _controllable_values(dev: Device, domain: str, info: Any, s: Any) -> dict:
    a = dev.attributes
    out: dict[str, Any] = {}
    if domain == "light":
        out["on"] = bool(s.state)
        if "brightness_pct" in a:
            # A light that is on never reports 0 %.
            out["brightness_pct"] = max(1, round(s.brightness * 100)) if s.state else 0
        if "color_rgb" in a:
            # ESPHome keeps the colour at full strength and its dimness in
            # color_brightness; put them back together so a dim red reads as
            # dim red, as it was set.
            cb = s.color_brightness if s.color_brightness else 1.0
            out["color_rgb"] = {"r": round(s.red * cb * 255), "g": round(s.green * cb * 255),
                                "b": round(s.blue * cb * 255)}  # fmt: skip
        if "color_temp" in a and s.color_temperature:
            out["color_temp"] = round(1e6 / s.color_temperature)
        if "effect" in a:
            out["effect"] = s.effect or None
    elif domain == "switch":
        out["on"] = bool(s.state)
    elif domain == "fan":
        out["on"] = bool(s.state)
        if "speed_pct" in a:
            count = info.supported_speed_count or 1
            out["speed_pct"] = round(s.speed_level * 100 / count) if s.state else 0
        if "oscillating" in a:
            out["oscillating"] = bool(s.oscillating)
        if "preset" in a:
            out["preset"] = s.preset_mode or None
    elif domain in ("cover", "valve"):
        out["position"] = round(s.position * 100)
        op = int(s.current_operation) if s.current_operation is not None else 0
        out["moving"] = _MOVING.get(op, "idle")
        if "tilt_pct" in a:
            out["tilt_pct"] = round(s.tilt * 100)
    elif domain == "lock":
        st = s.state if s.state is not None else LockState.NONE
        out["lock_state"] = _LOCK_STATE.get(st, "unknown")
        out["locked"] = st == LockState.LOCKED
    elif domain == "climate":
        if "temperature" in a:
            out["temperature"] = _num(_to_c(info, s.current_temperature), 1)
        if "setpoint" in a:
            out["setpoint"] = _num(_to_c(info, s.target_temperature), 1)
        if "heat_setpoint" in a:
            out["heat_setpoint"] = _num(_to_c(info, s.target_temperature_low), 1)
            out["cool_setpoint"] = _num(_to_c(info, s.target_temperature_high), 1)
        if "hvac_mode" in a and s.mode is not None:
            out["hvac_mode"] = _HVAC_MODE.get(s.mode)
        if "hvac_action" in a and s.action is not None:
            out["hvac_action"] = _HVAC_ACTION.get(s.action)
        if "humidity" in a:
            out["humidity"] = _num(s.current_humidity, 1)
        if "fan_mode" in a:
            out["fan_mode"] = s.custom_fan_mode or (
                s.fan_mode.name.lower() if s.fan_mode is not None else None
            )
    return out


# ── commands ────────────────────────────────────────────────────────────────


# Fields homeCore adds to every command for its own bookkeeping, never settings.
_ENVELOPE = frozenset({"correlation_id"})


def _settings(payload: dict) -> dict:
    """A command's settings: everything but ``_``-prefixed keys and homeCore's envelope."""
    return {k: v for k, v in payload.items() if not k.startswith("_") and k not in _ENVELOPE}


def command_calls(dev: Device, payload: dict) -> list[Call]:
    """The calls a homeCore command becomes on the board.

    Raises :class:`CommandError` for one the device can't take.
    """
    action = payload.get("action")
    if dev.entity is None:
        return _board_calls(dev, payload, action)
    e, ref = dev.entity, _ref(dev.entity)
    d = dev.domain
    if action is not None:
        if d in ("cover", "valve") and action in ("open", "close", "stop"):
            if action == "stop":
                if not e.supports_stop:
                    raise CommandError(f"{dev.name} can't stop part-way")
                return [Call(f"{d}_command", {**ref, "stop": True})]
            return [Call(f"{d}_command", {**ref, "position": 1.0 if action == "open" else 0.0})]
        if d == "lock" and action in ("lock", "unlock", "open"):
            if action == "open" and not e.supports_open:
                raise CommandError(f"{dev.name} can't open the door, only lock and unlock")
            cmd = {"lock": LockCommand.LOCK, "unlock": LockCommand.UNLOCK, "open": LockCommand.OPEN}[action]
            return [Call("lock_command", {**ref, "command": cmd})]
        if action == "toggle" and d in ("light", "switch", "fan"):
            raise CommandError("toggle needs the current state; send on: true or false")
        raise CommandError(f"{dev.name} has no action {action!r}")
    wanted = _settings(payload)
    unknown = [k for k in wanted if k not in dev.attributes or not dev.attributes[k]["writable"]]
    if unknown:
        raise CommandError(f"{dev.name} can't be set: {', '.join(sorted(unknown))}")
    if not wanted:
        raise CommandError("nothing to do")

    if d == "light":
        kw: dict[str, Any] = {**ref}
        if "on" in wanted:
            kw["state"] = bool(wanted["on"])
        if "brightness_pct" in wanted:
            pct = _clamp(wanted["brightness_pct"], 0, 100)
            if pct > 0:
                kw["brightness"] = pct / 100
            # 0 % is off and more is on, unless the command says on or off
            # itself: on: false with a brightness sets it for next time.
            kw.setdefault("state", pct > 0)
        if "color_rgb" in wanted:
            c = wanted["color_rgb"] or {}
            try:
                rgb = tuple(_clamp(c[k], 0, 255) / 255 for k in ("r", "g", "b"))
            except (KeyError, TypeError) as err:
                raise CommandError("color_rgb needs r, g and b, 0–255") from err
            peak = max(rgb)
            if peak == 0:
                raise CommandError("color_rgb 0,0,0 is no colour; send on: false to turn it off")
            # The colour at full strength, and how dim it is on its own, so
            # {128,0,0} stays a dim red instead of becoming full red.
            kw["rgb"] = tuple(v / peak for v in rgb)
            kw["color_brightness"] = peak
            kw.setdefault("state", True)
        if "color_temp" in wanted:
            k = _clamp(wanted["color_temp"], 1000, 20000)
            kw["color_temperature"] = 1e6 / k
            kw.setdefault("state", True)
        if "effect" in wanted:
            if str(wanted["effect"]) not in e.effects:
                raise CommandError(f"{dev.name} has no effect {wanted['effect']!r}")
            kw["effect"] = str(wanted["effect"])
            kw.setdefault("state", True)
        if "transition_ms" in wanted:
            kw["transition_length"] = _clamp(wanted["transition_ms"], 0, 3_600_000) / 1000
        return [Call("light_command", kw)]
    if d == "switch":
        return [Call("switch_command", {**ref, "state": bool(wanted["on"])})]
    if d == "fan":
        kw = {**ref}
        if "on" in wanted:
            kw["state"] = bool(wanted["on"])
        if "speed_pct" in wanted:
            pct = _clamp(wanted["speed_pct"], 0, 100)
            if pct > 0:
                count = e.supported_speed_count or 1
                kw["speed_level"] = max(1, round(pct * count / 100))
            kw.setdefault("state", pct > 0)
        if "oscillating" in wanted:
            kw["oscillating"] = bool(wanted["oscillating"])
        if "preset" in wanted:
            if str(wanted["preset"]) not in e.supported_preset_modes:
                raise CommandError(f"{dev.name} has no preset {wanted['preset']!r}")
            kw["preset_mode"] = str(wanted["preset"])
        return [Call("fan_command", kw)]
    if d in ("cover", "valve"):
        calls = []
        if "position" in wanted:
            pct = _clamp(wanted["position"], 0, 100)
            if not e.supports_position:
                pct = 100 if pct >= 50 else 0
            calls.append(Call(f"{d}_command", {**ref, "position": pct / 100}))
        if "tilt_pct" in wanted:
            calls.append(Call("cover_command", {**ref, "tilt": _clamp(wanted["tilt_pct"], 0, 100) / 100}))
        return calls
    if d == "lock":
        cmd = LockCommand.LOCK if wanted["locked"] else LockCommand.UNLOCK
        return [Call("lock_command", {**ref, "command": cmd})]
    if d == "climate":
        kw = {**ref}
        lo, hi = _to_c(e, e.visual_min_temperature), _to_c(e, e.visual_max_temperature)
        if not (lo is not None and hi is not None and lo < hi):
            lo, hi = -math.inf, math.inf
        for name, field in (("setpoint", "target_temperature"), ("heat_setpoint", "target_temperature_low"),
                            ("cool_setpoint", "target_temperature_high")):  # fmt: skip
            if name in wanted:
                kw[field] = _from_c(e, _clamp(wanted[name], lo, hi))
        if "hvac_mode" in wanted:
            mode = _HVAC_MODE_BACK.get(wanted["hvac_mode"])
            if mode is None or mode not in e.supported_modes:
                raise CommandError(f"{dev.name} has no mode {wanted['hvac_mode']!r}")
            kw["mode"] = mode
        if "fan_mode" in wanted:
            fm = str(wanted["fan_mode"])
            std = {m.name.lower(): m for m in e.supported_fan_modes}
            if fm in std:
                kw["fan_mode"] = std[fm]
            elif fm in e.supported_custom_fan_modes:
                kw["custom_fan_mode"] = fm
            else:
                raise CommandError(f"{dev.name} has no fan mode {fm!r}")
        return [Call("climate_command", kw)]
    raise CommandError(f"{dev.name} takes no commands")


def _board_calls(dev: Device, payload: dict, action: Any) -> list[Call]:
    if action is not None:
        svc = dev.services.get(str(action))
        if svc is not None:
            return [_service_call(svc, _settings({k: v for k, v in payload.items() if k != "action"}))]
        upd = dev.updates.get(str(action))
        if upd is not None:
            return [Call("update_command", {**_ref(upd[0]), "command": upd[1]})]
        btn = dev.buttons.get(str(action))
        if btn is None:
            raise CommandError(f"{dev.name} has no action {action!r}")
        return [Call("button_command", _ref(btn))]
    calls = []
    for name, value in _settings(payload).items():
        attr = dev.attributes.get(name)
        if attr is None or not attr["writable"]:
            raise CommandError(f"{dev.name} can't be set: {name}")
        domain, e = dev.attr_entities[name]
        if domain == "number":
            v = _clamp(value, -math.inf, math.inf)
            if math.isfinite(e.min_value) and math.isfinite(e.max_value) and e.min_value < e.max_value:
                v = _clamp(v, e.min_value, e.max_value)
            calls.append(Call("number_command", {**_ref(e), "state": v}))
        elif domain == "select":
            if value not in e.options:
                raise CommandError(f"{name} can't be {value!r}")
            calls.append(Call("select_command", {**_ref(e), "state": str(value)}))
        elif domain == "text":
            text = str(value)
            if not e.min_length <= len(text) <= e.max_length:
                raise CommandError(f"{name} must be {e.min_length}–{e.max_length} characters")
            if e.pattern and not _matches(e.pattern, text):
                raise CommandError(f"{name} doesn't match the board's pattern {e.pattern}")
            calls.append(Call("text_command", {**_ref(e), "state": text}))
    if not calls:
        raise CommandError("nothing to do")
    return calls


def _matches(pattern: str, text: str) -> bool:
    """Whether *text* fits a text entity's pattern. The pattern is the board's
    (a JavaScript regex for its web page); one Python can't read is left to
    the board, which checks it again, rather than refuse every value."""
    try:
        return re.fullmatch(pattern, text) is not None
    except re.error:
        return True


def _service_call(svc: UserService, given: dict) -> Call:
    """Running one of the board's own actions: every argument, as its type.
    The board needs each one, so a missing optional one gets its default, or
    its type's empty value."""
    unknown = sorted(set(given) - {a.name for a in svc.args})
    if unknown:
        raise CommandError(f"{svc.name} takes no {', '.join(unknown)}")
    data: dict[str, Any] = {}
    for a in svc.args:
        if a.name in given:
            data[a.name] = _arg_value(a.type, given[a.name], a.name)
        elif not a.optional:
            raise CommandError(f"{svc.name} needs {a.name}")
        elif a.default_value:
            data[a.name] = _arg_value(a.type, a.default_value, a.name)
        else:
            data[a.name] = [] if a.type in _ITEM else {UserServiceArgType.BOOL: False, UserServiceArgType.INT: 0,
                                                      UserServiceArgType.FLOAT: 0.0}.get(a.type, "")  # fmt: skip
    # An action that reports how it went (ESPHome 2025.10+) is waited on, so
    # the command says whether it worked; the rest are sent and done.
    reports = svc.supports_response not in (None, SupportsResponseType.NONE)
    kw: dict[str, Any] = {"service": svc, "data": data}
    if reports:
        kw["return_response"] = svc.supports_response == SupportsResponseType.ONLY
    return Call("execute_service", kw)


def _ref(e: EntityInfo) -> dict[str, int]:
    """Which entity a call is for: its key, and the sub-device it is on (the
    board finds a sub-device's entity only with both)."""
    return {"key": e.key, "device_id": e.device_id} if e.device_id else {"key": e.key}


def _clamp(v: Any, lo: float, hi: float) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError) as err:
        raise CommandError(f"{v!r} is not a number") from err
    if not math.isfinite(f):
        raise CommandError(f"{v!r} is not a number")
    if f < lo or f > hi:
        raise CommandError(f"{v!r} is outside {lo:g}–{hi:g}")
    return f
