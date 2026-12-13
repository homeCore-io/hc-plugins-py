import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from hc_esphome import builder
from hc_esphome.boards import BoardError

KEY = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8="

DEVICES = {
    "configured": [
        {"name": "atom-a", "friendly_name": "Atom A", "configuration": "atom-a.yaml",
         "address": "atom-a.local", "ip": "", "api_enabled": True, "api_encrypted": True},
        {"name": "no-api", "configuration": "no-api.yaml", "api_enabled": False},
    ],
    "importable": [],
}  # fmt: skip
CONFIG = {
    "esphome": {"name": "atom-a"},
    "api": {"port": 6053, "encryption": {"key": KEY}},
    "wifi": {"use_address": "10.0.0.7", "networks": [{"ssid": "home", "password": "hunter2"}]},
}


class Fake(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/devices":
            body = DEVICES
        elif self.path.startswith("/json-config?configuration=atom-a.yaml"):
            body = CONFIG
        else:
            self.send_response(404)
            self.end_headers()
            return
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


@pytest.fixture
def url():
    srv = HTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def test_boards_are_listed_without_their_secrets(url):
    boards = builder.list_boards(url + "/")
    assert [b.public() for b in boards] == [
        {"configuration": "atom-a.yaml", "node": "atom-a", "name": "Atom A",
         "address": "atom-a.local", "ip": "", "encrypted": True}
    ]  # fmt: skip


def test_only_the_key_and_port_are_taken(url):
    got = builder.fetch_key(url, "atom-a.yaml")
    assert (got.key, got.port, got.node, got.address) == (KEY, 6053, "atom-a", "10.0.0.7")
    assert "hunter2" not in repr(got)


def test_bad_addresses_and_names_are_refused(url):
    with pytest.raises(BoardError):
        builder.check_url("not a url")
    with pytest.raises(BoardError):
        builder.fetch_key(url, "../secrets.yaml")
    with pytest.raises(BoardError):
        builder.fetch_key(url, "missing.yaml")
    with pytest.raises(BoardError):
        builder.list_boards("http://127.0.0.1:9")
