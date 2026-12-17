"""The plugin around the mapping, with a fake board client and the MQTT
publishes recorded. Nothing here talks to a network."""

import asyncio
import json
import os
import threading

import pytest
from aioesphomeapi import (
    DeviceInfo,
    FanInfo,
    FanState,
    LightColorCapability,
    LightInfo,
    SensorInfo,
    SensorState,
    SubDeviceInfo,
    SwitchInfo,
    SwitchState,
)
from aioesphomeapi.core import ConnectionNotEstablishedAPIError, TimeoutAPIError

from hc_esphome.boards import BoardError, BoardStore
from hc_esphome.plugin import BoardLink, EspHomePlugin

KEY = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8="
INFO = DeviceInfo(name="atom-a", friendly_name="Atom A", mac_address="AA:BB:CC:DD:EE:FF",
                  esphome_version="2026.11.3")  # fmt: skip
RGB = LightColorCapability.ON_OFF | LightColorCapability.BRIGHTNESS | LightColorCapability.RGB


def entities(switch=True):
    out = [
        LightInfo(object_id="led", key=1, name="LED", supported_color_modes=[int(RGB)]),
        SensorInfo(object_id="wifi_signal", key=5, name="Wi-Fi signal", unit_of_measurement="dBm"),
    ]
    if switch:
        out.append(SwitchInfo(object_id="relay", key=10, name="Relay"))
    return out


class FakeClient:
    """What BoardLink uses of aioesphomeapi's APIClient."""

    def __init__(self, info=INFO, ents=None, fail=None):
        self.info, self.entities, self.fail = info, entities() if ents is None else ents, fail
        self.sent = []
        self.disconnects = 0
        self.on_state = None

    async def device_info_and_list_entities(self):
        if self.fail is not None:
            raise self.fail
        return self.info, list(self.entities), list(self.services)

    def subscribe_home_assistant_states_and_services(self, on_state, on_service_call, on_state_sub,
                                                     on_state_request=None):  # fmt: skip
        self.on_state = on_state
        self.on_service_call, self.on_state_sub, self.on_state_request = (
            on_service_call,
            on_state_sub,
            on_state_request,
        )

    def send_home_assistant_state(self, entity_id, attribute, state):
        self.sent.append(("state", (entity_id, attribute, state)))

    def send_homeassistant_action_response(self, call_id, success=True, error_message=""):
        self.sent.append(("answer", (call_id, success, error_message)))

    async def execute_service(self, service, data, return_response=None):
        self.sent.append(("execute_service", {"service": service.name, "data": data}))
        return self.service_answer

    async def disconnect(self, force=False):
        self.disconnects += 1
        if not force and self.silent:
            # A board gone from the Wi-Fi a moment ago, not yet noticed: the
            # polite goodbye waits DISCONNECT_RESPONSE_TIMEOUT (10 s) for an
            # answer that never comes.
            await asyncio.sleep(10.5)

    silent = False
    service_answer = None
    services = ()

    def __getattr__(self, name):
        if name.endswith("_command"):
            return lambda **kw: self.sent.append((name, kw))
        raise AttributeError(name)


class Ctx:
    """A streaming action's context, recorded."""

    def __init__(self):
        self.events = []

    def progress(self, **kw):
        self.events.append(("progress", kw))

    def complete(self, data=None):
        self.events.append(("complete", data))

    def error(self, message):
        self.events.append(("error", message))


class Recorder(EspHomePlugin):
    def __init__(self, data_dir):
        super().__init__()
        self.sent = []
        self.store = BoardStore(os.path.join(data_dir, "boards.json"))

    def _publish(self, topic, payload, qos=0, retain=False):
        self.sent.append((topic, payload))

    def published(self, kind):
        """(device id's local part, payload) of every publish to a device topic of *kind*."""
        out = []
        for topic, payload in self.sent:
            parts = topic.split("/")
            if parts[:2] == ["homecore", "devices"] and "/".join(parts[4:]) == kind:
                out.append((parts[3], payload))
        return out

    def unregistered(self):
        return sorted(json.loads(p)["device_id"] for t, p in self.sent if t.endswith("/unregister"))


@pytest.fixture
def make_plugin(tmp_path, monkeypatch):
    made = []
    # Asking the Device Builder in the background goes to the network: a
    # test asks it itself (_refresh_builder) with a stand-in.
    monkeypatch.setattr(EspHomePlugin, "_ask_builder_soon", lambda self: None)

    def make():
        p = Recorder(str(tmp_path))
        p._loop = asyncio.new_event_loop()
        threading.Thread(target=p._loop.run_forever, daemon=True).start()
        made.append(p)
        return p

    yield make
    for p in made:
        p._loop.call_soon_threadsafe(p._loop.stop)


def connect(plugin, rec, client):
    """A board link for *rec*, connected through *client*."""
    link = BoardLink(plugin, rec)
    link.client = client
    plugin.links[rec.id] = link
    plugin._submit(link._on_connect()).result(timeout=5)
    return link


def settle(plugin):
    """Wait for what was handed to the plugin's event loop to have run."""

    async def nothing():
        pass

    plugin._submit(nothing()).result(timeout=5)


