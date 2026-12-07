"""Vendor notes files (SPEC 8.2, SPEC 15, CONTRACTS 9): every hard rule, against the fake Vendors root."""
from __future__ import annotations

import builtins
import os
import shutil
import time
from pathlib import Path

import pytest

from daybook import categories, filewrite, render_md
from daybook.filewrite import is_within, sha256_bytes
from daybook.vendor_sync import SKILL_PATTERNS, allowed_name, conflict_copies

DAY = "2026-11-03"
PAST = "2026-10-28"
EM = chr(0x2014)
EN = chr(0x2013)


def up(bid, body, parent=None, pos=1.0, base=None, **fields):
    block = {"id": bid, "parent_id": parent, "position": pos, "body": body, "private": False,
             "collapsed": False, "task_ref": None, "conflict_of": None}
    block.update(fields)
    return {"op": "upsert", "base": base, "block": block}


def snapshot(root: Path) -> dict:
    """Every path under root: folders by name, files with size and modified time.

    (A folder's own mtime moves whenever an entry is added to it, which the names already show.)
    """
    out = {}
    for p in sorted(root.rglob("*")):
        st = p.stat()
        out[str(p.relative_to(root))] = ("dir",) if p.is_dir() else ("file", st.st_size, st.st_mtime_ns)
    return out


def birth_ns(st: os.stat_result) -> int:
    return getattr(st, "st_birthtime_ns", st.st_ctime_ns)


def move_folder(src: Path, dst: Path) -> None:
    """os.rename, retried for up to 3 s: right after the app writes a notes file, a virus scanner
    may still hold it open, and Windows then refuses to rename its folder (access denied)."""
    deadline = time.monotonic() + 3
    while True:
        try:
            os.rename(src, dst)
            return
        except PermissionError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.05)


@pytest.fixture
def root(ctx) -> Path:
    return Path(ctx.settings.get("vendors_root"))


@pytest.fixture
def cats(ctx):
    categories.rescan_vendors(ctx)
    return {c["name"]: c["id"] for c in categories.list_categories(ctx)}


@pytest.fixture
def sync(ctx):
    return ctx.sync


@pytest.fixture
def val(cats):
    return cats["Quillstream"]


@pytest.fixture
def notes(root) -> Path:
    return root / "Quillstream" / "Quillstream_Notes.md"


def note(store, bid, body, day=DAY, **fields):
    pos = fields.pop("pos", None) or (len(store.get_day(day)["blocks"]) + 1.0)
    return store.apply_ops(day, [up(bid, body, pos=pos, **fields)], "w1")


# ---------------------------------------------------------------------------
# SPEC 15 vendor sync list
# ---------------------------------------------------------------------------

def test_in_place_update_keeps_file_id_and_creation_time(store, sync, val, notes, clock):
    note(store, "a", "@Quillstream first note")
    assert sync.sync_one(val) == {"result": "created", "status": "ok", "retry": False, "detail": None}
    before = os.stat(notes)
    clock.advance(minutes=5)
    note(store, "b", "@Quillstream second note")
    assert sync.sync_one(val)["result"] == "written"
    after = os.stat(notes)
    assert after.st_ino == before.st_ino and after.st_ino != 0
    assert birth_ns(after) == birth_ns(before)
    assert "second note" in notes.read_text(encoding="utf-8")


def test_identical_content_is_not_rewritten_and_the_skip_is_logged(ctx, store, sync, val, notes, clock):
    note(store, "a", "@Quillstream first note")
    sync.sync_one(val)
    mtime = notes.stat().st_mtime_ns
    clock.advance(hours=1)
    out = sync.sync_one(val)
    assert (out["result"], out["status"]) == ("identical", "ok")
    assert notes.stat().st_mtime_ns == mtime
    last = sync.status()["events"][0]
    assert (last["action"], last["result"], last["name"]) == ("skip", "identical", "Quillstream")
    log_text = (Path(ctx.profile.logs_dir) / "sync_2026-11.log").read_text(encoding="utf-8")
    assert "\tskip\tidentical\t" in log_text


def test_no_file_for_a_vendor_whose_only_content_is_private(store, sync, val, notes):
    store.apply_ops(DAY, [up("p", "@Quillstream pricing worry", private=True), up("c", "child of private", "p"),
                          up("t", "[ ] private ask @Quillstream", pos=2.0, private=True)], "w1")
    upd = store.add_task_update("t")                         # an update on a private task is private too
    store.apply_ops(DAY, [up(upd["id"], "update text", base=upd["updated_at"], task_ref="t",
                             position=upd["position"])], "w1")
    out = sync.sync_one(val)
    assert (out["result"], out["status"]) == ("empty", "none")
    assert not notes.exists()
    assert sync.plan(val)["reason"] == "Nothing to write yet"


def test_external_edit_pauses_and_overwrite_restores_the_app_version(store, sync, val, notes):
    note(store, "a", "@Quillstream first note")
    sync.sync_one(val)
    app_version = notes.read_bytes()
    notes.write_text("my own edit\n", encoding="utf-8")
    note(store, "b", "@Quillstream second note")
    out = sync.sync_one(val)
    assert (out["result"], out["status"]) == ("edited", "paused_edited")
    assert notes.read_text(encoding="utf-8") == "my own edit\n"
    assert sync.vendor_status(val)["status"] == "paused_edited"
    assert sync.status()["global"] == "paused"
    note(store, "c", "@Quillstream third note")                  # later changes stay paused
    assert sync.sync_one(val)["status"] == "paused_edited"
    ino = os.stat(notes).st_ino
    restored = sync.overwrite(val)
    assert restored["status"] == "ok" and restored["detail"] is None
    text = notes.read_text(encoding="utf-8")
    assert text.startswith("# Quillstream notes") and "third note" in text and app_version != notes.read_bytes()
    assert os.stat(notes).st_ino == ino
    assert sync.sync_one(val)["result"] == "identical"


def test_pre_existing_notes_file_pauses(store, sync, val, notes):
    notes.write_text("# Notes I keep by hand\n", encoding="utf-8")
    note(store, "a", "@Quillstream first note")
    out = sync.sync_one(val)
    assert (out["result"], out["status"]) == ("exists", "paused_exists")
    assert notes.read_text(encoding="utf-8") == "# Notes I keep by hand\n"
    assert "not written by the app" in sync.vendor_status(val)["detail"]
    assert sync.plan(val)["action"] == "pause"
    assert sync.overwrite(val)["status"] == "ok"
    assert notes.read_text(encoding="utf-8").startswith("# Quillstream notes")


