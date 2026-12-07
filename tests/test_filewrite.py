"""filewrite: in-place writes, the edit guard, failure mapping, and the sync log (SPEC 8.2 rules 2 to 7)."""
from __future__ import annotations

import builtins
import os
import shutil

import pytest

from daybook import filewrite
from daybook.filewrite import SyncLog, file_hash, is_within, sha256_bytes, write_in_place

EM = chr(0x2014)
EN = chr(0x2013)


def birth_ns(st: os.stat_result) -> int:
    return getattr(st, "st_birthtime_ns", st.st_ctime_ns)


@pytest.fixture
def no_delete_or_rename(monkeypatch):
    """Fail the test if anything deletes, renames, moves, or replaces a file."""
    def refuse(name):
        def fn(*args, **kwargs):
            raise AssertionError(f"{name} must never be called by filewrite")
        return fn
    for mod, name in ((os, "remove"), (os, "unlink"), (os, "rename"), (os, "replace"), (os, "rmdir"),
                      (shutil, "move"), (shutil, "rmtree")):
        monkeypatch.setattr(mod, name, refuse(f"{mod.__name__}.{name}"))


def fake_open(monkeypatch, fail_modes, exc):
    """filewrite's open raises exc for the given modes; other modes use the real open."""
    real = builtins.open

    def opener(path, mode="r", *args, **kwargs):
        if mode in fail_modes:
            raise exc
        return real(path, mode, *args, **kwargs)
    monkeypatch.setattr(filewrite, "open", opener, raising=False)


def test_hash_helpers(tmp_path):
    p = tmp_path / "a.md"
    assert file_hash(p) is None
    p.write_bytes(b"hello")
    assert file_hash(p) == sha256_bytes(b"hello")


def test_create_uses_exclusive_create(tmp_path, no_delete_or_rename):
    p = tmp_path / "Quillstream_Notes.md"
    res = write_in_place(p, b"first", expected_hash=None, allow_create=True, guard_edits=True)
    assert (res.result, res.bytes, res.hash) == ("created", 5, sha256_bytes(b"first"))
    assert p.read_bytes() == b"first" and res.ok and not res.retry


def test_missing_file_without_create_and_missing_folder(tmp_path):
    p = tmp_path / "x.md"
    assert write_in_place(p, b"x", expected_hash=None, allow_create=False, guard_edits=False).result == "missing"
    assert not p.exists()
    gone = tmp_path / "no_such_folder" / "x.md"
    res = write_in_place(gone, b"x", expected_hash=None, allow_create=True, guard_edits=False)
    assert res.result == "unreachable" and res.retry
    assert not gone.parent.exists()                     # never creates folders


def test_identical_content_is_not_rewritten(tmp_path):
    p = tmp_path / "a.md"
    p.write_bytes(b"same")
    os.utime(p, ns=(1_000_000_000, 1_000_000_000))
    res = write_in_place(p, b"same", expected_hash=None, allow_create=True, guard_edits=True)
    assert res.result == "identical" and res.ok
    assert p.stat().st_mtime_ns == 1_000_000_000


def test_edit_guard(tmp_path):
    p = tmp_path / "a.md"
    p.write_bytes(b"not ours")
    res = write_in_place(p, b"app", expected_hash=None, allow_create=True, guard_edits=True)
    assert res.result == "exists" and p.read_bytes() == b"not ours"
    res = write_in_place(p, b"app", expected_hash=sha256_bytes(b"what we wrote"), allow_create=True,
                         guard_edits=True)
    assert res.result == "edited" and res.hash == sha256_bytes(b"not ours")
    assert p.read_bytes() == b"not ours"
    res = write_in_place(p, b"app", expected_hash=None, allow_create=True, guard_edits=False)
    assert res.result == "written" and p.read_bytes() == b"app"


def test_update_is_in_place_and_truncates(tmp_path, no_delete_or_rename):
    p = tmp_path / "a.md"
    write_in_place(p, b"a long first version\n" * 20, expected_hash=None, allow_create=True, guard_edits=True)
    before = os.stat(p)
    res = write_in_place(p, b"short", expected_hash=sha256_bytes(b"a long first version\n" * 20),
                         allow_create=True, guard_edits=True)
    after = os.stat(p)
    assert res.result == "written" and p.read_bytes() == b"short"
    assert after.st_ino == before.st_ino and birth_ns(after) == birth_ns(before)


