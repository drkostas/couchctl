"""Philips Hue lights, through the bridge's local API (CLIP v2).

The bridge answers on the local network over HTTPS. Reading and changing lights needs an
application key, which the bridge hands out only within about 30 seconds of its round link button
being pressed: that press is the permission, and nothing can take a key without it.

    keys = pair("192.0.2.40")                      # press the link button first, or within `wait`
    bridge = Bridge("192.0.2.40", keys["key"])
    bridge.lights()                                # [{"id", "name", "on", "brightness", ...}]
    bridge.set_light("Desk lamp", on=True, brightness=40, color="#ff8800")
    bridge.set_group("Living room", on=False)
    bridge.recall_scene("Relax", group="Living room")

What comes back is a plain summary of the bridge's own resources:

- a light: its id, name, whether it is on, its brightness (0 to 100, or None for a plug that only
  switches), whether it takes colors and color temperatures, and whether the bridge can reach it
  (None when the bridge does not say);
- a group: a room or a zone, with the id of the grouped light that switches all of it at once and
  the ids of its lights;
- a scene: its id, name and the group it belongs to.

The key is a secret: whoever holds it can switch every light. Keep it where you keep passwords.

The discovery service is reached over fully verified HTTPS. A bridge's own certificate is signed
by one of the vendor's Hue root CAs, with the bridge id as its name rather than the address, so the
connection to a bridge is verified against those roots (its name is not checked, since we dial an
address and the certificate names the bridge id, and a certificate signed by a Hue root is proof of
a genuine bridge). An old bridge that serves a self-signed certificate needs `insecure=True`, which
turns the check off and sends the key to whatever answers, so use it only on a network you trust.
"""
from __future__ import annotations

import json
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable

#: the vendor's discovery service: the bridges seen from this network's public address
DISCOVERY_URL = "https://discovery.meethue.com/"
#: how long a pair attempt keeps asking for a key, in seconds. The bridge accepts a request for
#: about 30 seconds after its button is pressed, so asking for longer lets the person press it after
#: starting the command.
PAIR_WAIT = 30.0
#: the bridge's error type for "the link button was not pressed"
LINK_BUTTON_NOT_PRESSED = 101

#: (method, url, body or None, headers, timeout) -> (status, body). Tests pass a fake bridge.
Transport = Callable[[str, str, "bytes | None", dict, float], "tuple[int, bytes]"]