def test_a_board_connects_and_its_devices_follow(make_plugin):
    p = make_plugin()
    rec = p.store.add("10.0.0.5", 6053, KEY, node="atom-a")
    client = FakeClient()
    link = connect(p, rec, client)
    assert link.status == "connected"
    assert sorted(link.device_ids) == ["esphome.atom-a", "esphome.atom-a_light_led",
                                       "esphome.atom-a_switch_relay"]  # fmt: skip
    assert client.on_state is not None


def test_a_failure_while_connecting_lets_the_board_try_again(make_plugin):
    # An exception out of on_connect ends ReconnectLogic's connect task with
    # the session left up and nothing subscribed: the board would sit at
    # "connecting" until the plugin restarts. Dropping the session hands it
    # back to ReconnectLogic, which tries again.
    p = make_plugin()
    rec = p.store.add("10.0.0.5", 6053, KEY, node="atom-a")
    client = FakeClient(fail=TimeoutAPIError("Timeout waiting for ListEntitiesDoneResponse"))
    link = connect(p, rec, client)
    assert client.disconnects == 1
    assert link.status == "error" and link.error


def test_a_failure_while_connecting_is_retried_by_the_real_reconnect_logic(make_plugin, monkeypatch):
    # The same, through aioesphomeapi's own ReconnectLogic: the disconnect
    # made inside its connect callback must not deadlock on its lock, and a
    # second attempt must follow and succeed.
    import time

    from aioesphomeapi import APIClient, reconnect_logic
    from aioesphomeapi.util import create_eager_task

    from hc_esphome import plugin as plugin_mod

    monkeypatch.setattr(reconnect_logic, "EXPECTED_DISCONNECT_COOLDOWN", 0.05)
    reads = []

    class Wire(APIClient):
        """A client whose connection is pretend; ReconnectLogic is real."""

        async def start_resolve_host(self, on_stop=None, log_errors=True):
            self._fake_stop = on_stop

        async def start_connection(self):
            pass

        async def finish_connection(self, login=False):
            pass

        async def device_info_and_list_entities(self):
            reads.append(1)
            if len(reads) == 1:
                raise TimeoutAPIError("Timeout waiting for ListEntitiesDoneResponse")
            return INFO, entities(), []

        def subscribe_home_assistant_states_and_services(self, **callbacks):
            pass

        async def disconnect(self, force=False):
            stop, self._fake_stop = self._fake_stop, None
            if stop is not None:
                create_eager_task(stop(True))

    monkeypatch.setattr(plugin_mod, "APIClient", Wire)
    p = make_plugin()
    rec = p.store.add("10.0.0.5", 6053, KEY, node="atom-a")
    link = p._submit(p._start_link(rec)).result(timeout=5)
    deadline = time.monotonic() + 5
    while link.status != "connected" and time.monotonic() < deadline:
        time.sleep(0.05)
    assert len(reads) == 2 and link.status == "connected"
    p._submit(link.logic.stop()).result(timeout=5)


def test_a_broker_reconnect_does_not_mark_an_offline_board_online(make_plugin):
    # Core restarts while a board is unplugged: the plugin says its devices
    # again on the new connection, and they must still read offline.
    p = make_plugin()
    rec = p.store.add("10.0.0.5", 6053, KEY, node="atom-a")
    link = connect(p, rec, FakeClient())
    p._submit(link._on_disconnect(False)).result(timeout=5)
    p.sent.clear()
    p._started = True
    p.on_connect()
    settle(p)
    said = dict(p.published("availability"))
    assert set(said) == {"atom-a", "atom-a_light_led", "atom-a_switch_relay"}
    assert set(said.values()) == {"offline"}


def test_removing_a_board_after_a_restart_removes_its_devices(make_plugin):
    # The plugin restarts while the board is unplugged (or its key is
    # wrong), then the board is removed: its devices must leave homeCore,
    # though this run never saw it connect.
    first = make_plugin()
    rec = first.store.add("10.0.0.5", 6053, KEY, node="atom-a")
    connect(first, rec, FakeClient())
    again = make_plugin()
    link = BoardLink(again, again.store.get(rec.id))
    again.links[rec.id] = link
    out = again._remove_board(rec.id)
    assert again.unregistered() == ["esphome.atom-a", "esphome.atom-a_light_led",
                                    "esphome.atom-a_switch_relay"]  # fmt: skip
    assert out["devices"] == 3


def test_removing_a_board_that_just_dropped_off_removes_its_devices(make_plugin):
    # Unplugged, then removed before the keepalive notices (up to 90 s): the
    # removal must not wait out a goodbye the board can't answer, and its
    # devices must go even if stopping it is slow.
    p = make_plugin()
    rec = p.store.add("10.0.0.5", 6053, KEY, node="atom-a")
    client = FakeClient()
    connect(p, rec, client)
    client.silent = True
    out = p._remove_board(rec.id)
    assert out["devices"] == 3
    assert p.unregistered() == ["esphome.atom-a", "esphome.atom-a_light_led", "esphome.atom-a_switch_relay"]
    assert p.store.all() == []


