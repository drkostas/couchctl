import os
import stat

import pytest

from couchctl import power, redirect, samsung, tokens
from couchctl.config import Device, Redirect

from fake_samsung import FakeTV


@pytest.fixture
def tv():
    t = FakeTV()
    yield t
    t.close()


@pytest.fixture
def token_file(tmp_path):
    return tmp_path / "tokens.json"


def test_info_reads_the_set(tv):
    assert samsung.info(tv.device())["wifiMac"] == "AA:BB:CC:DD:EE:FF"


def test_pairing_keeps_the_token_in_a_private_file(tv, token_file):
    outcome, _ = samsung.pair(tv.device(), token_file)
    assert outcome == "success"
    assert tokens.read(token_file, "tv") == "tok-123456"
    assert stat.S_IMODE(os.stat(token_file).st_mode) == 0o600


def test_pair_again_replaces_a_token_the_set_no_longer_accepts(tv, token_file):
    """A held token answers "already paired" without asking the set, so a token the set has stopped accepting could never
    be replaced. `again` forgets it first, as `couchctl pair --again` does, and the set is asked."""
    tokens.write(token_file, "tv", "a-token-the-set-forgot")
    assert samsung.pair(tv.device(), token_file) == ("success", "already paired")
    assert tokens.read(token_file, "tv") == "a-token-the-set-forgot"
    assert samsung.pair(tv.device(), token_file, again=True) == ("success", "paired")
    assert tokens.read(token_file, "tv") == "tok-123456"


def test_pair_again_leaves_nothing_held_when_the_prompt_is_declined(token_file):
    declined = FakeTV(allow=False)
    try:
        tokens.write(token_file, "tv", "a-token-the-set-forgot")
        outcome, _ = samsung.pair(declined.device(), token_file, again=True)
        assert outcome == "refused" and tokens.read(token_file, "tv") is None
    finally:
        declined.close()


def test_a_declined_prompt_is_refused(token_file):
    t = FakeTV(allow=False)
    try:
        outcome, _ = samsung.pair(t.device(), token_file)
        assert outcome == "refused"
        assert tokens.read(token_file, "tv") is None
    finally:
        t.close()


def test_keys_need_pairing_first(tv, token_file):
    ok, why = samsung.send_key(tv.device(), token_file, "KEY_HOME")
    assert not ok and "not paired" in why
    samsung.pair(tv.device(), token_file)
    ok, _ = samsung.send_key(tv.device(), token_file, "KEY_HOME")
    assert ok and tv.keys == ["KEY_HOME"]
    assert tv.tokens_seen[-1] == "tok-123456"


def test_send_text_types_the_string_and_submit_ends_the_input(tv, token_file):
    ok, why = samsung.send_text(tv.device(), token_file, "hello world")
    assert not ok and "not paired" in why       # a text field needs the same pairing a key does
    samsung.pair(tv.device(), token_file)
    ok, why = samsung.send_text(tv.device(), token_file, "hello world")
    assert ok and why == "text sent"
    assert tv.typed == ["hello world"] and tv.input_ended == 0   # the string, no Done without submit
    ok, why = samsung.send_text(tv.device(), token_file, "搜索 & more", submit=True)
    assert ok and why == "text sent and submitted"
    assert tv.typed == ["hello world", "搜索 & more"]   # base64 carries any unicode unharmed
    assert tv.input_ended == 1                          # submit adds exactly one SendInputEnd


def test_send_keys_presses_each_move_in_order(tv, token_file):
    samsung.pair(tv.device(), token_file)
    ok, _ = samsung.send_keys(tv.device(), token_file, ["left", "down", "ok"], pace=0)
    assert ok and tv.keys == ["KEY_LEFT", "KEY_DOWN", "KEY_ENTER"]


def test_send_keys_with_nothing_opens_no_connection(tv, token_file):
    ok, why = samsung.send_keys(tv.device(), token_file, [], pace=0)
    assert ok and "nothing" in why and tv.keys == []