#: the vendor's own root certificate authorities, which sign every genuine Hue bridge's local
#: certificate: "root-bridge" (Philips Hue, 2017 to 2038) and "Hue Root CA 01" (Signify Hue, from
#: 2025). A bridge call is verified against these, so the application key goes only to a real bridge.
_HUE_ROOT_CA = """\
-----BEGIN CERTIFICATE-----
MIICMjCCAdigAwIBAgIUO7FSLbaxikuXAljzVaurLXWmFw4wCgYIKoZIzj0EAwIw
OTELMAkGA1UEBhMCTkwxFDASBgNVBAoMC1BoaWxpcHMgSHVlMRQwEgYDVQQDDAty
b290LWJyaWRnZTAiGA8yMDE3MDEwMTAwMDAwMFoYDzIwMzgwMTE5MDMxNDA3WjA5
MQswCQYDVQQGEwJOTDEUMBIGA1UECgwLUGhpbGlwcyBIdWUxFDASBgNVBAMMC3Jv
b3QtYnJpZGdlMFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEjNw2tx2AplOf9x86
aTdvEcL1FU65QDxziKvBpW9XXSIcibAeQiKxegpq8Exbr9v6LBnYbna2VcaK0G22
jOKkTqOBuTCBtjAPBgNVHRMBAf8EBTADAQH/MA4GA1UdDwEB/wQEAwIBhjAdBgNV
HQ4EFgQUZ2ONTFrDT6o8ItRnKfqWKnHFGmQwdAYDVR0jBG0wa4AUZ2ONTFrDT6o8
ItRnKfqWKnHFGmShPaQ7MDkxCzAJBgNVBAYTAk5MMRQwEgYDVQQKDAtQaGlsaXBz
IEh1ZTEUMBIGA1UEAwwLcm9vdC1icmlkZ2WCFDuxUi22sYpLlwJY81Wrqy11phcO
MAoGCCqGSM49BAMCA0gAMEUCIEBYYEOsa07TH7E5MJnGw557lVkORgit2Rm1h3B2
sFgDAiEA1Fj/C3AN5psFMjo0//mrQebo0eKd3aWRx+pQY08mk48=
-----END CERTIFICATE-----
-----BEGIN CERTIFICATE-----
MIIBzDCCAXOgAwIBAgICEAAwCgYIKoZIzj0EAwIwPDELMAkGA1UEBhMCTkwxFDAS
BgNVBAoMC1NpZ25pZnkgSHVlMRcwFQYDVQQDDA5IdWUgUm9vdCBDQSAwMTAgFw0y
NTAyMjUwMDAwMDBaGA8yMDUwMTIzMTIzNTk1OVowPDELMAkGA1UEBhMCTkwxFDAS
BgNVBAoMC1NpZ25pZnkgSHVlMRcwFQYDVQQDDA5IdWUgUm9vdCBDQSAwMTBZMBMG
ByqGSM49AgEGCCqGSM49AwEHA0IABFfOO0jfSAUXGQ9kjEDzyBrcMQ3ItyA5krE+
cyvb1Y3xFti7KlAad8UOnAx0FBLn7HZrlmIwm1QnX0fK3LPM13mjYzBhMB0GA1Ud
DgQWBBTF1pSpsCASX/z0VHLigxU2CAaqoTAfBgNVHSMEGDAWgBTF1pSpsCASX/z0
VHLigxU2CAaqoTAPBgNVHRMBAf8EBTADAQH/MA4GA1UdDwEB/wQEAwIBBjAKBggq
hkjOPQQDAgNHADBEAiAk7duT+IHbOGO4UUuGLAEpyYejGZK9Z7V9oSfnvuQ5BQIg
IYSgwwxHXm73/JgcU9lAM6c8Bmu3UE3kBIUwBs1qXFw=
-----END CERTIFICATE-----
"""


def _discovery_context() -> ssl.SSLContext:
    """discovery.meethue.com is a public service with an ordinary certificate, so verify it fully."""
    return ssl.create_default_context()


def _bridge_context() -> ssl.SSLContext:
    """Verify a bridge's certificate against the Hue root CAs. Hostname checking stays off, because
    the certificate names the bridge id and we dial an address: a certificate that chains to a Hue
    root is itself proof of a genuine bridge."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cadata=_HUE_ROOT_CA)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


def _insecure_context() -> ssl.SSLContext:
    """No certificate check at all, for an old bridge that serves a self-signed certificate and only
    when the caller opts in. The key is then sent to whatever answers, so trust the network first."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _context_for(url: str) -> ssl.SSLContext:
    host = urllib.parse.urlsplit(url).hostname or ""
    return _discovery_context() if host == "discovery.meethue.com" else _bridge_context()


def _open(url: str, ctx: ssl.SSLContext, method: str, body: bytes | None, headers: dict,
          timeout: float) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _https(method: str, url: str, body: bytes | None, headers: dict, timeout: float) -> tuple[int, bytes]:
    """Verifying transport: the discovery service against the public CAs, a bridge against the Hue
    roots."""
    return _open(url, _context_for(url), method, body, headers, timeout)


def _https_insecure(method: str, url: str, body: bytes | None, headers: dict, timeout: float) -> tuple[int, bytes]:
    """Opt-in transport for an old self-signed bridge: no certificate check (discovery is never
    reached through this)."""
    return _open(url, _insecure_context(), method, body, headers, timeout)


def _transport_for(transport: "Transport | None", insecure: bool) -> "Transport":
    """A caller's own transport if given, else the verifying one, or the insecure one on opt-in."""
    return transport or (_https_insecure if insecure else _https)


def _json(raw: bytes):
    try:
        return json.loads(raw or b"null")
    except ValueError:
        return None


class HueError(Exception):
    """The bridge refused a request, or did not answer. The message is the bridge's own words."""


