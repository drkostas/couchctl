"""Hue: pairing waits for the link button, reading summarises the bridge, changes reach the right resource."""
import json

import pytest

from couchctl import hue
from couchctl.cli import main

KEY = "test-application-key"


class FakeBridge:
    """A bridge's local API, answering the requests couchctl makes."""

    def __init__(self, presses_after: int = 0):
        self.calls: list[tuple[str, str, dict | None, dict]] = []
        self.presses_after = presses_after
        self.res = {
            "light": [
                {"id": "l1", "owner": {"rid": "d1"}, "metadata": {"name": "Desk lamp", "archetype": "classic_bulb"},
                 "on": {"on": True}, "dimming": {"brightness": 80.0}, "color": {}, "color_temperature": {}},
                {"id": "l2", "owner": {"rid": "d2"}, "metadata": {"name": "Plant plug", "archetype": "plug"},
                 "on": {"on": False}},
                {"id": "l3", "owner": {"rid": "d3"}, "metadata": {"name": "Strip", "archetype": "hue_lightstrip"},
                 "on": {"on": False}, "dimming": {"brightness": 10.0}, "color": {}},
            ],
            "zigbee_connectivity": [
                {"id": "z1", "owner": {"rid": "d1"}, "status": "connected"},
                {"id": "z2", "owner": {"rid": "d2"}, "status": "connectivity_issue"},
            ],
            "room": [{"id": "r1", "metadata": {"name": "Living room"},
                      "children": [{"rid": "d1", "rtype": "device"}, {"rid": "d2", "rtype": "device"}],
                      "services": [{"rid": "g1", "rtype": "grouped_light"}]}],
            "zone": [{"id": "zn1", "metadata": {"name": "Top lights"},
                      "children": [{"rid": "l3", "rtype": "light"}],
                      "services": [{"rid": "g2", "rtype": "grouped_light"}]}],
            "scene": [{"id": "s1", "metadata": {"name": "Relax"}, "group": {"rid": "r1", "rtype": "room"}},
                      {"id": "s2", "metadata": {"name": "Relax"}, "group": {"rid": "zn1", "rtype": "zone"}},
                      {"id": "s3", "metadata": {"name": "Read"}, "group": {"rid": "r1", "rtype": "room"}}],
        }

    def __call__(self, method, url, body, headers, timeout):
        sent = json.loads(body) if body else None
        self.calls.append((method, url, sent, headers))
        path = url.split("://", 1)[1].split("/", 1)[1]
        if path == "api" and method == "POST":
            if self.presses_after > 0:
                self.presses_after -= 1
                return 200, json.dumps([{"error": {"type": 101, "address": "", "description": "link button not pressed"}}]).encode()
            return 200, json.dumps([{"success": {"username": KEY, "clientkey": "CK"}}]).encode()
        if path == "api/0/config":
            return 200, json.dumps({"name": "Hue Bridge", "bridgeid": "001788FFFE000000", "modelid": "BSB002"}).encode()
        if headers.get("hue-application-key") != KEY:
            return 403, json.dumps({"errors": [{"description": "unauthorized user"}], "data": []}).encode()
        rtype = path.split("/")[3]
        if method == "GET":
            return 200, json.dumps({"errors": [], "data": self.res.get(rtype, [])}).encode()
        rid = path.split("/")[4]
        if not any(r["id"] == rid for r in self.res.get(rtype, [])) and rtype != "grouped_light":
            return 404, json.dumps({"errors": [{"description": "Not Found"}], "data": []}).encode()
        return 200, json.dumps({"errors": [], "data": [{"rid": rid, "rtype": rtype}]}).encode()

    def puts(self):
        return [(url.rsplit("/clip/v2/", 1)[1], body) for method, url, body, _ in self.calls if method == "PUT"]


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, s):
        self.now += s


def test_pair_waits_for_the_link_button_and_returns_the_key():
    bridge, clock = FakeBridge(presses_after=3), Clock()
    out = hue.pair("192.0.2.40", "app#test", transport=bridge, sleep=clock.sleep, clock=clock)
    assert out == {"outcome": "success", "key": KEY, "clientkey": "CK"}
    assert len(bridge.calls) == 4
    assert bridge.calls[0][2] == {"devicetype": "app#test", "generateclientkey": True}