def test_type_on_keyboard_walks_the_grid_to_the_letters(tv, token_file):
    from couchctl import keyboard
    samsung.pair(tv.device(), token_file)
    ok, why = samsung.type_on_keyboard(tv.device(), token_file, "cat",
                                       keyboard.KEYMAPS["youtube"], pace=0)
    assert ok and "3 characters" in why
    assert tv.keys == [
        "KEY_RIGHT", "KEY_RIGHT", "KEY_ENTER",                       # c
        "KEY_LEFT", "KEY_LEFT", "KEY_ENTER",                         # a
        "KEY_RIGHT", "KEY_RIGHT", "KEY_RIGHT", "KEY_RIGHT", "KEY_RIGHT",
        "KEY_DOWN", "KEY_DOWN", "KEY_ENTER"]                         # t
    assert tv.typed == []   # nothing goes through the set's own keyboard, only remote keys


def test_a_prompt_nobody_answers_is_named_and_no_key_is_sent(token_file, monkeypatch):
    """A set that no longer accepts the held token asks on its screen and, after its prompt time,
    says ms.channel.timeOut. The client must wait past that time to hear it, and must not report
    the key as sent."""
    monkeypatch.setattr(samsung, "PROMPT_SECONDS", 0.5)
    t = FakeTV(unanswered_after=0.5)
    try:
        tokens.write(token_file, "tv", "a-token-the-set-forgot")
        ok, why = samsung.send_key(t.device(), token_file, "KEY_POWER")
        assert not ok and "nobody answered" in why and "--again" in why
        assert t.keys == []
        outcome, _ = power.power_off(t.device(), token_file)
        assert outcome != "success" and t.keys == []
    finally:
        t.close()


def test_a_remote_command_says_what_the_set_did_with_the_token(tv, token_file, monkeypatch):
    """`.token` is "accepted" when the channel opened with the held token, "refused" when the set no longer accepts it
    (at once, or by asking on its own screen and getting no answer), and None when the exchange never reached the
    question. The answer still unpacks as (ok, why), as it always did."""
    samsung.pair(tv.device(), token_file)
    got = samsung.send_key(tv.device(), token_file, "KEY_HOME")
    ok, why = got
    assert ok and why == "KEY_HOME sent" and got.token == "accepted"
    assert samsung.send_keys(tv.device(), token_file, ["up"]).token == "accepted"
    assert samsung.send_text(tv.device(), token_file, "hi").token == "accepted"

    rejected = FakeTV(allow=False)
    try:
        tokens.write(token_file, "tv", "a-token-the-set-forgot")
        got = samsung.send_key(rejected.device(), token_file, "KEY_POWER")
        assert not got[0] and got.token == "refused" and "refused the token" in got[1]
        assert rejected.keys == []
    finally:
        rejected.close()

    monkeypatch.setattr(samsung, "PROMPT_SECONDS", 0.5)
    asking = FakeTV(unanswered_after=0.5)
    try:
        tokens.write(token_file, "tv", "a-token-the-set-forgot")
        got = samsung.send_key(asking.device(), token_file, "KEY_POWER")
        assert not got[0] and got.token == "refused" and "nobody answered" in got[1]
    finally:
        asking.close()


def test_a_command_that_never_reached_the_token_question_says_nothing_about_the_token(tv, token_file):
    fresh = samsung.send_key(tv.device(), token_file, "KEY_HOME")          # token auth, and nothing is held yet
    assert not fresh[0] and "not paired" in fresh[1] and fresh.token is None
    away = Device(name="tv", kind="samsung", host="127.0.0.1", api_port=9)   # nothing listens there
    tokens.write(token_file, "tv", "whatever")
    silent = samsung.send_key(away, token_file, "KEY_HOME")
    assert not silent[0] and "not answering" in silent[1] and silent.token is None


def test_pairing_that_nobody_answers_says_so(token_file, monkeypatch):
    monkeypatch.setattr(samsung, "PROMPT_SECONDS", 0.5)
    t = FakeTV(unanswered_after=0.5)
    try:
        outcome, why = samsung.pair(t.device(), token_file)
        assert outcome == "refused" and "nobody answered" in why
        assert tokens.read(token_file, "tv") is None
    finally:
        t.close()


def test_power_off_sends_the_power_key_only_when_on(tv, token_file):
    samsung.pair(tv.device(), token_file)
    outcome, _ = power.power_off(tv.device(), token_file)
    assert outcome == "success" and tv.keys == ["KEY_POWER"]


def test_power_off_of_an_unreachable_set_is_refused(tmp_path):
    from couchctl.config import Device

    dev = Device(name="gone", kind="samsung", host="127.0.0.1", api_port=1)
    outcome, why = power.power_off(dev, tmp_path / "t.json")
    assert outcome == "refused" and "already off" in why