def discover(timeout: float = 6.0, transport: Transport | None = None) -> list[dict]:
    """The bridges the vendor's discovery service has seen from this network: [{"id", "host"}].

    The service lists bridges that have reported in from the same public address, so it finds a
    bridge on a home network without any multicast. It needs internet access, and it can list a
    bridge a few minutes late after the bridge first comes online. An empty list means none was
    found, not that none exists."""
    status, raw = (transport or _https)("GET", DISCOVERY_URL, None, {}, timeout)
    found = _json(raw) if status == 200 else None
    return [{"id": b.get("id", ""), "host": b.get("internalipaddress", "")}
            for b in (found or []) if isinstance(b, dict) and b.get("internalipaddress")]


def config(host: str, timeout: float = 6.0, transport: Transport | None = None, *,
           insecure: bool = False) -> dict:
    """What a bridge says about itself without a key (name, model, bridge id, software version),
    or {} when nothing answered as a bridge there. `insecure=True` skips the certificate check for
    an old self-signed bridge."""
    try:
        status, raw = _transport_for(transport, insecure)("GET", f"https://{host}/api/0/config", None, {}, timeout)
    except OSError:
        return {}
    said = _json(raw) if status == 200 else None
    return said if isinstance(said, dict) and said.get("bridgeid") else {}


def reach(host: str, timeout: float = 6.0, transport: Transport | None = None, *,
          insecure: bool = False) -> dict:
    """Probe a bridge and say WHY if it is not usable, which `config()` cannot (it returns {} for
    every failure alike). A caller that must record the difference uses this:

      {"ok": True, "config": {...}}                        it answered as a bridge
      {"ok": False, "reason": "untrusted", "why": "..."}   it answered, but its certificate is not a
                                                           trusted Hue certificate (a man in the middle,
                                                           or an old self-signed bridge that needs insecure=True)
      {"ok": False, "reason": "unreachable", "why": "..."} nothing answered as a bridge (off, or no route)

    `config()` is left exactly as it is, so its callers and their tests are untouched; this stands
    beside it only to tell a certificate failure apart from an unreachable bridge."""
    try:
        status, raw = _transport_for(transport, insecure)("GET", f"https://{host}/api/0/config", None, {}, timeout)
    except OSError as e:
        why = getattr(e, "reason", e)
        if isinstance(why, ssl.SSLCertVerificationError):
            return {"ok": False, "reason": "untrusted",
                    "why": f"the bridge at {host} did not present a trusted Hue certificate "
                           f"({getattr(why, 'verify_message', None) or why})"}
        return {"ok": False, "reason": "unreachable",
                "why": f"the bridge at {host} did not answer ({type(e).__name__})"}
    said = _json(raw) if status == 200 else None
    if isinstance(said, dict) and said.get("bridgeid"):
        return {"ok": True, "config": said}
    return {"ok": False, "reason": "unreachable", "why": f"nothing answered as a bridge at {host} (HTTP {status})"}


def pair(host: str, app: str = "couchctl#device", *, wait: float = PAIR_WAIT, every: float = 2.0,
         transport: Transport | None = None, insecure: bool = False,
         sleep=time.sleep, clock=time.monotonic) -> dict:
    """Ask the bridge for an application key, until its link button is pressed or `wait` passes.

    Returns {"outcome": "success", "key": ..., "clientkey": ...} once the bridge hands a key over,
    {"outcome": "refused", "why": ...} when nobody pressed the button in time, and
    {"outcome": "failure", "why": ...} when the bridge did not answer or refused for another reason.
    `app` is the name the bridge lists the key under ("application#device", at most 40 characters).
    The key is never printed or logged here; the caller keeps it."""
    send = _transport_for(transport, insecure)
    body = json.dumps({"devicetype": app[:40], "generateclientkey": True}).encode()
    started, last = clock(), "the bridge did not answer"
    while True:
        try:
            status, raw = send("POST", f"https://{host}/api", body, {"Content-Type": "application/json"}, 8.0)
            said = _json(raw)
            if not isinstance(said, list) or not said:
                last = f"the bridge answered HTTP {status} with no result"
            elif "success" in said[0]:
                ok = said[0]["success"]
                return {"outcome": "success", "key": ok.get("username", ""), "clientkey": ok.get("clientkey", "")}
            else:
                err = said[0].get("error") or {}
                if err.get("type") != LINK_BUTTON_NOT_PRESSED:
                    return {"outcome": "failure", "why": f"the bridge refused: {err.get('description', 'no reason given')}"}
                last = "the link button was not pressed"
        except OSError as e:
            last = f"the bridge did not answer ({type(e).__name__})"
        if clock() - started + every > wait:
            break
        sleep(every)
    if last == "the link button was not pressed":
        return {"outcome": "refused", "why": f"the link button on the bridge was not pressed within {wait:.0f} s"}
    return {"outcome": "failure", "why": last}


