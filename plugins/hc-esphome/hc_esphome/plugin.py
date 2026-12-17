"""hc-esphome: ESPHome boards in homeCore, over ESPHome's native API.

Run it the way homeCore runs every plugin, with its config file as argv[1]::

    python -m hc_esphome.plugin /path/to/config.toml

Boards are added on the plugin's page: the board's address and its API
encryption key (``api: encryption: key:`` in its YAML). Each board keeps one
connection open; its states are pushed, not polled, and it reconnects by
itself when the board comes back.

Where it keeps the board list: its data folder, in order
``HC_ESPHOME_DATA_DIR``; for a plugin in a runtime (config at
``.../plugins/<id>/<version>/config.toml``) the plugin's own folder above the
versions, ``.../plugins/<id>/data``, so an upgrade keeps it; else
``esphome-data`` beside the config file.

**Finding boards on the network (mDNS)** is off until an admin turns it on
here. It needs the plugin runtime on the host's network to see the boards'
announcements. Boards added by address never use mDNS.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from typing import Any

from aioesphomeapi import (
    APIClient,
    APIConnectionError,
    BadNameAPIError,
    DeviceInfo,
    EncryptionPlaintextAPIError,
    HomeassistantServiceCall,
    InvalidAuthAPIError,
    InvalidEncryptionKeyAPIError,
    ReconnectLogic,
    RequiresEncryptionAPIError,
)
from homecore_plugin_sdk import (
    Action,
    Capabilities,
    PluginBase,
    PluginNotice,
    RequiresRole,
    StreamContext,
    removal_patch,
    ui,
)
from homecore_plugin_sdk.device_id import split

from . import __version__, bridge, builder, firmware, settings
from .boards import (
    BoardError,
    BoardRecord,
    BoardStore,
    check_host,
    check_key,
    check_port,
)
from .mapping import (
    Board,
    CommandError,
    Device,
    build_board,
    command_calls,
    node_of,
    state_values,
)

logger = logging.getLogger("hc_esphome")

PLUGIN_ID = "plugin.esphome"
CLIENT_INFO = "homeCore"
#: How long adding a board may take to answer.
PROBE_SECS = 12.0
#: How long the mDNS look for boards lasts.
DISCOVER_SECS = 5.0
#: How long a board may be unreachable before it gets a notice: long enough
#: for the plugin starting up, a reboot or a firmware update (OTA) to finish
#: without crying wolf. The page shows the board's state at once regardless.
NOTICE_GRACE_SECS = 90.0
#: How long the boards wait at start for homeCore's time zone, which a board
#: is given when it connects. It comes retained, just after the plugin's
#: connect; a homeCore too old to say it costs this much.
TIME_ZONE_WAIT_SECS = 2.0
#: How often the Device Builder is asked what changed: a board whose YAML
#: was edited, a new ESPHome. The plugin's page asks too, when it's opened.
BUILDER_REFRESH_SECS = 600.0
#: How fresh what the Device Builder said must be for the page.
BUILDER_FRESH_SECS = 30.0
#: How long a board may take to come back after its firmware is installed.
INSTALL_BACK_SECS = 180.0
SERVICE = "_esphomelib._tcp.local."
DOCS = "https://homecore.io/docs/plugins/esphome"

_BOARD_ID = {"type": "string", "pattern": "^[0-9a-f]{8}$"}


def capabilities() -> Capabilities:
    return Capabilities(
        actions=[
            Action(
                id="boards",
                label="Boards",
                description="The ESPHome boards added here, and how each one is doing.",
                requires_role=RequiresRole.READ_ONLY,
            ),
            Action(
                id="add_board",
                label="Add a board",
                description=(
                    "Connect to an ESPHome board by its address and API encryption key, and add its devices."
                ),
                params={
                    "type": "object",
                    "properties": {
                        "host": {"type": "string", "minLength": 1},
                        "port": {"type": "integer", "minimum": 1, "maximum": 65535},
                        "key": {"type": "string", "minLength": 1},
                        "name": {"type": "string", "maxLength": 64},
                    },
                    "required": ["host", "key"],
                },
                stream=True,
                requires_role=RequiresRole.ADMIN,
                timeout_ms=30_000,
            ),
            Action(
                id="update_board",
                label="Change a board",
                description="A board's name, address or key. A new address or key is tried first.",
                params={
                    "type": "object",
                    "properties": {
                        "id": _BOARD_ID,
                        "host": {"type": "string"},
                        "port": {"type": "integer", "minimum": 1, "maximum": 65535},
                        "key": {"type": "string"},
                        "name": {"type": "string", "maxLength": 64},
                        # May its YAML's homeassistant.action control
                        # homeCore devices? Off until an admin says so.
                        "allow_actions": {"type": "boolean"},
                    },
                    "required": ["id"],
                },
                stream=True,
                requires_role=RequiresRole.ADMIN,
                timeout_ms=30_000,
            ),
            Action(
                id="remove_board",
                label="Remove a board",
                description="Disconnect a board and remove its devices from homeCore.",
                params={"type": "object", "properties": {"id": _BOARD_ID}, "required": ["id"]},
                # Streamed: it waits on the board, which must not hold up the
                # plugin's message handling (device commands) meanwhile.
                stream=True,
                requires_role=RequiresRole.ADMIN,
                timeout_ms=30_000,
            ),
            Action(
                id="set_discovery",
                label="Find boards on the network",
                description="Turn looking for boards over mDNS on or off.",
                params={
                    "type": "object",
                    "properties": {"enabled": {"type": "boolean"}},
                    "required": ["enabled"],
                },
                requires_role=RequiresRole.ADMIN,
            ),
            Action(
                id="discover",
                label="Look for boards",
                description="Listen for ESPHome boards announcing themselves on the network.",
                stream=True,
                requires_role=RequiresRole.ADMIN,
                timeout_ms=30_000,
            ),
            Action(
                id="set_builder",
                label="Use a Device Builder",
                description=(
                    "Where ESPHome's Device Builder is, to add its boards without copying keys. "
                    "Empty to stop using one."
                ),
                params={
                    "type": "object",
                    "properties": {
                        "url": {"type": "string"},
                        # Only when it has a password (ESPHOME_USERNAME and
                        # ESPHOME_PASSWORD). An empty password keeps the one
                        # saved for the same address and username.
                        "username": {"type": "string", "maxLength": 128},
                        "password": {"type": "string", "maxLength": 256},
                    },
                },
                stream=True,
                requires_role=RequiresRole.ADMIN,
                timeout_ms=15_000,
            ),
            Action(
                id="builder_boards",
                label="Device Builder boards",
                description="The boards in the Device Builder, and which are added here.",
                stream=True,
                requires_role=RequiresRole.ADMIN,
                timeout_ms=15_000,
            ),
            Action(
                id="add_from_builder",
                label="Add a board from the Device Builder",
                description="Add one of the Device Builder's boards, with the key from its YAML.",
                params={
                    "type": "object",
                    "properties": {
                        "configuration": {"type": "string", "minLength": 1},
                        "host": {"type": "string"},
                        "name": {"type": "string", "maxLength": 64},
                    },
                    "required": ["configuration"],
                },
                stream=True,
                requires_role=RequiresRole.ADMIN,
                # Worst case: list 8 s + read config 30 s + try 15 s + start 10 s.
                timeout_ms=90_000,
            ),
            Action(
                id="install_firmware",
                label="Install a board's firmware",
                description=(
                    "Build a board's firmware from its YAML in the Device Builder and install it over the air."
                ),
                params={"type": "object", "properties": {"id": _BOARD_ID}, "required": ["id"]},
                stream=True,
                requires_role=RequiresRole.ADMIN,
                # Build, install and the board's restart; a first build
                # fetches the whole toolchain.
                timeout_ms=int((builder.JOB_SECS * 2 + INSTALL_BACK_SECS + 60) * 1000),
            ),
        ],
        alert_kinds=firmware.ALERT_KINDS,
        config_schema=settings.CONFIG_SCHEMA,
        config_descriptor=settings.CONFIG_DESCRIPTOR,
        # Reading devices for a board's homeassistant sensors, and commanding
        # them for a board allowed to (homeassistant.action).
        api_scopes=["devices:read", "devices:command"],
    )


def data_dir_for(config_path: str | None, own_id: str = PLUGIN_ID) -> str:
    env = os.environ.get("HC_ESPHOME_DATA_DIR")
    if env:
        return env
    base = os.path.dirname(os.path.abspath(config_path)) if config_path else os.getcwd()
    version_dir, plugin_dir = base, os.path.dirname(base)
    if os.path.basename(plugin_dir) in (PLUGIN_ID, own_id) and os.path.basename(version_dir):
        return os.path.join(plugin_dir, "data")
    return os.path.join(base, "esphome-data")


def ui_dir() -> str | None:
    found = ui.find_dir(__file__)
    if found:
        return found
    here = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ui")
    return here if os.path.isfile(os.path.join(here, "manifest.json")) else None


def explain(err: BaseException, host: str, port: int) -> str:
    """What went wrong connecting to a board: for the person adding it, and in
    the notice of one that was working and stopped answering."""
    if isinstance(err, InvalidEncryptionKeyAPIError):
        return "the board refused the encryption key; check it against api: encryption: key: in its YAML"
    if isinstance(err, RequiresEncryptionAPIError):
        return "the board wants an encryption key; give the one from its YAML"
    if isinstance(err, EncryptionPlaintextAPIError):
        return (
            "the board has no encryption key set. ESPHome needs one since 2026.1: "
            "add api: encryption: key: to its YAML and flash it again"
        )
    if isinstance(err, InvalidAuthAPIError):
        return "the board refused to log in"
    if isinstance(err, BadNameAPIError):
        return f"a different board answers at {host}; it may have a new address"
    if isinstance(err, (TimeoutError, asyncio.TimeoutError)):
        return f"no answer from {host}:{port}; check that the board is powered and on Wi-Fi, and its address"
    if isinstance(err, (APIConnectionError, OSError)):
        text = str(err) or type(err).__name__
        if isinstance(err, ConnectionRefusedError) or "Errno 111" in text or "refused" in text.lower():
            return (
                f"{host} refused port {port}. Check the port, and that the board's YAML "
                "has api: (the native API) turned on"
            )
        if "Errno 113" in text or "Errno 101" in text or "unreachable" in text.lower():
            return f"nothing answers at {host}; check that the board is powered and on Wi-Fi, and its address"
        if "Errno -2" in text or "Name or service not known" in text:
            return f"{host} isn't a name this machine can look up; use the board's IP address"
        return f"couldn't connect to {host}:{port}: {text}"
    return str(err) or type(err).__name__


class BoardLink:
    """One board's connection, kept open; its devices follow it."""

    def __init__(self, plugin: EspHomePlugin, record: BoardRecord) -> None:
        self.plugin = plugin
        self.record = record
        self.client: APIClient | None = None
        self.logic: ReconnectLogic | None = None
        self.board: Board | None = None
        self.info: DeviceInfo | None = None
        #: The entities it reported when it last connected.
        self.entities: list = []
        #: homeCore device id → the latest values the board reported for it,
        #: for the whole state said when its devices are (said again).
        self.values: dict[str, dict] = {}
        self.status = "connecting"
        self.error = ""
        #: When it was last seen to go away (or started trying), for the
        #: notice's grace period; None while connected.
        self.down_since: float | None = time.monotonic()
        self.device_ids: set[str] = set(record.devices)
        #: The actions its YAML defines (``api: actions:``).
        self.services: list = []
        #: What its homeassistant sensors follow: (homeCore device id,
        #: attribute or None), as the board asked; and what each was last sent.
        self.wants: set[tuple[str, str | None]] = set()
        self.sent: dict[tuple[str, str | None], str] = {}
        #: The last homeassistant.action it asked for and may not run.
        self.refused = ""
        #: The time zone its connection gives the board.
        self.time_zone: str | None = None
        #: How many times it has connected, to see it come back after an
        #: install (the same YAML builds the same firmware, so nothing else
        #: about it need change).
        self.connects = 0

    @property
    def firmware(self) -> firmware.Firmware:
        """Its firmware, kept by the plugin: an install outlives a reconnect."""
        return self.plugin.firmware_of(self.record.id)

    def public(self) -> dict:
        out = self.record.public()
        out.update(status=self.status, error=self.error or None,
                   board_name=self.info.friendly_name or self.info.name if self.info else None,
                   esphome_version=self.info.esphome_version if self.info else None,
                   model=self.info.model if self.info else None,
                   devices=len(self.device_ids),
                   skipped=self.board.skipped if self.board else [],
                   reads=sorted(f"{d} {a}" if a else d for d, a in self.wants),
                   refused=self.refused or None,
                   firmware=self.firmware.public())  # fmt: skip
        return out

    async def start(self) -> None:
        r = self.record
        self.time_zone = self.plugin.time_zone
        self.client = APIClient(r.host, r.port, None, noise_psk=r.key, client_info=CLIENT_INFO,
                                expected_name=r.node or None, keepalive=float(self.plugin.settings.keepalive_secs),
                                timezone=self.plugin.time_zone)  # fmt: skip
        self.logic = ReconnectLogic(
            client=self.client,
            on_connect=self._on_connect,
            on_disconnect=self._on_disconnect,
            on_connect_error=self._on_connect_error,
            name=r.node or None,
            zeroconf_wake=False,
        )
        await self.logic.start()

    async def stop(self) -> None:
        if self.logic is not None:
            await self.logic.stop()
        if self.client is not None:
            try:
                # Says goodbye without waiting 10 s for an answer a board that
                # just dropped off can't give.
                await self.client.disconnect(force=True)
            except Exception as err:  # noqa: BLE001  # already gone is fine
                logger.debug("Disconnecting %s: %s", self.record.host, err)

    async def _on_connect(self) -> None:
        assert self.client is not None
        try:
            await self._connected()
        except Exception as err:
            # Raised out of here, ReconnectLogic's connect task ends with the
            # session up and nothing subscribed, and never tries again. Drop
            # the session instead: it reconnects, as after any disconnect.
            self.status = "error"
            self.error = explain(err, self.record.host, self.record.port)
            logger.warning("Board %s at %s: reading it failed: %s", self.record.node or self.record.id,
                           self.record.host, self.error,
                           exc_info=not isinstance(err, APIConnectionError))  # fmt: skip
            self.plugin.refresh_notices()
            await self.client.disconnect()

    async def _connected(self) -> None:
        assert self.client is not None
        info, entities, services = await self.client.device_info_and_list_entities()
        board = build_board(info, entities, title=self.record.name or None, services=services)
        if not self.record.node:
            self.record = self.plugin.store.update(self.record.id, node=board.node)
        self.info, self.board, self.entities, self.services = info, board, entities, services
        self.status, self.error = "connected", ""
        self.connects += 1
        self.down_since = None
        logger.info("Board %s connected at %s (ESPHome %s, %d entities)",
                    board.node, self.record.host, info.esphome_version, len(entities))  # fmt: skip
        if board.skipped:
            logger.info("Board %s: not shown in homeCore yet: %s", board.node, ", ".join(board.skipped))
        self.plugin.declare(self)
        # Its states, and what it asks of its home system: events and
        # actions, and the values its homeassistant sensors follow.
        self.client.subscribe_home_assistant_states_and_services(
            on_state=self._on_state,
            on_service_call=self._on_service_call,
            on_state_sub=self._on_state_sub,
            on_state_request=self._on_state_request,
        )
        self.plugin.refresh_notices()

    def _went_away(self) -> None:
        if self.down_since is None:
            self.down_since = time.monotonic()
            # Look again when the grace period is up, so the notice comes
            # then even if nothing else happens meanwhile.
            asyncio.get_running_loop().call_later(NOTICE_GRACE_SECS + 1, self.plugin.refresh_notices)

    def _forget_asks(self) -> None:
        """A new session asks again for what it follows."""
        self.wants.clear()
        self.sent.clear()
        self.plugin.unfollow_unwanted()

    async def _on_disconnect(self, expected: bool) -> None:
        self.status = "offline"
        self._forget_asks()
        self._went_away()
        if not expected:
            logger.warning("Board %s at %s dropped off", self.record.node or self.record.id, self.record.host)
        self.plugin.set_available(self, False)
        self.plugin.refresh_notices()

    async def _on_connect_error(self, err: Exception) -> None:
        self.status = "error"
        self._went_away()
        self.error = explain(err, self.record.host, self.record.port)
        logger.warning("Board %s at %s: %s", self.record.node or self.record.id, self.record.host, self.error)
        # Unreachable: say so, though homeCore may still hold "online" from a
        # run that ended without a goodbye.
        self.plugin.set_available(self, False)
        self.plugin.refresh_notices()

    def _on_state(self, state: Any) -> None:
        board = self.board
        if board is None:
            return
        route = board.route(state)
        if route is None:
            return
        try:
            values = state_values(route, state)
        except Exception:
            logger.exception("Board %s: couldn't read a state of %s", board.node, route[2].name)
            return
        dev = route[0]
        device_id = self.plugin.device_id(dev.local)
        self.values.setdefault(device_id, {}).update(values)
        # A value the board can't read now goes as null: homeCore keeps it.
        self.plugin.publish_state_partial(device_id, values)
        if route[1] == "event":
            self.plugin.publish_event("esphome_event", {
                "device_id": device_id,
                "event": route[3],
                "event_type": getattr(state, "event_type", ""),
                "board": board.node,
            })  # fmt: skip

    async def send(self, calls: list) -> str | None:
        """Make calls on the board's client; in the event loop. What the board
        said went wrong, for an action of its own that reports it; else None."""
        assert self.client is not None
        for c in calls:
            out = getattr(self.client, c.method)(**c.kwargs)
            if asyncio.iscoroutine(out):
                answer = await out
                if answer is not None and not answer.success:
                    return answer.error_message or "the board says it failed"
        return None

    # ── what it asks of homeCore ───────────────────────────────────────────

    def _on_service_call(self, call: HomeassistantServiceCall) -> None:
        board = self.board
        if board is None:
            return
        data = bridge.merged_data(call.data, call.data_template, call.variables)
        if call.is_event:
            self.plugin.publish_event(bridge.BOARD_EVENT, {
                "board": board.node,
                "device_id": self.plugin.device_id(board.board.local),
                "event": call.service,
                "data": {k: bridge.as_value(v) for k, v in data.items()},
            })  # fmt: skip
            return
        if not self.record.allow_actions:
            self.refused = call.service
            logger.warning("Board %s asked for %s, but may not control homeCore devices; allow it on the "
                           "plugin's page", board.node, call.service)  # fmt: skip
            self._answer(call, "this board may not control homeCore devices")
            self.plugin.refresh_notices()
            return
        asyncio.get_running_loop().create_task(self._run_action(call, data))

    async def _run_action(self, call: HomeassistantServiceCall, data: dict) -> None:
        node = self.board.node if self.board else self.record.id
        try:
            commands = bridge.commands_for(call.service, data)
            await asyncio.get_running_loop().run_in_executor(None, self.plugin.run_commands, commands)
        except bridge.AskError as err:
            logger.warning("Board %s asked for %s: %s", node, call.service, err)
            self._answer(call, str(err))
            return
        logger.info("Board %s ran %s on %s", node, call.service, ", ".join(c.device_id for c in commands))
        self._answer(call, None)

    def _answer(self, call: HomeassistantServiceCall, error: str | None) -> None:
        """Tell a board that waits for it (call_id set) how its action went."""
        if call.call_id and self.client is not None:
            try:
                self.client.send_homeassistant_action_response(call.call_id, error is None, error or "")
            except Exception as err:  # noqa: BLE001  # gone meanwhile
                logger.debug("Answering %s: %s", self.record.host, err)

    def _on_state_sub(self, entity_id: str, attribute: str | None) -> None:
        self.wants.add((entity_id, attribute or None))
        self.plugin.follow(self, entity_id, attribute or None)

    def _on_state_request(self, entity_id: str, attribute: str | None) -> None:
        self.plugin.follow(self, entity_id, attribute or None, once=True)

    def push(
        self, device_id: str, attributes: dict | None, once: tuple[str, str | None] | None = None
    ) -> None:
        """Send the board what it follows of *device_id* that changed; in the
        event loop. *attributes* None: homeCore has no such device."""
        if self.client is None or self.status != "connected":
            return
        asks = [once] if once else [w for w in self.wants if w[0] == device_id]
        for ask in asks:
            text = bridge.as_text(None if attributes is None else bridge.pick(attributes, ask[1]))
            if not once and self.sent.get(ask) == text:
                continue
            self.sent[ask] = text
            try:
                self.client.send_home_assistant_state(device_id, ask[1], text)
            except Exception as err:  # noqa: BLE001  # gone meanwhile; it asks again
                logger.debug("Sending %s to %s: %s", device_id, self.record.host, err)
                return