def test_state(tv):
    assert power.state(tv.device()) is True
    assert power.state(tv.device(), on_their_network=False) is None


@pytest.fixture
def standby():
    t = FakeTV(power_state="standby")
    yield t
    t.close()


def test_a_set_in_standby_is_off_though_it_answers(standby):
    assert power.state(standby.device()) is False


def test_a_set_too_old_to_report_its_power_state_is_on_when_it_answers():
    t = FakeTV(power_state=None)
    try:
        assert power.state(t.device()) is True
    finally:
        t.close()


def test_a_set_that_answers_but_does_not_describe_itself_cannot_be_told(tmp_path):
    import socket

    from couchctl.config import Device

    with socket.socket() as srv:                      # accepts a connection and never answers
        srv.bind(("127.0.0.1", 0))
        srv.listen(8)
        dev = Device(name="mute", kind="samsung", host="127.0.0.1", api_port=srv.getsockname()[1])
        assert power.state(dev) is None
        outcome, why = power.power_off(dev, tmp_path / "t.json")
        assert outcome == "refused" and "was not sent" in why


def test_power_off_of_a_set_in_standby_sends_no_key(standby, token_file):
    samsung.pair(standby.device(), token_file)
    outcome, why = power.power_off(standby.device(), token_file)
    assert outcome == "refused" and "already off" in why and standby.keys == []


def test_wake_waits_until_a_set_in_standby_says_it_is_on(standby):
    import dataclasses

    sent = []

    def send(mac, address):
        sent.append(address)
        if len(sent) == 4:                            # it comes on with the second packet
            standby.power_state = "on"

    dev = dataclasses.replace(standby.device(), mac="AA:BB:CC:DD:EE:FF")
    outcome, why = power.wake(dev, send=send, sleep=lambda s: None)
    assert outcome == "success" and len(sent) == 4, (outcome, why, sent)


def test_foreground_and_launch(tv):
    dev = tv.device(redirects=[Redirect("app.unwanted", "app.wanted")])
    assert redirect.peek(dev) == (True, None)
    ok, _ = samsung.launch(dev, "app.unwanted")
    assert ok
    assert redirect.peek(dev) == (True, "app.unwanted")


def _closed_port():
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_a_set_that_does_not_answer_is_asked_once_and_not_app_by_app(monkeypatch):
    dev = Device(name="off", kind="samsung", host="127.0.0.1", api_port=_closed_port())
    asked = []
    monkeypatch.setattr(samsung, "app_state", lambda d, app_id, timeout=4.0: asked.append(app_id) or (None, None))
    assert samsung.foreground(dev, ["a", "b", "c"]) == (False, None)
    assert asked == []


def test_foreground_can_skip_the_reach_check(monkeypatch):
    dev = Device(name="off", kind="samsung", host="127.0.0.1", api_port=_closed_port())
    asked = []
    monkeypatch.setattr(samsung, "app_state", lambda d, app_id, timeout=4.0: asked.append(app_id) or (None, None))
    assert samsung.foreground(dev, ["a", "b", "c"], reach_timeout=None) == (False, None)
    assert asked == ["a", "b", "c"]


def test_watch_redirects_a_real_press(tv):
    dev = tv.device(redirects=[Redirect("app.unwanted", "app.wanted")])
    steps = iter([None, "press", None])

    def peek(d):
        if next(steps, None) == "press":
            samsung.launch(d, "app.unwanted")  # somebody pressed the button
        return redirect.peek(d)

    done = redirect.watch(dev, polls=2, poll_s=0, peek_fn=peek)
    assert [o["outcome"] for o in done] == ["success"]
    assert tv.launched == ["app.unwanted", "app.wanted"]
    assert tv.apps["app.wanted"]["visible"]


def test_wake_packet():
    pkt = power.wake_packet("aa:bb:cc:dd:ee:ff")
    assert pkt[:6] == b"\xff" * 6 and pkt[6:12] == bytes.fromhex("aabbccddeeff") and len(pkt) == 102
    with pytest.raises(ValueError):
        power.wake_packet("nope")


def test_power_on_without_a_mac_is_refused(tv):
    outcome, _ = power.power_on(tv.device())
    assert outcome == "refused"