@pytest.mark.parametrize("copy", ["Quillstream_Notes-LAPTOP.md", "Quillstream_Notes (1).md", "quillstream_notes-x.MD"])
def test_conflict_copy_pauses_and_resume_continues_after_removal(store, sync, val, notes, copy):
    note(store, "a", "@Quillstream first note")
    sync.sync_one(val)
    before = notes.read_bytes()
    (notes.parent / copy).write_text("conflict copy\n", encoding="utf-8")
    note(store, "b", "@Quillstream second note")
    out = sync.sync_one(val)
    assert (out["result"], out["status"]) == ("conflict", "paused_conflict")
    assert copy in out["detail"] and notes.read_bytes() == before
    assert sync.resume(val)["status"] == "paused_conflict"       # still there
    assert sync.overwrite(val)["status"] == "paused_conflict"    # overwrite does not skip rule 5
    (notes.parent / copy).unlink()
    assert sync.resume(val)["status"] == "ok"
    assert "second note" in notes.read_text(encoding="utf-8")


def test_conflict_copy_names():
    names = ["Quillstream_Notes.md", "Quillstream_Notes-LAPTOP-7Q2.md", "Quillstream_Notes (2).md", "Quillstream_Notes2.md",
             "Quillstream_Notes (x).md", "Quillstream_Brief_2026-10-01.md", "Other_Notes-PC.md"]
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        for n in names:
            (Path(d) / n).write_text("x", encoding="utf-8")
        assert conflict_copies(d, "Quillstream_Notes.md") == ["Quillstream_Notes (2).md", "Quillstream_Notes-LAPTOP-7Q2.md"]


def test_no_other_file_changes_and_nothing_at_the_root(store, sync, cats, root):
    before = snapshot(root)
    root_mtime = root.stat().st_mtime_ns
    note(store, "a", "@Quillstream first note")
    note(store, "b", "## @Kestrelware call", pos=5.0, private=True)
    for cid in cats.values():
        sync.sync_one(cid)
    sync.reconcile_all()
    after = snapshot(root)
    changed = {k for k in set(before) | set(after) if before.get(k) != after.get(k)}
    assert changed == {os.path.join("Quillstream", "Quillstream_Notes.md")}
    assert sorted(p.name for p in root.iterdir()) == ["Kestrelware", "Mossgate (Talmere)", "Quillstream"]
    assert root.stat().st_mtime_ns == root_mtime               # nothing added or removed at the root
    assert not (root / "Kestrelware" / "Kestrelware_Notes.md").exists()
    assert not (root / "Mossgate (Talmere)" / "Mossgate_Notes.md").exists()


def test_no_content_free_file_is_created_after_the_app_file_is_gone(store, sync, val, notes):
    note(store, "a", "@Quillstream first note")
    sync.sync_one(val)
    a = store.get_block("a")
    store.apply_ops(DAY, [up("a", a["body"], base=a["updated_at"], private=True)], "w1")
    sync.sync_one(val)                       # rewritten without the note
    assert "first note" not in notes.read_text(encoding="utf-8")
    notes.unlink()                           # the user deletes the content-free file
    assert sync.reconcile_all()["written"] == 0          # every launch
    assert not notes.exists()
    assert sync.vendor_status(val)["status"] == "none"
    assert (sync.plan(val)["action"], sync.plan(val)["reason"]) == ("skip", "Nothing to write yet")
    sync.set_mode("dry_run")
    assert sync.sync_one(val)["status"] == "none"
    sync.set_mode("live")
    note(store, "b", "@Quillstream something to say again")
    assert sync.sync_one(val)["result"] == "created"     # real content creates it again
    assert "something to say again" in notes.read_text(encoding="utf-8")


def test_a_remap_with_nothing_to_say_creates_no_file(ctx, store, sync, val, root):
    note(store, "a", "@Quillstream first note")
    sync.sync_one(val)
    store.apply_ops(DAY, [{"op": "delete", "id": "a", "base": store.get_block("a")["updated_at"]}], "w1")
    sync.sync_one(val)
    (root / "Quillstream 2").mkdir()
    categories.remap_folder(ctx, val, str(root / "Quillstream 2"))
    assert sync.sync_one(val)["status"] == "none"
    assert list((root / "Quillstream 2").iterdir()) == []


def test_renamed_vendor_folder_keeps_syncing_after_a_rescan(ctx, store, sync, val, root):
    note(store, "a", "@Quillstream first note")
    sync.sync_one(val)
    move_folder(root / "Quillstream", root / "Quillstream (Osprey)")
    categories.rescan_vendors(ctx)                  # startup or Rescan
    categories.remap_folder(ctx, val, str(root / "Quillstream (Osprey)"))
    note(store, "b", "@Quillstream second note")
    assert sync.sync_one(val)["status"] == "ok"
    assert "second note" in (root / "Quillstream (Osprey)" / "Quillstream_Notes.md").read_text(encoding="utf-8")


def test_the_apps_own_file_in_a_remapped_folder_is_not_paused(ctx, store, sync, val, root):
    note(store, "a", "@Quillstream first note")
    sync.sync_one(val)
    move_folder(root / "Quillstream", root / "Quillstream Inc")
    categories.remap_folder(ctx, val, str(root / "Quillstream Inc"))      # no rescan in between
    note(store, "b", "@Quillstream second note")
    out = sync.sync_one(val)
    assert (out["result"], out["status"]) == ("written", "ok")
    hand = root / "Kestrelware" / "Quillstream_Notes.md"                       # a file the app never wrote
    hand.write_text("# kept by hand\n", encoding="utf-8")
    with ctx.db.tx() as c:
        c.execute("UPDATE categories SET folder_path=?, folder_name='Kestrelware' WHERE id=?", (str(root / "Kestrelware"), val))
    note(store, "c", "@Quillstream third note")
    assert sync.sync_one(val)["status"] == "paused_exists"
    assert hand.read_text(encoding="utf-8") == "# kept by hand\n"