def test_change_between_check_and_open_is_caught(tmp_path, monkeypatch):
    p = tmp_path / "a.md"
    p.write_bytes(b"edited by someone")
    # the first check saw the app's own bytes; the handle we write through sees the edit
    monkeypatch.setattr(filewrite, "file_hash", lambda path: sha256_bytes(b"ours"))
    res = write_in_place(p, b"new", expected_hash=sha256_bytes(b"ours"), allow_create=True, guard_edits=True)
    assert res.result == "edited" and p.read_bytes() == b"edited by someone"


@pytest.mark.parametrize("mode", ["rb", "r+b"])
def test_locked_file(tmp_path, monkeypatch, mode):
    p = tmp_path / "a.md"
    p.write_bytes(b"old")
    fake_open(monkeypatch, {mode}, PermissionError(13, "The process cannot access the file"))
    res = write_in_place(p, b"new", expected_hash=sha256_bytes(b"old"), allow_create=True, guard_edits=True)
    assert res.result == "locked" and res.retry and not res.ok


def test_create_race_and_other_errors(tmp_path, monkeypatch):
    p = tmp_path / "a.md"
    fake_open(monkeypatch, {"xb"}, FileExistsError(17, "exists"))
    assert write_in_place(p, b"x", expected_hash=None, allow_create=True, guard_edits=True).result == "exists"
    fake_open(monkeypatch, {"xb"}, OSError(28, "No space left on device"))
    res = write_in_place(p, b"x", expected_hash=None, allow_create=True, guard_edits=True)
    assert res.result == "error" and not res.retry and "No space" in res.detail
    err = OSError(0, "device not ready")
    err.winerror = 21
    assert filewrite.failure_result(p, err).result == "unreachable"


def test_is_within(tmp_path):
    root = tmp_path / "Vendors"
    (root / "Quillstream").mkdir(parents=True)
    assert is_within(root / "Quillstream" / "x.md", root)
    assert is_within(str(root).upper(), root)          # case-insensitive on Windows
    assert not is_within(tmp_path / "Daybook" / "x.md", root)
    assert not is_within(tmp_path / "VendorsOld", root)


def test_sync_log_lines(tmp_path, clock):
    logs = tmp_path / "logs"
    SyncLog(logs).log("write", tmp_path / "a.md", "written", 12, "abc", f"note {EM} with\ttab\nand line")
    SyncLog(logs).log("skip", None, "identical")
    lines = (logs / "sync_2026-11.log").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    fields = lines[0].split("\t")
    assert fields == ["2026-11-03T15:42:00", "write", "written", "12", "abc", str(tmp_path / "a.md"),
                      "note, with tab and line"]
    assert lines[1].split("\t")[1:5] == ["skip", "identical", "0", ""]
    assert EM not in lines[0] and EN not in lines[0]


def test_the_sync_log_rolls_over_at_its_cap(tmp_path, monkeypatch, clock):
    month = "2026-11"
    assert SyncLog.MAX_BYTES == 5_000_000
    monkeypatch.setattr(SyncLog, "MAX_BYTES", 200)
    for _ in range(20):
        SyncLog(tmp_path).log("write", "x", "written")
    assert (tmp_path / f"sync_{month}.log.1").is_file() and (tmp_path / f"sync_{month}.log").stat().st_size <= 400
    assert (tmp_path / f"sync_{month}.log.1").stat().st_size <= 200          # one rollover file, replaced each time
    assert sorted(p.name for p in tmp_path.iterdir()) == [f"sync_{month}.log", f"sync_{month}.log.1"]


def test_a_rollover_that_fails_still_writes_the_line(tmp_path, monkeypatch, clock):
    """The .1 file held open by a reader: the line still goes to the current log."""
    monkeypatch.setattr(SyncLog, "MAX_BYTES", 10)
    SyncLog(tmp_path).log("write", "x", "written")

    def held(*args):
        raise PermissionError(13, "The file is in use")
    monkeypatch.setattr(os, "replace", held)
    SyncLog(tmp_path).log("write", "y", "written")
    assert len((tmp_path / "sync_2026-11.log").read_text(encoding="utf-8").splitlines()) == 2