def test_a_board_that_cannot_be_reached_reads_offline(make_plugin):
    # The last run ended without saying goodbye (killed, or the host lost
    # power), so homeCore still holds "online" for the board's devices; this
    # run can't reach the board. Its failed attempt says they're offline.
    first = make_plugin()
    rec = first.store.add("10.0.0.5", 6053, KEY, node="atom-a")
    connect(first, rec, FakeClient())
    again = make_plugin()
    link = BoardLink(again, again.store.get(rec.id))
    again.links[rec.id] = link
    again._submit(link._on_connect_error(TimeoutError())).result(timeout=5)
    said = dict(again.published("availability"))
    assert set(said) == {"atom-a", "atom-a_light_led", "atom-a_switch_relay"}
    assert set(said.values()) == {"offline"}


def test_an_entity_gone_while_the_plugin_was_down_is_removed(make_plugin):
    # Reflashed without its relay while the plugin wasn't running: the relay
    # leaves homeCore when the board next connects.
    first = make_plugin()
    rec = first.store.add("10.0.0.5", 6053, KEY, node="atom-a")
    connect(first, rec, FakeClient())
    again = make_plugin()
    connect(again, again.store.get(rec.id), FakeClient(ents=entities(switch=False)))
    assert again.unregistered() == ["esphome.atom-a_switch_relay"]


def test_renaming_an_offline_board_renames_its_devices(make_plugin):
    # The name is the only change, so nothing needs the board: its devices
    # are renamed from what it reported last, and the page hears "saved".
    p = make_plugin()
    rec = p.store.add("10.0.0.5", 6053, KEY, node="atom-a")
    client = FakeClient()
    link = connect(p, rec, client)
    p._submit(link._on_disconnect(False)).result(timeout=5)
    client.fail = ConnectionNotEstablishedAPIError("Not connected to atom-a!")
    p.sent.clear()
    ctx = Ctx()
    p._update_board({"id": rec.id, "name": "Porch"}, ctx)
    assert ctx.events[-1][0] == "complete"
    names = {json.loads(m)["name"] for t, m in p.sent if t.endswith("/register")}
    assert names == {"Porch", "Porch LED", "Porch Relay"}
    assert set(dict(p.published("availability")).values()) == {"offline"}


def test_entities_sharing_a_key_keep_their_own_states_and_commands(make_plugin):
    # ESPHome's entity key is a hash of the object id alone: a switch and a
    # fan both named "Fan" share one, and so do two "Relay"s on two
    # sub-devices. A state's type and device_id tell them apart, and a
    # command to a sub-device's entity must name it (device_id), or the
    # board finds no such entity.
    info = DeviceInfo(name="atom-b", friendly_name="Atom B", mac_address="AA:BB:CC:DD:EE:01",
                      devices=[SubDeviceInfo(device_id=11, name="Left"),
                               SubDeviceInfo(device_id=22, name="Right")])  # fmt: skip
    ents = [
        SwitchInfo(object_id="fan", key=7, name="Fan"),
        FanInfo(object_id="fan", key=7, name="Fan", supports_oscillation=True),
        SwitchInfo(object_id="relay", key=10, name="Relay", device_id=11),
        SwitchInfo(object_id="relay", key=10, name="Relay", device_id=22),
    ]
    p = make_plugin()
    rec = p.store.add("10.0.0.6", 6053, KEY, node="atom-b")
    client = FakeClient(info=info, ents=ents)
    link = connect(p, rec, client)
    assert len(link.device_ids) == 5  # the board, two fans, two relays
    by_entity = {(d.domain, d.entity.device_id): i for i, (_l, d) in p.devices.items() if d.entity}
    p.sent.clear()

    def run_on_loop(f, *args):
        async def go():
            f(*args)

        p._submit(go()).result(timeout=5)

    run_on_loop(client.on_state, SwitchState(key=7, state=True))
    run_on_loop(client.on_state, FanState(key=7, state=False, oscillating=True))
    run_on_loop(client.on_state, SwitchState(key=10, device_id=22, state=True))
    got = {f"esphome.{local}": json.loads(m) for local, m in p.published("state/partial")}
    assert got == {
        by_entity[("switch", 0)]: {"on": True},
        by_entity[("fan", 0)]: {"on": False, "oscillating": True},
        by_entity[("switch", 22)]: {"on": True},
    }

    p.on_command(by_entity[("switch", 11)], {"on": True})
    p.on_command(by_entity[("switch", 0)], {"on": False})
    run_on_loop(lambda: None)
    assert client.sent == [
        ("switch_command", {"key": 10, "device_id": 11, "state": True}),
        ("switch_command", {"key": 7, "state": False}),
    ]
    # Every command sent is answered, so homeCore can confirm an action too.
    answers = {f"esphome.{local}": json.loads(m) for local, m in p.published("cmd/result")}
    assert answers == {by_entity[("switch", 11)]: {"ok": True}, by_entity[("switch", 0)]: {"ok": True}}