def test_a_remapped_vendor_stops_showing_folder_missing(ctx, store, sync, val, root):
    """Gm1: after a successful Remap the vendor kept saying folder_missing (beside the new
    folder's path) until its next write about 10 s later. A stored folder_missing whose folder
    is fine again reads pending while a sync job is queued for the vendor, else none."""
    note(store, "a", "@Quillstream first note")
    sync.sync_one(val)
    move_folder(root / "Quillstream", root / "Quillstream Inc")
    assert sync.sync_one(val)["status"] == "folder_missing"
    assert sync.vendor_status(val)["status"] == "folder_missing"       # true: the folder is gone (no rescan yet)
    categories.remap_folder(ctx, val, str(root / "Quillstream Inc"))
    vs = sync.vendor_status(val)
    assert (vs["status"], vs["detail"]) == ("none", None)
    assert vs["path"] == str(root / "Quillstream Inc" / "Quillstream_Notes.md")
    assert sync.status()["global"] == "ok"
    ctx.jobs = FakeJobs(pending=[f"sync:{val}"])                        # the job the Remap queued
    try:
        assert sync.vendor_status(val)["status"] == "pending"
        assert sync.status()["global"] == "pending"
    finally:
        ctx.jobs = None
    assert sync.sync_one(val)["status"] == "ok" and sync.vendor_status(val)["status"] == "ok"
    # a folder that was flagged missing and is back (Rescan clears the flag) reads the same way
    move_folder(root / "Quillstream Inc", root / "_parked")
    categories.rescan_vendors(ctx)
    assert sync.sync_one(val)["status"] == "folder_missing"
    assert sync.vendor_status(val)["status"] == "folder_missing"
    move_folder(root / "_parked", root / "Quillstream Inc")
    assert categories.rescan_vendors(ctx)["restored"] == ["Quillstream"]
    assert sync.vendor_status(val)["status"] == "none"
    # remapped while its stored status was ok (no write in between): the path names the new folder
    assert sync.sync_one(val)["status"] == "ok"
    move_folder(root / "Quillstream Inc", root / "Quillstream 2")
    categories.remap_folder(ctx, val, str(root / "Quillstream 2"))
    vs = sync.vendor_status(val)
    assert (vs["status"], vs["path"]) == ("ok", str(root / "Quillstream 2" / "Quillstream_Notes.md"))


def test_deleted_task_text_leaves_the_file_even_with_an_update(store, sync, val, notes):
    store.apply_ops(DAY, [up("t", "[ ] ask about a 60k ceiling @Quillstream")], "w1")
    upd = store.add_task_update("t")
    store.apply_ops(DAY, [up(upd["id"], "rep answered by phone", base=upd["updated_at"], task_ref="t",
                             position=upd["position"])], "w1")
    sync.sync_one(val)
    assert "Update on: ask about a 60k ceiling" in notes.read_text(encoding="utf-8")
    t = store.get_block("t")
    store.apply_ops(DAY, [{"op": "delete", "id": "t", "base": t["updated_at"]}], "w1")
    assert store.get_block(upd["id"])["ref_task"] is None
    sync.sync_one(val)
    text = notes.read_text(encoding="utf-8")
    assert "60k ceiling" not in text and "- rep answered by phone" in text
    store.restore_block("t")
    sync.sync_one(val)
    assert "Update on: ask about a 60k ceiling" in notes.read_text(encoding="utf-8")


def test_as_of_is_the_last_change_when_sync_was_off(store, sync, val, notes, clock):
    note(store, "a", "@Quillstream first note")
    sync.sync_one(val)
    sync.set_mode("off")
    clock.set(clock.now.replace(hour=16, minute=5))
    note(store, "b", "@Quillstream second note")       # last content change, 4:05 PM
    clock.set(clock.now.replace(day=10, hour=9, minute=0))
    sync.set_mode("live")                           # reconciles inline (no jobs in tests)
    assert "As of Nov 3, 2026, 4:05 PM." in notes.read_text(encoding="utf-8")


def test_as_of_for_a_first_file_is_its_last_change(ctx, store, sync, root, clock):
    categories.seed_topics(ctx)
    clock.set(clock.now.replace(month=10, day=28, hour=9, minute=15))
    store.apply_ops(PAST, [up("a", "@Helpdesk intake form")], "w1")
    clock.set(clock.now.replace(month=11, day=3, hour=15, minute=42))
    (root / "Helpdesk").mkdir()
    assert categories.rescan_vendors(ctx)["converted"] == ["Helpdesk"]
    cid = store.category_id_for("Helpdesk")
    assert ctx.sync.sync_one(cid)["result"] == "created"
    text = (root / "Helpdesk" / "Helpdesk_Notes.md").read_text(encoding="utf-8")
    assert "As of Oct 28, 2026, 9:15 AM." in text


def test_repeated_and_off_skips_reach_the_sync_log(ctx, store, sync, cats, val):
    log = Path(ctx.profile.logs_dir) / "sync_2026-11.log"
    hyl = cats["Kestrelware"]
    sync.sync_one(hyl)                              # first "Nothing to write yet": logged today
    before = len(log.read_text(encoding="utf-8").splitlines())
    events = len(sync.events(100))
    sync.sync_one(hyl)                              # the same skip again
    sync.set_mode("off")
    note(store, "a", "@Quillstream note while sync is off")
    sync.sync_one(val)                              # skipped: sync is off
    ctx.settings.set("sync_mode", "live")           # (set_mode would reconcile every vendor)
    categories.update_category(ctx, val, {"sync_enabled": False})
    sync.sync_one(val)                              # skipped: sync is off for the vendor
    lines = log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == before + 3
    assert [line.split("\t")[1:3] for line in lines[-3:]] == [["skip", "empty"], ["skip", "off"], ["skip", "off"]]
    assert len(sync.events(100)) == events          # the last-20 list is not flooded


def test_vendor_folder_deleted_after_mapping_is_never_recreated(ctx, store, sync, cats, root):
    shutil.rmtree(root / "Kestrelware")
    note(store, "a", "@Kestrelware population basis")
    out = sync.sync_one(cats["Kestrelware"])
    assert (out["result"], out["status"], out["retry"]) == ("missing", "folder_missing", False)
    assert not (root / "Kestrelware").exists()
    categories.rescan_vendors(ctx)                             # flags it; still nothing on disk
    assert sync.sync_one(cats["Kestrelware"])["status"] == "folder_missing"
    assert sync.vendor_status(cats["Kestrelware"])["status"] == "folder_missing"
    assert not (root / "Kestrelware").exists()
    assert sync.status()["global"] == "error"


