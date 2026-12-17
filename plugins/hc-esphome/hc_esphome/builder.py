"""ESPHome's Device Builder (the dashboard), read for its boards and keys.

The Device Builder keeps every board's YAML and compiles it. Its HTTP API
lists the boards (``GET /devices``) and gives each one's whole resolved
configuration (``GET /json-config?configuration=<file>``), which is how Home
Assistant picks up a board's encryption key without anyone copying it.

That configuration holds more secrets than the key (the Wi-Fi password, for
one). Only the API key and port are taken from it; the rest is dropped here
and never logged, stored or handed on.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import socket
import ssl
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass

from homecore_plugin_sdk import local_id

from .boards import BoardError

TIMEOUT_SECS = 8.0
#: Where a Device Builder on the plugin's own machine answers: with the
#: Python runtime and the Device Builder both on host networking (as
#: compose.esphome.yml runs it), the plugin reaches it here.
LOCAL_URL = "http://127.0.0.1:6052"
#: How long to look for one there, when no Device Builder is set yet.
LOCAL_PROBE_SECS = 1.5
#: Resolving a configuration runs ESPHome's validator, which takes a while.
CONFIG_TIMEOUT_SECS = 30.0


def check_url(url: str) -> str:
    url = (url or "").strip().rstrip("/")
    p = urllib.parse.urlparse(url)
    if p.scheme not in ("http", "https") or not p.netloc:
        raise BoardError("give the Device Builder's address, such as http://192.168.1.5:6052")
    return url


#: A Device Builder's username and password, or None when it has no password.
Auth = tuple[str, str] | None


def _basic(auth: Auth) -> str:
    pair = f"{auth[0]}:{auth[1]}".encode() if auth else b""
    return "Basic " + base64.b64encode(pair).decode("ascii")


class SignInError(BoardError):
    """The Device Builder wants a sign-in it didn't get. `kind` says which:
    "needed" (none given), "refused" (wrong) or "too_many" (locked a while)."""

    def __init__(self, message: str, kind: str) -> None:
        super().__init__(message)
        self.kind = kind


def _refused(code: int, said: str, auth: Auth) -> SignInError:
    if "Too many" in said:
        return SignInError(
            "the Device Builder refused too many tries; wait a minute and try again", "too_many"
        )
    if auth:
        return SignInError("the Device Builder refused that username or password", "refused")
    return SignInError("the Device Builder has a password; give its username and password", "needed")


def _get(url: str, timeout: float, auth: Auth = None) -> object:
    headers = {"Accept": "application/json"}
    if auth:
        # The Device Builder takes Basic on its REST routes (and limits wrong
        # tries per address), so no session is needed.
        headers["Authorization"] = _basic(auth)
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        if err.code in (401, 403):
            said = err.read(200).decode("utf-8", "replace") if err.fp else ""
            raise _refused(err.code, said, auth) from err
        raise BoardError(f"the Device Builder answered {err.code}") from err
    except (urllib.error.URLError, TimeoutError, OSError) as err:
        raise BoardError(_unreachable(url, getattr(err, "reason", err), timeout)) from err
    except ValueError as err:
        raise BoardError("that address answers, but not as an ESPHome Device Builder") from err


def _unreachable(url: str, reason: object, timeout: float) -> str:
    """Why the Device Builder couldn't be reached, and what to give instead,
    said from where the plugin runs (often not the machine with the browser)."""
    p = urllib.parse.urlparse(url)
    where = p.netloc
    here = socket.gethostname() or "the plugin's machine"
    same = f"; if it runs on {here} itself, give {LOCAL_URL}"
    if isinstance(reason, ssl.SSLCertVerificationError):
        return (
            f"the Device Builder's HTTPS certificate at {where} isn't one homeCore trusts (its own "
            f"HTTPS front makes its own); give its plain address instead, http://<machine>:6052{same}"
        )
    if isinstance(reason, ssl.SSLError):
        return f"{where} doesn't answer HTTPS; give http://{p.hostname}:{p.port or 6052} instead"
    if isinstance(reason, ConnectionRefusedError):
        return f"nothing answers at {where}, as seen from {here}, where the plugin runs{same}"
    if isinstance(reason, (TimeoutError, socket.timeout)) or "timed out" in str(reason):
        return (
            f"{where} didn't answer within {timeout:g} seconds, as seen from {here}, where the "
            f"plugin runs; check the address and that a firewall lets {here} reach it"
        )
    if isinstance(reason, socket.gaierror):
        return f"{p.hostname} isn't a name {here} can look up; give the Device Builder's IP address"
    return f"couldn't reach the Device Builder at {where} from {here}: {reason}"


def has_password(url: str, timeout: float = TIMEOUT_SECS) -> bool | None:
    """Whether the Device Builder asks for a password: None when it can't be
    reached, or doesn't answer as a Device Builder."""
    try:
        data = _get(f"{check_url(url)}/devices", timeout)
    except BoardError as err:
        return True if "has a password" in str(err) or "too many tries" in str(err) else None
    return False if isinstance(data, dict) and isinstance(data.get("configured"), list) else None