def test_an_unreachable_board_gets_a_notice_only_after_the_grace_period(make_plugin):
    # A reboot or a firmware update drops a board for a minute; that alone
    # must not raise a notice. Still unreachable after the grace period, it does.
    from hc_esphome.plugin import NOTICE_GRACE_SECS

    p = make_plugin()
    shown = []
    p.notices = type("N", (), {"set": lambda self, n: shown.append([x.code for x in n])})()
    rec = p.store.add("10.0.0.5", 6053, KEY, node="atom-a")
    link = connect(p, rec, FakeClient())
    p._submit(link._on_disconnect(False)).result(timeout=5)
    p._submit(link._on_connect_error(TimeoutError())).result(timeout=5)
    assert f"board_{rec.id}" not in shown[-1]
    link.down_since -= NOTICE_GRACE_SECS + 1
    p.refresh_notices()
    assert f"board_{rec.id}" in shown[-1]
    p._submit(link._on_connect()).result(timeout=5)
    assert f"board_{rec.id}" not in shown[-1]


def test_a_board_that_stops_answering_is_not_blamed_on_its_address():
    from hc_esphome.plugin import explain

    text = explain(OSError(113, "[Errno 113] No route to host"), "10.0.10.95", 6053)
    assert "powered" in text and "Wi-Fi" in text and "10.0.10.95" in text
    assert "powered" in explain(TimeoutError(), "10.0.10.95", 6053)


def test_each_device_gets_a_whole_state_with_null_for_what_the_board_has_not_said(make_plugin):
    p = make_plugin()
    rec = p.store.add("10.0.0.5", 6053, KEY, node="atom-a")
    client = FakeClient()
    connect(p, rec, client)
    whole = {local: json.loads(m) for local, m in p.published("state")}
    assert set(whole) == {"atom-a", "atom-a_light_led", "atom-a_switch_relay"}
    assert whole["atom-a_switch_relay"] == {"on": None}
    # Every reported attribute is there; a command-only one is not.
    light = whole["atom-a_light_led"]
    assert light and set(light.values()) == {None} and "transition_ms" not in light


def test_a_broker_reconnect_keeps_what_homecore_holds(make_plugin):
    p = make_plugin()
    rec = p.store.add("10.0.0.5", 6053, KEY, node="atom-a")
    client = FakeClient()
    link = connect(p, rec, client)
    relay = next(e for e in client.entities if getattr(e, "object_id", "") == "relay")

    async def report():
        client.on_state(SwitchState(key=relay.key, state=True))

    p._submit(report()).result(timeout=5)
    assert link.values["esphome.atom-a_switch_relay"] == {"on": True}
    p.sent.clear()
    p._started = True
    p.on_connect()
    settle(p)
    # A device homeCore already has: no whole state, which would replace
    # what homeCore holds (the last event, which the board never says again).
    assert p.published("state") == []


def test_a_restart_does_not_blank_what_homecore_holds(make_plugin):
    p = make_plugin()
    rec = p.store.add("10.0.0.5", 6053, KEY, node="atom-a")
    connect(p, rec, FakeClient())
    assert p.published("state")  # new devices: their whole state once
    # The plugin starts again: the board's devices are remembered.
    p2 = make_plugin()
    p2.store = p.store
    connect(p2, p2.store.get(rec.id), FakeClient())
    assert p2.published("state") == []


def test_a_value_the_board_cannot_read_stays_as_null(make_plugin):
    # homeCore keeps a null in a partial as a null: it goes as one.
    p = make_plugin()
    rec = p.store.add("10.0.0.5", 6053, KEY, node="atom-a")
    client = FakeClient()
    connect(p, rec, client)

    async def report(state):
        client.on_state(state)

    p.sent.clear()
    p._submit(report(SensorState(key=5, state=-40.0))).result(timeout=5)
    assert [json.loads(m) for _, m in p.published("state/partial")] == [{"wifi_signal": -40.0}]
    p.sent.clear()
    p._submit(report(SensorState(key=5, state=0.0, missing_state=True))).result(timeout=5)
    assert [json.loads(m) for _, m in p.published("state/partial")] == [{"wifi_signal": None}]
    assert p.published("state") == []


def test_a_name_the_board_no_longer_has_is_removed(make_plugin):
    # Renamed or removed in the board's YAML: homeCore would keep the old
    # name, with its last value, unless it is removed by name.
    p = make_plugin()
    rec = p.store.add("10.0.0.5", 6053, KEY, node="atom-a")
    connect(p, rec, FakeClient())
    rec = p.store.get(rec.id)
    assert rec.keys["esphome.atom-a"]  # the names are remembered
    old = dict(rec.keys)
    old["esphome.atom-a"] = old["esphome.atom-a"] + ["wi-fi_signal"]
    p.store.update(rec.id, keys=old)
    p2 = make_plugin()
    p2.store = p.store
    connect(p2, p2.store.get(rec.id), FakeClient())
    removals = [json.loads(m) for d, m in p2.published("state/partial") if d == "atom-a"]
    assert removals == [{"_hc": {"remove": ["wi-fi_signal"]}}]
    assert "wi-fi_signal" not in p2.store.get(rec.id).keys["esphome.atom-a"]


def test_names_saved_before_this_version_remove_nothing(make_plugin):
    # A record without names (an older plugin wrote it) can't say what went.
    p = make_plugin()
    rec = p.store.add("10.0.0.5", 6053, KEY, node="atom-a")
    connect(p, rec, FakeClient())
    p.store.update(rec.id, keys={})
    p2 = make_plugin()
    p2.store = p.store
    connect(p2, p2.store.get(rec.id), FakeClient())
    assert p2.published("state/partial") == []
    assert p2.store.get(rec.id).keys  # and they're saved from now on


