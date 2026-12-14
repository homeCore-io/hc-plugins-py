"""The boards a person added, kept in the plugin's data folder.

``boards.json``, readable by the plugin alone (mode 0600), because it holds
each board's encryption key. A key goes in and is never handed back out: what
the page sees says only whether a board has one.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import os
import secrets
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, field

DEFAULT_PORT = 6053

logger = logging.getLogger("hc_esphome")


class BoardError(ValueError):
    """A board that can't be added as given; the message says why."""


@dataclass
class BoardRecord:
    id: str
    host: str
    port: int = DEFAULT_PORT
    key: str = ""
    #: What the person called it; the board's own name when empty.
    name: str = ""
    #: The board's ESPHome node name, learned on first connect. A board that
    #: answers with another name is a different board, and is refused.
    node: str = ""
    #: The homeCore device ids made from it, kept so a restarted plugin can
    #: still remove them: when the board is removed before it connects, or
    #: when it comes back without an entity it had.
    devices: list[str] = field(default_factory=list)
    #: The state names each device was last declared with, by device id. A
    #: name the board no longer has (a sensor renamed or removed in its YAML)
    #: is removed from homeCore when it comes back; otherwise homeCore would
    #: keep it with its last value.
    keys: dict[str, list[str]] = field(default_factory=dict)
    #: May its YAML's ``homeassistant.action`` control homeCore devices? Off
    #: until an admin allows it, as in Home Assistant.
    allow_actions: bool = False

    def public(self) -> dict:
        out = asdict(self)
        out.pop("key")
        out["has_key"] = bool(self.key)
        return out


@dataclass
class StoreDoc:
    boards: list[BoardRecord] = field(default_factory=list)
    discovery: bool = False
    #: The ESPHome Device Builder to read boards and keys from; empty for none.
    builder_url: str = ""
    #: The Device Builder's sign-in, when it has a password (ESPHOME_USERNAME
    #: and ESPHOME_PASSWORD). Kept here beside the boards' keys, in a file only
    #: the plugin reads; the password is never sent back to the app.
    builder_username: str = ""
    builder_password: str = ""


def check_key(key: str) -> str:
    """A board's API encryption key: 32 bytes, base64, as in its YAML."""
    key = (key or "").strip()
    if not key:
        raise BoardError("the board's encryption key is needed: api: encryption: key: in its YAML")
    try:
        raw = base64.b64decode(key, validate=True)
    except (binascii.Error, ValueError) as err:
        raise BoardError("that key isn't base64; copy it from the board's YAML") from err
    if len(raw) != 32:
        raise BoardError("that key isn't 32 bytes; copy it from the board's YAML")
    return key


def check_host(host: str) -> str:
    host = (host or "").strip()
    if not host or any(c.isspace() for c in host) or "/" in host:
        raise BoardError("give the board's address, such as 192.168.1.40")
    return host


def check_port(port: object) -> int:
    try:
        p = int(port if port not in (None, "") else DEFAULT_PORT)
    except (TypeError, ValueError) as err:
        raise BoardError("the port is a number, 6053 unless the YAML says otherwise") from err
    if not 0 < p < 65536:
        raise BoardError("the port is between 1 and 65535")
    return p


class BoardStore:
    """Thread-safe load and save of ``boards.json``."""

    def __init__(self, path: str) -> None:
        self.path = path
        self._lock = threading.Lock()
        #: Where an unreadable boards.json was moved, for the plugin's notice.
        self.unreadable = ""
        self._doc = self._load()

    def _load(self) -> StoreDoc:
        try:
            with open(self.path, encoding="utf-8") as f:
                raw = json.load(f)
            if not isinstance(raw, dict):
                raise ValueError("not a JSON object")  # noqa: TRY004  # handled below with bad JSON
        except FileNotFoundError:
            return StoreDoc()
        except ValueError as err:
            # Starting with no boards would save over it at the first change,
            # keys and all: kept beside it instead, for someone to look at.
            self.unreadable = f"{self.path}.unreadable-{time.strftime('%Y%m%d-%H%M%S')}"
            os.replace(self.path, self.unreadable)
            logger.error("%s can't be read (%s); moved to %s, starting with no boards",
                         self.path, err, self.unreadable)  # fmt: skip
            return StoreDoc()
        boards = []
        for b in raw.get("boards", []):
            try:
                boards.append(BoardRecord(**{k: b[k] for k in b if k in BoardRecord.__annotations__}))
            except TypeError:
                continue
        return StoreDoc(
            boards=boards,
            discovery=bool(raw.get("discovery", False)),
            builder_url=str(raw.get("builder_url") or ""),
            builder_username=str(raw.get("builder_username") or ""),
            builder_password=str(raw.get("builder_password") or ""),
        )

    def _save(self) -> None:
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        data = {
            "boards": [asdict(b) for b in self._doc.boards],
            "discovery": self._doc.discovery,
            "builder_url": self._doc.builder_url,
            "builder_username": self._doc.builder_username,
            "builder_password": self._doc.builder_password,
        }
        fd, tmp = tempfile.mkstemp(prefix=".boards.", dir=os.path.dirname(self.path) or ".")
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def all(self) -> list[BoardRecord]:
        with self._lock:
            return [BoardRecord(**asdict(b)) for b in self._doc.boards]

    def get(self, board_id: str) -> BoardRecord | None:
        with self._lock:
            for b in self._doc.boards:
                if b.id == board_id:
                    return BoardRecord(**asdict(b))
        return None

    @property
    def discovery(self) -> bool:
        with self._lock:
            return self._doc.discovery

    def set_discovery(self, on: bool) -> None:
        with self._lock:
            self._doc.discovery = bool(on)
            self._save()

    @property
    def builder_url(self) -> str:
        with self._lock:
            return self._doc.builder_url

    @property
    def builder_username(self) -> str:
        with self._lock:
            return self._doc.builder_username

    @property
    def builder_auth(self) -> tuple[str, str] | None:
        """The Device Builder's username and password, or None for none."""
        with self._lock:
            d = self._doc
            return (d.builder_username, d.builder_password) if d.builder_username else None

    def set_builder(self, url: str, username: str = "", password: str = "") -> None:
        with self._lock:
            self._doc.builder_url = url
            self._doc.builder_username = username if url else ""
            self._doc.builder_password = password if url and username else ""
            self._save()

    def add(self, host: str, port: int, key: str, name: str = "", node: str = "") -> BoardRecord:
        with self._lock:
            for b in self._doc.boards:
                if b.host == host and b.port == port:
                    raise BoardError(f"{host}:{port} is already added")
                if node and b.node == node:
                    raise BoardError(f"the board {node} is already added, at {b.host}")
            rec = BoardRecord(id=secrets.token_hex(4), host=host, port=port, key=key,
                              name=name.strip(), node=node)  # fmt: skip
            self._doc.boards.append(rec)
            self._save()
            return BoardRecord(**asdict(rec))

    def update(self, board_id: str, **changes: object) -> BoardRecord:
        with self._lock:
            for b in self._doc.boards:
                if b.id == board_id:
                    for k, v in changes.items():
                        if v is not None and k in (
                            "host",
                            "port",
                            "key",
                            "name",
                            "node",
                            "devices",
                            "keys",
                            "allow_actions",
                        ):
                            setattr(b, k, v)
                    self._save()
                    return BoardRecord(**asdict(b))
        raise BoardError("there is no such board")

    def remove(self, board_id: str) -> BoardRecord:
        with self._lock:
            for i, b in enumerate(self._doc.boards):
                if b.id == board_id:
                    del self._doc.boards[i]
                    self._save()
                    return b
        raise BoardError("there is no such board")
