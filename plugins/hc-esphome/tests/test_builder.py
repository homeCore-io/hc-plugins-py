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
         "address": "atom-a.local", "ip": "", "api_enabled": True, "api_encrypted": True,
         "has_pending_changes": True, "update_available": False, "current_version": "2026.11.3",
         "deployed_version": "2026.11.3"},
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
         "address": "atom-a.local", "ip": "", "encrypted": True, "changed": True, "outdated": False,
         "esphome": "2026.11.3", "deployed": "2026.11.3"}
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
    with pytest.raises(BoardError, match="has a password; give its username and password") as got:
        builder.list_boards(locked)
    assert got.value.kind == "needed"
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


# ── jobs, over the Device Builder's WebSocket ───────────────────────────


class FakeJobs:
    """A Device Builder's /compile and /upload, just enough of them: the
    handshake, the spawn message read, *frames* sent back."""

    def __init__(self, frames, status=101):
        import socket

        self.frames, self.status = frames, status
        self.got = {}
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(1)
        self.url = f"http://127.0.0.1:{self.srv.getsockname()[1]}"
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        import base64
        import hashlib

        conn, _ = self.srv.accept()
        buf = b""
        while b"\r\n\r\n" not in buf:
            buf += conn.recv(4096)
        head, buf = buf.split(b"\r\n\r\n", 1)
        lines = head.decode().split("\r\n")
        self.got["path"] = lines[0].split(" ")[1]
        hdrs = dict(line.split(": ", 1) for line in lines[1:])
        self.got["auth"] = hdrs.get("Authorization")
        if self.status != 101:
            conn.sendall(f"HTTP/1.1 {self.status} No\r\nContent-Length: 0\r\n\r\n".encode())
            conn.close()
            return
        accept = base64.b64encode(
            hashlib.sha1(
                (hdrs["Sec-WebSocket-Key"] + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()
            ).digest()
        ).decode()
        conn.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                      f"Sec-WebSocket-Accept: {accept}\r\n\r\n").encode())  # fmt: skip
        while len(buf) < 2:
            buf += conn.recv(4096)
        n = buf[1] & 0x7F
        while len(buf) < 6 + n:
            buf += conn.recv(4096)
        mask, data = buf[2:6], buf[6 : 6 + n]
        self.got["spawn"] = json.loads(bytes(b ^ mask[i % 4] for i, b in enumerate(data)))
        for f in self.frames:
            body = json.dumps(f).encode()
            head = bytes([0x81]) + (
                bytes([len(body)]) if len(body) < 126 else bytes([126]) + len(body).to_bytes(2)
            )
            conn.sendall(head + body)
        conn.sendall(bytes([0x88, 0]))
        conn.close()


def test_a_job_runs_and_its_output_is_heard():
    jobs = FakeJobs([
        {"event": "line", "data": "\x1b[32mINFO Compiling app\x1b[0m\nINFO Linking\n"},
        {"event": "line", "data": "x" * 300},
        {"event": "exit", "code": 0},
    ])  # fmt: skip
    heard = []
    code = builder.run_job(jobs.url, ("admin", "pw"), "upload", "atom-a.yaml", heard.append, port="10.0.0.7")
    assert code == 0
    assert heard[:2] == ["INFO Compiling app", "INFO Linking"] and heard[2] == "x" * 300
    assert jobs.got["path"] == "/upload"
    assert jobs.got["spawn"] == {"type": "spawn", "configuration": "atom-a.yaml", "port": "10.0.0.7"}
    assert jobs.got["auth"].startswith("Basic ")


def test_a_failed_build_says_its_exit_code():
    jobs = FakeJobs([{"event": "exit", "code": 2}])
    assert builder.run_job(jobs.url, None, "compile", "atom-a.yaml", lambda s: None) == 2
    assert jobs.got["spawn"] == {"type": "spawn", "configuration": "atom-a.yaml"}
    assert jobs.got["auth"] is None


def test_a_job_refused_its_password_says_so():
    jobs = FakeJobs([], status=401)
    with pytest.raises(BoardError, match="username or password"):
        builder.run_job(jobs.url, ("admin", "wrong"), "compile", "atom-a.yaml", lambda s: None)


def test_a_job_that_ends_without_an_exit_is_an_error():
    jobs = FakeJobs([{"event": "line", "data": "INFO Compiling"}])
    with pytest.raises(BoardError, match="closed the connection"):
        builder.run_job(jobs.url, None, "compile", "atom-a.yaml", lambda s: None)


def test_a_job_is_only_for_a_boards_yaml():
    with pytest.raises(BoardError):
        builder.run_job("http://127.0.0.1:1", None, "compile", "../secrets.yaml", lambda s: None)


def test_a_failed_job_says_its_telling_line():
    out = [
        "[120/147] Performing configure step for 'bootloader'",
        "FAILED: [code=1] bootloader-prefix/src/bootloader-stamp/bootloader-configure",
        "cd /config/.esphome/build && cmake -DIDF_TARGET=esp32s3 -Wno-error=format",
        'CMake Error: The source "/cache/idf/CMakeLists.txt" does not match the source "/root/x"',
        "ninja: build stopped: subcommand failed.",
        "ERROR ninja all size failed with exit code 1",
    ]
    assert builder.telling_line(out).startswith("CMake Error: The source")
    assert builder.telling_line(["INFO Compiling", "INFO Done?"]) == "INFO Done?"
    assert builder.telling_line([]) == ""


def test_colours_sent_as_text_are_taken_out():
    jobs = FakeJobs([
        {"event": "line", "data": "\\033[32mINFO ESPHome 2026.11.3\\033[0m"},
        {"event": "line", "data": "[0/2] Re-checking globbed directories...\\033[K"},
        {"event": "exit", "code": 0},
    ])  # fmt: skip
    heard = []
    builder.run_job(jobs.url, None, "compile", "atom-a.yaml", heard.append)
    assert heard == ["INFO ESPHome 2026.11.3", "[0/2] Re-checking globbed directories..."]
