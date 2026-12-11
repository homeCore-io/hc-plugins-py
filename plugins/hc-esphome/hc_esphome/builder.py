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

import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from homecore_plugin_sdk import local_id

from .boards import BoardError

TIMEOUT_SECS = 8.0
#: Resolving a configuration runs ESPHome's validator, which takes a while.
CONFIG_TIMEOUT_SECS = 30.0


def check_url(url: str) -> str:
    url = (url or "").strip().rstrip("/")
    p = urllib.parse.urlparse(url)
    if p.scheme not in ("http", "https") or not p.netloc:
        raise BoardError("give the Device Builder's address, such as http://192.168.1.5:6052")
    return url


def _get(url: str, timeout: float) -> object:
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        if err.code in (401, 403):
            raise BoardError("the Device Builder wants a password; homeCore can't sign in to it yet") from err
        raise BoardError(f"the Device Builder answered {err.code}") from err
    except (urllib.error.URLError, TimeoutError, OSError) as err:
        reason = getattr(err, "reason", err)
        raise BoardError(f"couldn't reach the Device Builder: {reason}") from err
    except ValueError as err:
        raise BoardError("that address answers, but not as an ESPHome Device Builder") from err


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


def list_boards(url: str) -> list[BuilderBoard]:
    data = _get(f"{check_url(url)}/devices", TIMEOUT_SECS)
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


def fetch_key(url: str, configuration: str) -> BuilderKey:
    """A board's API key and port from its resolved configuration."""
    if not configuration or "/" in configuration or not configuration.endswith((".yaml", ".yml")):
        raise BoardError("that isn't one of the Device Builder's boards")
    q = urllib.parse.urlencode({"configuration": configuration})
    data = _get(f"{check_url(url)}/json-config?{q}", CONFIG_TIMEOUT_SECS)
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
