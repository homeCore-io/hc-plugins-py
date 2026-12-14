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


class Locked(Fake):
    """A Device Builder with a password, as ESPHOME_USERNAME/PASSWORD make it."""

    tries = 0

    def do_GET(self):
        want = "Basic " + __import__("base64").b64encode(b"admin:s3cret").decode()
        if self.headers.get("Authorization") == want:
            return super().do_GET()
        # As the real one: only a wrong password counts toward the lockout,
        # not a request with none.
        if self.headers.get("Authorization"):
            Locked.tries += 1
        body = (
            b"Too many failed attempts; try again later" if Locked.tries > 3 else b"Authentication required"
        )
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="ESPHome Device Builder", Bearer')
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def locked():
    Locked.tries = 0
    srv = HTTPServer(("127.0.0.1", 0), Locked)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def test_a_device_builder_with_a_password_is_signed_in_to(locked):
    auth = ("admin", "s3cret")
    assert [b.node for b in builder.list_boards(locked, auth)] == ["atom-a"]
    assert builder.fetch_key(locked, "atom-a.yaml", auth).key == KEY


def test_a_missing_or_wrong_sign_in_is_said_in_words(locked):
    with pytest.raises(BoardError, match="has a password; give its username and password"):
        builder.list_boards(locked)
    with pytest.raises(BoardError, match="refused that username or password"):
        builder.list_boards(locked, ("admin", "wrong"))
    for _ in range(3):
        try:
            builder.list_boards(locked, ("admin", "wrong"))
        except BoardError as err:
            last = str(err)
    assert "too many tries" in last


def test_whether_it_has_a_password_is_asked_without_signing_in(url, locked):
    assert builder.has_password(url) is False
    assert builder.has_password(locked) is True
    assert Locked.tries == 0  # asking costs no try
    assert builder.has_password("http://127.0.0.1:1") is None


def test_what_cant_be_reached_says_what_to_give_instead(monkeypatch):
    import ssl

    def fail(reason):
        def urlopen(*a, **k):
            raise __import__("urllib.error").error.URLError(reason)

        monkeypatch.setattr(builder.urllib.request, "urlopen", urlopen)
        with pytest.raises(BoardError) as err:
            builder.list_boards("https://10.0.0.9:6443")
        return str(err.value)

    said = fail(ssl.SSLCertVerificationError(1, "self-signed certificate"))
    assert "isn't one homeCore trusts" in said and "http://<machine>:6052" in said
    assert builder.LOCAL_URL in said
    said = fail(ConnectionRefusedError(111, "refused"))
    assert "nothing answers at 10.0.0.9:6443" in said and "where the plugin runs" in said
    said = fail(TimeoutError("timed out"))
    assert "didn't answer within 8 seconds" in said
    said = fail(__import__("socket").gaierror(-2, "Name or service not known"))
    assert "isn't a name" in said


def test_a_device_builder_on_this_machine_is_found(monkeypatch, url):
    monkeypatch.setattr(builder, "LOCAL_URL", url)
    assert builder.local_builder() == url
    monkeypatch.setattr(builder, "LOCAL_URL", "http://127.0.0.1:1")
    assert builder.local_builder() == ""