def local_builder() -> str:
    """LOCAL_URL when a Device Builder answers there, else ""."""
    return LOCAL_URL if has_password(LOCAL_URL, LOCAL_PROBE_SECS) is not None else ""


@dataclass
class BuilderBoard:
    configuration: str
    node: str
    name: str
    address: str
    ip: str
    encrypted: bool
    #: Its YAML (or a file it includes) changed since it was last installed,
    #: as the Device Builder sees it.
    changed: bool = False
    #: It was built with an older ESPHome than the Device Builder runs.
    outdated: bool = False
    #: The ESPHome the Device Builder runs: what an install would build with.
    esphome: str = ""
    #: The ESPHome the board was last installed with, as the Device Builder
    #: last saw it.
    deployed: str = ""

    def public(self) -> dict:
        return {
            "configuration": self.configuration,
            "node": self.node,
            "name": self.name,
            "address": self.address,
            "ip": self.ip,
            "encrypted": self.encrypted,
            "changed": self.changed,
            "outdated": self.outdated,
            "esphome": self.esphome,
            "deployed": self.deployed,
        }


def list_boards(url: str, auth: Auth = None) -> list[BuilderBoard]:
    data = _get(f"{check_url(url)}/devices", TIMEOUT_SECS, auth)
    if not isinstance(data, dict) or not isinstance(data.get("configured"), list):
        raise BoardError("that address answers, but not as an ESPHome Device Builder")
    out = []
    for d in data["configured"]:
        if not isinstance(d, dict) or not d.get("configuration"):
            continue
        if d.get("api_enabled") is False:
            continue
        name = str(d.get("name") or "")
        out.append(
            BuilderBoard(
                configuration=str(d["configuration"]),
                node=local_id(name) or name,
                name=str(d.get("friendly_name") or name),
                address=str(d.get("address") or ""),
                ip=str(d.get("ip") or ""),
                encrypted=bool(d.get("api_encrypted", True)),
                changed=d.get("has_pending_changes") is True,
                outdated=d.get("update_available") is True,
                esphome=str(d.get("current_version") or ""),
                deployed=str(d.get("deployed_version") or ""),
            )
        )
    return out


@dataclass
class BuilderKey:
    key: str
    port: int
    node: str
    address: str


def fetch_key(url: str, configuration: str, auth: Auth = None) -> BuilderKey:
    """A board's API key and port from its resolved configuration."""
    if not configuration or "/" in configuration or not configuration.endswith((".yaml", ".yml")):
        raise BoardError("that isn't one of the Device Builder's boards")
    q = urllib.parse.urlencode({"configuration": configuration})
    data = _get(f"{check_url(url)}/json-config?{q}", CONFIG_TIMEOUT_SECS, auth)
    if not isinstance(data, dict):
        raise BoardError("the Device Builder couldn't read that board's configuration")
    api = data.get("api") or {}
    key = ((api.get("encryption") or {}) if isinstance(api, dict) else {}).get("key") or ""
    port = int(api.get("port") or 6053) if isinstance(api, dict) else 6053
    name = str((data.get("esphome") or {}).get("name") or "")
    address = str((data.get("wifi") or {}).get("use_address") or "")
    del data, api  # the rest (Wi-Fi password and all) goes no further
    if not key:
        raise BoardError(
            "that board has no API encryption key in its YAML; add api: encryption: key: and install it again"
        )
    return BuilderKey(key=key, port=port, node=local_id(name) or name, address=address)


# ── building and installing firmware ─────────────────────────────────────
#
# The Device Builder builds and installs over two WebSocket routes, the ones
# Home Assistant's ESPHome integration uses: /compile and /upload. Each takes
# one message, {"type": "spawn", "configuration": "<file>", "port": "..."},
# and answers with the build's output, {"event": "line", "data": "..."}, then
# {"event": "exit", "code": 0}. The jobs run in its firmware queue, so they
# show in its own "Firmware tasks" too.