def test_dry_run_writes_nothing_and_lists_planned_writes(store, sync, val, cats, root, notes):
    sync.set_mode("dry_run")
    before = snapshot(root)
    note(store, "a", "@Quillstream first note")
    out = sync.sync_one(val)
    assert (out["result"], out["status"]) == ("planned", "planned")
    assert "Would create Quillstream_Notes.md" in out["detail"]
    items = {i["name"]: i for i in sync.planned_writes()}
    assert set(items) == {"Kestrelware", "Mossgate", "Quillstream"}
    item = items["Quillstream"]
    assert item["action"] == "create" and item["bytes"] > 100 and item["path"] == str(notes)
    assert item["reason"] == "First notes for this vendor"
    assert set(item) == {"category_id", "name", "path", "bytes", "reason", "action"}
    assert (items["Kestrelware"]["action"], items["Kestrelware"]["reason"]) == ("skip", "Nothing to write yet")
    assert sync.reconcile_all()["planned"] == 1
    assert sync.status()["global"] == "dry_run"
    assert snapshot(root) == before


# ---------------------------------------------------------------------------
# Planned writes preview: each vendor's plan is reused until something it depends on changes (H1)
# ---------------------------------------------------------------------------

def counting_renders(monkeypatch) -> list:
    """Names of the categories render_md.render_category renders from now on."""
    seen = []
    real = render_md.render_category

    def counting(content, **kwargs):
        seen.append(content["category"]["name"])
        return real(content, **kwargs)
    monkeypatch.setattr(render_md, "render_category", counting)
    return seen


def age(*paths) -> None:
    """Set modified times an hour back: what a folder looks like long after its last change."""
    old = time.time_ns() - 3600 * 10**9
    for p in paths:
        os.utime(p, ns=(old, old))


def test_planned_writes_render_each_vendor_once_until_it_changes(monkeypatch, store, sync, cats, val, root):
    """The preview rendered every vendor's file on every call (seconds on a real profile)."""
    age(*root.iterdir())                                           # the folders were made a moment ago
    sync.set_mode("dry_run")
    note(store, "a", "@Quillstream first note")
    note(store, "h", "@Kestrelware population basis")
    rendered = counting_renders(monkeypatch)
    first = sync.planned_writes()
    assert [i["name"] for i in first] == ["Kestrelware", "Mossgate", "Quillstream"] and sorted(rendered) == ["Kestrelware", "Quillstream"]
    rendered.clear()
    assert sync.planned_writes() == first and sync.plan(val) == first[-1]
    assert rendered == []                                          # nothing changed: nothing rendered again
    note(store, "b", "@Quillstream second note")                      # a change to that vendor
    second = sync.planned_writes()
    assert rendered == ["Quillstream"]                                # only that vendor renders again
    assert second[-1]["bytes"] > first[-1]["bytes"] and second[:2] == first[:2]
    sync.set_mode("live")                                          # a mode change starts over (and reconciles)
    rendered.clear()
    third = sync.planned_writes()
    assert sorted(rendered) == ["Kestrelware", "Quillstream"]
    assert [(i["action"], i["reason"]) for i in third] == [("skip", "No change"), ("skip", "Nothing to write yet"),
                                                           ("skip", "No change")]


def test_a_reused_plan_never_hides_a_change(ctx, store, sync, val, root, notes, clock):
    """Correctness first: the file, the folder, settings, the date, and the category each make
    the preview compute that vendor's plan again."""
    note(store, "a", "@Quillstream first note")
    note(store, "t", "[x] confirm scope @Quillstream")                 # closed today: in the file for 90 days
    sync.sync_one(val)
    app_version = notes.read_bytes()

    def plan():
        out = sync.plan(val)
        assert [i for i in sync.planned_writes() if i["category_id"] == val] == [out]
        return out
    assert (plan()["action"], plan()["reason"]) == ("skip", "No change")
    size = plan()["bytes"]
    notes.write_text("my own edit\n", encoding="utf-8")            # the file
    assert (plan()["action"], plan()["reason"]) == ("pause", "Edited outside the app")
    notes.write_bytes(app_version)
    assert plan()["reason"] == "No change"
    copy = root / "Quillstream" / "Quillstream_Notes-LAPTOP.md"           # the folder: a OneDrive conflict copy
    copy.write_text("copy\n", encoding="utf-8")
    assert plan()["action"] == "pause" and "Quillstream_Notes-LAPTOP.md" in plan()["reason"]
    copy.unlink()
    assert plan()["reason"] == "No change"
    ctx.settings.set("user_name", "Another Person")                # settings
    assert (plan()["action"], plan()["bytes"]) == ("update", size + 1)
    ctx.settings.set("user_name", "Dana Whitlock")
    assert plan()["reason"] == "No change"
    clock.advance(days=91)                                         # the date: the closed task ages out
    assert plan()["action"] == "update" and plan()["bytes"] < size
    clock.advance(days=-91)
    assert plan()["reason"] == "No change"
    categories.update_category(ctx, val, {"sync_enabled": False})  # the category
    assert plan()["reason"] == "Sync is off for this vendor"
    categories.update_category(ctx, val, {"sync_enabled": True})
    assert plan()["reason"] == "No change"
    categories.update_category(ctx, val, {"name": "Quillstream Inc"})
    assert plan()["action"] == "update" and plan()["name"] == "Quillstream Inc"
    ctx.settings.set("vendors_root", str(root.parent / "Offline drive"))   # the Vendors folder
    assert plan()["reason"] == "Vendors folder not reachable"
    ctx.settings.set("vendors_root", str(root))
    assert plan()["action"] == "update"
    shutil.rmtree(root / "Quillstream")                               # the vendor folder
    assert plan()["reason"] == "Folder missing"