# ---- pairing(): the check that the way back (a power key) will be accepted, asked while somebody may be at the set ----

STALE = "a-token-the-set-forgot"


def test_pairing_accepted_sends_no_key_and_keeps_the_token(tv, token_file):
    samsung.pair(tv.device(), token_file)
    state, why = samsung.pairing(tv.device(), token_file)
    assert state == "accepted" and "is accepted" in why
    assert tv.keys == [] and tokens.read(token_file, "tv") == "tok-123456"


def test_pairing_refused_when_the_set_no_longer_accepts_the_token(token_file):
    """The planted fault: a set that refuses the held token. The answer is refused, the token is left where it is (only
    pair --again forgets one, because a refusal can be wrong), and no key goes out."""
    refusing = FakeTV(allow=False)
    try:
        tokens.write(token_file, "tv", STALE)
        state, why = samsung.pairing(refusing.device(), token_file)
        assert state == "refused" and "pair tv --again" in why
        assert tokens.read(token_file, "tv") == STALE
        assert refusing.keys == []
    finally:
        refusing.close()


def test_pairing_refused_when_the_prompt_is_not_answered(token_file, monkeypatch):
    monkeypatch.setattr(samsung, "PROMPT_SECONDS", 0.5)
    asking = FakeTV(unanswered_after=0.5)
    try:
        tokens.write(token_file, "tv", STALE)
        state, why = samsung.pairing(asking.device(), token_file)
        assert state == "refused" and "nobody answered" in why
        assert tokens.read(token_file, "tv") == STALE and asking.keys == []
    finally:
        asking.close()


def test_a_prompt_allowed_during_the_check_saves_the_new_token(tv, token_file):
    """A set that does not accept the held token asks on its screen, and when somebody allows it the channel opens and
    the set hands back a new token. The check keeps it. Discarding it left the file holding the old token while the
    answer said the pairing was good, and the prompt came back at the next switch-off."""
    tokens.write(token_file, "tv", STALE)
    state, why = samsung.pairing(tv.device(), token_file)
    assert state == "renewed" and "new pairing is saved" in why
    assert tokens.read(token_file, "tv") == "tok-123456"
    assert samsung.pairing(tv.device(), token_file)[0] == "accepted"


def test_pairing_without_a_token(tv, token_file):
    assert samsung.pairing(tv.device(), token_file)[0] == "unpaired"
    open_set = FakeTV(token_auth=False)
    try:
        assert samsung.pairing(open_set.device(), token_file)[0] == "not_needed"
    finally:
        open_set.close()


def test_pairing_of_a_set_that_is_not_answering_is_off_and_asks_nothing(token_file):
    away = Device(name="tv", kind="samsung", host="127.0.0.1", api_port=9)
    tokens.write(token_file, "tv", STALE)
    assert samsung.pairing(away, token_file)[0] == "off"


def test_a_remote_channel_that_fails_is_unknown_and_not_a_refusal(tv, token_file):
    """The API port answers and the remote channel does not (a set that has just come on, a dropped connection). That
    says nothing about the token, so it is not a refusal, the token stays, and the connection is tried once more."""
    shut = Device(name="tv", kind="samsung", host="127.0.0.1", api_port=tv.api_port, remote_scheme="ws", remote_port=9)
    tokens.write(token_file, "tv", STALE)
    pauses = []
    state, why = samsung.pairing(shut, token_file, attempts=2, pause=3.0, sleep=pauses.append)
    assert state == "unknown" and "could not be told" in why
    assert pauses == [3.0]
    assert tokens.read(token_file, "tv") == STALE


def test_a_remote_channel_that_opens_on_the_second_try_is_read(tv, token_file, monkeypatch):
    samsung.pair(tv.device(), token_file)
    real, calls = samsung._talk, []

    async def flaky(dev, token, payloads=None, timeout=None, pace=0.2):
        calls.append(1)
        if len(calls) == 1:
            raise ConnectionRefusedError("the channel is not up yet")
        return await real(dev, token, payloads, timeout, pace)

    monkeypatch.setattr(samsung, "_talk", flaky)
    assert samsung.pairing(tv.device(), token_file, sleep=lambda s: None)[0] == "accepted"
    assert len(calls) == 2


