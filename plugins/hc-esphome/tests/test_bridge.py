import pytest

from hc_esphome import bridge
from hc_esphome.bridge import AskError, Command, commands_for


def test_a_whole_template_takes_its_variable_and_others_stay_as_written():
    got = bridge.merged_data({"a": "1"}, {"b": "{{ level }}", "c": "{{ x * 2 }}"}, {"level": "40"})
    assert got == {"a": "1", "b": "40", "c": "{{ x * 2 }}"}


def test_text_from_the_board_reads_as_what_it_says():
    assert [bridge.as_value(v) for v in ("true", "OFF", "12", "2.5", '{"r": 1}', "kitchen")] == [
        True, False, 12, 2.5, {"r": 1}, "kitchen"]  # fmt: skip


def test_turn_on_off_and_toggle_name_homecore_devices():
    assert commands_for("light.turn_on", {"entity_id": "hue.kitchen, hue.hall", "brightness": "255"}) == [
        Command("hue.kitchen", {"on": True, "brightness_pct": 100}),
        Command("hue.hall", {"on": True, "brightness_pct": 100}),
    ]
    assert commands_for("switch.turn_off", {"entity_id": "zwave.7"}) == [Command("zwave.7", {"on": False})]
    assert commands_for("homeassistant.toggle", {"entity_id": "zwave.7"}) == [
        Command("zwave.7", {}, toggle=True)
    ]


def test_homecore_command_sends_its_fields():
    assert commands_for("homecore.command", {"device_id": "yolink.lock", "action": "lock"}) == [
        Command("yolink.lock", {"action": "lock"})
    ]


@pytest.mark.parametrize(
    ("action", "data"),
    [
        ("light.turn_on", {}),
        ("light.turn_on", {"entity_id": "light.kitchen.extra"}),
        ("notify.mobile", {"message": "hi"}),
        ("homecore.command", {"device_id": "hue.kitchen"}),
    ],
)
def test_what_homecore_cannot_do_is_refused_with_a_reason(action, data):
    with pytest.raises(AskError):
        commands_for(action, data)


def test_values_go_to_the_board_as_it_reads_them():
    assert [bridge.as_text(v) for v in (True, False, 21.0, 21.5, 3, None, float("nan"), "home")] == [
        "on", "off", "21", "21.5", "3", "unavailable", "unavailable", "home"]  # fmt: skip
    assert bridge.pick({"on": True, "temperature": 20}, None) is True
    assert bridge.pick({"temperature": 20}, "temperature") == 20


def test_a_partial_update_applies_and_removes():
    got = bridge.apply_partial({"a": 1, "b": 2}, {"a": 3, "_hc": {"remove": ["b"]}})
    assert got == {"a": 3}