def test_two_changes_in_one_clock_tick_never_leave_a_stale_plan(store, sync, val, root, notes):
    """A change stamps the folder's or the file's modified time from a clock that moves every few
    milliseconds, so a conflict copy that comes and goes within one tick leaves the folder's time
    as it was (a flaky run of the test above). A plan keyed on a time that fresh is not reused."""
    note(store, "a", "@Quillstream first note")
    sync.sync_one(val)
    folder = root / "Quillstream"
    tick = time.time_ns() + 10 * 10**9                             # a time the clock has not left yet
    age(notes)
    copy = folder / "Quillstream_Notes-LAPTOP.md"
    copy.write_text("copy\n", encoding="utf-8")
    os.utime(folder, ns=(tick, tick))
    assert sync.plan(val)["action"] == "pause"
    copy.unlink()
    os.utime(folder, ns=(tick, tick))                              # gone in the same tick
    assert sync.plan(val)["reason"] == "No change"
    age(folder)
    data = notes.read_bytes()
    os.utime(notes, ns=(tick, tick))                               # the app's own write, this tick
    assert sync.plan(val)["reason"] == "No change"
    notes.write_bytes(data.replace(b"first note", b"FIRST NOTE"))  # a hand edit of the same size, same tick
    os.utime(notes, ns=(tick, tick))
    assert sync.plan(val)["reason"] == "Edited outside the app"


def test_a_plan_whose_as_of_comes_from_the_clock_follows_the_clock(store, sync, val, clock):
    """After a delete the content has no newer edit, so "As of" is the current time until the
    next sync remembers it: a reused plan must not keep an older minute."""
    sync.set_mode("dry_run")
    note(store, "a", "@Quillstream first note")
    note(store, "b", "@Quillstream second note")
    sync.sync_one(val)                                             # remembers the content and its As of
    b = store.get_block("b")
    store.apply_ops(DAY, [{"op": "delete", "id": "b", "base": b["updated_at"]}], "w1")
    before = sync.plan(val)["bytes"]                               # As of Nov 3, 2026, 3:42 PM
    assert sync.plan(val)["bytes"] == before
    clock.set(clock.now.replace(hour=22, minute=5))                # 10:05 PM is one character longer
    assert sync.plan(val)["bytes"] == before + 1


def test_editing_a_task_refreshes_the_vendors_of_its_updates(ctx, store, sync, cats, val, root):
    """An update block shows its task's text ("Update on: ..."), so editing or deleting the task
    changes the file of every vendor the update carries, not only the task's own: the Change
    names them all and the update's day (the jobs queue those files), and the preview follows."""
    hyl = cats["Kestrelware"]
    store.apply_ops(PAST, [up("t", "[ ] ask about the ceiling @Quillstream")], "w1")
    upd = store.add_task_update("t")                               # in today's note
    store.apply_ops(DAY, [up(upd["id"], "@Kestrelware heard back from their rep", base=upd["updated_at"], task_ref="t",
                             position=upd["position"])], "w1")
    assert sync.sync_one(hyl)["result"] == "created"
    kestrelware_notes = root / "Kestrelware" / "Kestrelware_Notes.md"
    assert "Update on: ask about the ceiling" in kestrelware_notes.read_text(encoding="utf-8")
    assert sync.plan(hyl)["reason"] == "No change"
    changes = []
    ctx.events.subscribe(changes.append)
    t = store.get_block("t")
    store.apply_ops(PAST, [up("t", "[ ] ask about the 60k ceiling @Quillstream", base=t["updated_at"])], "w1")
    assert {val, hyl} <= changes[-1].category_ids and {PAST, DAY} <= changes[-1].days
    assert sync.plan(hyl)["action"] == "update"
    sync.sync_one(hyl)
    assert "Update on: ask about the 60k ceiling" in kestrelware_notes.read_text(encoding="utf-8")
    t = store.get_block("t")
    store.apply_ops(PAST, [{"op": "delete", "id": "t", "base": t["updated_at"]}], "w1")
    assert hyl in changes[-1].category_ids and DAY in changes[-1].days
    assert sync.plan(hyl)["action"] == "update"
    sync.sync_one(hyl)
    assert "60k ceiling" not in kestrelware_notes.read_text(encoding="utf-8")


def test_moving_an_untagged_block_refreshes_the_vendors_under_it(ctx, store, sync, cats, val, notes):
    """A day's notes are listed in document order, so moving an untagged heading past another
    note reorders the tagged notes under it: the Change names their vendors (the jobs rewrite the
    files) and the Planned writes preview follows."""
    changes = []
    ctx.events.subscribe(changes.append)
    store.apply_ops(DAY, [up("p", "## Standup"), up("c", "@Quillstream rep called back", "p"),
                          up("g", "@Kestrelware under the Quillstream note", "c"), up("r", "@Quillstream quote is in", None, 2.0),
                          up("h", "@Kestrelware basis is FTE", None, 3.0)], "w1")
    sync.sync_one(val)
    text = notes.read_text(encoding="utf-8")
    assert text.index("rep called back") < text.index("quote is in")
    assert sync.plan(val)["reason"] == "No change"
    p = store.get_block("p")
    store.apply_ops(DAY, [up("p", "## Standup", None, 4.0, base=p["updated_at"])], "w1")     # Alt+Down twice
    assert {val, cats["Kestrelware"]} <= changes[-1].category_ids
    assert sync.plan(val)["action"] == "update"
    sync.sync_one(val)
    text = notes.read_text(encoding="utf-8")
    assert text.index("quote is in") < text.index("rep called back")


def test_mode_off_writes_nothing(store, sync, val, root, notes):
    sync.set_mode("off")
    note(store, "a", "@Quillstream first note")
    assert sync.sync_one(val)["status"] == "off"
    assert sync.reconcile_all()["written"] == 0
    assert not notes.exists()
    status = sync.status()
    assert status["global"] == "off" and {v["status"] for v in status["vendors"]} == {"off"}
    with pytest.raises(PermissionError):
        sync.overwrite(val)
    with pytest.raises(ValueError):
        sync.set_mode("sometimes")


