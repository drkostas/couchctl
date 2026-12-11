"""Samsung Tizen televisions over the local network.

Port 8001 answers plain HTTP without authentication. `/api/v2/` describes the set, and
`/api/v2/applications/<id>` reports whether an app is running and visible (GET) or launches it
(POST). The remote-control channel is a websocket on 8002. Sets that support token auth show a
prompt on screen the first time a client connects, and hand back a token once somebody allows it.

A set in standby leaves the network, so "not answering" usually means "off". Callers must still
treat it as unknown when they cannot be sure they are on the same network as the set.
"""
from __future__ import annotations

import asyncio
import base64
import json
import socket
import ssl
import time
import urllib.request

from . import tokens as token_store
from .config import Device

CLIENT_NAME = "couchctl"


def reachable(host: str, port: int, timeout: float = 2.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def info(dev: Device, timeout: float = 4.0) -> dict:
    """The set's own description (model, name, wifiMac, TokenAuthSupport), or {} when it is not answering."""
    try:
        with urllib.request.urlopen(f"http://{dev.host}:{dev.api_port}/api/v2/", timeout=timeout) as r:
            return (json.loads(r.read() or b"{}") or {}).get("device") or {}
    except Exception:  # noqa: BLE001 - a set that does not answer is an answer
        return {}


def app_state(dev: Device, app_id: str, timeout: float = 4.0) -> tuple[bool | None, bool | None]:
    """(running, visible) for one app, or (None, None) when the set did not answer."""
    try:
        with urllib.request.urlopen(f"http://{dev.host}:{dev.api_port}/api/v2/applications/{app_id}", timeout=timeout) as r:
            d = json.loads(r.read() or b"{}") or {}
        return bool(d.get("running")), bool(d.get("visible"))
    except Exception:  # noqa: BLE001
        return None, None


#: how long `foreground` waits for the set to answer at all before it asks about apps
REACH_TIMEOUT = 2.0


def foreground(dev: Device, among: list[str], reach_timeout: float | None = REACH_TIMEOUT) -> tuple[bool, str | None]:
    """(could the set be reached, which of `among` is on screen).

    None for the app means none of `among` is visible, not that nothing is. The home screen and
    any app outside the list read the same way.

    A set that is off or asleep answers nothing, and each app question waits up to four seconds,
    so asking three apps took twelve seconds on every poll of a set nobody is watching. One
    connection to the set's API port first says in `reach_timeout` seconds that nobody is there.
    Pass `reach_timeout=None` to ask the apps without that check.
    """
    if reach_timeout is not None and not reachable(dev.host, dev.api_port, reach_timeout):
        return False, None
    reached = False
    for app_id in among:
        running, visible = app_state(dev, app_id)
        if running is not None:
            reached = True
            if visible:
                return True, app_id
    return reached, None


def launch(dev: Device, app_id: str, timeout: float = 10.0) -> tuple[bool, str]:
    req = urllib.request.Request(f"http://{dev.host}:{dev.api_port}/api/v2/applications/{app_id}", method="POST", data=b"")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return 200 <= r.status < 300, f"HTTP {r.status}"
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__}: {str(e)[:120]}"


def remote_url(dev: Device, token: str | None) -> str:
    name = base64.b64encode(CLIENT_NAME.encode()).decode()
    url = f"{dev.remote_scheme}://{dev.host}:{dev.remote_port}/api/v2/channels/samsung.remote.control?name={name}"
    return f"{url}&token={token}" if token else url


#: How long a set shows its "allow this device?" prompt before it gives up and sends
#: ms.channel.timeOut. A client that waits only this long reads its own timeout instead of the
#: set's answer, so every wait for a greeting is longer than this.
PROMPT_SECONDS = 30.0


def _unanswered(dev: Device) -> str:
    return (f"the television asked on its screen whether to allow this remote, and nobody answered "
            f"within {PROMPT_SECONDS:.0f} seconds. It no longer accepts the held token: run "
            f"`couchctl pair {dev.name} --again` with someone at the set to allow it")