def hex_to_xy(color: str) -> tuple[float, float]:
    """An sRGB color ("#ff8800") as the CIE xy point the bridge takes. The bridge moves the point
    into the range each light can show, so any color is accepted."""
    h = color.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if len(h) != 6:
        raise ValueError(f"not a color in #rrggbb form: {color!r}")
    rgb = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    r, g, b = (((c + 0.055) / 1.055) ** 2.4 if c > 0.04045 else c / 12.92 for c in rgb)
    x = r * 0.664511 + g * 0.154324 + b * 0.162028
    y = r * 0.283881 + g * 0.668433 + b * 0.047685
    z = r * 0.000088 + g * 0.072310 + b * 0.986039
    total = x + y + z
    if total == 0:
        return 0.3127, 0.3290       # black: keep the white point; brightness decides what is seen
    return round(x / total, 4), round(y / total, 4)


def kelvin_to_mirek(kelvin: int) -> int:
    """A white's color temperature in kelvin as the bridge's mirek, within the 153 to 500 it takes."""
    return max(153, min(500, round(1_000_000 / kelvin)))


def _state(on=None, brightness=None, color=None, kelvin=None, transition_ms=None) -> dict:
    body: dict = {}
    if on is not None:
        body["on"] = {"on": bool(on)}
    if brightness is not None:
        b = max(0.0, min(100.0, float(brightness)))
        if b == 0:
            body["on"] = {"on": False}
        else:
            body["dimming"] = {"brightness": b}
            body.setdefault("on", {"on": True})
    if color is not None:
        x, y = hex_to_xy(color)
        body["color"] = {"xy": {"x": x, "y": y}}
    if kelvin is not None:
        body["color_temperature"] = {"mirek": kelvin_to_mirek(int(kelvin))}
    if transition_ms is not None:
        body["dynamics"] = {"duration": int(transition_ms)}
    if not body:
        raise ValueError("nothing to change: give on, brightness, color or kelvin")
    return body


def _strings(obj) -> set:
    """Every string anywhere in a configuration, keys and values, so the ids it names can be found whatever its shape."""
    out: set = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.add(k)
            out |= _strings(v)
    elif isinstance(obj, list):
        for v in obj:
            out |= _strings(v)
    elif isinstance(obj, str):
        out.add(obj)
    return out


def _holds(have, sent) -> bool:
    """Whether what the bridge reports holds everything that was sent (it may add defaults of its own, but an empty object that was
    sent is held only by an empty one, so a bridge that ignored the change cannot pass for one that kept it)."""
    if isinstance(sent, dict):
        return isinstance(have, dict) and (bool(sent) or not have) and all(k in have and _holds(have[k], v) for k, v in sent.items())
    if isinstance(sent, list):
        return isinstance(have, list) and len(have) == len(sent) and all(_holds(h, v) for h, v in zip(have, sent))
    return have == sent


#: what a button event of a behaviour is called. Only the events seen on a real dimmer switch and a smart button are given words of their
#: own, every other event is its key with the "on_" taken off and the underscores read as spaces, so nothing is claimed that was not seen
EVENT_WORDS = {"on_short_release": "Short press", "on_long_press": "Long press", "on_repeat": "While held"}
#: the order a button's parts are read in: where it applies, then a short press, a long press and while held, then anything else as the
#: configuration gave it. A JSON store may keep an object's keys in any order, so the words must not depend on it
_EVENT_ORDER = {"where": 0, "on_short_release": 1, "on_long_press": 2, "on_repeat": 3}