def test_locked_file_returns_retry_then_mark_error(monkeypatch, store, sync, val, notes):
    note(store, "a", "@Quillstream first note")
    sync.sync_one(val)
    note(store, "b", "@Quillstream second note")
    real = builtins.open

    def locked(path, mode="r", *args, **kwargs):
        if mode == "r+b":
            raise PermissionError(13, "The process cannot access the file because it is being used")
        return real(path, mode, *args, **kwargs)
    monkeypatch.setattr(filewrite, "open", locked, raising=False)
    out = sync.sync_one(val)
    assert (out["result"], out["status"], out["retry"], out["detail"]) == ("locked", "pending", True, None)
    assert sync.vendor_status(val)["status"] == "pending"
    sync.mark_error(val, f"Still locked after 3 tries {EM} retrying")
    vs = sync.vendor_status(val)
    assert vs["status"] == "error" and vs["last_error"] == "Still locked after 3 tries, retrying"
    assert sync.status()["global"] == "error"
    monkeypatch.undo()
    out = sync.sync_one(val)                                   # the next change or the 10-minute retry
    assert (out["result"], out["status"]) == ("written", "ok")
    assert sync.vendor_status(val)["last_error"] is None


def test_notes_file_name_is_fixed_at_first_write(ctx, store, sync, val, root, notes):
    assert categories.get_category(ctx, val)["notes_filename"] is None
    note(store, "a", "@Quillstream first note")
    sync.sync_one(val)
    assert categories.get_category(ctx, val)["notes_filename"] == "Quillstream_Notes.md"
    categories.update_category(ctx, val, {"name": "Quillstream Inc"})
    assert sync.sync_one(val)["result"] == "written"
    assert notes.read_text(encoding="utf-8").startswith("# Quillstream Inc notes")
    assert sorted(p.name for p in (root / "Quillstream").iterdir()) == [
        "Order Form 2023.pdf", "Quillstream_Brief_2026-10-01.md", "Quillstream_Notes.md"]
    assert categories.get_category(ctx, val)["notes_filename"] == "Quillstream_Notes.md"


def test_names_matching_the_skill_output_patterns_are_rejected(ctx, store, sync, root, val):
    assert len(SKILL_PATTERNS) == 4
    assert allowed_name("Quillstream_Notes.md") and allowed_name("Emberwick_Hosting_Notes.md")
    for bad in ("Quillstream_Brief_2026-10-01.md", "Quillstream_Brief_2026-10-01_appendix.md", "Log_2026-11-03_run.md",
                "Portfolio_Summary_Notes.md", "portfolio_summary_x_Notes.md", "Quillstream Notes.md",
                "Quillstream_notes.md", "..\\Quillstream_Notes.md", "Quillstream_Notes.md.txt", "", None):
        assert not allowed_name(bad), bad
    (root / "Portfolio Summary").mkdir()
    categories.rescan_vendors(ctx)
    ps = categories.get_category(ctx, store.category_id_for("Portfolio Summary"))
    assert ps["folder_name"] == "Portfolio Summary"
    note(store, "a", "@[Portfolio Summary] something")
    assert sync.target_path(ps) is None
    out = sync.sync_one(ps["id"])
    assert out["status"] == "error" and "not allowed" in out["detail"]
    assert list((root / "Portfolio Summary").iterdir()) == []
    with ctx.db.tx() as c:
        c.execute("UPDATE categories SET notes_filename='Quillstream_Brief_2026-11-03.md' WHERE id=?", (val,))
    assert sync.target_path(val) is None


def test_sync_log_lines_land_in_the_monthly_log(ctx, store, sync, val, notes):
    note(store, "a", "@Quillstream first note")
    sync.sync_one(val)
    lines = (Path(ctx.profile.logs_dir) / "sync_2026-11.log").read_text(encoding="utf-8").splitlines()
    fields = lines[-1].split("\t")
    assert fields[:3] == ["2026-11-03T15:42:00", "create", "created"]
    assert int(fields[3]) == notes.stat().st_size
    assert fields[4] == sha256_bytes(notes.read_bytes()) and fields[5] == str(notes)


# ---------------------------------------------------------------------------
# Content
# ---------------------------------------------------------------------------

EXPECTED = """# Quillstream notes

As of Nov 3, 2026, 3:42 PM. Generated by SAM Daybook from Dana Whitlock's daily notes; edit in the app, not here. \
Working notes, Candidate status, not executed paper.

## Open tasks (1)
- [ ] Send revised order form to the rep (due Nov 6, 2026; waiting on vendor rep; opened Oct 28, 2026)

## Notes, newest first
### Nov 3, 2026
- Update on: Send revised order form to the rep
  - Rep confirmed annual invoicing in writing
    - Domain allowance unchanged

### Oct 28, 2026
- **@Quillstream renewal call**
  - [ ] Send revised order form to the rep (due Nov 6, 2026; waiting on vendor rep)
  - Quote came in, 3% uplift

### Oct 26, 2026
- [x] Confirm scope with the business owner @Quillstream

## Closed tasks, last 90 days (1)
- [x] Confirm scope with the business owner @Quillstream (closed Oct 30, 2026)
"""


def build_example(store, clock):
    """The contract example: open task, update with a child, private material, a closed task."""
    clock.set(clock.now.replace(month=10, day=26, hour=10))
    store.apply_ops("2026-10-26", [up("t0", "[ ] Confirm scope with the business owner @Quillstream")], "w1")
    clock.set(clock.now.replace(day=28, hour=9))
    store.apply_ops(PAST, [up("h", "## @Quillstream renewal call"),
                           up("t1", "[ ] Send revised order form to the rep due:2026-11-06 wait:[vendor rep]", "h"),
                           up("q", f"Quote came in {EM} 3% uplift", "h", 2.0),
                           up("p", "Pricing worry", "h", 3.0, private=True),
                           up("p1", "under the private one", "p"),
                           up("e", "", "h", 4.0)], "w1")
    clock.set(clock.now.replace(day=30, hour=11))
    store.set_task_status("t0", "done")
    clock.set(clock.now.replace(month=11, day=3, hour=15, minute=42))
    upd = store.add_task_update("t1")
    store.apply_ops(DAY, [up(upd["id"], "Rep confirmed annual invoicing in writing", base=upd["updated_at"],
                             task_ref="t1", position=upd["position"]),
                          up("c", "Domain allowance unchanged", upd["id"])], "w1")


def test_content_matches_the_contract_example(store, sync, val, notes, clock):
    build_example(store, clock)
    assert sync.sync_one(val)["result"] == "created"
    assert notes.read_text(encoding="utf-8") == EXPECTED
    assert notes.read_bytes() == EXPECTED.encode("utf-8")      # UTF-8, LF line ends, no BOM