async def _talk(dev: Device, token: str | None, payloads: list[dict] | None = None,
                timeout: float | None = None, pace: float = 0.2):
    """Connect, read the greeting, and send each command in `payloads`, one after another, only if
    the set opened the channel, `pace` seconds apart. Returns (greeting, new token)."""
    if timeout is None:
        timeout = PROMPT_SECONDS + 10
    from websockets.asyncio.client import connect

    ctx = None
    if dev.remote_scheme == "wss":
        # A television signs its own certificate, so it cannot be verified. Verification is off for
        # this socket only.
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    async with connect(remote_url(dev, token), ssl=ctx, open_timeout=timeout, close_timeout=5, max_size=2**20) as ws:
        greeting = json.loads(await asyncio.wait_for(ws.recv(), timeout))
        fresh = (greeting.get("data") or {}).get("token")
        # a command sent after any other greeting goes nowhere, and must not read as sent
        if payloads and greeting.get("event") == "ms.channel.connect":
            for i, payload in enumerate(payloads):
                if i:
                    await asyncio.sleep(pace)  # let the set take each one before the next
                await ws.send(json.dumps(payload))
            await asyncio.sleep(1.0)  # give the set a moment to act before the socket closes
        return greeting, fresh


def pair(dev: Device, token_file, timeout: float = PROMPT_SECONDS + 10, *, again: bool = False) -> tuple[str, str]:
    """Ask the set for a token. It shows a prompt, and somebody in the room has to allow it.

    Returns (outcome, message), where outcome is "success", "refused" or "failure".

    A held token answers "already paired" without asking the set, whether or not the set still accepts it. A token the
    set has stopped accepting therefore can never be replaced by calling this alone. With `again`, the held token is
    forgotten first (what `couchctl pair --again` does), so the set is asked and the prompt appears.
    """
    if again:
        token_store.forget(token_file, dev.name)
    if token_store.read(token_file, dev.name):
        return "success", "already paired"
    try:
        greeting, fresh = asyncio.run(_talk(dev, None, None, timeout))
    except Exception as e:  # noqa: BLE001
        return "failure", f"{type(e).__name__}: {str(e)[:140]}"
    if greeting.get("event") == "ms.channel.unauthorized":
        return "refused", "the prompt on the television was declined"
    if greeting.get("event") == "ms.channel.timeOut":
        return "refused", (f"nobody answered the prompt on the television within "
                           f"{PROMPT_SECONDS:.0f} seconds")
    if not fresh:
        return "refused", "the television offered no token (the prompt was declined or timed out)"
    token_store.write(token_file, dev.name, fresh)
    return "success", "paired"


class Sent(tuple):
    """What a remote command answered: `(ok, why)`, so `ok, why = send_key(...)` works as it always did, and `.token`.

    `.token` says what the set did with the token that was held, when the exchange reached that question.
    "accepted" means the set opened the remote channel with it. "refused" means the set answered that it no longer
    accepts it, either at once (`ms.channel.unauthorized`) or by asking on its own screen for somebody to allow
    the remote and getting no answer (`ms.channel.timeOut`). None means the exchange never reached the question
    (the set was not answering, no token was held, or something else went wrong), so nothing is known about the token.
    A caller that keeps a record of its television can write "refused" down without parsing a sentence.
    """

    def __new__(cls, ok: bool, why: str, token: str | None = None) -> "Sent":
        self = super().__new__(cls, (ok, why))
        self.token = token
        return self


def _send(dev: Device, token_file, payloads: list[dict], done: str, pace: float = 0.2) -> Sent:
    """Open the remote channel with the held token and send each message on it, `pace` apart.

    The token and greeting handling every remote command needs lives here once: the set must be
    answering, token-auth sets must be paired, and a command counts as sent only when the set
    opened the channel (`ms.channel.connect`), not after a refusal or a timed-out prompt.
    """
    said = info(dev)
    if not said:
        return Sent(False, "the set is not answering, so there is nothing to talk to")
    token = token_store.read(token_file, dev.name)
    if said.get("TokenAuthSupport") == "true" and not token:
        return Sent(False, f"not paired: run `couchctl pair {dev.name}` once and allow the prompt on the television")
    try:
        greeting, fresh = asyncio.run(_talk(dev, token, payloads, pace=pace))
    except Exception as e:  # noqa: BLE001
        return Sent(False, f"{type(e).__name__}: {str(e)[:140]}")
    # a token that was held and then refused is a different fact from a set that never got as far as the question
    refused = "refused" if token else None
    if greeting.get("event") == "ms.channel.unauthorized":
        return Sent(False, f"the television refused the token: run `couchctl pair {dev.name} --again`", refused)
    if greeting.get("event") == "ms.channel.timeOut":
        return Sent(False, _unanswered(dev), refused)
    if greeting.get("event") != "ms.channel.connect":
        return Sent(False, f"the television did not open the remote channel ({greeting.get('event')!r})")
    if fresh and fresh != token:
        token_store.write(token_file, dev.name, fresh)
    return Sent(True, done, "accepted" if token else None)


