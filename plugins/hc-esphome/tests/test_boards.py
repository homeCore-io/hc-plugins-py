import base64
import json
import os
import stat

import pytest

from hc_esphome.boards import BoardError, BoardStore, check_key, check_port
from hc_esphome.plugin import data_dir_for

KEY = base64.b64encode(bytes(range(32))).decode()


def test_keys_are_checked():
    assert check_key(f"  {KEY} ") == KEY
    for bad in ("", "not base64!!", base64.b64encode(b"short").decode()):
        with pytest.raises(BoardError):
            check_key(bad)
    assert check_port(None) == 6053
    with pytest.raises(BoardError):
        check_port(70000)


def test_the_store_keeps_keys_private_and_refuses_duplicates(tmp_path):
    path = tmp_path / "data" / "boards.json"
    s = BoardStore(str(path))
    rec = s.add("10.0.0.5", 6053, KEY, name="Hall", node="atom-a")
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert "key" not in rec.public() and rec.public()["has_key"] is True
    with pytest.raises(BoardError):
        s.add("10.0.0.5", 6053, KEY)
    with pytest.raises(BoardError):
        s.add("10.0.0.6", 6053, KEY, node="atom-a")
    s.update(rec.id, name="Porch")
    again = BoardStore(str(path))
    assert [b.name for b in again.all()] == ["Porch"]
    assert json.loads(path.read_text())["boards"][0]["key"] == KEY
    again.remove(rec.id)
    assert BoardStore(str(path)).all() == []


def test_the_data_folder_survives_upgrades_on_a_runtime(tmp_path, monkeypatch):
    monkeypatch.delenv("HC_ESPHOME_DATA_DIR", raising=False)
    cfg = tmp_path / "plugins" / "plugin.esphome" / "0.1.0" / "config.toml"
    assert data_dir_for(str(cfg)) == str(tmp_path / "plugins" / "plugin.esphome" / "data")
    copy = tmp_path / "plugins" / "plugin.esphome-2" / "0.1.0" / "config.toml"
    assert data_dir_for(str(copy), "plugin.esphome-2") == str(
        tmp_path / "plugins" / "plugin.esphome-2" / "data"
    )
    assert data_dir_for(str(tmp_path / "x" / "config.toml")).endswith("esphome-data")


def test_an_unreadable_board_list_is_kept_aside_not_saved_over(tmp_path):
    path = tmp_path / "boards.json"
    path.write_text('{"boards": [{"id": "ab12cd34", "host": "10.0.0.5", "key"')
    store = BoardStore(str(path))
    assert store.all() == [] and store.unreadable
    assert not path.exists()
    with open(store.unreadable) as f:
        assert f.read().startswith('{"boards"')
    store.add("10.0.0.6", 6053, KEY)
    assert json.loads(path.read_text())["boards"][0]["host"] == "10.0.0.6"
