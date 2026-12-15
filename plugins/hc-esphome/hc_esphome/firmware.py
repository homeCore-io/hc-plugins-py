"""A board's firmware, as the Device Builder keeps it.

A board whose YAML is in the Device Builder can be built and installed from
homeCore: the Device Builder compiles its YAML and sends it to the board over
the air (OTA), the way its own Install button does.

What the board's device gets, for a board the Device Builder has, named as
the other plugins name them (so the System page lists it with theirs):

- ``firmware_latest``: the ESPHome an install would build it with;
- ``firmware_update_available``: that ESPHome is newer than the one it runs;
- ``firmware_changed``: its YAML changed since it was installed;
- ``firmware_status``: ``up_to_date``, ``available`` (a newer ESPHome),
  ``changed`` (only its YAML), ``installing`` or ``failed``;
- the device action ``install_firmware``.

The alerts it raises (declared in :data:`ALERT_KINDS`):

- ``firmware_update`` (news, off unless turned on): a newer ESPHome is out
  for it, keyed by that version, with an "Update…" button;
- ``firmware_updating``: an install is running, so an automation can wait;
- ``firmware_update_failed``: the last install didn't take.
"""

from __future__ import annotations

from dataclasses import dataclass

from homecore_plugin_sdk import AlertAction, AlertSeverity, PluginAlert, PluginAlertKind

from .builder import BuilderBoard

STATUSES = ["up_to_date", "available", "changed", "installing", "failed"]

ALERT_KINDS = [
    PluginAlertKind(
        "firmware_update",
        "Firmware update available",
        description="The Device Builder runs a newer ESPHome than the board was installed with.",
        severity=AlertSeverity.INFO,
        default_on=False,
    ),
    PluginAlertKind(
        "firmware_updating",
        "Firmware update in progress",
        description="While the Device Builder builds and installs a board's firmware, for automations "
        "to hold off.",
        severity=AlertSeverity.INFO,
    ),
    PluginAlertKind(
        "firmware_update_failed",
        "Firmware update failed",
        description="The last install didn't take: the build failed, the board refused it, or it "
        "didn't come back.",
        severity=AlertSeverity.ERROR,
    ),
]

INSTALL_ACTION = {
    "id": "install_firmware",
    "label": "Install firmware",
    "description": "Build the board's firmware from its YAML in the Device Builder and install it over "
    "the air.",
    "category": "Maintenance",
    "icon": "download",
    "confirm": "Build this board's firmware in the Device Builder and install it? The board restarts "
    "and is offline for a minute or so; a first build can take several minutes.",
    "sentence": "install firmware on {device}",
    # The app's firmware list sends the version it offered; the build is
    # always the Device Builder's own ESPHome.
    "params": [{"name": "version", "kind": "string", "label": "Version", "required": False}],
    "requires_role": "admin",
}


def attributes() -> dict[str, dict]:
    def attr(kind: str, label: str, **more: object) -> dict:
        return {"kind": kind, "writable": False, "display_name": label, "category": "diagnostic", **more}

    return {
        "firmware_latest": attr("string", "Newest firmware"),
        "firmware_update_available": attr("bool", "Firmware update"),
        "firmware_changed": attr("bool", "Changes not installed"),
        "firmware_status": attr("enum", "Firmware", options=STATUSES),
    }


@dataclass
class Firmware:
    """One board's firmware: what the Device Builder says, and the install
    this plugin is running or last ran."""

    #: The board in the Device Builder; None when it isn't there.
    builder: BuilderBoard | None = None
    #: "installing" or "failed" while either is so; else None.
    state: str | None = None
    #: What went wrong, when it failed.
    failure: str = ""
    #: What an install is doing now, for the page.
    step: str = ""

    @property
    def status(self) -> str:
        if self.state:
            return self.state
        b = self.builder
        if b is None:
            return "up_to_date"
        if b.outdated:
            return "available"
        return "changed" if b.changed else "up_to_date"

    def values(self) -> dict:
        b = self.builder
        return {
            "firmware_latest": b.esphome or None if b else None,
            "firmware_update_available": bool(b and b.outdated),
            "firmware_changed": bool(b and b.changed),
            "firmware_status": self.status,
        }

    def alerts(self) -> list[PluginAlert]:
        out = []
        b = self.builder
        if self.state == "installing":
            out.append(PluginAlert("firmware_updating", "Installing firmware"))
        # Through the install too, so "wait until it clears" waits for it.
        if b is not None and b.outdated and b.esphome:
            out.append(PluginAlert(
                "firmware_update", f"ESPHome {b.esphome} is out for it", key=b.esphome,
                action=AlertAction("Update…", "install_firmware", params={"version": b.esphome}, confirm=True),
            ))  # fmt: skip
        if self.state == "failed" and self.failure:
            out.append(PluginAlert("firmware_update_failed", f"Firmware install failed: {self.failure}"))
        return out

    def public(self) -> dict | None:
        b = self.builder
        if b is None:
            return None
        return {"configuration": b.configuration, "esphome": b.esphome, "deployed": b.deployed,
                "changed": b.changed, "outdated": b.outdated, "status": self.status,
                "failure": self.failure or None, "step": self.step or None}  # fmt: skip