def test_pair_says_the_button_was_not_pressed_when_time_runs_out():
    bridge, clock = FakeBridge(presses_after=999), Clock()
    out = hue.pair("192.0.2.40", transport=bridge, wait=10, every=2, sleep=clock.sleep, clock=clock)
    assert out["outcome"] == "refused"
    assert "link button" in out["why"] and "10 s" in out["why"]
    assert len(bridge.calls) == 6      # at 0, 2, 4, 6, 8 and 10 s


def test_pair_reports_a_bridge_that_does_not_answer():
    def down(*_a):
        raise ConnectionRefusedError()
    clock = Clock()
    out = hue.pair("192.0.2.40", transport=down, wait=4, every=2, sleep=clock.sleep, clock=clock)
    assert out == {"outcome": "failure", "why": "the bridge did not answer (ConnectionRefusedError)"}


def test_config_and_discover():
    bridge = FakeBridge()
    assert hue.config("192.0.2.40", transport=bridge)["modelid"] == "BSB002"

    def service(method, url, body, headers, timeout):
        assert url == hue.DISCOVERY_URL
        return 200, b'[{"id":"001788fffe000000","internalipaddress":"192.0.2.40","port":443}]'
    assert hue.discover(transport=service) == [{"id": "001788fffe000000", "host": "192.0.2.40"}]
    assert hue.discover(transport=lambda *a: (429, b"")) == []


def test_lights_are_summarised_with_reachability():
    lights = {x["name"]: x for x in hue.Bridge("192.0.2.40", KEY, transport=FakeBridge()).lights()}
    assert lights["Desk lamp"] == {"id": "l1", "name": "Desk lamp", "archetype": "classic_bulb", "on": True,
                                   "brightness": 80.0, "color": True, "temperature": True, "reachable": True,
                                   "device": "d1"}
    assert lights["Plant plug"]["brightness"] is None and lights["Plant plug"]["reachable"] is False
    assert lights["Strip"]["reachable"] is None      # the bridge said nothing about it


def test_groups_resolve_room_devices_and_zone_lights():
    groups = {g["name"]: g for g in hue.Bridge("192.0.2.40", KEY, transport=FakeBridge()).groups()}
    assert groups["Living room"] == {"id": "r1", "kind": "room", "name": "Living room", "grouped_light": "g1",
                                     "lights": ["l1", "l2"]}
    assert groups["Top lights"]["lights"] == ["l3"] and groups["Top lights"]["grouped_light"] == "g2"


def test_set_light_by_name_sends_one_put_to_that_light():
    fake = FakeBridge()
    hue.Bridge("192.0.2.40", KEY, transport=fake).set_light("desk LAMP", brightness=40, color="#ffffff")
    [(path, body)] = fake.puts()
    assert path == "resource/light/l1"
    assert body["on"] == {"on": True} and body["dimming"] == {"brightness": 40.0}
    assert body["color"]["xy"] == {"x": 0.3227, "y": 0.329}


def test_brightness_zero_switches_off_and_kelvin_is_clamped():
    fake = FakeBridge()
    b = hue.Bridge("192.0.2.40", KEY, transport=fake)
    b.set_light("l1", brightness=0)
    b.set_light("l1", kelvin=10000)
    assert fake.puts() == [("resource/light/l1", {"on": {"on": False}}),
                           ("resource/light/l1", {"color_temperature": {"mirek": 153}})]


def test_set_group_goes_through_its_grouped_light():
    fake = FakeBridge()
    hue.Bridge("192.0.2.40", KEY, transport=fake).set_group("Living room", on=False)
    assert fake.puts() == [("resource/grouped_light/g1", {"on": {"on": False}})]


def test_a_scene_name_shared_by_two_groups_needs_the_group():
    fake = FakeBridge()
    b = hue.Bridge("192.0.2.40", KEY, transport=fake)
    with pytest.raises(hue.HueError, match="use the id"):
        b.recall_scene("Relax")
    assert b.recall_scene("Relax", group="Top lights")["id"] == "s2"
    assert fake.puts() == [("resource/scene/s2", {"recall": {"action": "active"}})]


def test_unknown_names_and_a_refused_key_are_errors_in_words():
    with pytest.raises(hue.HueError, match="no light called 'Lamp' on the bridge"):
        hue.Bridge("192.0.2.40", KEY, transport=FakeBridge()).set_light("Lamp", on=True)
    with pytest.raises(hue.HueError, match="does not accept this key"):
        hue.Bridge("192.0.2.40", "wrong", transport=FakeBridge()).lights()
    with pytest.raises(ValueError, match="nothing to change"):
        hue.Bridge("192.0.2.40", KEY, transport=FakeBridge()).set_light("l1")


