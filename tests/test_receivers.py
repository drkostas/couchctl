"""Which ways a set can take a video sent to it: Cast, DLNA and AirPlay, each yes, no or unknown.

The fake set's API port stands for the port 8001 of a real set, and the three receiver ports are local
servers started here, so no real television or network is touched.
"""
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from couchctl import receivers
from couchctl.cli import main
from couchctl.config import Device

from fake_samsung import FakeTV

CAST_JSON = {"name": "Living room", "cast_build_revision": "1.68.cast_20250101", "connected": True}
DMR_XML = (b'<?xml version="1.0"?><root><device>'
           b"<deviceType>urn:schemas-upnp-org:device:MediaRenderer:1</deviceType>"
           b"<friendlyName>Living room</friendlyName></device></root>")


def closed_port() -> int:
    """A port on this machine that nothing listens on, so a connection to it is refused."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Web:
    """A tiny web service on a free port that answers each path with a status and a body."""

    def __init__(self, pages):
        pages_ = pages

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                status, body = pages_.get(self.path, (404, b""))
                self.send_response(status)
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Listener:
    """A TCP listener that accepts a connection and never says anything, held open until closed."""

    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.held = []
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            self.held.append(conn)

    def close(self):
        self.sock.close()
        for c in self.held:
            c.close()


@pytest.fixture
def things():
    made = []

    def make(thing):
        made.append(thing)
        return thing

    yield make
    for t in made:
        t.close()


def set_of(tv: FakeTV) -> Device:
    return tv.device()


def test_a_set_that_answers_as_all_three_is_yes_for_each(things):
    tv = things(FakeTV())
    cast = things(Web({"/setup/eureka_info": (200, json.dumps(CAST_JSON).encode())}))
    dmr = things(Web({"/dmr": (200, DMR_XML)}))
    air = things(Listener())
    got = receivers.receivers(set_of(tv), timeout=1.0, cast_port=cast.port, dlna_port=dmr.port, airplay_port=air.port)
    assert got == {"cast": True, "dlna": True, "airplay": True}


def test_a_set_that_answers_and_has_no_receiver_is_no_for_each(things):
    tv = things(FakeTV())
    got = receivers.receivers(set_of(tv), timeout=1.0, cast_port=closed_port(), dlna_port=closed_port(),
                              airplay_port=closed_port())
    assert got == {"cast": False, "dlna": False, "airplay": False}


def test_each_kind_is_answered_by_itself(things):
    """One that answers does not make the others answer, and one that refuses does not stop the others."""
    tv = things(FakeTV())
    cast = things(Web({"/setup/eureka_info": (200, json.dumps(CAST_JSON).encode())}))
    got = receivers.receivers(set_of(tv), timeout=1.0, cast_port=cast.port, dlna_port=closed_port(),
                              airplay_port=closed_port())
    assert got == {"cast": True, "dlna": False, "airplay": False}


def test_a_page_that_is_something_else_is_no(things):
    """The port answered, and what answered is not a receiver of that kind."""
    tv = things(FakeTV())
    not_cast = things(Web({"/setup/eureka_info": (200, b"<html>a router</html>")}))
    not_dmr = things(Web({"/dmr": (200, b"<root><device><deviceType>urn:schemas-upnp-org:device:Basic:1"
                                         b"</deviceType></device></root>")}))
    got = receivers.receivers(set_of(tv), timeout=1.0, cast_port=not_cast.port, dlna_port=not_dmr.port,
                              airplay_port=closed_port())
    assert got["cast"] is False and got["dlna"] is False
    missing = things(Web({}))      # answers 404 for every path
    got = receivers.receivers(set_of(tv), timeout=1.0, cast_port=missing.port, dlna_port=missing.port,
                              airplay_port=closed_port())
    assert got["cast"] is False and got["dlna"] is False


def test_a_set_that_does_not_answer_its_own_port_is_unknown_and_never_no(things):
    """⭐ A set in standby leaves the network, so all three of its ports read as closed. That is not what it is:
    it has told nothing about what it can receive, and writing it down as unable to receive anything would be
    a guess recorded as a fact."""
    asleep = Device(name="asleep", kind="samsung", host="127.0.0.1", api_port=closed_port())
    got = receivers.receivers(asleep, timeout=1.0, gate_timeout=0.5, cast_port=closed_port(),
                              dlna_port=closed_port(), airplay_port=closed_port())
    assert got == {"cast": None, "dlna": None, "airplay": None}


def test_the_set_is_asked_about_its_own_port_before_the_three(things):
    """Even when the three ports answer, a set that did not answer its own port is not read: the gate comes
    first, so the answer does not depend on what a machine at that address happens to run."""
    cast = things(Web({"/setup/eureka_info": (200, json.dumps(CAST_JSON).encode())}))
    dmr = things(Web({"/dmr": (200, DMR_XML)}))
    air = things(Listener())
    asleep = Device(name="asleep", kind="samsung", host="127.0.0.1", api_port=closed_port())
    got = receivers.receivers(asleep, timeout=1.0, gate_timeout=0.5, cast_port=cast.port, dlna_port=dmr.port,
                              airplay_port=air.port)
    assert got == {"cast": None, "dlna": None, "airplay": None}


def test_a_port_that_accepts_and_never_answers_is_unknown_for_the_web_kinds(things):
    """Silence is not a refusal. A page that never arrives says nothing about the receiver."""
    tv = things(FakeTV())
    mute = things(Listener())
    got = receivers.receivers(set_of(tv), timeout=0.4, cast_port=mute.port, dlna_port=mute.port,
                              airplay_port=mute.port)
    assert got == {"cast": None, "dlna": None, "airplay": True}


def test_tcp_tells_a_refusal_from_a_silence_that_says_nothing(things):
    listener = things(Listener())
    assert receivers.tcp("127.0.0.1", listener.port, 1.0) is True
    assert receivers.tcp("127.0.0.1", closed_port(), 1.0) is False
    # an address with no route is no answer about the port
    assert receivers.tcp("192.0.2.1", 7000, 0.3) is None


def test_the_command_prints_each_set_and_json_keeps_unknown_apart(things, capsys):
    tv = things(FakeTV())
    cast = things(Web({"/setup/eureka_info": (200, json.dumps(CAST_JSON).encode())}))
    rc = main(["receivers", "--host", "127.0.0.1", "--api-port", str(tv.api_port), "--cast-port", str(cast.port),
               "--dlna-port", str(closed_port()), "--airplay-port", str(closed_port())])
    assert rc == 0
    assert capsys.readouterr().out.strip() == "127.0.0.1: cast yes, dlna no, airplay no"
    rc = main(["receivers", "--host", "127.0.0.1", "--api-port", str(closed_port()), "--json"])
    assert rc == 0
    assert json.loads(capsys.readouterr().out) == {"127.0.0.1": {"cast": None, "dlna": None, "airplay": None}}


def test_the_command_reads_the_sets_of_a_config_and_skips_what_is_not_samsung(tmp_path, monkeypatch, capsys):
    asked = []
    monkeypatch.setattr(receivers, "receivers", lambda dev, **k: asked.append(dev.name) or
                        {"cast": True, "dlna": None, "airplay": False})
    conf = tmp_path / "c.toml"
    conf.write_text('[devices.living]\nkind = "samsung"\nhost = "192.0.2.10"\n'
                    '[devices.box]\nkind = "androidtv"\nadb = "192.0.2.11:5555"\n')
    assert main(["--config", str(conf), "receivers"]) == 0
    out = capsys.readouterr()
    assert asked == ["living"]
    assert out.out.strip() == "living: cast yes, dlna unknown, airplay no"
    assert "box: receivers are read for samsung sets only" in out.err


def test_the_command_takes_a_host_or_names_but_not_both(capsys):
    assert main(["receivers", "--host", "192.0.2.10", "living"]) == 2