def test_the_device_builder_sign_in_is_kept_and_never_sent_back(make_plugin):
    import threading as _t
    from http.server import HTTPServer

    from test_builder import Locked

    Locked.tries = 0
    srv = HTTPServer(("127.0.0.1", 0), Locked)
    _t.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_port}"
    try:
        p = make_plugin()
        with pytest.raises(BoardError, match="give the Device Builder's password"):
            p._set_builder({"url": url, "username": "admin"})
        got = p._set_builder({"url": url, "username": "admin", "password": "s3cret"})
        assert got == {"builder_url": url, "builder_username": "admin", "builder_open": False}
        assert "builder_no_password" not in p.notices._notices
        assert p.store.builder_auth == ("admin", "s3cret")
        # Saved again from the page, which never has the password: it stays.
        p._set_builder({"url": url, "username": "admin", "password": ""})
        assert p.store.builder_auth == ("admin", "s3cret")
        assert [b["node"] for b in p._builder_boards()["boards"]] == ["atom-a"]
        # Its password changed since: the page is told to ask for the sign-in.
        p.store.set_builder(url, "admin", "old")
        got = p._builder_boards()
        assert (
            got["sign_in"] == "refused" and got["boards"] == [] and "username or password" in got["message"]
        )
        p.store.set_builder(url, "admin", "s3cret")
        boards = p.on_action("boards", {})
        assert boards["builder_username"] == "admin" and "s3cret" not in json.dumps(boards)
        # Stopping forgets the sign-in too.
        p._set_builder({"url": ""})
        assert p.store.builder_auth is None and p.store.builder_url == ""
    finally:
        srv.shutdown()


def test_a_board_cannot_be_moved_onto_another_boards_address(make_plugin):
    p = make_plugin()
    a = p.store.add("10.0.0.5", 6053, KEY, node="atom-a")
    p.store.add("10.0.0.6", 6053, KEY, node="atom-b")
    with pytest.raises(BoardError, match="another board"):
        p._update_board({"id": a.id, "host": "10.0.0.6"}, Ctx())
    with pytest.raises(BoardError, match="mDNS"):
        p._update_board({"id": a.id, "host": "atom-a.local"}, Ctx())
    assert p.store.get(a.id).host == "10.0.0.5"


def test_a_command_after_an_address_change_waits_for_the_new_connection(make_plugin, monkeypatch):
    p = make_plugin()
    rec = p.store.add("10.0.0.5", 6053, KEY, node="atom-a")
    old_client = FakeClient()
    connect(p, rec, old_client)

    async def no_network(self):
        pass

    monkeypatch.setattr(BoardLink, "start", no_network)
    monkeypatch.setattr(p, "_probe_sync", lambda *a: INFO)
    p._update_board({"id": rec.id, "host": "10.0.0.9"}, Ctx())
    p.sent.clear()
    p.on_command("esphome.atom-a_switch_relay", {"on": True})
    settle(p)
    [(_, said)] = p.published("cmd/result")
    assert json.loads(said)["code"] == "unreachable" and "10.0.0.9" in json.loads(said)["message"]
    assert old_client.sent == []


class FakeApi:
    def __init__(self, devices):
        self.devices, self.commands = devices, []

    def attributes(self, device_id):
        from hc_esphome.bridge import AskError

        if device_id not in self.devices:
            raise AskError("homeCore has no such device")
        return dict(self.devices[device_id])

    def command(self, device_id, payload):
        self.commands.append((device_id, payload))


def on_loop(plugin, fn, *args):
    plugin._loop.call_soon_threadsafe(fn, *args)
    settle(plugin)


def until(cond, plugin):
    import time

    for _ in range(100):
        settle(plugin)
        if cond():
            return
        time.sleep(0.02)
    raise AssertionError("never happened")


def test_a_board_event_becomes_a_homecore_event(make_plugin):
    from aioesphomeapi import HomeassistantServiceCall

    p = make_plugin()
    rec = p.store.add("10.0.0.5", 6053, KEY, node="atom-a")
    client = FakeClient()
    connect(p, rec, client)
    p.sent.clear()
    call = HomeassistantServiceCall(service="esphome.doorbell", is_event=True, data={"presses": "2"})
    on_loop(p, client.on_service_call, call)
    [(topic, payload)] = [(t, m) for t, m in p.sent if t.startswith("homecore/events/")]
    assert topic == "homecore/events/esphome_board_event"
    assert json.loads(payload) == {"board": "atom-a", "device_id": "esphome.atom-a",
                                   "event": "esphome.doorbell", "data": {"presses": 2}}  # fmt: skip