def test_the_key_stays_out_of_repr():
    assert KEY not in repr(hue.Bridge("192.0.2.40", KEY))


def test_hex_to_xy_matches_the_known_primaries():
    assert hue.hex_to_xy("#ff0000") == (0.7006, 0.2993)
    assert hue.hex_to_xy("#0f0") == (0.1724, 0.7468)
    with pytest.raises(ValueError):
        hue.hex_to_xy("red")


def test_cli_pairs_a_hue_device_and_keeps_the_key(tmp_path, monkeypatch, capsys):
    cfg = tmp_path / "config.toml"
    tokens = tmp_path / "tokens.json"
    cfg.write_text(f'token_file = "{tokens}"\n[devices.lights]\nkind = "hue"\nhost = "192.0.2.40"\n'
                   '[devices.tv]\nkind = "samsung"\nhost = "192.0.2.10"\n')
    fake = FakeBridge()
    monkeypatch.setattr(hue, "_https", fake)
    assert main(["--config", str(cfg), "pair", "lights"]) == 0
    assert json.loads(tokens.read_text()) == {"lights": KEY}
    assert KEY not in capsys.readouterr().out
    assert main(["--config", str(cfg), "hue", "lights", "lights"]) == 0
    assert "Desk lamp: on 80%" in capsys.readouterr().out
    assert main(["--config", str(cfg), "hue", "group", "lights", "Living room", "--off"]) == 0
    assert fake.puts()[-1] == ("resource/grouped_light/g1", {"on": {"on": False}})


def test_cli_state_leaves_a_bridge_out(tmp_path, monkeypatch, capsys):
    from couchctl import power
    cfg = tmp_path / "config.toml"
    cfg.write_text('[devices.lights]\nkind = "hue"\nhost = "192.0.2.40"\n')
    monkeypatch.setattr(power, "state", lambda *a, **k: pytest.fail("a bridge is not a screen"))
    assert main(["--config", str(cfg), "state"]) == 0


def test_discovery_is_verified_and_a_bridge_is_checked_against_the_hue_roots():
    import ssl
    assert hue._discovery_context().verify_mode == ssl.CERT_REQUIRED
    assert hue._discovery_context().check_hostname is True
    bridge = hue._bridge_context()
    assert bridge.verify_mode == ssl.CERT_REQUIRED
    assert bridge.check_hostname is False          # the certificate names the bridge id, not the address
    assert len(bridge.get_ca_certs()) == 2         # both Hue roots are trusted
    assert hue._insecure_context().verify_mode == ssl.CERT_NONE


def test_the_transport_is_chosen_by_url_and_the_insecure_opt_in():
    assert hue._context_for(hue.DISCOVERY_URL).check_hostname is True                  # discovery: full check
    assert hue._context_for("https://192.0.2.40/clip/v2/x").check_hostname is False    # a bridge: chain only
    assert hue._transport_for(None, False) is hue._https
    assert hue._transport_for(None, True) is hue._https_insecure
    mine = lambda *a: (200, b"[]")
    assert hue._transport_for(mine, True) is mine                                      # a caller's own transport wins


def test_reach_tells_untrusted_apart_from_unreachable_while_config_stays_empty():
    import ssl

    def cert_fail(*a):
        raise ssl.SSLCertVerificationError("certificate verify failed: unable to get local issuer certificate")

    def refused(*a):
        raise ConnectionRefusedError("connection refused")

    good = lambda *a: (200, b'{"bridgeid": "001788fffe000000", "modelid": "BSB002"}')  # noqa: E731

    # a certificate failure is named, never hidden as "offline"
    untrusted = hue.reach("192.0.2.40", transport=cert_fail)
    assert untrusted["ok"] is False and untrusted["reason"] == "untrusted"
    assert "certificate" in untrusted["why"]

    # an unreachable bridge is its own reason
    down = hue.reach("192.0.2.40", transport=refused)
    assert down["ok"] is False and down["reason"] == "unreachable"

    # a bridge that answers comes back ok with its config
    ok = hue.reach("192.0.2.40", transport=good)
    assert ok["ok"] is True and ok["config"]["bridgeid"] == "001788fffe000000"

    # config() keeps its contract: {} for BOTH failures, so its callers and their tests are untouched
    assert hue.config("192.0.2.40", transport=cert_fail) == {}
    assert hue.config("192.0.2.40", transport=refused) == {}


