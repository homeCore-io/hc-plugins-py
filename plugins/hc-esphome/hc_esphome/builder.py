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
import json
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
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


def _get(url: str, timeout: float, auth: Auth = None) -> object:
    headers = {"Accept": "application/json"}
    if auth:
        # The Device Builder takes Basic on its REST routes (and limits wrong
        # tries per address), so no session is needed.
        pair = f"{auth[0]}:{auth[1]}".encode()
        headers["Authorization"] = "Basic " + base64.b64encode(pair).decode("ascii")
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        if err.code in (401, 403):
            said = err.read(200).decode("utf-8", "replace") if err.fp else ""
            if "Too many" in said:
                raise BoardError(
                    "the Device Builder refused too many tries; wait a minute and try again"
                ) from err
            if auth:
                raise BoardError("the Device Builder refused that username or password") from err
            raise BoardError("the Device Builder has a password; give its username and password") from err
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

    def public(self) -> dict:
        return {
            "configuration": self.configuration,
            "node": self.node,
            "name": self.name,
            "address": self.address,
            "ip": self.ip,
            "encrypted": self.encrypted,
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