def test_a_board_may_not_control_devices_until_allowed(make_plugin, monkeypatch):
    from aioesphomeapi import HomeassistantServiceCall

    p = make_plugin()
    api = FakeApi({"hue.kitchen": {"on": False}})
    monkeypatch.setattr(p, "_home", lambda: api)
    rec = p.store.add("10.0.0.5", 6053, KEY, node="atom-a")
    client = FakeClient()
    link = connect(p, rec, client)
    call = HomeassistantServiceCall(service="light.toggle", data={"entity_id": "hue.kitchen"}, call_id=7)
    on_loop(p, client.on_service_call, call)
    assert api.commands == []
    assert ("answer", (7, False, "this board may not control homeCore devices")) in client.sent
    assert f"board_actions_{rec.id}" in p.notices._notices
    assert link.public()["refused"] == "light.toggle"

    p._update_board({"id": rec.id, "allow_actions": True}, Ctx())
    assert link.refused == ""
    assert f"board_actions_{rec.id}" not in p.notices._notices
    on_loop(p, client.on_service_call, call)
    until(lambda: api.commands, p)
    assert api.commands == [("hue.kitchen", {"on": True})]
    until(lambda: ("answer", (7, True, "")) in client.sent, p)


def test_a_homeassistant_sensor_follows_a_homecore_device(make_plugin, monkeypatch):
    p = make_plugin()
    api = FakeApi({"weather.out": {"temperature": 4.5, "on": None}})
    monkeypatch.setattr(p, "_home", lambda: api)
    rec = p.store.add("10.0.0.5", 6053, KEY, node="atom-a")
    client = FakeClient()
    link = connect(p, rec, client)
    on_loop(p, client.on_state_sub, "weather.out", "temperature")
    until(lambda: ("state", ("weather.out", "temperature", "4.5")) in client.sent, p)
    assert link.public()["reads"] == ["weather.out temperature"]

    # A change comes as a partial; one that leaves the value alone sends nothing.
    p.on_state_partial("weather.out", {"temperature": 5.0})
    until(lambda: ("state", ("weather.out", "temperature", "5")) in client.sent, p)
    before = len(client.sent)
    p.on_state_partial("weather.out", {"humidity": 80})
    settle(p)
    assert len(client.sent) == before
    # An old retained whole state doesn't undo what the API said.
    p.on_state("weather.out", {"temperature": 1.0}, retain=True)
    settle(p)
    assert len(client.sent) == before

    # A device homeCore doesn't have reads as unavailable.
    on_loop(p, client.on_state_sub, "weather.gone", None)
    until(lambda: ("state", ("weather.gone", None, "unavailable")) in client.sent, p)

    # Gone with the session: followed no more.
    p._submit(link._on_disconnect(False)).result(timeout=5)
    assert p._following == set() and link.wants == set()


def test_a_boards_own_action_says_whether_it_worked(make_plugin):
    from aioesphomeapi import ExecuteServiceResponse, SupportsResponseType, UserService, UserServiceArg

    p = make_plugin()
    rec = p.store.add("10.0.0.5", 6053, KEY, node="atom-a")
    client = FakeClient()
    client.services = [UserService(name="set_level", key=51, supports_response=SupportsResponseType.STATUS,
                                   args=[UserServiceArg(name="level", type=1)])]  # fmt: skip
    connect(p, rec, client)
    client.service_answer = ExecuteServiceResponse(success=False, error_message="level too high")
    p.sent.clear()
    p.on_command("esphome.atom-a", {"action": "run_set_level", "level": 400})
    until(lambda: p.published("cmd/result"), p)
    [(_, said)] = p.published("cmd/result")
    assert json.loads(said)["ok"] is False and json.loads(said)["message"] == "level too high"
    assert ("execute_service", {"service": "set_level", "data": {"level": 400}}) in client.sent


def test_values_asked_for_before_homecore_gave_the_key_are_read_when_it_does(make_plugin, monkeypatch):
    from hc_esphome.bridge import AskError

    p = make_plugin()
    api = FakeApi({"weather.out": {"temperature": 4.5}})

    def no_key():
        raise AskError("homeCore hasn't given the plugin access to its devices")

    monkeypatch.setattr(p, "_home", no_key)
    rec = p.store.add("10.0.0.5", 6053, KEY, node="atom-a")
    client = FakeClient()
    connect(p, rec, client)
    on_loop(p, client.on_state_sub, "weather.out", "temperature")
    until(lambda: ("state", ("weather.out", "temperature", "unavailable")) in client.sent, p)
    monkeypatch.setattr(p, "_home", lambda: api)
    p.on_api_access("http://127.0.0.1:8080/api/v1", "k", ["devices:read"])
    until(lambda: ("state", ("weather.out", "temperature", "4.5")) in client.sent, p)


def test_removing_a_board_stops_following_what_it_read(make_plugin, monkeypatch):
    p = make_plugin()
    monkeypatch.setattr(p, "_home", lambda: FakeApi({"weather.out": {"temperature": 4.5}}))
    rec = p.store.add("10.0.0.5", 6053, KEY, node="atom-a")
    client = FakeClient()
    connect(p, rec, client)
    on_loop(p, client.on_state_sub, "weather.out", "temperature")
    until(lambda: p._followed, p)
    p._remove_board(rec.id)
    settle(p)
    assert p._following == set() and p._followed == {}