def test_as_of_comes_from_content_changed_at(ctx, store, sync, val, notes, clock):
    build_example(store, clock)
    sync.sync_one(val)
    state = ctx.db.one("SELECT * FROM sync_state WHERE category_id=?", (val,))
    assert state["content_changed_at"].startswith("2026-11-03T15:42")
    clock.advance(hours=2)
    store.apply_ops(DAY, [up("z", "unrelated note", pos=9.0)], "w1")
    assert sync.sync_one(val)["result"] == "identical"
    assert "As of Nov 3, 2026, 3:42 PM." in notes.read_text(encoding="utf-8")
    assert ctx.db.one("SELECT content_changed_at FROM sync_state WHERE category_id=?", (val,))[0] == \
        state["content_changed_at"]
    note(store, "n", "@Quillstream late note")
    assert sync.sync_one(val)["result"] == "written"
    assert "As of Nov 3, 2026, 5:42 PM." in notes.read_text(encoding="utf-8")


def test_em_dashes_in_note_text_are_scrubbed(store, sync, val, notes):
    store.apply_ops(DAY, [up("a", f"@Quillstream quote {EM} 3% uplift"), up("b", f"term 2023{EN}2026 {EN} renew", "a"),
                          up("t", f"[ ] ask {EM} wait:[Rep {EM} AM] @Quillstream", pos=2.0)], "w1")
    sync.sync_one(val)
    text = notes.read_text(encoding="utf-8")
    assert EM not in text and f" {EN} " not in text
    assert "- @Quillstream quote, 3% uplift" in text and f"term 2023{EN}2026, renew" in text


def test_marking_a_block_private_later_removes_it_from_the_file(store, sync, val, notes):
    res = store.apply_ops(DAY, [up("a", "@Quillstream public note"), up("b", "@Quillstream soon private", pos=2.0)], "w1")
    sync.sync_one(val)
    assert "soon private" in notes.read_text(encoding="utf-8")
    base = {b["id"]: b for b in res["blocks"]}["b"]["updated_at"]
    store.apply_ops(DAY, [up("b", "@Quillstream soon private", pos=2.0, base=base, private=True)], "w1")
    sync.sync_one(val)
    assert "soon private" not in notes.read_text(encoding="utf-8")
    first = store.get_block("a")
    store.apply_ops(DAY, [up("a", "@Quillstream public note", base=first["updated_at"], private=True)], "w1")
    out = sync.sync_one(val)                       # nothing left to say: rewritten, never left stale
    assert out["result"] == "written"
    text = notes.read_text(encoding="utf-8")
    assert "public note" not in text and "## Open tasks (0)\nNone" in text


def test_stale_second_window_cannot_unmark_private(store, sync, val, notes):
    r = store.apply_ops(DAY, [up("h", "## @Quillstream call"), up("x", "we would pay up to 60k", "h")], "winA")
    seen = {b["id"]: b for b in r["blocks"]}["x"]          # window B loaded this version
    a = store.get_block("x")
    store.apply_ops(DAY, [up("x", a["body"], "h", base=a["updated_at"], private=True)], "winA")
    store.apply_ops(DAY, [up("x", seen["body"], "h", base=seen["updated_at"], collapsed=True)], "winB")
    assert store.get_block("x")["private"] is True
    sync.sync_one(val)
    assert "60k" not in notes.read_text(encoding="utf-8")


def test_conflict_copy_of_a_private_block_is_private(store, sync, val, notes):
    r = store.apply_ops(DAY, [up("h", "## @Quillstream call"), up("x", "we would pay up to 60k", "h")], "winA")
    seen = {b["id"]: b for b in r["blocks"]}["x"]
    a = store.get_block("x")
    store.apply_ops(DAY, [up("x", a["body"], "h", base=a["updated_at"], private=True)], "winA")
    res = store.apply_ops(DAY, [up("x", "we would pay up to 60k, maybe 65k", "h", base=seen["updated_at"])], "winB")
    assert store.get_block(res["conflicts"][0]["copy_id"])["private"] is True
    sync.sync_one(val)
    assert "65k" not in notes.read_text(encoding="utf-8")


def test_deleting_an_emptied_private_parent_keeps_the_child_out_of_the_file(store, sync, val, notes):
    res = store.apply_ops(DAY, [up("h", "## @Quillstream call with the rep"), up("p", "", "h", private=True),
                                up("c", "CFO said the budget cap is 50k", "p")], "w1")
    got = {b["id"]: b for b in res["blocks"]}
    store.apply_ops(DAY, [up("c", "CFO said the budget cap is 50k", "h", 1.5, base=got["c"]["updated_at"]),
                          {"op": "delete", "id": "p", "base": got["p"]["updated_at"]}], "w1")
    sync.sync_one(val)
    assert "50k" not in notes.read_text(encoding="utf-8")


def test_stop_keeps_the_file_and_later_changes_do_nothing(ctx, store, sync, val, notes):
    note(store, "a", "@Quillstream first note")
    sync.sync_one(val)
    before = notes.read_bytes()
    vs = sync.stop(val)
    assert vs["status"] == "off" and categories.get_category(ctx, val)["sync_enabled"] is False
    note(store, "b", "@Quillstream second note")
    assert sync.sync_one(val)["status"] == "off"
    assert notes.read_bytes() == before
    with pytest.raises(PermissionError):
        sync.overwrite(val)
    categories.update_category(ctx, val, {"sync_enabled": True})
    assert sync.sync_one(val)["result"] == "written"


def test_status_shapes_and_unknown_ids(ctx, store, sync, cats, val):
    note(store, "a", "@Quillstream first note")
    sync.sync_one(val)
    status = sync.status()
    assert set(status) == {"mode", "global", "vendors", "events", "counts"}
    assert status["mode"] == "live" and status["global"] == "ok"
    assert [v["name"] for v in status["vendors"]] == ["Kestrelware", "Mossgate", "Quillstream"]
    v = sync.vendor_status(val)
    assert set(v) == {"category_id", "name", "status", "path", "detail", "last_written_at", "last_error"}
    assert v["last_written_at"].startswith("2026-11-03T15:42") and v["path"].endswith("Quillstream_Notes.md")
    assert status["counts"] == {"none": 2, "ok": 1}
    assert set(status["events"][0]) == {"at", "category_id", "name", "path", "action", "result", "bytes", "detail"}
    topic = categories.create_category(ctx, "Team check-ins")
    assert sync.vendor_status(topic["id"]) is None
    with pytest.raises(LookupError):
        sync.vendor_status(99999)
    with pytest.raises(ValueError):
        sync.resume(topic["id"])
    assert sync.sync_one(topic["id"])["status"] == "none"


