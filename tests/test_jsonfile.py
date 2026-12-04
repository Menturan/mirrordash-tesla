import json
import os
import stat

from mirrordash_tesla import jsonfile


def test_save_then_load_round_trips(tmp_path):
    path = str(tmp_path / "a.json")
    assert jsonfile.save(path, {"x": 1}) is True
    assert jsonfile.load(path) == {"x": 1}
    assert not os.path.exists(path + ".tmp")


def test_load_gives_empty_dict_for_missing_broken_or_non_object(tmp_path):
    assert jsonfile.load(str(tmp_path / "missing.json")) == {}
    assert jsonfile.load(None) == {}
    broken = tmp_path / "broken.json"
    broken.write_text("{nope", encoding="utf-8")
    assert jsonfile.load(str(broken)) == {}
    listing = tmp_path / "list.json"
    listing.write_text("[1, 2]", encoding="utf-8")
    assert jsonfile.load(str(listing)) == {}


def test_save_without_a_path_does_nothing(tmp_path):
    assert jsonfile.save(None, {"x": 1}) is False


def test_every_file_is_readable_by_the_owner_only(tmp_path):
    path = tmp_path / "secret.json"
    assert jsonfile.save(str(path), {"t": 1}) is True
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_a_file_written_loosely_before_is_private_after_the_next_save(tmp_path):
    path = tmp_path / "old.json"
    path.write_text("{}")
    path.chmod(0o644)
    jsonfile.save(str(path), {"t": 1})
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_failed_write_leaves_the_old_file_intact(tmp_path, monkeypatch):
    path = str(tmp_path / "a.json")
    jsonfile.save(path, {"old": True})

    def broken_dump(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(json, "dump", broken_dump)
    assert jsonfile.save(path, {"new": True}) is False
    monkeypatch.undo()
    assert jsonfile.load(path) == {"old": True}


def test_unwritable_folder_returns_false(tmp_path):
    assert jsonfile.save(str(tmp_path / "no-such-dir" / "a.json"), {}) is False


def test_the_temp_file_is_synced_before_the_rename(tmp_path, monkeypatch):
    events = []
    real_fsync, real_replace = os.fsync, os.replace
    monkeypatch.setattr(os, "fsync", lambda fd: (events.append("fsync"), real_fsync(fd))[1])
    monkeypatch.setattr(os, "replace", lambda a, b: (events.append("replace"), real_replace(a, b))[1])
    assert jsonfile.save(str(tmp_path / "a.json"), {"x": 1}) is True
    assert events == ["fsync", "replace"]


def test_a_failing_fsync_returns_false_and_keeps_the_old_file(tmp_path, monkeypatch):
    path = str(tmp_path / "a.json")
    jsonfile.save(path, {"old": True})

    def broken(fd):
        raise OSError("io error")

    monkeypatch.setattr(os, "fsync", broken)
    assert jsonfile.save(path, {"new": True}) is False
    monkeypatch.undo()
    assert jsonfile.load(path) == {"old": True}


def test_a_leftover_temp_file_with_a_wider_mode_is_narrowed(tmp_path):
    path = tmp_path / "a.json"
    leftover = tmp_path / "a.json.tmp"
    leftover.write_text("{}", encoding="utf-8")
    os.chmod(leftover, 0o644)
    assert jsonfile.save(str(path), {"x": 1}) is True
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