def test_boards_connect_with_homecores_time_zone(make_plugin, monkeypatch):
    p = make_plugin()
    zones = []

    async def record(self):
        self.time_zone = self.plugin.time_zone
        zones.append(self.time_zone)

    async def nothing(self):
        pass

    monkeypatch.setattr(BoardLink, "start", record)
    monkeypatch.setattr(BoardLink, "stop", nothing)
    rec = p.store.add("10.0.0.5", 6053, KEY, node="atom-a")
    started = p._submit(p._start_links([rec]))
    # The zone comes just after the plugin connects; the boards wait for it.
    p._time_zone = "America/Chicago"
    p.on_time_zone("America/Chicago")
    started.result(timeout=5)
    assert zones == ["America/Chicago"]

    # Changed later: the boards connect again to be given it.
    p._time_zone = "Europe/Berlin"
    p.on_time_zone("Europe/Berlin")
    until(lambda: zones == ["America/Chicago", "Europe/Berlin"], p)


def test_boards_start_anyway_when_homecore_says_no_time_zone(make_plugin, monkeypatch):
    import hc_esphome.plugin as plugin_mod

    p = make_plugin()
    zones = []

    async def record(self):
        zones.append(self.plugin.time_zone)

    monkeypatch.setattr(BoardLink, "start", record)
    monkeypatch.setattr(plugin_mod, "TIME_ZONE_WAIT_SECS", 0.05)
    rec = p.store.add("10.0.0.5", 6053, KEY, node="atom-a")
    p._submit(p._start_links([rec])).result(timeout=5)
    assert zones == [None]


def test_a_device_builder_with_no_password_is_warned_about(make_plugin):
    import threading as _t
    from http.server import HTTPServer

    from test_builder import Fake

    srv = HTTPServer(("127.0.0.1", 0), Fake)
    _t.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_port}"
    try:
        p = make_plugin()
        assert p._set_builder({"url": url})["builder_open"] is True
        assert "builder_no_password" in p.notices._notices
        assert p.on_action("boards", {})["builder_open"] is True
        # Stopping using it takes the warning away.
        p._set_builder({"url": ""})
        assert "builder_no_password" not in p.notices._notices
    finally:
        srv.shutdown()


def test_the_page_is_offered_a_device_builder_on_this_machine(make_plugin, monkeypatch):
    from hc_esphome import builder

    p = make_plugin()
    asked = []
    monkeypatch.setattr(builder, "local_builder", lambda: asked.append(1) or "http://127.0.0.1:6052")
    assert p.on_action("boards", {})["builder_here"] == "http://127.0.0.1:6052"
    p.on_action("boards", {})
    assert asked == [1]  # looked for once a minute at most
    p.store.set_builder("http://10.0.0.9:6052")
    assert p.on_action("boards", {})["builder_here"] == ""


# ── firmware, through the Device Builder ────────────────────────────────


def builder_board(**kw):
    from hc_esphome.builder import BuilderBoard

    base = {"configuration": "atom-a.yaml", "node": "atom-a", "name": "Atom A", "address": "atom-a.local",
            "ip": "", "encrypted": True, "changed": False, "outdated": True, "esphome": "2026.12.0",
            "deployed": "2026.11.3"}  # fmt: skip
    return BuilderBoard(**{**base, **kw})


def alerts_of(p, local="atom-a"):
    said = [json.loads(x) for d, x in p.published("alerts") if d == local]
    return [a["topic"] for a in said[-1]] if said else None


def firmware_board(make_plugin, monkeypatch, **kw):
    from hc_esphome import builder

    p = make_plugin()
    p.store.set_builder("http://builder.test:6052")
    rec = p.store.add("10.0.0.5", 6053, KEY, node="atom-a")
    link = connect(p, rec, FakeClient())
    monkeypatch.setattr(builder, "list_boards", lambda url, auth=None: [builder_board(**kw)])
    p._refresh_builder()
    settle(p)
    return p, rec, link


def test_a_board_in_the_device_builder_gets_its_firmware(make_plugin, monkeypatch):
    p, _rec, _link = firmware_board(make_plugin, monkeypatch)
    schema = json.loads([x for d, x in p.published("schema") if d == "atom-a"][-1])
    assert {"firmware_latest", "firmware_update_available", "firmware_status", "firmware_changed"} <= set(
        schema["attributes"]
    )
    assert "install_firmware" in [a["id"] for a in schema["actions"]]
    latest = {}
    for d, x in p.published("state/partial"):
        if d == "atom-a":
            latest.update(json.loads(x))
    assert latest["firmware_latest"] == "2026.12.0" and latest["firmware_update_available"] is True
    assert latest["firmware_status"] == "available"
    assert alerts_of(p) == ["firmware_update"]
    # It says what it runs, for the System page.
    regs = [json.loads(x) for t, x in p.sent if t.endswith("/register")]
    assert any(r.get("sw_version") == "2026.11.3" for r in regs if r["device_id"] == "esphome.atom-a")
    assert any(r.get("parent_device_id") == "esphome.atom-a" for r in regs
               if r["device_id"] == "esphome.atom-a_switch_relay")  # fmt: skip
    assert p.on_action("boards", {})["boards"][0]["firmware"]["status"] == "available"


def test_a_board_whose_yaml_changed_says_so(make_plugin, monkeypatch):
    p, _rec, link = firmware_board(make_plugin, monkeypatch, outdated=False, changed=True)
    assert link.firmware.values()["firmware_status"] == "changed"
    assert link.firmware.values()["firmware_changed"] is True
    assert alerts_of(p) == []  # news only for a newer ESPHome