def test_events_keep_the_newest_500(ctx, sync, val):
    cat = categories.get_category(ctx, val)
    for i in range(510):
        sync._event(cat, None, "skip", "identical", detail=str(i))
    assert ctx.db.scalar("SELECT COUNT(*) FROM sync_events") == 500
    assert [e["detail"] for e in sync.events(2)] == ["509", "508"]


# ---------------------------------------------------------------------------
# Paths and safety
# ---------------------------------------------------------------------------

def test_target_path_only_inside_an_immediate_vendor_folder(ctx, store, sync, val, root, tmp_path):
    cat = categories.get_category(ctx, val)
    assert sync.target_path(cat) == root / "Quillstream" / "Quillstream_Notes.md"
    outside = tmp_path / "Elsewhere" / "Quillstream"
    outside.mkdir(parents=True)
    nested = root / "Quillstream" / "Sub"
    nested.mkdir()
    for folder in (outside, nested, root):
        with ctx.db.tx() as c:
            c.execute("UPDATE categories SET folder_path=? WHERE id=?", (str(folder), val))
        assert sync.target_path(val) is None, folder
    note(store, "a", "@Quillstream first note")
    assert sync.sync_one(val)["status"] == "folder_missing"
    assert list(outside.iterdir()) == [] and list(nested.iterdir()) == []
    with ctx.db.tx() as c:
        c.execute("UPDATE categories SET folder_path=? WHERE id=?", (str(root / "Quillstream").upper(), val))
    assert sync.target_path(val) is not None               # case-insensitive match


def test_unreachable_vendors_root_returns_retry(ctx, store, sync, val, root):
    note(store, "a", "@Quillstream first note")
    ctx.settings.set("vendors_root", str(root.parent / "Offline drive"))
    out = sync.sync_one(val)
    assert (out["result"], out["status"], out["retry"]) == ("unreachable", "pending", True)
    assert not (root.parent / "Offline drive").exists()


def test_a_full_cycle_touches_only_the_notes_file(monkeypatch, ctx, store, sync, val, root, notes):
    """Every open, mkdir, delete, and rename under the Vendors root is recorded and checked."""
    seen = []
    real_open = builtins.open

    def watch_open(path, mode="r", *args, **kwargs):
        if isinstance(path, (str, os.PathLike)) and is_within(path, root):
            seen.append((Path(path), mode))
        return real_open(path, mode, *args, **kwargs)

    def guard(name, fn):
        def wrapped(*args, **kwargs):
            for a in args[:2]:
                if isinstance(a, (str, os.PathLike)) and is_within(a, root):
                    raise AssertionError(f"{name} under the Vendors root: {a}")
            return fn(*args, **kwargs)
        return wrapped

    monkeypatch.setattr(builtins, "open", watch_open)
    for mod, name in ((os, "mkdir"), (os, "makedirs"), (os, "remove"), (os, "unlink"), (os, "rename"),
                      (os, "replace"), (os, "rmdir"), (shutil, "move"), (shutil, "rmtree")):
        monkeypatch.setattr(mod, name, guard(name, getattr(mod, name)))
    note(store, "a", "@Quillstream first note")
    sync.sync_one(val)                                       # create
    note(store, "b", "@Quillstream second note")
    sync.sync_one(val)                                       # update in place
    sync.sync_one(val)                                       # identical
    sync.set_mode("dry_run")
    note(store, "c", "@Quillstream third note")
    sync.sync_one(val)                                       # plan only
    sync.planned_writes()
    sync.set_mode("live")                                    # reconcile writes it
    monkeypatch.undo()
    assert {p for p, _ in seen} == {notes}
    assert {m for _, m in seen} <= {"rb", "r+b", "xb"}
    assert [m for _, m in seen].count("xb") == 1


# ---------------------------------------------------------------------------
# Jobs wiring
# ---------------------------------------------------------------------------

class FakeJobs:
    def __init__(self, pending=()):
        self.scheduled, self.changes, self.syncs, self._pending = [], [], [], list(pending)

    def schedule(self, key, delay_s, fn):
        self.scheduled.append((key, delay_s, fn))

    def schedule_sync(self, cat_id, delay_s=None):
        self.syncs.append(cat_id)

    def on_change(self, change):
        self.changes.append(change)

    def status(self):
        return {"pending": [{"key": k, "in_s": 9.0} for k in self._pending]}


def test_switching_to_live_reconciles(ctx, store, sync, val, notes):
    sync.set_mode("dry_run")
    note(store, "a", "@Quillstream first note")
    assert not notes.exists()
    sync.set_mode("live")                                    # no jobs in tests: inline
    assert notes.exists()
    ctx.jobs = FakeJobs()
    try:
        sync.set_mode("dry_run")
        assert [(k, d) for k, d, _ in ctx.jobs.scheduled] == [("sync:reconcile", 0)]
        sync.set_mode("dry_run")                             # no switch, no reconcile
        assert len(ctx.jobs.scheduled) == 1
    finally:
        ctx.jobs = None


def test_reconcile_hands_locked_vendors_to_jobs_and_pending_shows(monkeypatch, ctx, store, sync, val):
    note(store, "a", "@Quillstream first note")
    sync.sync_one(val)
    note(store, "b", "@Quillstream second note")
    real = builtins.open

    def locked(path, mode="r", *args, **kwargs):
        if mode == "r+b":
            raise PermissionError(13, "locked")
        return real(path, mode, *args, **kwargs)
    monkeypatch.setattr(filewrite, "open", locked, raising=False)
    ctx.jobs = FakeJobs(pending=[f"sync:{val}", "mirror:open"])
    try:
        counts = sync.reconcile_all()
        assert counts["errors"] == 1
        assert ctx.jobs.syncs == [val] and ctx.jobs.changes == []     # "sync:<id>" only, no mirror jobs
        assert sync.vendor_status(val)["status"] == "pending"
    finally:
        ctx.jobs = None