def send_key(dev: Device, token_file, key: str) -> Sent:
    """Press one remote key (KEY_POWER, KEY_HOME, KEY_VOLUP and so on)."""
    payload = {
        "method": "ms.remote.control",
        "params": {"Cmd": "Click", "DataOfCmd": key, "Option": "false", "TypeOfRemote": "SendRemoteKey"},
    }
    return _send(dev, token_file, [payload], f"{key} sent")


_REMOTE_MOVE = {"left": "KEY_LEFT", "right": "KEY_RIGHT", "up": "KEY_UP",
                "down": "KEY_DOWN", "ok": "KEY_ENTER"}


def send_keys(dev: Device, token_file, moves, *, pace: float = 0.35) -> Sent:
    """Press a run of remote keys on one connection, `pace` seconds apart.

    `moves` are the abstract names `keyboard.plan` emits ("left", "right", "up", "down", "ok"),
    each mapped to the matching remote key. The pace is slower than a single key's default so the
    on-screen highlight has time to move before the next press.
    """
    payloads = [{"method": "ms.remote.control",
                 "params": {"Cmd": "Click", "DataOfCmd": _REMOTE_MOVE[m], "Option": "false",
                            "TypeOfRemote": "SendRemoteKey"}} for m in moves]
    if not payloads:
        return True, "nothing to type"
    return _send(dev, token_file, payloads, f"{len(payloads)} keys sent", pace=pace)


def type_on_keyboard(dev: Device, token_file, text: str, keymap, *, submit: bool = False,
                     pace: float = 0.35) -> tuple[bool, str]:
    """Type `text` into an app's own on-screen search keyboard by walking it with the remote.

    `keymap` is a `keyboard.Keymap` describing that app's grid. It works only while that search
    keyboard is open and its highlight is still on the key the app started it on. See the
    `keyboard` module.
    """
    from . import keyboard
    moves = keyboard.plan(keymap, text, submit=submit)
    ok, msg = send_keys(dev, token_file, moves, pace=pace)
    if ok and moves:
        return True, f"typed {len(text)} characters with {len(moves)} key presses"
    return ok, msg


def send_text(dev: Device, token_file, text: str, *, submit: bool = False) -> Sent:
    """Type `text` into whatever text field the set has open, over the remote channel.

    The characters go as one `SendInputString` message (the text base64-encoded in `Cmd`), and
    `submit` adds a `SendInputEnd` after it, which on most fields acts like pressing Done on the
    on-screen keyboard. The set accepts this only while that keyboard is up (a search box, a login
    field); with no field open the characters go nowhere and the set reports no error either way,
    so a caller that must know the text arrived has to look at the screen.
    """
    payloads = [{
        "method": "ms.remote.control",
        "params": {"Cmd": base64.b64encode(text.encode()).decode(), "DataOfCmd": "base64",
                   "TypeOfRemote": "SendInputString"},
    }]
    if submit:
        payloads.append({"method": "ms.remote.control", "params": {"TypeOfRemote": "SendInputEnd"}})
    return _send(dev, token_file, payloads, "text sent and submitted" if submit else "text sent")


