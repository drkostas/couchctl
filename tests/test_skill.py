from couchctl.cli import main


def test_skill_installs_without_a_config(tmp_path, monkeypatch):
    monkeypatch.setenv("COUCHCTL_CONFIG", str(tmp_path / "missing.toml"))
    assert main(["skill", "--dir", str(tmp_path)]) == 0
    text = (tmp_path / "couchctl" / "SKILL.md").read_text()
    assert text.startswith("---\nname: couchctl\n")


def test_skill_says_what_to_do_when_sdb_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("COUCHCTL_CONFIG", str(tmp_path / "missing.toml"))
    assert main(["skill", "--dir", str(tmp_path)]) == 0
    text = (tmp_path / "couchctl" / "SKILL.md").read_text()
    # the catalogue names the symptom, says that sideload retries through a relay by itself, and
    # names the relay command for a person's own sdb commands
    assert "failed to connect to remote target" in text
    assert "starts a relay by itself" in text
    assert "couchctl relay <address>:26101" in text
    assert "-s 127.0.0.1:26102" in text


def test_skill_description_stays_short_and_names_what_it_controls(tmp_path, monkeypatch):
    # Claude Code lists every installed skill's description in a list of a fixed size, and a long
    # description pushes other skills out of it. The detail belongs in the body of the skill.
    monkeypatch.setenv("COUCHCTL_CONFIG", str(tmp_path / "missing.toml"))
    assert main(["skill", "--dir", str(tmp_path)]) == 0
    front = (tmp_path / "couchctl" / "SKILL.md").read_text().split("---\n")[1]
    line = next(item for item in front.splitlines() if item.startswith("description:"))
    description = line.split(":", 1)[1].strip()
    assert len(description) <= 450
    # A plain YAML value that holds a colon followed by a space is read as a mapping, so the skill would not load.
    assert ": " not in description
    for needed in ("Samsung", "Android TV", "Hue", "pair", "power", "remote"):
        assert needed in description
