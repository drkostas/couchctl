"""Which ways a Samsung set can take a video sent to it from a phone or a computer.

A set that is on usually runs a receiver for each of three ways of sending a video, and each one
announces itself on its own port.

- Google Cast. A small web service on port 8008 describes the receiver at `/setup/eureka_info`.
- DLNA, an older home network standard. The set serves a UPnP device description at `/dmr` on
  port 9197, and it names the device type `MediaRenderer`.
- AirPlay. Something listens on TCP port 7000. A listening port says less than a description does,
  so the answer for AirPlay is that the port is open, not that a receiver was seen working.

Every answer is yes, no or unknown, and the three are told apart on purpose.

- Yes, the set answered as that kind of receiver.
- No, the set answered and it is not one: the port refused the connection, or the page was
  something else.
- Unknown, nothing was learned: the set did not answer, or the answer never came.

⚠️ A set that does not answer its own API port (8001) says nothing about what it can receive. A set
in standby usually leaves the network, so every one of its ports reads as closed, and closed is not
what it is. The receivers of such a set are unknown and never no, and the three ports are not even
asked. Callers that record a reading must keep the difference, or a sleeping set is written down as
unable to receive anything.

Nothing here wakes a set, plays anything or changes anything. Every question is a read.
"""
from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request
from typing import Optional

from . import samsung
from .config import Device

CAST_PORT = 8008
DLNA_PORT = 9197
AIRPLAY_PORT = 7000
#: the three ways, in the order they are told
KINDS = ("cast", "dlna", "airplay")
#: how long each question waits for the set
TIMEOUT = 3.0
#: what the set's own device description calls a DLNA receiver
MEDIA_RENDERER = b"urn:schemas-upnp-org:device:MediaRenderer"

#: True, False or None (the three answers of the module's note)
Answer = Optional[bool]


def tcp(host: str, port: int, timeout: float = TIMEOUT) -> Answer:
    """True when a connection to the port opens, False when the host refuses it, None when nothing says.

    A refusal means a machine answered and nothing listens there. A timeout, no route and a network
    that is not there are not refusals: they tell nothing about the port.
    """
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except ConnectionRefusedError:
        return False
    except OSError:
        return None


def _get(host: str, port: int, path: str, timeout: float) -> tuple[Answer, bytes]:
    """(whether the web service answered with a page, the page). (None, b"") when nothing is known.

    A page the service refuses to give (an HTTP error status) is False: the port answered and this
    is not there. A refused connection is False too. A timeout, a reset and the rest are None.
    """
    try:
        with urllib.request.urlopen(f"http://{host}:{port}{path}", timeout=timeout) as r:
            return True, r.read(65536)
    except urllib.error.HTTPError:
        return False, b""
    except urllib.error.URLError as e:
        # a refused connection arrives wrapped in a URLError, and it is the only one that is a no
        return (False, b"") if isinstance(e.reason, ConnectionRefusedError) else (None, b"")
    except OSError:
        return None, b""


def cast(host: str, port: int = CAST_PORT, timeout: float = TIMEOUT) -> Answer:
    """Whether a Google Cast receiver answers at `/setup/eureka_info` with a JSON description."""
    got, body = _get(host, port, "/setup/eureka_info", timeout)
    if got is not True:
        return got
    try:
        return isinstance(json.loads(body), dict)
    except ValueError:
        return False


def dlna(host: str, port: int = DLNA_PORT, timeout: float = TIMEOUT) -> Answer:
    """Whether a DLNA receiver describes itself at `/dmr` as a UPnP MediaRenderer."""
    got, body = _get(host, port, "/dmr", timeout)
    if got is not True:
        return got
    return MEDIA_RENDERER in body


def airplay(host: str, port: int = AIRPLAY_PORT, timeout: float = TIMEOUT) -> Answer:
    """Whether something listens on AirPlay's port. It is the port that is checked, not a receiver at work."""
    return tcp(host, port, timeout)


def receivers(dev: Device, timeout: float = TIMEOUT, *, cast_port: int = CAST_PORT,
              dlna_port: int = DLNA_PORT, airplay_port: int = AIRPLAY_PORT,
              gate_timeout: float = samsung.REACH_TIMEOUT) -> dict[str, Answer]:
    """{"cast": ..., "dlna": ..., "airplay": ...}, each True, False or None, for one Samsung set.

    The set must answer its own API port first. When it does not, all three are None and the three
    ports are not asked, for the reason in the module's note: a set that is not answering has told
    nothing about what it can receive.
    """
    if not samsung.reachable(dev.host, dev.api_port, gate_timeout):
        return {kind: None for kind in KINDS}
    return {
        "cast": cast(dev.host, cast_port, timeout),
        "dlna": dlna(dev.host, dlna_port, timeout),
        "airplay": airplay(dev.host, airplay_port, timeout),
    }
