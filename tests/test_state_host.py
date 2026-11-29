"""couchctl state --host: whether one Samsung set is on, with no config file, and unknown when this machine cannot see it.

The fake set's API port stands for the port 8001 of a real set, and the "always on" address that --via names is a
local listener, so no real television or network is touched.
"""
import json
import socket
import threading

import pytest

from couchctl.cli import main

from fake_samsung import FakeTV


def closed_port() -> int:
    """A port on this machine that nothing listens on, so a connection to it is refused."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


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


def read(argv, capsys) -> dict:
    assert main(argv) == 0
    return json.loads(capsys.readouterr().out)


def test_a_set_that_is_on_reads_on_and_nothing_is_sent_to_it(things, capsys):
    tv = things(FakeTV())
    got = read(["state", "--host", "127.0.0.1", "--api-port", str(tv.api_port), "--json"], capsys)
    assert got == {"127.0.0.1": True}
    assert tv.keys == [] and tv.launched == []


def test_a_set_in_standby_reads_off(things, capsys):
    tv = things(FakeTV(power_state="standby"))
    assert read(["state", "--host", "127.0.0.1", "--api-port", str(tv.api_port), "--json"], capsys) == {"127.0.0.1": False}


def test_a_silent_set_reads_off_when_the_network_is_seen_and_unknown_when_it_is_not(things, capsys):
    near = things(Listener())
    silent = ["state", "--host", "127.0.0.1", "--api-port", str(closed_port()), "--json"]
    assert read(silent + ["--via", f"127.0.0.1:{near.port}"], capsys) == {"127.0.0.1": False}
    # ⭐ the router (here a port nothing listens on) does not answer, so the silence says nothing about the set
    assert read(silent + ["--via", f"127.0.0.1:{closed_port()}"], capsys) == {"127.0.0.1": None}
    assert read(silent + ["--maybe-away"], capsys) == {"127.0.0.1": None}


def test_a_set_is_not_read_through_a_vantage_that_cannot_see_the_network(things, capsys):
    tv = things(FakeTV())
    got = read(["state", "--host", "127.0.0.1", "--api-port", str(tv.api_port), "--json",
                "--via", f"127.0.0.1:{closed_port()}"], capsys)
    assert got == {"127.0.0.1": None}


def test_the_text_says_unknown_and_not_off(things, capsys):
    tv = things(FakeTV())
    assert main(["state", "--host", "127.0.0.1", "--api-port", str(tv.api_port)]) == 0
    assert capsys.readouterr().out.strip() == "127.0.0.1: on"
    assert main(["state", "--host", "127.0.0.1", "--api-port", str(closed_port()), "--maybe-away"]) == 0
    assert capsys.readouterr().out.strip() == "127.0.0.1: unknown"


def test_via_must_be_a_host_and_a_port(capsys):
    assert main(["state", "--host", "127.0.0.1", "--via", "router"]) == 2
    assert "HOST:PORT" in capsys.readouterr().err
    assert main(["state", "--host", "127.0.0.1", "--via", "192.0.2.1:http"]) == 2


def test_a_host_needs_no_config_and_is_not_given_with_names(things, tmp_path, capsys):
    tv = things(FakeTV())
    nowhere = str(tmp_path / "no-such-file.toml")
    assert main(["--config", nowhere, "state", "--host", "127.0.0.1", "--api-port", str(tv.api_port)]) == 0
    assert "127.0.0.1: on" in capsys.readouterr().out
    assert main(["state", "--host", "127.0.0.1", "living"]) == 2
    assert "not both" in capsys.readouterr().err


def test_the_sets_of_a_config_are_read_through_via_too(tmp_path, capsys):
    conf = tmp_path / "c.toml"
    conf.write_text('[devices.gone]\nkind = "samsung"\nhost = "127.0.0.1"\napi_port = 1\n')
    assert read(["--config", str(conf), "state", "--json", "--via", f"127.0.0.1:{closed_port()}"], capsys) == {"gone": None}