class SwitchBridge(FakeBridge):
    """The fake bridge with a wall switch, a second room and a second zone, and a bridge that keeps what it is sent."""

    def __init__(self):
        super().__init__()
        self.res["device"] = [
            {"id": "d1", "metadata": {"name": "Desk lamp"}, "product_data": {"product_name": "Hue color lamp"}},
            {"id": "d2", "metadata": {"name": "Plant plug"}, "product_data": {"product_name": "Hue smart plug"}},
            {"id": "d3", "metadata": {"name": "Strip"}, "product_data": {"product_name": "Hue lightstrip"}},
            {"id": "sw1", "metadata": {"name": "Hall switch"}, "product_data": {"product_name": "Hue dimmer switch"}},
        ]
        self.res["button"] = [{"id": "b2", "owner": {"rid": "sw1"}, "metadata": {"control_id": 2}},
                              {"id": "b1", "owner": {"rid": "sw1"}, "metadata": {"control_id": 1}}]
        self.res["behavior_instance"] = [{
            "id": "bi1", "script_id": "script-1", "enabled": True, "status": "running",
            "metadata": {"name": "Hall switch buttons"},
            "configuration": {"device": {"rid": "sw1", "rtype": "device"},
                              "buttons": {"b1": {"on_short_release": {"scene": "s1"}},
                                          "b2": {"on_short_release": {"scene": "s3"}}}},
            "dependees": [{"type": "ResourceDependee", "target": {"rid": "sw1", "rtype": "device"}, "level": "critical"}]}]
        self.res["room"].append({"id": "r2", "metadata": {"name": "Bedroom"}, "children": [],
                                 "services": [{"rid": "g3", "rtype": "grouped_light"}]})
        self.res["zone"].append({"id": "zn2", "metadata": {"name": "Reading"}, "children": [],
                                 "services": [{"rid": "g4", "rtype": "grouped_light"}]})
        self.ignore: set[str] = set()       # "kind/id" the bridge says yes to and does not keep
        self.refuse: set[str] = set()       # "kind/id" the bridge refuses

    def __call__(self, method, url, body, headers, timeout):
        out = super().__call__(method, url, body, headers, timeout)
        parts = url.split("/clip/v2/", 1)[-1].split("/")
        if len(parts) == 3 and parts[0] == "resource":
            _, rtype, rid = parts
            if method == "GET":
                rows = [r for r in self.res.get(rtype, []) if r["id"] == rid]
                return 200, json.dumps({"errors": [], "data": rows}).encode()
            if method == "PUT":
                key = f"{rtype}/{rid}"
                if key in self.refuse:
                    return 400, json.dumps({"errors": [{"description": "device is already in a room"}], "data": []}).encode()
                sent = json.loads(body) if body else {}
                row = next((r for r in self.res.get(rtype, []) if r["id"] == rid), None)
                if row is not None and key not in self.ignore:
                    for k in ("children", "configuration"):
                        if k in sent:
                            row[k] = sent[k]
        return out


def _bridge(fake):
    return hue.Bridge("192.0.2.40", KEY, transport=fake)


def test_switches_list_each_button_with_the_behaviours_that_name_it():
    b = _bridge(SwitchBridge())
    [behavior] = b.behaviors()
    assert behavior["devices"] == ["sw1"] and behavior["buttons"] == ["b1", "b2"] and behavior["enabled"] is True
    [switch] = b.switches()
    assert switch["name"] == "Hall switch" and switch["product"] == "Hue dimmer switch"
    assert [x["control"] for x in switch["buttons"]] == [1, 2]                 # in button order, however the bridge listed them
    assert switch["buttons"][0]["behaviors"] == [{"id": "bi1", "name": "Hall switch buttons", "enabled": True}]


DIMMER_BUTTONS = {          # the shapes a dimmer switch and a smart button report, with invented ids
    "b-on": {"on_short_release": {"time_based_extended": {
                 "repeat_timeout": {"seconds": 3}, "with_off": {"enabled": True},
                 "slots": [{"actions": [{"action": {"recall": {"rid": "sc-relax", "rtype": "scene"}}}], "start_time": {"hour": 17, "minute": 0}},
                           {"actions": [{"action": {"recall": {"rid": "rc-1", "rtype": "recipe"}}}], "start_time": {"hour": 23, "minute": 5}}]}},
             "on_long_press": {"action": "all_off"}},
    "b-dim": {"on_repeat": {"action": "dim_down"}},
}