def _reference(ref: dict, names: dict) -> str:
    """A reference to another resource ({"rid": ..., "rtype": ...}) as its name when it is known, else as "a <type>"."""
    rid = ref.get("rid")
    return names.get(rid) or f"a {str(ref.get('rtype') or 'resource').replace('_', ' ')}"


def _words(value, names: dict) -> str:
    """Any part of a button's configuration in plain words: strings with their underscores read as spaces, a recall by the name of what it
    recalls, a time slot as "from 17:00 ..." when it has a start time, and anything not known as its key and its words, so an unfamiliar shape still reads."""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return value.replace("_", " ")
    if isinstance(value, list):
        return "; ".join(_words(v, names) for v in value)
    if not isinstance(value, dict):
        return str(value)
    if set(value) == {"action"}:
        return _words(value["action"], names)
    if isinstance(value.get("recall"), dict) and "rid" in value["recall"]:
        return "recall " + _reference(value["recall"], names)
    if "rid" in value:
        return _reference(value, names)
    if set(value) == {"seconds"}:
        return f"{value['seconds']} seconds"
    if isinstance(value.get("slots"), list):
        slots = []
        for slot in value["slots"]:
            # a slot is an object with its actions and, for a timed one, its start time, or just the list of its actions
            doing = _words(slot.get("actions") or [] if isinstance(slot, dict) else slot, names)
            start = slot.get("start_time") if isinstance(slot, dict) else None
            # a slot that has a start time says when, and one that has none (a cycle of scenes) is only what it does
            slots.append(f"from {int(start.get('hour', 0)):02d}:{int(start.get('minute', 0)):02d} {doing}" if isinstance(start, dict) else doing)
        rest = {k: v for k, v in value.items() if k != "slots"}
        return ", ".join(slots + [f"{k.replace('_', ' ')} {_words(v, names)}" for k, v in rest.items()])
    return ", ".join(f"{k.replace('_', ' ')} {_words(v, names)}" for k, v in value.items())


def describe_events(button: dict, names: dict | None = None) -> list[dict]:
    """What one button does, in plain words, from its entry in a behaviour's configuration (the object under `buttons`, keyed by the
    button's id). Each part of it comes back as {"event", "label", "does"}: an event the bridge reports (a short press, a long press, while
    held) with what it does, and a setting that is not an event (such as the room it applies to) with the setting's words.
    `names` maps ids to names (scenes, rooms, zones) so a recall or a group is named, and one it does not know reads as "a scene"
    or "a recipe". The words are read from the configuration and nothing else is added to them."""
    names = names or {}
    out = []
    for key, value in sorted((button or {}).items(), key=lambda kv: _EVENT_ORDER.get(kv[0], 4)):
        if key.startswith("on_"):
            label = EVENT_WORDS.get(key) or key[3:].replace("_", " ").capitalize()
        elif key == "where":
            label, value = "Applies to", [(g.get("group") or g) for g in value or []]
        else:
            label = key.replace("_", " ").capitalize()
        out.append({"event": key, "label": label, "does": _words(value, names)})
    return out