def pairing(dev: Device, token_file, *, attempts: int = 2, pause: float = 3.0,
            sleep=time.sleep) -> tuple[str, str]:
    """Ask the set one time whether the held token still opens its remote channel, and say what it answered.

    No key is sent. Returns `(state, why)`, where `why` is one plain sentence for the person who asked, and `state` is

    - `"accepted"`: the channel opened with the held token.
    - `"renewed"`: the set no longer accepted the held token, asked on its own screen, somebody allowed it, and the
      token it handed back is now saved. The new token is kept because the channel opened, and a check that
      discarded it would call the pairing good while the file still held the old one.
    - `"refused"`: the set answered that it no longer accepts the held token (`ms.channel.unauthorized`), or asked on
      its screen and nobody answered (`ms.channel.timeOut`). The held token is left in place. Only `pair(again=True)`
      forgets it, because this answer can be wrong (a prompt nobody was there to see) and a token thrown away on a guess
      cannot be got back.
    - `"unpaired"`: no token is held for this device.
    - `"not_needed"`: no token is held, and the set says it needs none.
    - `"off"`: nothing answered on the set's API port, so nothing was asked.
    - `"unknown"`: the set answers on its API port but the remote channel gave no answer about the token (the
      connection failed, or the set said something else). Nothing is known about the token then, and it is not a
      refusal.

    A set that has only just come on can take a few seconds to open its remote channel, so a connection that fails
    quickly is tried again, `attempts` times in all, `pause` seconds apart. A wait that ran out is not tried again,
    because a set that was silent for that long will not answer sooner the second time.

    When the held token is not accepted the set shows its "allow this device?" prompt for the length of this call, so
    ask while somebody who can answer it is at the set.
    """
    token = token_store.read(token_file, dev.name)
    if not token:
        said = info(dev) if reachable(dev.host, dev.api_port) else {}
        if said and said.get("TokenAuthSupport") != "true":
            return "not_needed", f"{dev.name} needs no pairing"
        return "unpaired", (f"no pairing is held for {dev.name}: run `couchctl pair {dev.name}` once and allow the "
                            f"prompt on the television")
    if not reachable(dev.host, dev.api_port):
        return "off", f"{dev.name} is not answering, so its pairing was not checked"
    failure = "no attempt was made"
    for attempt in range(max(1, attempts)):
        try:
            greeting, fresh = asyncio.run(_talk(dev, token, None))
        except (TimeoutError, asyncio.TimeoutError) as e:
            return "unknown", (f"the pairing of {dev.name} could not be told, because its remote channel gave no answer "
                               f"({type(e).__name__})")
        except Exception as e:  # noqa: BLE001
            failure = f"{type(e).__name__}: {str(e)[:100]}"
            if attempt + 1 < attempts:
                sleep(pause)
            continue
        event = greeting.get("event")
        if event == "ms.channel.connect":
            if fresh and fresh != token:
                token_store.write(token_file, dev.name, fresh)
                return "renewed", (f"the saved pairing of {dev.name} was no longer accepted. The set asked on its screen, "
                                   f"somebody allowed it, and the new pairing is saved")
            return "accepted", f"the saved pairing of {dev.name} is accepted"
        if event == "ms.channel.unauthorized":
            return "refused", (f"{dev.name} refused the saved pairing, so it cannot be switched off from here: run "
                               f"`couchctl pair {dev.name} --again` with someone at the set")
        if event == "ms.channel.timeOut":
            return "refused", (f"{dev.name} no longer accepts the saved pairing, so it cannot be switched off from here. "
                               f"It asked on its screen whether to allow this remote and nobody answered within "
                               f"{PROMPT_SECONDS:.0f} seconds: run `couchctl pair {dev.name} --again` with someone at the set")
        return "unknown", (f"the pairing of {dev.name} could not be told, because its remote channel answered "
                           f"{event!r} and not a pairing answer")
    return "unknown", f"the pairing of {dev.name} could not be told, because the remote channel failed ({failure})"


def paired_and_accepted(dev: Device, token_file) -> bool | None:
    """True when the held token opens the remote channel, False when it does not, None when that could not be told.

    None is a set that is not answering, and also a set that answers but whose remote channel gave no answer about the
    token. Earlier a failed connection read as False, which is the same answer as a refusal, and a caller that
    answers a refusal by forgetting the token and asking again threw away a good token on a dropped connection.
    `pairing` says which of the cases it was."""
    state, _ = pairing(dev, token_file, attempts=1)
    if state in ("accepted", "renewed"):
        return True
    if state in ("off", "unknown"):
        return None
    return False