def test_describe_events_reads_a_buttons_configuration_in_plain_words():
    names = {"sc-relax": "Relax", "room-1": "Hall"}
    assert hue.describe_events(DIMMER_BUTTONS["b-dim"]) == [{"event": "on_repeat", "label": "While held", "does": "dim down"}]
    short, long_ = hue.describe_events(DIMMER_BUTTONS["b-on"], names)
    assert short["label"] == "Short press" and long_ == {"event": "on_long_press", "label": "Long press", "does": "all off"}
    assert short["does"] == ("time based extended from 17:00 recall Relax, from 23:05 recall a recipe, "
                             "repeat timeout 3 seconds, with off enabled yes")                    # a name it knows, and "a recipe" for one it does not
    where = hue.describe_events({"on_long_press": {"action": "do_nothing"}, "where": [{"group": {"rid": "room-1", "rtype": "room"}}]}, names)
    assert where[0] == {"event": "where", "label": "Applies to", "does": "Hall"} and where[1]["does"] == "do nothing"


def test_describe_events_reads_a_button_in_the_same_order_whatever_order_it_was_stored_in():
    parts = {"on_repeat": {"action": "dim_up"}, "on_long_press": {"action": "all_off"}, "on_short_release": {"action": "do_nothing"}}
    backwards = dict(reversed(list(parts.items())))
    assert [p["label"] for p in hue.describe_events(parts)] == ["Short press", "Long press", "While held"]
    assert hue.describe_events(parts) == hue.describe_events(backwards)


def test_describe_events_does_not_invent_a_time_for_a_cycle_of_scenes():
    cycle = {"on_short_release": {"scene_cycle_extended": {"with_off": {"enabled": False}, "repeat_timeout": {"seconds": 3},
             "slots": [[{"action": {"recall": {"rid": "sc-a", "rtype": "scene"}}}], [{"action": {"recall": {"rid": "sc-b", "rtype": "scene"}}}]]}}}
    [short] = hue.describe_events(cycle, {"sc-a": "Bright", "sc-b": "Dimmed"})
    assert short["does"] == "scene cycle extended recall Bright, recall Dimmed, with off enabled no, repeat timeout 3 seconds"
    assert "from" not in short["does"]                                                           # no start time was given, so none is said


def test_describe_events_says_what_it_does_not_know_in_the_configurations_own_words():
    [new] = hue.describe_events({"on_initial_press": {"action": "something_new"}})
    assert new == {"event": "on_initial_press", "label": "Initial press", "does": "something new"}       # no meaning is made up for an event
    [dial] = hue.describe_events({"on_dial_turn": {"rotation": {"steps": 3}}})
    assert dial["label"] == "Dial turn" and dial["does"] == "rotation steps 3"
    assert hue.describe_events({}) == [] and hue.describe_events(None) == []


def test_button_actions_describes_every_button_a_behaviour_configures():
    out = _bridge(SwitchBridge()).button_actions()
    assert sorted(out) == ["b1", "b2"]
    assert out["b1"] == [{"event": "on_short_release", "label": "Short press", "does": "scene s1"}]


def test_set_behavior_returns_the_old_configuration_and_reads_the_new_one_back():
    fake = SwitchBridge()
    b = _bridge(fake)
    new = {"device": {"rid": "sw1", "rtype": "device"}, "buttons": {"b1": {"on_short_release": {"scene": "s3"}}}}
    out = b.set_behavior("Hall switch buttons", new)
    assert out["old"]["buttons"]["b1"] == {"on_short_release": {"scene": "s1"}}
    assert out["new"] == new and fake.res["behavior_instance"][0]["configuration"] == new
    b.set_behavior("bi1", out["old"])                                           # putting it back is the same call
    assert fake.res["behavior_instance"][0]["configuration"] == out["old"]


def test_set_behavior_sends_the_old_one_again_when_the_bridge_does_not_keep_the_new():
    fake = SwitchBridge()
    before = json.loads(json.dumps(fake.res["behavior_instance"][0]["configuration"]))
    fake.ignore.add("behavior_instance/bi1")
    with pytest.raises(hue.HueError, match="did not keep"):
        _bridge(fake).set_behavior("bi1", {"buttons": {}})
    sent = [body for path, body in fake.puts() if path == "resource/behavior_instance/bi1"]
    assert sent == [{"configuration": {"buttons": {}}}, {"configuration": before}]      # the change, then the old one back
    assert fake.res["behavior_instance"][0]["configuration"] == before


