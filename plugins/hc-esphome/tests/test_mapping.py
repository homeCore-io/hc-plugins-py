import pytest
from aioesphomeapi import (
    BinarySensorInfo,
    BinarySensorState,
    ButtonInfo,
    ClimateFeature,
    ClimateInfo,
    ClimateMode,
    ClimateState,
    CoverInfo,
    CoverState,
    DeviceInfo,
    EntityCategory,
    Event,
    EventInfo,
    LightColorCapability,
    LightInfo,
    LightState,
    LockCommand,
    LockEntityState,
    LockInfo,
    LockState,
    NumberInfo,
    SelectInfo,
    SensorInfo,
    SensorState,
    SwitchInfo,
)

from hc_esphome.mapping import CommandError, build_board, command_calls, state_values

INFO = DeviceInfo(name="atom-a", friendly_name="Atom A", mac_address="AA:BB:CC:DD:EE:FF",
                  esphome_version="2026.11.0")  # fmt: skip

RGB = LightColorCapability.ON_OFF | LightColorCapability.BRIGHTNESS | LightColorCapability.RGB


def entities():
    return [
        LightInfo(
            object_id="led", key=1, name="LED", supported_color_modes=[int(RGB)], effects=["None", "Rainbow"]
        ),
        BinarySensorInfo(object_id="button", key=2, name="Button"),
        SensorInfo(
            object_id="chip_temp",
            key=3,
            name="Chip temperature",
            device_class="temperature",
            unit_of_measurement="°F",
            accuracy_decimals=1,
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        SensorInfo(
            object_id="room_temp",
            key=4,
            name="Room temperature",
            device_class="temperature",
            unit_of_measurement="°C",
            accuracy_decimals=1,
        ),
        SensorInfo(
            object_id="wi-fi_signal",
            key=5,
            name="Wi-Fi signal",
            device_class="signal_strength",
            unit_of_measurement="dBm",
            entity_category=EntityCategory.DIAGNOSTIC,
        ),
        ButtonInfo(object_id="restart", key=6, name="Restart"),
        EventInfo(object_id="press", key=7, name="Press", event_types=["single", "double", "long"]),
        NumberInfo(object_id="level", key=8, name="Level", min_value=0, max_value=10, step=1),
        SelectInfo(object_id="mode", key=9, name="Mode", options=["a", "b"]),
        SwitchInfo(object_id="relay", key=10, name="Relay"),
    ]


def values(board, state):
    """What *state* gives the device it routes to."""
    return state_values(board.route(state), state)


def test_a_board_becomes_one_device_plus_one_per_controllable():
    b = build_board(INFO, entities())
    assert b.node == "atom-a"
    assert b.board.local == "atom-a"
    assert b.board.name == "Atom A"
    assert [d.local for d in b.devices] == ["atom-a_light_led", "atom-a_switch_relay"]
    assert [d.name for d in b.devices] == ["Atom A LED", "Atom A Relay"]
    a = b.board.attributes
    # The room's temperature gets the shared name; the chip's (diagnostic)
    # keeps its own, still in °C.
    assert set(a) >= {"temperature", "chip_temp", "button", "rssi", "press", "press_at",
                      "level", "mode"}  # fmt: skip
    assert a["chip_temp"]["unit"] == "°C"
    assert a["chip_temp"]["category"] == "diagnostic"
    assert "category" not in a["temperature"]
    assert a["level"]["writable"] and a["level"]["max"] == 10
    assert b.board.actions == [{"id": "press_restart", "label": "Restart", "icon": "button"}]
    assert b.board.device_type == "temperature_sensor"
    # Diagnostic readings are not what the board is for.
    assert "chip_temp" not in b.board.primary and "temperature" in b.board.primary


def test_a_title_names_the_board_and_its_devices():
    b = build_board(INFO, entities(), title="Hall")
    assert b.board.name == "Hall"
    assert b.devices[0].name == "Hall LED"


def test_the_light_reads_in_homecore_terms():
    b = build_board(INFO, entities())
    light = b.devices[0]
    assert set(light.attributes) == {"on", "brightness_pct", "color_rgb", "effect", "transition_ms"}
    s = LightState(key=1, state=True, brightness=0.5, red=1.0, green=0.0, blue=0.25, effect="Rainbow")
    assert values(b, s) == {
        "on": True,
        "brightness_pct": 50,
        "color_rgb": {"r": 255, "g": 0, "b": 64},
        "effect": "Rainbow",
    }
    # Dimness kept apart from the colour reads back as the colour that was set.
    dimred = LightState(key=1, state=True, brightness=1.0, red=1.0, color_brightness=128 / 255)
    assert values(b, dimred)["color_rgb"] == {"r": 128, "g": 0, "b": 0}
    off = LightState(key=1, state=False, brightness=0.5)
    assert values(b, off)["brightness_pct"] == 0
    # 1/255, as another client may set it: on, so never 0 % (the vocabulary's rule).
    dim = LightState(key=1, state=True, brightness=1 / 255)
    assert values(b, dim)["brightness_pct"] == 1


def test_readings_are_converted_to_homecore_units():
    b = build_board(INFO, entities())
    assert values(b, SensorState(key=3, state=98.6)) == {"chip_temp": 37.0}
    assert values(b, SensorState(key=4, state=21.25)) == {"temperature": 21.2}
    assert values(b, SensorState(key=4, state=0, missing_state=True)) == {"temperature": None}
    assert values(b, BinarySensorState(key=2, state=True)) == {"button": True}
    ev = values(b, Event(key=7, event_type="double"))
    assert ev["press"] == "double" and ev["press_at"]


def test_light_commands():
    b = build_board(INFO, entities())
    light = b.devices[0]
    [c] = command_calls(light, {"brightness_pct": 40})
    assert c.method == "light_command" and c.kwargs == {"key": 1, "state": True, "brightness": 0.4}
    [c] = command_calls(light, {"brightness_pct": 0})
    assert c.kwargs == {"key": 1, "state": False}
    [c] = command_calls(light, {"color_rgb": {"r": 255, "g": 0, "b": 0}, "transition_ms": 500})
    assert c.kwargs == {"key": 1, "rgb": (1.0, 0.0, 0.0), "color_brightness": 1.0, "state": True,
                        "transition_length": 0.5}  # fmt: skip
    # A dim colour keeps its dimness: full-strength hue plus colour brightness.
    [c] = command_calls(light, {"color_rgb": {"r": 128, "g": 64, "b": 0}})
    assert c.kwargs["rgb"] == (1.0, 0.5, 0.0)
    assert c.kwargs["color_brightness"] == pytest.approx(128 / 255)
    # A command as homeCore sends it carries its correlation id and _hc envelope.
    [c] = command_calls(light, {"on": True, "brightness_pct": 40, "correlation_id": "x", "_hc": {}})
    assert c.kwargs == {"key": 1, "state": True, "brightness": 0.4}
    with pytest.raises(CommandError):
        command_calls(light, {"color_rgb": {"r": 0, "g": 0, "b": 0}})
    with pytest.raises(CommandError):
        command_calls(light, {"color_temp": 3000})  # this one has no white channel
    with pytest.raises(CommandError):
        command_calls(light, {"color_rgb": {"r": 1}})


def test_board_commands():
    b = build_board(INFO, entities())
    [c] = command_calls(b.board, {"action": "press_restart"})
    assert (c.method, c.kwargs) == ("button_command", {"key": 6})
    [c] = command_calls(b.board, {"level": 10, "correlation_id": "x"})
    assert (c.method, c.kwargs) == ("number_command", {"key": 8, "state": 10})
    # Out of range is refused, not quietly turned into the nearest end.
    with pytest.raises(CommandError, match="outside"):
        command_calls(b.board, {"level": 99})
    with pytest.raises(CommandError):
        command_calls(b.board, {"mode": "z"})
    with pytest.raises(CommandError):
        command_calls(b.board, {"temperature": 3})  # a reading, not a setting
    [c] = command_calls(b.devices[1], {"on": True})
    assert (c.method, c.kwargs) == ("switch_command", {"key": 10, "state": True})


def test_cover_lock_and_climate():
    ents = [
        CoverInfo(object_id="blind", key=20, name="Blind", supports_position=True, supports_stop=True),
        LockInfo(object_id="door", key=21, name="Door"),
        ClimateInfo(
            object_id="hvac",
            key=22,
            name="HVAC",
            supports_current_temperature=True,
            supported_modes=[ClimateMode.OFF, ClimateMode.HEAT],
            visual_min_temperature=7,
            visual_max_temperature=30,
            visual_target_temperature_step=0.5,
        ),
    ]
    b = build_board(INFO, ents)
    cover, lock, hvac = b.devices
    assert values(b, CoverState(key=20, position=0.3))["position"] == 30
    assert [a["id"] for a in cover.actions] == ["open", "close", "stop"]
    [c] = command_calls(cover, {"action": "close"})
    assert c.kwargs == {"key": 20, "position": 0.0}
    assert values(b, LockEntityState(key=21, state=LockState.JAMMED)) == {
        "lock_state": "jammed",
        "locked": False,
    }
    [c] = command_calls(lock, {"locked": True})
    assert c.kwargs == {"key": 21, "command": LockCommand.LOCK}
    assert hvac.device_type == "thermostat"
    assert hvac.attributes["hvac_mode"]["options"] == ["off", "heat"]
    s = ClimateState(key=22, mode=ClimateMode.HEAT, current_temperature=19.04, target_temperature=21)
    v = values(b, s)
    assert v["temperature"] == 19.0 and v["setpoint"] == 21 and v["hvac_mode"] == "heat"
    [c] = command_calls(hvac, {"setpoint": 22.5, "hvac_mode": "off"})
    assert c.kwargs == {"key": 22, "target_temperature": 22.5, "mode": ClimateMode.OFF}
    with pytest.raises(CommandError):
        command_calls(hvac, {"hvac_mode": "cool"})


def test_a_value_that_is_not_a_number_is_an_invalid_command():
    # A ValueError escaping command_calls is dropped by the SDK with no
    # cmd/result: the sender waits out its window for "didn't report back".
    hvac = ClimateInfo(object_id="hvac", key=22, name="HVAC", supported_modes=[ClimateMode.HEAT])
    b = build_board(INFO, [*entities(), hvac])
    thermostat = b.devices[-1]
    for bad in ("warm", None, float("nan")):
        with pytest.raises(CommandError):
            command_calls(thermostat, {"setpoint": bad})
        with pytest.raises(CommandError):
            command_calls(b.board, {"level": bad})


def test_a_thermostat_on_current_firmware_reads_its_features_from_its_flags():
    # API 1.13+ says what a climate supports in feature_flags; the old
    # supports_* booleans are deprecated (aioesphomeapi's own
    # supported_feature_flags_compat reads the flags from 1.13 on).
    F = ClimateFeature
    common = {"supported_modes": [ClimateMode.OFF, ClimateMode.HEAT], "visual_min_temperature": 7,
              "visual_max_temperature": 30, "visual_target_temperature_step": 0.5}  # fmt: skip
    one = ClimateInfo(object_id="heater", key=40, name="Heater",
                      feature_flags=F.SUPPORTS_CURRENT_TEMPERATURE | F.SUPPORTS_ACTION, **common)  # fmt: skip
    two = ClimateInfo(object_id="hvac", key=41, name="HVAC",
                      feature_flags=F.REQUIRES_TWO_POINT_TARGET_TEMPERATURE | F.SUPPORTS_CURRENT_HUMIDITY,
                      **common)  # fmt: skip
    b = build_board(INFO, [one, two])
    heater, hvac = (d.attributes for d in b.devices)
    assert {"temperature", "setpoint", "hvac_action"} <= set(heater)
    assert "heat_setpoint" in hvac and "cool_setpoint" in hvac and "setpoint" not in hvac
    assert "humidity" in hvac
    v = values(b, ClimateState(key=40, current_temperature=20.5, target_temperature=21))
    assert v["temperature"] == 20.5


def test_entities_it_does_not_map_yet_are_listed():
    from aioesphomeapi import MediaPlayerInfo

    b = build_board(INFO, [MediaPlayerInfo(object_id="spk", key=30, name="Speaker")])
    assert b.skipped == ["mediaplayer Speaker"]
    assert b.devices == []


def test_commands_the_entity_cant_take_are_refused():
    b = build_board(INFO, entities())
    light = b.devices[0]
    with pytest.raises(CommandError, match="no effect"):
        command_calls(light, {"effect": "Strobe"})
    [c] = command_calls(light, {"effect": "Rainbow"})
    assert c.kwargs["effect"] == "Rainbow"
    with pytest.raises(CommandError, match="outside"):
        command_calls(light, {"brightness_pct": 150})


def test_climate_in_fahrenheit_reads_and_writes_celsius():
    from aioesphomeapi import ClimateInfo, ClimateMode, ClimateState, TemperatureUnit

    from hc_esphome.mapping import _controllable, _controllable_values

    info = ClimateInfo(key=20, object_id="hvac", name="HVAC", temperature_unit=TemperatureUnit.FAHRENHEIT,
                       visual_min_temperature=50.0, visual_max_temperature=86.0,
                       supported_modes=[ClimateMode.HEAT], supports_current_temperature=True)  # fmt: skip
    dev = _controllable("hall", "Hall", "climate", info, "hvac")
    assert dev.attributes["setpoint"]["min"] == pytest.approx(10.0)
    assert dev.attributes["setpoint"]["max"] == pytest.approx(30.0)
    st = ClimateState(key=20, current_temperature=68.0, target_temperature=71.6)
    out = _controllable_values(dev, "climate", info, st)
    assert out["temperature"] == 20.0 and out["setpoint"] == 22.0
    [c] = command_calls(dev, {"setpoint": 21})
    assert c.kwargs["target_temperature"] == pytest.approx(69.8)
    with pytest.raises(CommandError, match="outside"):
        command_calls(dev, {"setpoint": 35})


def test_signal_strength_takes_the_shared_name_and_names_have_no_hyphens():
    b = build_board(INFO, entities())
    assert "rssi" in b.board.attributes and b.board.attributes["rssi"]["unit"] == "dBm"
    assert values(b, SensorState(key=5, state=-41.0)) == {"rssi": -41.0}
    assert not [n for d in b.all_devices() for n in d.attributes if "-" in n]
    # A signal_strength in % is not dBm: it keeps its own name, made snake case.
    pct = [SensorInfo(object_id="link-quality", key=20, name="Link quality",
                      device_class="signal_strength", unit_of_measurement="%")]  # fmt: skip
    assert "link_quality" in build_board(INFO, pct).board.attributes


def test_a_reading_in_a_unit_homecore_cannot_convert_keeps_its_own_name():
    es = [
        SensorInfo(object_id="wind", key=30, name="Wind", device_class="wind_speed",
                   unit_of_measurement="km/h", accuracy_decimals=1),
        SensorInfo(object_id="gust", key=31, name="Gust", device_class="wind_speed",
                   unit_of_measurement="Bft"),
        SensorInfo(object_id="tank", key=32, name="Tank", device_class="pressure",
                   unit_of_measurement="psi", accuracy_decimals=1),
        SensorInfo(object_id="co2_mass", key=33, name="CO2", device_class="carbon_dioxide",
                   unit_of_measurement="mg/m³"),
        SensorInfo(object_id="lux", key=34, name="Light", device_class="illuminance",
                   unit_of_measurement="lx"),
    ]  # fmt: skip
    b = build_board(INFO, es)
    a = b.board.attributes
    assert a["wind_speed"]["unit"] == "m/s"
    assert values(b, SensorState(key=30, state=36.0)) == {"wind_speed": 10.0}
    assert a["gust"]["unit"] == "Bft"
    assert values(b, SensorState(key=31, state=5.0)) == {"gust": 5.0}
    assert a["pressure"]["unit"] == "hPa"
    assert values(b, SensorState(key=32, state=1.0)) == {"pressure": 68.9}
    assert a["co2_mass"]["unit"] == "mg/m³" and "co2" not in a
    assert "illuminance" in a


def test_a_text_pattern_python_cannot_read_is_left_to_the_board():
    from aioesphomeapi import TextInfo

    t = TextInfo(object_id="code", key=40, name="Code", min_length=0, max_length=8, pattern="(?<n>[0-9]+)")
    b = build_board(INFO, [t])
    calls = command_calls(b.board, {"code": "1234"})
    assert calls[0].kwargs["state"] == "1234"


def test_on_or_off_in_a_command_wins_over_a_brightness_with_it():
    light = build_board(INFO, entities()).devices[0]
    [c] = command_calls(light, {"on": False, "brightness_pct": 50})
    assert c.kwargs == {"key": 1, "state": False, "brightness": 0.5}
    [c] = command_calls(light, {"on": True, "brightness_pct": 0})
    assert c.kwargs == {"key": 1, "state": True}


def test_the_boards_own_actions_are_actions_on_its_device():
    from aioesphomeapi import SupportsResponseType, UserService, UserServiceArg, UserServiceArgType

    svcs = [
        UserService(name="play_rtttl", key=50, args=[UserServiceArg(name="song", type=UserServiceArgType.STRING)]),
        UserService(name="set_level", key=51, supports_response=SupportsResponseType.STATUS, args=[
            UserServiceArg(name="level", type=UserServiceArgType.INT),
            UserServiceArg(name="fade", type=UserServiceArgType.BOOL, optional=True, default_value="true"),
            UserServiceArg(name="steps", type=UserServiceArgType.FLOAT_ARRAY, optional=True),
        ]),
    ]  # fmt: skip
    b = build_board(INFO, entities(), services=svcs)
    acts = {a["id"]: a for a in b.board.actions}
    assert acts["run_play_rtttl"]["label"] == "Play RTTTL"
    assert acts["run_play_rtttl"]["params"] == [
        {"name": "song", "kind": "string", "label": "Song", "required": True}
    ]
    assert [p["kind"] for p in acts["run_set_level"]["params"]] == ["int", "bool", "json"]
    assert acts["run_set_level"]["params"][1]["default"] is True

    [c] = command_calls(b.board, {"action": "run_set_level", "level": "40", "correlation_id": "x"})
    assert c.method == "execute_service"
    assert c.kwargs["data"] == {"level": 40, "fade": True, "steps": []}
    assert c.kwargs["return_response"] is False
    [c] = command_calls(b.board, {"action": "run_play_rtttl", "song": "siren:d=8"})
    assert "return_response" not in c.kwargs
    with pytest.raises(CommandError, match="needs level"):
        command_calls(b.board, {"action": "run_set_level"})
    with pytest.raises(CommandError, match="whole number"):
        command_calls(b.board, {"action": "run_set_level", "level": 2.5})
    with pytest.raises(CommandError, match="takes no"):
        command_calls(b.board, {"action": "run_play_rtttl", "song": "x", "volume": 3})


def test_action_labels_keep_their_acronyms():
    from hc_esphome.mapping import _sentence

    assert _sentence("flash_led") == "Flash LED"
    assert _sentence("set_wifi_power") == "Set Wi-Fi power"
    assert _sentence("send_ir_code") == "Send IR code"
    assert _sentence("play_rtttl") == "Play RTTTL"
    # Words with capitals of their own are left as written.
    assert _sentence("toggle_RGBww_mode") == "Toggle RGBww mode"
    assert _sentence("led") == "LED"
    assert _sentence("") == ""


def test_an_update_entity_is_firmware_on_the_boards_device():
    from aioesphomeapi import UpdateCommand, UpdateInfo, UpdateState

    upd = UpdateInfo(object_id="firmware", key=40, name="Firmware")
    b = build_board(INFO, [upd])
    a = b.board.attributes
    assert {"firmware_installed", "firmware_newest", "firmware_available", "firmware_progress"} <= set(a)
    assert a["firmware_newest"]["display_name"] == "Firmware: newest"
    assert all(a[k]["category"] == "diagnostic" for k in a)
    acts = {x["id"]: x for x in b.board.actions}
    # Not install_firmware, which is the Device Builder's.
    assert set(acts) == {"install_firmware_update", "check_firmware_update"}
    assert "confirm" in acts["install_firmware_update"]

    busy = UpdateState(key=40, current_version="2026.11.0", latest_version="2026.12.0",
                       in_progress=True, has_progress=True, progress=41.6)  # fmt: skip
    route = b.route(busy)
    assert state_values(route, busy) == {
        "firmware_installed": "2026.11.0",
        "firmware_newest": "2026.12.0",
        "firmware_available": True,
        "firmware_progress": 42.0,
    }
    same = UpdateState(key=40, current_version="2026.12.0", latest_version="2026.12.0")
    assert state_values(route, same)["firmware_available"] is False
    assert state_values(route, same)["firmware_progress"] is None
    gone = UpdateState(key=40, missing_state=True)
    assert set(state_values(route, gone).values()) == {None}

    calls = command_calls(b.board, {"action": "install_firmware_update"})
    assert [(c.method, c.kwargs) for c in calls] == [
        ("update_command", {"key": 40, "command": UpdateCommand.INSTALL})
    ]
    calls = command_calls(b.board, {"action": "check_firmware_update"})
    assert calls[0].kwargs["command"] == UpdateCommand.CHECK


def test_the_firmware_names_are_kept_for_the_device_builder():
    # A text sensor called "Firmware status" doesn't take the name the
    # plugin gives a board the Device Builder keeps.
    from aioesphomeapi import TextSensorInfo

    b = build_board(INFO, [TextSensorInfo(object_id="firmware_status", key=3, name="Firmware status")])
    assert "firmware_status" not in b.board.attributes
    assert "firmware_status_text_sensor" in b.board.attributes