def test_a_wait_that_ran_out_is_not_asked_again(tv, token_file, monkeypatch):
    tokens.write(token_file, "tv", STALE)
    calls = []

    async def silent(dev, token, payloads=None, timeout=None, pace=0.2):
        calls.append(1)
        raise TimeoutError()

    monkeypatch.setattr(samsung, "_talk", silent)
    state, _ = samsung.pairing(tv.device(), token_file, sleep=lambda s: None)
    assert state == "unknown" and len(calls) == 1


def test_paired_and_accepted_keeps_its_answers_and_no_longer_calls_a_failed_connection_a_refusal(tv, token_file):
    samsung.pair(tv.device(), token_file)
    assert samsung.paired_and_accepted(tv.device(), token_file) is True
    refusing = FakeTV(allow=False, issue_token="a-different-token")
    try:
        assert samsung.paired_and_accepted(refusing.device(), token_file) is False        # held token, set refuses it
    finally:
        refusing.close()
    shut =Device(name="tv", kind="samsung", host="127.0.0.1", api_port=tv.api_port, remote_scheme="ws", remote_port=9)
    assert samsung.paired_and_accepted(shut, token_file) is None                          # was False, read as a refusal
    away = Device(name="tv", kind="samsung", host="127.0.0.1", api_port=9)
    assert samsung.paired_and_accepted(away, token_file) is None


def _config(tmp_path, tv):
    conf = tmp_path / "couchctl.toml"
    conf.write_text(f'token_file = "{tmp_path / "tokens.json"}"\n'
                    f'[devices.tv]\nkind = "samsung"\nhost = "127.0.0.1"\nmac = "AA:BB:CC:DD:EE:FF"\n'
                    f'api_port = {tv.api_port}\nremote_scheme = "ws"\nremote_port = {tv.remote_port}\n')
    return conf


def test_cli_on_says_whether_the_saved_pairing_is_accepted(tv, tmp_path, monkeypatch, capsys):
    from couchctl.cli import main

    conf = _config(tmp_path, tv)
    monkeypatch.setattr(power, "power_on", lambda dev, **kw: ("success", "tv is on, after 2 s"))
    tokens.write(tmp_path / "tokens.json", "tv", STALE)
    assert main(["--config", str(conf), "on", "tv"]) == 0           # the wake worked, so the exit code says so
    out = capsys.readouterr().out
    assert "success: tv is on" in out and "pairing renewed" in out
    assert tokens.read(tmp_path / "tokens.json", "tv") == "tok-123456"
    assert main(["--config", str(conf), "on", "tv"]) == 0
    assert "pairing accepted" in capsys.readouterr().out
    assert main(["--config", str(conf), "on", "tv", "--no-pairing-check"]) == 0
    assert "pairing" not in capsys.readouterr().out


def test_cli_on_names_a_refused_pairing_when_the_wake_worked(tmp_path, monkeypatch, capsys):
    from couchctl.cli import main

    refusing = FakeTV(allow=False)
    try:
        conf = _config(tmp_path, refusing)
        monkeypatch.setattr(power, "power_on", lambda dev, **kw: ("success", "tv is on, after 2 s"))
        tokens.write(tmp_path / "tokens.json", "tv", STALE)
        assert main(["--config", str(conf), "on", "tv"]) == 0
        out = capsys.readouterr().out
        assert "pairing refused" in out and "pair tv --again" in out
    finally:
        refusing.close()


def test_cli_on_does_not_ask_when_the_set_did_not_come_on(tv, tmp_path, monkeypatch, capsys):
    from couchctl.cli import main

    conf = _config(tmp_path, tv)
    monkeypatch.setattr(power, "power_on", lambda dev, **kw: ("unknown", "no answer yet"))
    assert main(["--config", str(conf), "on", "tv"]) == 1
    assert "pairing" not in capsys.readouterr().out and tv.tokens_seen == []


def test_cli_pair_check_exit_codes(tv, tmp_path, capsys):
    from couchctl.cli import main

    conf = _config(tmp_path, tv)
    assert main(["--config", str(conf), "pair", "tv", "--check"]) == 1                    # nothing held
    assert "unpaired" in capsys.readouterr().out
    assert main(["--config", str(conf), "pair", "tv"]) == 0
    capsys.readouterr()
    assert main(["--config", str(conf), "pair", "tv", "--check"]) == 0
    assert "accepted" in capsys.readouterr().out
    assert tv.keys == []