class EspHomePlugin(PluginBase):
    PLUGIN_ID = PLUGIN_ID

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.settings = settings.Settings()
        self.store: BoardStore | None = None
        self.links: dict[str, BoardLink] = {}
        #: homeCore device id → (its board's link, the device).
        self.devices: dict[str, tuple[BoardLink, Device]] = {}
        self._dev_lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._started = False
        #: Whether the Device Builder set here has no password: None until
        #: it's been asked (and when it can't be reached).
        self._builder_open: bool | None = None
        #: (when, address): a Device Builder on this machine, looked for
        #: while none is set, to offer on the page.
        self._local_builder: tuple[float, str] | None = None
        self._time_zone_heard: asyncio.Event = asyncio.Event()
        #: What boards' homeassistant sensors follow: homeCore device id →
        #: its attributes as last heard (once known); and the ids followed.
        self._followed: dict[str, dict] = {}
        self._following: set[str] = set()
        self._follow_lock = threading.Lock()
        #: Each board's firmware, by board id (firmware.py).
        self._firmware: dict[str, firmware.Firmware] = {}
        self._firmware_lock = threading.Lock()
        #: When the Device Builder was last asked about the boards.
        self._builder_seen = 0.0
        self._builder_asking = threading.Lock()

    def firmware_of(self, board_id: str) -> firmware.Firmware:
        with self._firmware_lock:
            return self._firmware.setdefault(board_id, firmware.Firmware())

    # ── life ──────────────────────────────────────────────────────────────

    def on_connect(self) -> None:
        if self._started:
            # A reconnect to the broker: say the boards' devices again, on the
            # boards' own thread, where a board reconnecting declares them
            # too (both change the link's device list and the store).
            assert self._loop is not None

            def again() -> None:
                for link in list(self.links.values()):
                    if link.board is not None:
                        self.declare(link)

            self._loop.call_soon_threadsafe(again)
            return
        self._started = True
        data = data_dir_for(self._bootstrap_config_path, self.PLUGIN_ID)
        self.store = BoardStore(os.path.join(data, "boards.json"))
        d = ui_dir()
        if d:
            self.with_ui_dir(d, __version__)
        self.enable_management(version=__version__, capabilities=capabilities())
        self._loop = asyncio.new_event_loop()
        threading.Thread(target=self._loop.run_forever, name="esphome", daemon=True).start()
        self._time_zone_heard = asyncio.Event()
        self._submit(self._start_links(self.store.all()))
        # Running, whatever the boards are doing (an unplugged one is the
        # board's notice, not the plugin's status); over an "offline" kept
        # from the last stop.
        self.publish_plugin_status("active")
        if self.store.builder_url:
            self._loop.call_soon_threadsafe(
                lambda: self._loop.run_in_executor(None, self._check_builder_open)
            )
        self._loop.call_soon_threadsafe(self._builder_tick)
        self.refresh_notices()
        # The first notices wait out the grace period; look again after it.
        self._loop.call_soon_threadsafe(self._loop.call_later, NOTICE_GRACE_SECS + 1, self.refresh_notices)

    async def _start_links(self, recs: list[BoardRecord]) -> None:
        """Connect the boards, once homeCore's time zone is known: a board
        that keeps time (time: platform: homeassistant) is given the zone
        when it connects."""
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(TIME_ZONE_WAIT_SECS):
                await self._time_zone_heard.wait()
        for rec in recs:
            try:
                await self._start_link(rec)
            except Exception:
                logger.exception("Starting board %s's connection failed", rec.node or rec.id)

    def on_time_zone(self, name: str) -> None:
        loop = self._loop
        if loop is None:
            return
        if not self._time_zone_heard.is_set():
            loop.call_soon_threadsafe(self._time_zone_heard.set)
            if not self.links:
                return  # the boards start with it
        # The zone changed, or came after the boards started: a board takes
        # it when it connects, so they connect again.
        logger.info("Time zone %s: reconnecting the boards to give it to them", name)
        self._submit(self._restart_links())

    async def _restart_links(self) -> None:
        for board_id, old in list(self.links.items()):
            if old.time_zone == self.time_zone:
                continue
            await old.stop()
            if self.links.get(board_id) is old:
                await self._start_link(old.record)

    def on_stop(self) -> None:
        if self._loop is None:
            return
        fut = self._submit(self._stop_all())
        try:
            fut.result(timeout=5)
        except Exception as err:  # noqa: BLE001  # stopping anyway
            logger.warning("Stopping the boards: %s", str(err) or type(err).__name__)

    def _submit(self, coro: Any) -> Future:
        assert self._loop is not None
        return asyncio.run_coroutine_threadsafe(coro, self._loop)

    async def _start_link(self, rec: BoardRecord) -> BoardLink:
        link = BoardLink(self, rec)
        self.links[rec.id] = link
        await link.start()
        return link

    async def _stop_all(self) -> None:
        await asyncio.gather(*(link.stop() for link in self.links.values()), return_exceptions=True)

    # ── devices ───────────────────────────────────────────────────────────

    def declare(self, link: BoardLink) -> None:
        """Register a board's devices, drop ones it no longer has, say whether
        they are available (said again after a broker reconnect, so an
        offline board's devices stay offline)."""
        board = link.board
        if board is None:
            return
        fw_on = link.firmware.builder is not None
        attrs, acts = board.board.attributes, board.board.actions
        for name, attr in firmware.attributes().items():
            if fw_on:
                attrs[name] = attr
            else:
                attrs.pop(name, None)
        acts[:] = [a for a in acts if a.get("id") != firmware.INSTALL_ACTION["id"]]
        if fw_on:
            acts.append(firmware.INSTALL_ACTION)
        ids = set()
        keys: dict[str, list[str]] = {}
        with self._dev_lock:
            for dev in board.all_devices():
                device_id = self.device_id(dev.local)
                ids.add(device_id)
                self.devices[device_id] = (link, dev)
            gone = link.device_ids - ids
            for device_id in gone:
                self.devices.pop(device_id, None)
        board_id = self.device_id(board.board.local)
        info = link.info
        for dev in board.all_devices():
            device_id = self.device_id(dev.local)
            self.register_device_full(device_id, dev.name, device_type=dev.device_type)
            # What it is and runs, for the device's page and the System
            # page's firmware list; what each controllable sits behind.
            if dev is board.board:
                self.register_device(device_id, dev.name, dev.schema(),
                                     manufacturer=(info.manufacturer or None) if info else None,
                                     model=(info.model or None) if info else None,
                                     sw_version=(info.esphome_version or None) if info else None)  # fmt: skip
            else:
                self.register_device(device_id, dev.name, dev.schema(), parent_device_id=board_id)
            self.register_device_schema(device_id, dev.schema())
            # A device homeCore has never had gets its whole state once, so a
            # value the board hasn't reported yet (an empty text, an event not
            # yet fired) is null, not missing. One it already has keeps what
            # homeCore holds: a whole state replaces it, which would blank
            # every reading until the board says them again (a blip in
            # history, a "changed" for automations) and lose the last event,
            # which the board never says again. Partials follow either way.
            if device_id not in link.record.devices and device_id not in link.device_ids:
                known = dict(link.values.get(device_id, {}))
                if dev is board.board and fw_on:
                    known.update(link.firmware.values())
                self.publish_state(device_id, {k: known.get(k) for k in dev.state_keys})
            else:
                # A name it had and no longer has: homeCore would keep it,
                # with its last value, so it's removed by name.
                retired = [k for k in link.record.keys.get(device_id, []) if k not in dev.state_keys]
                if retired:
                    logger.info(
                        "Board %s: %s no longer has %s; removing", board.node, device_id, ", ".join(retired)
                    )
                    self.publish_state_partial(device_id, removal_patch(*retired))
            keys[device_id] = sorted(dev.state_keys)
            self.publish_availability(device_id, link.status == "connected")
        for device_id in gone:
            logger.info("Board %s no longer has %s; removing it", board.node, device_id)
            self.unregister_device(device_id)
        link.device_ids = ids
        self.publish_firmware(link)
        if self.store is not None and (set(link.record.devices) != ids or link.record.keys != keys):
            try:
                link.record = self.store.update(link.record.id, devices=sorted(ids), keys=keys)
            except BoardError:
                pass  # removed meanwhile

    def publish_firmware(self, link: BoardLink) -> None:
        """Its firmware's attributes and alerts, as they are now."""
        if link.board is None:
            return
        device_id = self.device_id(link.board.board.local)
        fw = link.firmware
        if fw.builder is not None:
            self.publish_state_partial(device_id, fw.values())
        self.set_alerts(device_id, fw.alerts())

    def set_available(self, link: BoardLink, available: bool) -> None:
        for device_id in link.device_ids:
            self.publish_availability(device_id, available)

    def on_command(self, device_id: str, payload: dict) -> None:
        with self._dev_lock:
            found = self.devices.get(device_id)
        if found is None:
            self.publish_command_result(device_id, False, "unknown", "this plugin has no such device")
            return
        link, dev = found
        if dev.entity is None and payload.get("action") == firmware.INSTALL_ACTION["id"]:
            if link.firmware.builder is None:
                self.publish_command_result(device_id, False, "invalid",
                                            "the Device Builder doesn't have this board's YAML")  # fmt: skip
                return
            if link.firmware.state == "installing":
                self.publish_command_result(device_id, False, "busy", "its firmware is being installed now")
                return
            board_id = link.record.id
            threading.Thread(target=self._install_quietly, args=(board_id,),
                             name=f"esphome-install-{board_id}", daemon=True).start()  # fmt: skip
            # Started: its firmware_status and alerts say how it goes.
            self.publish_command_result(device_id, True)
            return
        try:
            calls = command_calls(dev, payload)
        except CommandError as err:
            self.publish_command_result(device_id, False, "invalid", str(err))
            return
        if link.status != "connected" or link.client is None:
            self.publish_command_result(device_id, False, "unreachable",
                                        f"{link.record.host} isn't connected right now")  # fmt: skip
            return
        assert self._loop is not None

        async def send() -> None:
            try:
                refused = await link.send(calls)
            except Exception as err:  # noqa: BLE001 - say it, don't die
                logger.warning("Command to %s failed: %s", device_id, err)
                self.publish_command_result(device_id, False, "failed", str(err) or type(err).__name__)
                return
            if refused:
                self.publish_command_result(device_id, False, "failed", refused)
                return
            # This plugin answers failures, so homeCore waits for an answer to
            # every command: an action (lock, close, stop) changes nothing it
            # can match, and would read "unconfirmed" though it worked. The
            # native API has no acknowledgement of its own; on the board is as
            # far as the plugin can know, and its state report follows.
            self.publish_command_result(device_id, True)

        self._submit(send())

    # ── what boards ask of homeCore ───────────────────────────────────────

    def _home(self) -> bridge.HomeApi:
        access = self.api_access
        if access is None:
            raise bridge.AskError(
                "homeCore hasn't given the plugin access to its devices (homeCore 0.3.7 or newer)"
            )
        return bridge.HomeApi(access.url, access.key)

    def run_commands(self, commands: list[bridge.Command]) -> None:
        """Carry out what a board's homeassistant.action asked for; blocking."""
        api = self._home()
        for c in commands:
            payload = c.payload
            if c.toggle:
                attrs = api.attributes(c.device_id)
                if not isinstance(attrs.get("on"), bool):
                    raise bridge.AskError(f"{c.device_id} has no on to toggle")
                payload = {"on": not attrs["on"]}
            api.command(c.device_id, payload)

    def follow(self, link: BoardLink, device_id: str, attribute: str | None, once: bool = False) -> None:
        """A board's homeassistant sensor asks for a device's value: send what
        homeCore has, and (unless *once*) every change after; in the event loop."""
        ask = (device_id, attribute)
        if split(device_id) is None:
            logger.warning("Board %s asks for %s, which isn't a homeCore device id (such as hue.kitchen)",
                           link.record.node or link.record.id, device_id)  # fmt: skip
            link.push(device_id, None, once=ask)
            return
        with self._follow_lock:
            known = self._followed.get(device_id)
            new = not once and device_id not in self._following
            if new:
                self._following.add(device_id)
        if new:
            self.subscribe_state(device_id)
        if known is not None:
            link.push(device_id, known, once=ask if once else None)
            return
        asyncio.get_running_loop().create_task(self._fetch(device_id, link if once else None, ask))

    async def _fetch(
        self, device_id: str, once_link: BoardLink | None = None, once: tuple[str, str | None] | None = None
    ) -> None:
        """A followed device's attributes now, from homeCore's API: its state
        topic carries only what changes, and its retained whole state can be
        old. *once_link*: send *once* to that board alone."""
        try:
            attrs: dict | None = await asyncio.get_running_loop().run_in_executor(
                None, lambda: self._home().attributes(device_id)
            )
        except bridge.AskError as err:
            logger.warning("A board asks for %s: %s", device_id, err)
            attrs = None
        if attrs is not None:
            with self._follow_lock:
                if device_id in self._following:
                    self._followed.setdefault(device_id, attrs)
                    attrs = self._followed[device_id]
        if once_link is not None:
            once_link.push(device_id, attrs, once=once)
        else:
            self._push_now(device_id, attrs)

    def on_api_access(self, url: str, key: str, scopes: list[str]) -> None:
        """homeCore gave the plugin its key, maybe after a board already asked
        for values (they went as unavailable): read them now."""
        if self._loop is None:
            return

        def again() -> None:
            with self._follow_lock:
                missing = sorted(self._following - set(self._followed))
            for d in missing:
                asyncio.get_running_loop().create_task(self._fetch(d))

        self._loop.call_soon_threadsafe(again)

    def on_state(self, device_id: str, state: dict, retain: bool = False) -> None:
        with self._follow_lock:
            if device_id not in self._following:
                return
            if retain and device_id in self._followed:
                return  # what the API said is newer than a retained state
            self._followed[device_id] = dict(state)
        self._push(device_id)

    def on_state_partial(self, device_id: str, patch: dict) -> None:
        with self._follow_lock:
            if device_id not in self._followed:
                return  # nothing to apply it to yet; the API read is coming
            self._followed[device_id] = bridge.apply_partial(self._followed[device_id], patch)
        self._push(device_id)

    def _push(self, device_id: str) -> None:
        if self._loop is not None:
            with self._follow_lock:
                attrs = self._followed.get(device_id)
            self._loop.call_soon_threadsafe(self._push_now, device_id, attrs)

    def _push_now(self, device_id: str, attrs: dict | None) -> None:
        for link in list(self.links.values()):
            if any(d == device_id for d, _ in link.wants):
                link.push(device_id, attrs)

    def unfollow_unwanted(self) -> None:
        """Stop following devices no board asks for any more; in the event loop."""
        wanted = {d for link in self.links.values() for d, _ in link.wants}
        with self._follow_lock:
            gone = self._following - wanted
            self._following -= gone
            for d in gone:
                self._followed.pop(d, None)
        for d in gone:
            self.unsubscribe_state(d)

    # ── notices ───────────────────────────────────────────────────────────

    def refresh_notices(self) -> None:
        notices = []
        if self.store is not None and self.store.unreadable and not self.store.all():
            notices.append(PluginNotice.warning(
                "boards_unreadable", "The saved board list couldn't be read, so no boards are connected.",
                remedy=f"It was kept as {self.store.unreadable}. Add the boards again on this page."))  # fmt: skip
        elif self.store is not None and not self.store.all():
            notices.append(PluginNotice.info(
                "no_boards", "No ESPHome boards have been added yet.",
                remedy="Add one on this page with its address and API encryption key."))  # fmt: skip
        now = time.monotonic()
        for link in list(self.links.values()):
            if link.refused and not link.record.allow_actions:
                who = link.record.name or link.record.node or link.record.host
                notices.append(PluginNotice.warning(
                    f"board_actions_{link.record.id}",
                    f"{who} asked homeCore to run {link.refused}, but may not control homeCore devices.",
                    remedy="Allow it under the board on this page, or take the action out of its YAML."))  # fmt: skip
            down = link.down_since
            if down is None or now - down < NOTICE_GRACE_SECS:
                continue
            if link.status in ("error", "offline", "connecting"):
                who = link.record.name or link.record.node or link.record.host
                notices.append(PluginNotice.warning(
                    f"board_{link.record.id}", f"{who}: {link.error or 'not reachable'}",
                    remedy="Fix it on this page, under the board."))  # fmt: skip
        if self._builder_open and self.store is not None and self.store.builder_url:
            notices.append(PluginNotice.warning(
                "builder_no_password",
                f"The Device Builder at {self.store.builder_url} has no password: anyone on your network "
                "can open it, read every board's API key and your Wi-Fi password, and install firmware "
                "on your boards.",
                remedy="Set ESPHOME_USERNAME and ESPHOME_PASSWORD on its container and restart it, then "
                       "give them here with Sign in."))  # fmt: skip
        self.notices.set(notices)

    # ── actions ───────────────────────────────────────────────────────────

    def on_action(self, action: str, params: dict, ctx: StreamContext | None = None) -> dict | None:
        if self.store is None:
            return {"status": "error", "error": "the plugin is still starting"}
        try:
            if action == "boards":
                url = self.store.builder_url
                if (
                    url
                    and self._loop is not None
                    and time.monotonic() - self._builder_seen > BUILDER_FRESH_SECS
                ):
                    # It shows what the last look found; the page asks again.
                    self._loop.call_soon_threadsafe(self._ask_builder_soon)
                return {"boards": [link.public() for link in list(self.links.values())],
                        "discovery": self.store.discovery, "docs": DOCS,
                        "builder_url": url,
                        "builder_username": self.store.builder_username,
                        "builder_open": bool(self._builder_open and url),
                        "builder_here": "" if url else self._builder_here()}  # fmt: skip
            if action == "add_board":
                self._add_board(params, ctx)
                return None
            if action == "update_board":
                self._update_board(params, ctx)
                return None
            if action == "remove_board":
                return self._answer(ctx, self._remove_board(str(params.get("id", ""))))
            if action == "set_discovery":
                self.store.set_discovery(bool(params.get("enabled")))
                return {"discovery": self.store.discovery}
            if action == "discover":
                self._discover(ctx)
                return None
            if action == "set_builder":
                return self._answer(ctx, self._set_builder(params))
            if action == "builder_boards":
                return self._answer(ctx, self._builder_boards())
            if action == "add_from_builder":
                self._add_from_builder(params, ctx)
                return None
            if action == "install_firmware":
                say = (lambda pct, text: ctx.progress(percent=pct, message=text)) if ctx else None
                return self._answer(ctx, self.install_firmware(str(params.get("id", "")), say))
        except BoardError as err:
            if ctx is not None:
                ctx.error(str(err))
                return None
            return {"status": "error", "error": str(err)}
        return None

    @staticmethod
    def _answer(ctx: StreamContext | None, result: dict) -> dict | None:
        """A streamed action's answer goes on its stream."""
        if ctx is None:
            return result
        ctx.complete(result)
        return None

    async def _probe(self, host: str, port: int, key: str, node: str = "") -> DeviceInfo:
        """Connect once, read the board's info and let go."""
        client = APIClient(host, port, None, noise_psk=key, client_info=CLIENT_INFO,
                           expected_name=node or None)  # fmt: skip
        try:
            async with asyncio.timeout(PROBE_SECS):
                await client.connect(login=True, log_errors=False)
                return await client.device_info()
        finally:
            try:
                await client.disconnect()
            except Exception as err:  # noqa: BLE001
                logger.debug("Disconnecting %s after the probe: %s", host, err)

    def _probe_sync(self, host: str, port: int, key: str, node: str = "") -> DeviceInfo:
        try:
            return self._submit(self._probe(host, port, key, node)).result(timeout=PROBE_SECS + 3)
        except BoardError:
            raise
        except Exception as err:
            raise BoardError(explain(err, host, port)) from err

    def _add_board(self, params: dict, ctx: StreamContext) -> None:
        assert self.store is not None
        host, port = check_host(params.get("host", "")), check_port(params.get("port"))
        self._check_findable(host)
        key = check_key(params.get("key", ""))
        name = str(params.get("name") or "").strip()
        ctx.progress(percent=10, message=f"Connecting to {host}:{port}")
        info = self._probe_sync(host, port, key)

        node = node_of(info)
        ctx.progress(percent=70, message=f"Found {info.friendly_name or info.name}")
        rec = self.store.add(host, port, key, name=name, node=node)
        self._submit(self._start_link(rec)).result(timeout=10)
        logger.info("Added board %s at %s:%d", node, host, port)
        self.refresh_notices()
        ctx.complete({"board": rec.public(), "board_name": info.friendly_name or info.name})

    def _check_findable(self, host: str) -> None:
        """A ``.local`` name needs mDNS, which is off unless an admin turned it on."""
        assert self.store is not None
        if host.endswith(".local") and not self.store.discovery:
            raise BoardError(
                f"{host} needs mDNS to find, and finding boards on the network is off; "
                "give the board's IP address (a fixed one, from your router, is best)"
            )

    def _set_builder(self, params: dict) -> dict:
        assert self.store is not None
        url = str(params.get("url") or "").strip()
        username = str(params.get("username") or "").strip()
        password = str(params.get("password") or "")
        if url:
            url = builder.check_url(url)
            saved = self.store.builder_auth
            if username and not password and saved and saved[0] == username and self.store.builder_url == url:
                password = saved[1]  # unchanged: the app never has it to send back
            if username and not password:
                raise BoardError("give the Device Builder's password with its username")
            # It answers, as a Device Builder, and takes this sign-in.
            builder.list_boards(url, (username, password) if username else None)
        self.store.set_builder(url, username, password)
        self._check_builder_open()
        self._refresh_builder()
        return {"builder_url": self.store.builder_url, "builder_username": self.store.builder_username,
                "builder_open": bool(self._builder_open)}  # fmt: skip

    def _check_builder_open(self) -> None:
        """Ask the Device Builder, without signing in, whether it needs a
        password, and say so in the notices if it doesn't."""
        url = self.store.builder_url if self.store is not None else ""
        self._builder_open = (builder.has_password(url) is False) if url else None
        self.refresh_notices()

    # ── firmware, through the Device Builder ──────────────────────────────

    def _builder_tick(self) -> None:
        """Ask the Device Builder about the boards now and every
        BUILDER_REFRESH_SECS; in the event loop."""
        assert self._loop is not None
        self._ask_builder_soon()
        self._loop.call_later(BUILDER_REFRESH_SECS, self._builder_tick)

    def _ask_builder_soon(self) -> None:
        assert self._loop is not None
        self._loop.run_in_executor(None, self._refresh_builder)

    def _refresh_builder(self) -> None:
        """What the Device Builder says of each board (its YAML changed, a
        newer ESPHome); blocking. A Device Builder that can't be reached keeps
        what it last said."""
        if self.store is None or self._loop is None:
            return
        if not self._builder_asking.acquire(blocking=False):
            return  # being asked already
        try:
            url = self.store.builder_url
            found: dict[str, builder.BuilderBoard] = {}
            if url:
                try:
                    found = {b.node: b for b in builder.list_boards(url, self.store.builder_auth)}
                except BoardError as err:
                    logger.warning("Asking the Device Builder about the boards: %s", err)
                    return
            self._builder_seen = time.monotonic()
            self._loop.call_soon_threadsafe(self._apply_builder, found)
        finally:
            self._builder_asking.release()

    def _apply_builder(self, found: dict[str, builder.BuilderBoard]) -> None:
        """In the event loop: a board that comes into the Device Builder, or
        leaves it, gains or loses its firmware attributes and action."""
        for link in list(self.links.values()):
            fw = link.firmware
            new = found.get(link.record.node) if link.record.node else None
            had, fw.builder = fw.builder, new
            if (had is None) != (new is None):
                self.declare(link)
            elif new is not None and had != new:
                self.publish_firmware(link)

    def _install_quietly(self, board_id: str) -> None:
        """An install asked for by the board's device action: its status and
        alerts say how it goes."""
        try:
            self.install_firmware(board_id, None)
        except BoardError as err:
            logger.warning("Installing firmware on board %s: %s", board_id, err)

    def install_firmware(self, board_id: str, say: Callable[[int, str], None] | None) -> dict:
        """Build a board's firmware from its YAML in the Device Builder and
        install it over the air, then wait for the board to come back on it.
        Blocking, for minutes; *say* hears how it goes."""
        assert self.store is not None and self._loop is not None
        link = self.links.get(board_id)
        if link is None:
            raise BoardError("there is no such board")
        url, auth = self.store.builder_url, self.store.builder_auth
        if not url:
            raise BoardError("no Device Builder is set up here")
        fw = link.firmware
        with self._firmware_lock:
            if fw.state == "installing":
                raise BoardError("its firmware is being installed now")
            fw.state, fw.failure, fw.step = "installing", "", "Starting"
        who = link.record.name or link.record.node or link.record.host
        last: dict = {"lines": [], "said": 0.0, "pct": 5}

        def why(what: str, code: int) -> BoardError:
            line = builder.telling_line(last["lines"]) or f"exit code {code}"
            return BoardError(f"{what}: {line[:300]} (the Device Builder's Firmware tasks has it all)")

        def tell(pct: int, text: str) -> None:
            fw.step, last["pct"], last["lines"] = text, pct, []
            logger.info("Board %s firmware: %s", who, text)
            if say is not None:
                say(pct, text)

        def heard(line: str, upload: bool) -> None:
            last["lines"].append(line)
            del last["lines"][:-400]  # enough to find why it failed
            pct = last["pct"]
            got = re.search(r"(\d{1,3})%", line) if upload else None
            if got:
                pct = last["pct"] = max(pct, min(90, 60 + int(got.group(1)) * 30 // 100))
            now = time.monotonic()
            if say is not None and now - last["said"] >= 1.0:
                last["said"] = now
                say(pct, line[:160])

        # Said at once (publishing is thread-safe), so "installing" is heard
        # before the install is done.
        self.publish_firmware(link)
        try:
            boards = {b.node: b for b in builder.list_boards(url, auth)}
            entry = boards.get(link.record.node)
            if entry is None:
                raise BoardError("the Device Builder doesn't have this board's YAML")
            fw.builder = entry
            tell(10, f"Building {entry.configuration} with ESPHome {entry.esphome or '?'}")
            code = builder.run_job(url, auth, "compile", entry.configuration, lambda s: heard(s, False))
            if code != 0:
                raise why("the build failed", code)
            tell(60, f"Installing it on {link.record.host}")
            # The board restarts after the install: it must connect again.
            before = self._link_mark(board_id)
            code = builder.run_job(url, auth, "upload", entry.configuration, lambda s: heard(s, True),
                                   port=link.record.host)  # fmt: skip
            if code != 0:
                raise why("the install failed", code)
            tell(92, "Waiting for the board to come back")
            back = self._came_back(board_id, before)
            if back is None:
                raise BoardError(f"the board didn't come back within {INSTALL_BACK_SECS / 60:g} minutes")
        except BoardError as err:
            fw.state, fw.failure = "failed", str(err)
            raise
        except Exception as err:
            fw.state, fw.failure = "failed", str(err) or type(err).__name__
            logger.exception("Installing firmware on board %s", who)
            raise BoardError(fw.failure) from err
        else:
            fw.state, fw.failure = None, ""
        finally:
            fw.step = ""
            # The board's connection now, which may be a new one.
            self.publish_firmware(self.links.get(board_id) or link)
            self._refresh_builder()
        logger.info("Board %s now runs ESPHome %s", who, back)
        return {"board": board_id, "esphome_version": back}

    def _link_mark(self, board_id: str) -> tuple[object, int]:
        """Which connection the board has, and how many times it connected."""
        link = self.links.get(board_id)
        return (link, link.connects if link else 0)

    def _came_back(self, board_id: str, before: tuple[object, int]) -> str | None:
        """Wait for the board to connect again after *before*: its ESPHome
        version, or None if it didn't in time."""
        deadline = time.monotonic() + INSTALL_BACK_SECS
        while time.monotonic() < deadline:
            link = self.links.get(board_id)
            if (
                link is not None
                and link.status == "connected"
                and link.info is not None
                and (self._link_mark(board_id) != before)
            ):
                return link.info.esphome_version or "?"
            time.sleep(1.0)
        return None

    def _builder_here(self) -> str:
        """A Device Builder answering on this machine, to offer while none is
        set; looked for once a minute at most."""
        now = time.monotonic()
        if self._local_builder is None or now - self._local_builder[0] > 60:
            self._local_builder = (now, builder.local_builder())
        return self._local_builder[1]

    def _builder_boards(self) -> dict:
        assert self.store is not None
        url = self.store.builder_url
        if not url:
            return {"boards": [], "builder_url": ""}
        known = {r.node for r in self.store.all() if r.node}
        try:
            found = builder.list_boards(url, self.store.builder_auth)
        except builder.SignInError as err:
            # Not a failure the page can only show: it opens the sign-in for
            # it, as when the Device Builder is given a password later.
            return {
                "boards": [],
                "builder_url": url,
                "builder_open": False,
                "sign_in": err.kind,
                "message": str(err),
            }
        out = []
        for b in found:
            item = b.public()
            item["added"] = b.node in known
            out.append(item)
        self._check_builder_open()
        return {"boards": out, "builder_url": url, "builder_open": bool(self._builder_open)}

    def _add_from_builder(self, params: dict, ctx: StreamContext) -> None:
        """Add a Device Builder board: its key and port from its YAML, its
        address as given, else the one the Device Builder last saw it at."""
        assert self.store is not None
        url = self.store.builder_url
        if not url:
            raise BoardError("no Device Builder is set up here")
        conf = str(params.get("configuration") or "")
        ctx.progress(percent=5, message="Reading the board's key from the Device Builder")
        auth = self.store.builder_auth
        found = {b.configuration: b for b in builder.list_boards(url, auth)}.get(conf)
        if found is None:
            raise BoardError("the Device Builder has no such board")
        got = builder.fetch_key(url, conf, auth)
        host = str(params.get("host") or "").strip() or found.ip or got.address or found.address
        if not host:
            raise BoardError("give the board's address")
        if host.endswith(".local") and not self.store.discovery:
            raise BoardError(
                f"the Device Builder knows {found.name} only as {host}, which needs mDNS; "
                "give its IP address (a fixed one, from your router, is best)"
            )
        self._add_board(
            {"host": host, "port": got.port, "key": got.key, "name": params.get("name") or ""},
            ctx,
        )

    def _update_board(self, params: dict, ctx: StreamContext) -> None:
        assert self.store is not None
        rec = self.store.get(str(params.get("id", "")))
        if rec is None:
            raise BoardError("there is no such board")
        host = check_host(params["host"]) if params.get("host") else rec.host
        port = check_port(params["port"]) if params.get("port") else rec.port
        key = check_key(params["key"]) if params.get("key") else rec.key
        name = params.get("name")
        allow = params.get("allow_actions")
        if (host, port) != (rec.host, rec.port):
            self._check_findable(host)
            other = next(
                (b for b in self.store.all() if b.id != rec.id and (b.host, b.port) == (host, port)), None
            )
            if other is not None:
                raise BoardError(
                    f"{host}:{port} is another board here, {other.name or other.node or other.id}"
                )
        reconnect = (host, port, key) != (rec.host, rec.port, rec.key)
        if reconnect:
            ctx.progress(percent=20, message=f"Trying {host}:{port}")
            self._probe_sync(host, port, key, rec.node)
        rec = self.store.update(rec.id, host=host, port=port, key=key,
                                name=None if name is None else str(name).strip(),
                                allow_actions=None if allow is None else bool(allow))  # fmt: skip

        async def restart() -> None:
            old = self.links.get(rec.id)
            if reconnect or old is None:
                if old is not None:
                    await old.stop()
                new = await self._start_link(rec)
                # Until it connects, its devices' commands are answered by
                # the new connection ("isn't connected right now"), not sent
                # to the one just closed.
                with self._dev_lock:
                    for device_id, (link, dev) in list(self.devices.items()):
                        if link is old:
                            self.devices[device_id] = (new, dev)
                self.unfollow_unwanted()
                return
            old.record = rec
            if rec.allow_actions:
                old.refused = ""
            if old.info is not None and old.board is not None:
                # A new name: the same devices, renamed, from what the board
                # reported last (it needn't be connected).
                old.board = build_board(old.info, old.entities, title=rec.name or None, services=old.services)
                self.declare(old)

        self._submit(restart()).result(timeout=20)
        self.refresh_notices()
        ctx.complete({"board": rec.public()})

    def _remove_board(self, board_id: str) -> dict:
        assert self.store is not None
        rec = self.store.remove(board_id)
        link = self.links.pop(board_id, None)
        with self._firmware_lock:
            self._firmware.pop(board_id, None)
        if link is not None:
            try:
                self._submit(link.stop()).result(timeout=10)
            except Exception as err:  # noqa: BLE001  # its devices go all the same
                logger.warning("Stopping board %s: %s", rec.node or rec.id, str(err) or type(err).__name__)
            with self._dev_lock:
                for device_id in link.device_ids:
                    self.devices.pop(device_id, None)
            for device_id in link.device_ids:
                self.unregister_device(device_id)
            assert self._loop is not None
            self._loop.call_soon_threadsafe(self.unfollow_unwanted)
        logger.info("Removed board %s at %s", rec.node or rec.id, rec.host)
        self.refresh_notices()
        return {"removed": rec.id, "devices": len(link.device_ids) if link else 0}

    def _discover(self, ctx: StreamContext) -> None:
        assert self.store is not None
        if not self.store.discovery:
            ctx.error("Finding boards on the network is off. Turn it on first.")
            return
        ctx.progress(percent=5, message="Listening for ESPHome boards")
        found = self._submit(self._browse(DISCOVER_SECS)).result(timeout=DISCOVER_SECS + 10)
        known_nodes = {r.node for r in self.store.all()}
        known_hosts = {r.host for r in self.store.all()}
        for item in found:
            item["added"] = item["node"] in known_nodes or item["host"] in known_hosts
            ctx.item_add(item)
        ctx.complete({"found": len(found)})

    async def _browse(self, secs: float) -> list[dict]:
        from homecore_plugin_sdk import local_id
        from zeroconf import ServiceStateChange
        from zeroconf.asyncio import AsyncServiceBrowser, AsyncServiceInfo, AsyncZeroconf

        names: set[str] = set()

        def seen(zeroconf: Any, service_type: str, name: str, state_change: Any) -> None:
            if state_change is not ServiceStateChange.Removed:
                names.add(name)

        azc = AsyncZeroconf()
        try:
            browser = AsyncServiceBrowser(azc.zeroconf, [SERVICE], handlers=[seen])
            await asyncio.sleep(secs)
            await browser.async_cancel()
            out = []
            for name in sorted(names):
                info = AsyncServiceInfo(SERVICE, name)
                if not await info.async_request(azc.zeroconf, 3000):
                    continue
                addrs = info.parsed_addresses()
                node = name.removesuffix("." + SERVICE)
                props = {k.decode(): (v or b"").decode(errors="replace")
                         for k, v in (info.properties or {}).items()}  # fmt: skip
                out.append({
                    "node": local_id(node) or node,
                    "name": props.get("friendly_name") or node,
                    "host": addrs[0] if addrs else (info.server or "").rstrip("."),
                    "port": info.port or 6053,
                    "version": props.get("version"),
                    "encrypted": "api_encryption" in props,
                })  # fmt: skip
            return out
        finally:
            await azc.async_close()


def main() -> None:
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)-8s %(name)s — %(message)s")  # fmt: skip
    plugin = EspHomePlugin.from_config()
    try:
        plugin.settings = settings.read(plugin.read_own_config())
    except ValueError as err:
        # Exit non-zero: homeCore shows the plugin failed, and the log says why.
        logger.error("The config file has a wrong setting: %s", err)
        sys.exit(1)
    plugin.run()


if __name__ == "__main__":
    main()