#: The longest a build may go without a word: a first build fetches the
#: whole toolchain, quietly at times.
JOB_IDLE_SECS = 600.0
#: The longest a whole job may take.
JOB_SECS = 3600.0

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class _Socket:
    """Just enough of a WebSocket client for the Device Builder's jobs: text
    messages, pings answered, no extensions. Blocking: run it off the loop."""

    def __init__(self, url: str, path: str, auth: Auth, timeout: float) -> None:
        p = urllib.parse.urlparse(url)
        secure = p.scheme == "https"
        host, port = p.hostname or "", p.port or (443 if secure else 80)
        try:
            sock: socket.socket = socket.create_connection((host, port), timeout=timeout)
            if secure:
                sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
        except OSError as err:
            raise BoardError(_unreachable(url, getattr(err, "reason", err), timeout)) from err
        self.sock = sock
        self.buf = b""
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        lines = [
            f"GET {p.path.rstrip('/')}{path} HTTP/1.1",
            f"Host: {p.netloc}",
            "Upgrade: websocket",
            "Connection: Upgrade",
            f"Sec-WebSocket-Key: {key}",
            "Sec-WebSocket-Version: 13",
        ]
        if auth:
            lines.append(f"Authorization: {_basic(auth)}")
        sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        head = self._until(b"\r\n\r\n").decode("iso-8859-1")
        status = head.split("\r\n", 1)[0].split(" ")
        code = int(status[1]) if len(status) > 1 and status[1].isdigit() else 0
        if code in (401, 403):
            self.close()
            raise _refused(code, self.buf.decode("utf-8", "replace"), auth)
        want = base64.b64encode(hashlib.sha1((key + _WS_GUID).encode()).digest()).decode()
        if code != 101 or want not in head:
            self.close()
            raise BoardError(f"the Device Builder wouldn't run the job (it answered {code or head[:40]!r})")

    def _until(self, end: bytes) -> bytes:
        while end not in self.buf:
            self._fill()
        out, self.buf = self.buf.split(end, 1)
        return out

    def _fill(self) -> None:
        chunk = self.sock.recv(65536)
        if not chunk:
            raise BoardError("the Device Builder closed the connection part-way")
        self.buf += chunk

    def _take(self, n: int) -> bytes:
        while len(self.buf) < n:
            self._fill()
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def _send(self, opcode: int, data: bytes) -> None:
        mask = os.urandom(4)
        n = len(data)
        head = bytes([0x80 | opcode])
        if n < 126:
            head += bytes([0x80 | n])
        elif n < 65536:
            head += bytes([0x80 | 126]) + struct.pack("!H", n)
        else:
            head += bytes([0x80 | 127]) + struct.pack("!Q", n)
        body = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        self.sock.sendall(head + mask + body)

    def send_text(self, text: str) -> None:
        self._send(0x1, text.encode())

    def recv_text(self) -> str | None:
        """The next text message; None once the Device Builder closes."""
        parts: list[bytes] = []
        while True:
            b0, b1 = self._take(2)
            fin, opcode, n = b0 & 0x80, b0 & 0x0F, b1 & 0x7F
            if n == 126:
                n = struct.unpack("!H", self._take(2))[0]
            elif n == 127:
                n = struct.unpack("!Q", self._take(8))[0]
            mask = self._take(4) if b1 & 0x80 else b""
            data = self._take(n)
            if mask:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if opcode == 0x8:
                return None
            if opcode == 0x9:
                self._send(0xA, data)
                continue
            if opcode == 0xA:
                continue
            parts.append(data)
            if fin:
                return b"".join(parts).decode("utf-8", "replace")

    def close(self) -> None:
        try:
            self._send(0x8, struct.pack("!H", 1000))
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


#: The terminal's colours, which the build's output keeps: as the escape
#: character, or spelled out (the Device Builder sends ``\\033[32m`` as text).
_ANSI = re.compile(r"(?:\x1b|\\033|\\x1b|\\u001b)\[[0-9;?]*[A-Za-z]")
#: A line that says what went wrong: "CMake Error: …", "main.cpp:12: error:
#: …", "ERROR Connecting to … failed" (not a compiler flag, -Wno-error=…).
_ERROR = re.compile(r"(?<![-\w])error\b", re.IGNORECASE)


def telling_line(lines: list[str]) -> str:
    """Of a failed job's output, the line that best says why: the first that
    names an error, else the last."""
    for line in lines:
        if _ERROR.search(line):
            return line.strip()
    return lines[-1].strip() if lines else ""


def run_job(
    url: str,
    auth: Auth,
    job: str,
    configuration: str,
    on_line: Callable[[str], None],
    port: str = "",
) -> int:
    """Run a Device Builder job (``compile`` or ``upload``) for one board's
    YAML, handing *on_line* each line of its output; its exit code. Blocking,
    for up to an hour."""
    if job not in ("compile", "upload"):
        raise ValueError(job)
    if not configuration or "/" in configuration or not configuration.endswith((".yaml", ".yml")):
        raise BoardError("that isn't one of the Device Builder's boards")
    ws = _Socket(check_url(url), f"/{job}", auth, TIMEOUT_SECS)
    try:
        ws.sock.settimeout(JOB_IDLE_SECS)
        spawn: dict = {"type": "spawn", "configuration": configuration}
        if job == "upload":
            spawn["port"] = port or "OTA"
        ws.send_text(json.dumps(spawn))
        deadline = time.monotonic() + JOB_SECS
        while time.monotonic() < deadline:
            try:
                text = ws.recv_text()
            except TimeoutError as err:
                raise BoardError(
                    f"the Device Builder said nothing for {JOB_IDLE_SECS / 60:g} minutes"
                ) from err
            except OSError as err:
                raise BoardError(f"the Device Builder's connection broke: {err}") from err
            if text is None:
                raise BoardError("the Device Builder closed the connection before the job ended")
            try:
                msg = json.loads(text)
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            if msg.get("event") == "line":
                for line in _ANSI.sub("", str(msg.get("data") or "")).splitlines():
                    if line.strip():
                        on_line(line.rstrip())
            elif msg.get("event") == "exit":
                code = msg.get("code")
                return code if isinstance(code, int) else 1
        raise BoardError(f"the job took longer than {JOB_SECS / 60:g} minutes")
    finally:
        ws.close()