def test_a_board_out_of_the_device_builder_loses_its_firmware(make_plugin, monkeypatch):
    from hc_esphome import builder

    p, _rec, _link = firmware_board(make_plugin, monkeypatch)
    monkeypatch.setattr(builder, "list_boards", lambda url, auth=None: [])
    p._refresh_builder()
    settle(p)
    schema = json.loads([x for d, x in p.published("schema") if d == "atom-a"][-1])
    assert "firmware_status" not in schema["attributes"]
    assert "install_firmware" not in [a.get("id") for a in schema.get("actions", [])]
    removed = json.loads([x for d, x in p.published("state/partial") if d == "atom-a"][-1])
    assert "firmware_status" in json.dumps(removed)
    assert alerts_of(p) == []


def test_a_device_builder_that_cant_be_reached_keeps_what_it_said(make_plugin, monkeypatch):
    from hc_esphome import builder

    p, _rec, link = firmware_board(make_plugin, monkeypatch)

    def down(url, auth=None):
        raise BoardError("nothing answers")

    monkeypatch.setattr(builder, "list_boards", down)
    p._refresh_builder()
    settle(p)
    assert link.firmware.builder is not None


def installing(p, monkeypatch, codes=(0, 0), comes_back=True):
    from dataclasses import replace

    from hc_esphome import builder, plugin

    ran = []

    def run_job(url, auth, job, configuration, on_line, port=""):
        ran.append((job, configuration, port))
        on_line(f"INFO {job} 50%")
        if job == "upload" and comes_back and codes[1] == 0:
            # The board restarts and connects again; on the same build it may
            # look no different.
            link = p.links[next(iter(p.links))]
            link.info = replace(link.info, esphome_version="2026.12.0")
            link.connects += 1
        return codes[0] if job == "compile" else codes[1]

    monkeypatch.setattr(builder, "run_job", run_job)
    monkeypatch.setattr(plugin, "INSTALL_BACK_SECS", 1.5)
    return ran


def test_firmware_is_built_and_installed(make_plugin, monkeypatch):
    p, rec, link = firmware_board(make_plugin, monkeypatch)
    ran = installing(p, monkeypatch)
    ctx = Ctx()
    p.on_action("install_firmware", {"id": rec.id}, ctx)
    assert ran == [("compile", "atom-a.yaml", ""), ("upload", "atom-a.yaml", "10.0.0.5")]
    assert ctx.events[-1] == ("complete", {"board": rec.id, "esphome_version": "2026.12.0"})
    assert any(k == "progress" and "Building atom-a.yaml" in e["message"] for k, e in ctx.events)
    settle(p)
    assert link.firmware.state is None
    said = [json.loads(x) for d, x in p.published("alerts") if d == "atom-a"]
    assert ["firmware_updating", "firmware_update"] in [[a["topic"] for a in s] for s in said]


def test_a_failed_build_is_said_and_alerted(make_plugin, monkeypatch):
    p, rec, link = firmware_board(make_plugin, monkeypatch)
    ran = installing(p, monkeypatch, codes=(1, 0))
    ctx = Ctx()
    p.on_action("install_firmware", {"id": rec.id}, ctx)
    assert [r[0] for r in ran] == ["compile"]
    assert ctx.events[-1][0] == "error" and "the build failed: INFO compile 50%" in ctx.events[-1][1]
    settle(p)
    assert link.firmware.state == "failed"
    assert link.firmware.values()["firmware_status"] == "failed"
    assert "firmware_update_failed" in alerts_of(p)


def test_a_board_that_doesnt_come_back_failed(make_plugin, monkeypatch):
    p, rec, _link = firmware_board(make_plugin, monkeypatch)
    installing(p, monkeypatch, comes_back=False)
    ctx = Ctx()
    p.on_action("install_firmware", {"id": rec.id}, ctx)
    assert "didn't come back" in ctx.events[-1][1]


def test_the_device_action_installs_in_the_background(make_plugin, monkeypatch):
    import time

    p, _rec, link = firmware_board(make_plugin, monkeypatch)
    ran = installing(p, monkeypatch)
    p.on_command("esphome.atom-a", {"action": "install_firmware", "version": "2026.12.0"})
    said = [json.loads(x) for d, x in p.published("cmd/result") if d == "atom-a"]
    assert said[-1]["ok"] is True
    for _ in range(50):
        if len(ran) == 2 and link.firmware.state is None:
            break
        time.sleep(0.05)
    assert len(ran) == 2 and link.firmware.state is None


def test_a_board_not_in_the_device_builder_cant_install(make_plugin, monkeypatch):
    p, rec, _link = firmware_board(make_plugin, monkeypatch, node="other")
    p.on_command("esphome.atom-a", {"action": "install_firmware"})
    said = json.loads([x for d, x in p.published("cmd/result") if d == "atom-a"][-1])
    assert said["ok"] is False and "Device Builder" in said["message"]
    with pytest.raises(BoardError, match="doesn't have this board"):
        p.install_firmware(rec.id, None)
