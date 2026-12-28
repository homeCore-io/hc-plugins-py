# hc-esphome

[ESPHome](https://esphome.io) boards in homeCore: the lights, switches, covers,
fans, locks and thermostats on them, and their sensors and buttons.

![Each board drawn with its link and what its devices say now](docs/boards.png)

*The Overview, drawn by the plugin's own code with made-up boards.*

The plugin connects to each board over ESPHome's native API, the one Home
Assistant uses (`aioesphomeapi`). A board pushes every change as it happens,
and nothing goes through the cloud. It can also read your boards and keys from
ESPHome's Device Builder, and build and install firmware through it.

It is a Python plugin and runs in a homeCore plugin runtime. Setting it up is
in the docs: https://homecore.io/docs/plugins/esphome

## What is where

- `hc_esphome/mapping.py`: entities → homeCore devices, states → attributes,
  commands → API calls. Pure; most tests are here.
- `hc_esphome/boards.py`: the board list (`boards.json`, mode 0600; keys never
  leave it).
- `hc_esphome/plugin.py`: the plugin: one kept-open connection per board
  (`ReconnectLogic`, mDNS wake off), actions for the page, notices.
- `hc_esphome/builder.py`: ESPHome's Device Builder: its boards and keys
  (REST), and building and installing firmware over its `/compile` and
  `/upload` WebSockets (the routes Home Assistant uses; a small client here,
  no extra dependency).
- `hc_esphome/firmware.py`: a board's firmware status, attributes and alerts.
- `hc_esphome/bridge.py`: what a board's YAML asks of homeCore (actions,
  events, followed values).
- `ui/`: the plugin's screens, Overview and Devices (plain JS, no build).
- `examples/`: two AtomS3 Lite boards for testing (`atom-a`: real LED and
  button; `atom-b`: one of each entity type). Fill `secrets.yaml` from
  `secrets.example.yaml`.

## Working on it

Test: `pytest` with the SDK and this package installed. Never test against a
real house; use a sandbox homeCore. Run by hand against a broker: `python -m hc_esphome.plugin config.toml` with a `[homecore]` table
(`broker_host`, `broker_port`, `plugin_id`); `HC_ESPHOME_DATA_DIR` sets where
the board list is kept.

`aioesphomeapi` is pinned to one major version: ESPHome changes monthly, so
bump it on purpose and try it against a board first.
