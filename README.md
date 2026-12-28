# hc-plugins-py

homeCore plugins written in Python. One directory per plugin, one CI and one
release workflow, the way `core/plugins/` holds the Rust ones.

| Plugin | What it brings into homeCore |
|---|---|
| [hc-esphome](plugins/hc-esphome) | ESPHome boards, over ESPHome's native API. [Docs](https://homecore.io/docs/plugins/esphome) |

A Python plugin is not a binary that homeCore unpacks and runs. It ships as
one self-contained file per architecture, holding the plugin, the SDK and
every dependency as wheels. A **plugin runtime** installs it offline and keeps
it running. Runtimes are explained at https://homecore.io/docs/plugins/runtimes,
and the design is `docs/pluginRuntimesPlan.md` in core.

To write one, start from the
[Python SDK](https://github.com/homeCore-io/hc-plugin-sdk-py).

## Why one repository

The Rust plugins once lived in thirteen repositories, each with a copy of the
same workflow, and the copies drifted. They were folded into core. A
repository per Python plugin would repeat that mistake.

## Layout

```
plugins/
  hc-<name>/
    pyproject.toml      # [project] + [tool.homecore]
    hc_<name>/          # the package
    ui/                 # its screens, if it has any
    tests/
```

## A plugin's manifest

`pyproject.toml` carries what a Cargo.toml carries, in the places Python
already puts them:

```toml
[project]
name        = "hc-foo"
version     = "0.2.1"
description = "Foo lights, over the Foo cloud API"   # shown on the registry card

[tool.homecore]
id         = "plugin.foo"
runtime    = "python"
entrypoint = "hc_foo.main"
min_core   = "0.3.7"     # optional: the oldest homeCore it runs on
```

`entrypoint` is what the runtime's adapter launches as `python -m <entrypoint>
<config>`. Every homeCore plugin, in every language, receives its config path
as `sys.argv[1]`, and `PluginBase.from_config()` reads it.

## Releasing

Tag `hc-<name>-v<version>`. `python-release.yml` in hc-scripts builds one
artifact per architecture, **installs it offline into a clean venv and waits
for the plugin to register** before publishing, then dispatches to the
registry and reads the served index back.

That install-and-run step is the gate. Python has no "it compiled", and a
well-formed archive says nothing about whether the plugin starts.

Every release also gets an entry in the
[release notes](https://homecore.io/docs/release-notes).

## The interpreter is pinned centrally

The Python version and manylinux baseline are defaults in **hc-scripts**, not
per plugin, so bumping the interpreter moves the whole fleet in one edit and no
plugin drifts onto its own.

## The SDK is pinned per plugin

Each plugin builds with the SDK tag its `pyproject.toml` pins in
`[tool.uv.sources]`, the one its tests ran against; the release reads it from
there and refuses a plugin that pins none. Raise the tag and the
`homecore-plugin-sdk>=` floor together.