def test_place_light_moves_the_device_between_rooms_and_sets_the_zones():
    fake = SwitchBridge()
    b = _bridge(fake)
    assert b.placement("Desk lamp") == {"light": "l1", "name": "Desk lamp", "device": "d1", "room": "r1", "zones": []}
    out = b.place_light("Desk lamp", room="Bedroom", zones=["Reading", "Top lights"])
    assert out["before"]["room"] == "r1" and out["after"]["room"] == "r2" and out["after"]["zones"] == ["zn1", "zn2"]
    assert [c["rid"] for c in fake.res["room"][0]["children"]] == ["d2"]
    assert fake.res["room"][1]["children"] == [{"rid": "d1", "rtype": "device"}]
    puts = [p for p, _ in fake.puts()]
    assert puts.index("resource/room/r1") < puts.index("resource/room/r2")           # out of the old room before into the new
    # the placement it returned puts the light back
    b.place_light("Desk lamp", room=out["before"]["room"], zones=out["before"]["zones"])
    assert b.placement("Desk lamp") == out["before"]


def test_place_light_leaves_the_zones_alone_unless_asked_and_empties_them_with_a_list():
    fake = SwitchBridge()
    b = _bridge(fake)
    b.place_light("Strip", zones=["Reading"])
    assert b.placement("Strip")["zones"] == ["zn2"]
    before = len(fake.puts())
    b.place_light("Strip", room="Bedroom")                                           # zones None
    assert b.placement("Strip")["zones"] == ["zn2"] and b.placement("Strip")["room"] == "r2"
    b.place_light("Strip", zones=[])
    assert b.placement("Strip")["zones"] == [] and len(fake.puts()) > before
    n = len(fake.puts())
    b.place_light("Strip", room="Bedroom", zones=[])                                 # already there: nothing to send
    assert len(fake.puts()) == n


def test_place_light_puts_back_what_it_moved_when_a_step_fails_or_is_not_kept():
    fake = SwitchBridge()
    fake.refuse.add("room/r2")
    b = _bridge(fake)
    with pytest.raises(hue.HueError, match="put back"):
        b.place_light("Desk lamp", room="Bedroom")
    assert b.placement("Desk lamp")["room"] == "r1"                                  # r1 lost the device and got it back
    fake.refuse.clear()
    fake.ignore.add("room/r2")
    with pytest.raises(hue.HueError, match="did not keep"):
        b.place_light("Desk lamp", room="Bedroom")
    assert b.placement("Desk lamp")["room"] == "r1"
    with pytest.raises(hue.HueError, match="no room called"):
        b.place_light("Desk lamp", room="Garage")


def test_identify_makes_one_light_blink():
    fake = SwitchBridge()
    _bridge(fake).identify("Strip")
    assert fake.puts() == [("resource/light/l3", {"identify": {"action": "identify"}})]


def test_cli_lists_switches_blinks_a_light_and_places_it(tmp_path, monkeypatch, capsys):
    cfg = tmp_path / "config.toml"
    tokens = tmp_path / "tokens.json"
    tokens.write_text(json.dumps({"lights": KEY}))
    cfg.write_text(f'token_file = "{tokens}"\n[devices.lights]\nkind = "hue"\nhost = "192.0.2.40"\n')
    fake = SwitchBridge()
    monkeypatch.setattr(hue, "_https", fake)
    assert main(["--config", str(cfg), "hue", "switches", "lights"]) == 0
    out = capsys.readouterr().out
    assert "Hall switch (Hue dimmer switch)" in out and "button 1: Hall switch buttons" in out
    assert "    Short press: scene s1" in out and "    Short press: scene s3" in out        # and what each button does, under it
    assert main(["--config", str(cfg), "hue", "identify", "lights", "Strip"]) == 0
    assert "Strip is blinking" in capsys.readouterr().out
    assert main(["--config", str(cfg), "hue", "place", "lights", "Desk lamp", "--room", "Bedroom", "--zone", "Reading"]) == 0
    assert "room r1 to r2" in capsys.readouterr().out
    assert main(["--config", str(cfg), "hue", "place", "lights", "Desk lamp"]) == 2          # nothing to change is not a change
    assert main(["--config", str(cfg), "hue", "place", "lights", "Desk lamp", "--room", "Garage"]) == 1
    assert "no room called" in capsys.readouterr().err