class Bridge:
    """One bridge, reached at `host` with an application key from pair()."""

    def __init__(self, host: str, key: str, *, timeout: float = 8.0, transport: Transport | None = None,
                 insecure: bool = False):
        self.host, self._key, self.timeout = host, key, timeout
        self._send = _transport_for(transport, insecure)

    def __repr__(self) -> str:      # the key stays out of logs and tracebacks
        return f"Bridge({self.host!r})"

    def _call(self, method: str, path: str, body: dict | None = None) -> list:
        headers = {"hue-application-key": self._key}
        raw_body = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            raw_body = json.dumps(body).encode()
        try:
            status, raw = self._send(method, f"https://{self.host}/clip/v2/{path}", raw_body, headers, self.timeout)
        except OSError as e:
            reason = getattr(e, "reason", e)
            if isinstance(reason, ssl.SSLCertVerificationError):
                raise HueError(f"the bridge at {self.host} did not present a trusted Hue certificate. "
                               "If it is an older bridge with a self-signed certificate, make the "
                               "Bridge with insecure=True.") from None
            raise HueError(f"the bridge at {self.host} did not answer ({type(e).__name__})") from None
        said = _json(raw)
        errors = [e.get("description", "") for e in (said or {}).get("errors") or []] if isinstance(said, dict) else []
        if status == 403 or status == 401:
            raise HueError("the bridge does not accept this key; pair again")
        if status >= 300 or errors:
            raise HueError("; ".join(e for e in errors if e) or f"the bridge answered HTTP {status}")
        return (said or {}).get("data") or []

    def resources(self, rtype: str) -> list[dict]:
        """The bridge's own resources of one type ("light", "room", "zone", "scene", "device", ...)."""
        return self._call("GET", f"resource/{rtype}")

    # ---------------------------------------------------------------- reading

    def lights(self) -> list[dict]:
        reach = {c.get("owner", {}).get("rid"): c.get("status") == "connected"
                 for c in self.resources("zigbee_connectivity")}
        out = []
        for light in self.resources("light"):
            device = (light.get("owner") or {}).get("rid")
            out.append({
                "id": light["id"],
                "name": (light.get("metadata") or {}).get("name", ""),
                "archetype": (light.get("metadata") or {}).get("archetype", ""),
                "on": bool((light.get("on") or {}).get("on")),
                "brightness": (light.get("dimming") or {}).get("brightness"),
                "color": "color" in light,
                "temperature": "color_temperature" in light,
                "reachable": reach.get(device),
                "device": device,
            })
        return out

    def groups(self) -> list[dict]:
        """Rooms and zones. A room holds devices and a zone holds lights; both come back as the ids
        of their lights, with the grouped light that switches them all at once."""
        light_of_device: dict[str, list[str]] = {}
        for light in self.resources("light"):
            light_of_device.setdefault((light.get("owner") or {}).get("rid"), []).append(light["id"])
        out = []
        for kind in ("room", "zone"):
            for g in self.resources(kind):
                lights: list[str] = []
                for child in g.get("children") or []:
                    if child.get("rtype") == "light":
                        lights.append(child["rid"])
                    elif child.get("rtype") == "device":
                        lights += light_of_device.get(child["rid"], [])
                grouped = next((s["rid"] for s in g.get("services") or [] if s.get("rtype") == "grouped_light"), None)
                out.append({"id": g["id"], "kind": kind, "name": (g.get("metadata") or {}).get("name", ""),
                            "grouped_light": grouped, "lights": lights})
        return out

    def scenes(self) -> list[dict]:
        return [{"id": s["id"], "name": (s.get("metadata") or {}).get("name", ""),
                 "group": (s.get("group") or {}).get("rid"), "group_kind": (s.get("group") or {}).get("rtype")}
                for s in self.resources("scene")]

    def behaviors(self) -> list[dict]:
        """What the bridge's behaviour instances are set to do: the scripts behind a switch's buttons, a schedule or a routine.
        Each comes back with its `configuration` as the bridge holds it, the ids of the devices and buttons that configuration
        names, and whether it is enabled, so a caller can see what a button does before it changes it."""
        devices = {d["id"] for d in self.resources("device")}
        buttons = {b["id"] for b in self.resources("button")}
        out = []
        for b in self.resources("behavior_instance"):
            config = b.get("configuration") or {}
            named = _strings(config) | {(d.get("target") or {}).get("rid") for d in b.get("dependees") or []}
            out.append({"id": b["id"], "name": (b.get("metadata") or {}).get("name", ""),
                        "script_id": b.get("script_id", ""), "enabled": bool(b.get("enabled")),
                        "status": b.get("status", ""), "devices": sorted(named & devices),
                        "buttons": sorted(named & buttons), "configuration": config})
        return out

    def switches(self) -> list[dict]:
        """Every device that has buttons (a dimmer switch, a tap, a wall module), with each button's number and the
        behaviour instances whose configuration names it."""
        by_button: dict[str, list[dict]] = {}
        for b in self.behaviors():
            for rid in b["buttons"]:
                by_button.setdefault(rid, []).append({"id": b["id"], "name": b["name"], "enabled": b["enabled"]})
        owners: dict[str, list[dict]] = {}
        for btn in self.resources("button"):
            owners.setdefault((btn.get("owner") or {}).get("rid"), []).append(
                {"id": btn["id"], "control": (btn.get("metadata") or {}).get("control_id"),
                 "behaviors": by_button.get(btn["id"], [])})
        out = []
        for d in self.resources("device"):
            if d["id"] in owners:
                out.append({"id": d["id"], "name": (d.get("metadata") or {}).get("name", ""),
                            "product": (d.get("product_data") or {}).get("product_name", ""),
                            "buttons": sorted(owners[d["id"]], key=lambda x: (x["control"] is None, x["control"]))})
        return out

    def button_actions(self) -> dict[str, list[dict]]:
        """What each button that a behaviour configures does, in plain words, by the button's id: describe_events of its entry in the
        configuration, with the scenes, rooms and zones the bridge holds as the names."""
        names = {s["id"]: s["name"] for s in self.scenes()}
        names.update({g["id"]: g["name"] for g in self.groups()})
        out: dict[str, list[dict]] = {}
        for b in self.behaviors():
            for button_id, entry in ((b["configuration"].get("buttons") or {}).items()):
                if isinstance(entry, dict):
                    out[button_id] = describe_events(entry, names)
        return out

    def placement(self, ref: str) -> dict:
        """Where one light sits now: the room that holds its device (None when no room does) and the zones that hold the light."""
        light = self.light(ref)
        room = next((r["id"] for r in self.resources("room")
                     if any(c.get("rid") == light["device"] for c in r.get("children") or [])), None)
        zones = sorted(z["id"] for z in self.resources("zone")
                       if any(c.get("rid") == light["id"] for c in z.get("children") or []))
        return {"light": light["id"], "name": light["name"], "device": light["device"], "room": room, "zones": zones}

    # ---------------------------------------------------------------- finding by id or name

    @staticmethod
    def _one(items: list[dict], ref: str, what: str) -> dict:
        hit = [i for i in items if i["id"] == ref] or [i for i in items if i["name"].casefold() == ref.casefold()]
        if len(hit) == 1:
            return hit[0]
        names = ", ".join(sorted({i["name"] for i in items})) or "none"
        if not hit:
            raise HueError(f"no {what} called {ref!r} on the bridge (known: {names})")
        raise HueError(f"{len(hit)} {what}s are called {ref!r}; use the id")

    def light(self, ref: str) -> dict:
        return self._one(self.lights(), ref, "light")

    def group(self, ref: str) -> dict:
        return self._one(self.groups(), ref, "room or zone")

    # ---------------------------------------------------------------- changing

    def set_light(self, ref: str, *, on=None, brightness=None, color=None, kelvin=None, transition_ms=None) -> dict:
        """Change one light, by id or name. Brightness is 0 to 100 (0 switches it off), color is
        "#rrggbb", kelvin a white's temperature. Returns the light as it was found before."""
        light = self.light(ref)
        self._call("PUT", f"resource/light/{light['id']}", _state(on, brightness, color, kelvin, transition_ms))
        return light

    def set_group(self, ref: str, *, on=None, brightness=None, color=None, kelvin=None, transition_ms=None) -> dict:
        """Change every light of a room or zone at once, by id or name, through its grouped light."""
        group = self.group(ref)
        if not group["grouped_light"]:
            raise HueError(f"{group['name']} has no grouped light to switch")
        self._call("PUT", f"resource/grouped_light/{group['grouped_light']}",
                   _state(on, brightness, color, kelvin, transition_ms))
        return group

    def recall_scene(self, ref: str, group: str | None = None) -> dict:
        """Show a scene, by id or name. Scenes of the same name exist in several rooms, so `group`
        (a room or zone, by id or name) says whose is meant."""
        scenes = self.scenes()
        if group is not None:
            gid = self.group(group)["id"]
            scenes = [s for s in scenes if s["group"] == gid]
        scene = self._one(scenes, ref, "scene")
        self._call("PUT", f"resource/scene/{scene['id']}", {"recall": {"action": "active"}})
        return scene

    def identify(self, ref: str) -> dict:
        """Make one light blink, so a person can say which one it is."""
        light = self.light(ref)
        self._call("PUT", f"resource/light/{light['id']}", {"identify": {"action": "identify"}})
        return light

    def set_behavior(self, ref: str, configuration: dict) -> dict:
        """Replace a behaviour instance's configuration (what a switch button does), by id or name.

        The old configuration is read first and returned as `old`, so the change can be put back with a second call. The new one
        is read back and compared with what was sent. When the bridge did not keep it, the old one is sent again and a HueError says so."""
        found = self._one([{"id": b["id"], "name": b["name"]} for b in self.behaviors()], ref, "behaviour")
        path = f"resource/behavior_instance/{found['id']}"
        old = (self._call("GET", path) or [{}])[0].get("configuration") or {}
        self._call("PUT", path, {"configuration": configuration})
        new = (self._call("GET", path) or [{}])[0].get("configuration") or {}
        if not _holds(new, configuration):
            self._call("PUT", path, {"configuration": old})
            raise HueError(f"the bridge did not keep the new configuration of {found['name'] or found['id']}; the old one was sent back")
        return {"id": found["id"], "name": found["name"], "old": old, "new": new}

    def place_light(self, ref: str, *, room: str | None = None, zones: list[str] | None = None) -> dict:
        """Put one light in a room and in zones, by id or name. `room` moves the light's device out of the room that holds it and into
        this one (a device sits in one room). `zones` is the whole list of zones that should hold the light, so [] takes it out of
        every zone, and None leaves them alone. Returns `before` and `after`, each a placement(), so putting it back is a second call
        with the ids of `before`. When a step fails or the read-back differs, every step already taken is put back and a HueError says so."""
        before = self.placement(ref)
        light_id, device = before["light"], before["device"]
        rooms = {r["id"]: r for r in self.resources("room")}
        zone_rows = {z["id"]: z for z in self.resources("zone")}
        steps: list[tuple[str, str, list]] = []          # (kind, id, the children it held before)
        plan: list[tuple[str, str, list]] = []           # (kind, id, the children it should hold)
        if room is not None:
            target = self._one([{"id": r["id"], "name": (r.get("metadata") or {}).get("name", "")} for r in rooms.values()],
                               room, "room")["id"]
            if target != before["room"]:
                if before["room"]:
                    held = rooms[before["room"]].get("children") or []
                    plan.append(("room", before["room"], [c for c in held if c.get("rid") != device]))
                held = rooms[target].get("children") or []
                plan.append(("room", target, held + [{"rid": device, "rtype": "device"}]))
        if zones is not None:
            want = {self._one([{"id": z["id"], "name": (z.get("metadata") or {}).get("name", "")} for z in zone_rows.values()],
                              ref_, "zone")["id"] for ref_ in zones}
            for zid, z in zone_rows.items():
                held = z.get("children") or []
                has = any(c.get("rid") == light_id for c in held)
                if zid in want and not has:
                    plan.append(("zone", zid, held + [{"rid": light_id, "rtype": "light"}]))
                elif zid not in want and has:
                    plan.append(("zone", zid, [c for c in held if c.get("rid") != light_id]))
        held_before = {("room", i): (r.get("children") or []) for i, r in rooms.items()}
        held_before.update({("zone", i): (z.get("children") or []) for i, z in zone_rows.items()})

        def undo() -> None:
            for kind, rid, _ in reversed(steps):
                try:
                    self._call("PUT", f"resource/{kind}/{rid}", {"children": held_before[(kind, rid)]})
                except HueError:
                    pass

        try:
            for kind, rid, children in plan:
                self._call("PUT", f"resource/{kind}/{rid}", {"children": children})
                steps.append((kind, rid, children))
        except HueError as e:
            undo()
            raise HueError(f"{e}; what was already moved was put back") from None
        after = self.placement(light_id)
        wanted_room = before["room"] if room is None else target
        wanted_zones = before["zones"] if zones is None else sorted(want)
        if after["room"] != wanted_room or after["zones"] != wanted_zones:
            undo()
            raise HueError(f"the bridge did not keep the new placement of {before['name']}; what was moved was put back")
        return {"before": before, "after": after}
