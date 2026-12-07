"""End to end acceptance checks without a browser (SPEC 15, acceptance items 2 to 10).

Requests go through the HTTP API (TestClient) the way the window sends them. Vendor and
mirror files are written by direct calls to ctx.sync and ctx.mirror, which is what the
jobs worker runs 10 seconds after a change; the debounce itself is tested with a real
Jobs object (flush, then a running worker with a short delay). Everything lives under the
temp profile: a fake Vendors root (Quillstream, Kestrelware, Mossgate (Talmere)), test copies of the
tracker and matrix, a temp mirror, and the clock pinned to Tue, Nov 3, 2026, 3:42 PM.
"""
from __future__ import annotations

import hashlib
import os
import sqlite3
import time
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Dict, Tuple

import pytest
from fastapi.testclient import TestClient

from daybook import categories, dates, people, search
from daybook.__main__ import make_shutdown
from daybook.app import create_app
from daybook.context import build_context
from daybook.jobs import Jobs
from daybook.text import has_forbidden_dash

DAY = "2026-11-03"              # Tuesday (tests/conftest.py)
YESTERDAY = "2026-11-02"
FRIDAY = "2026-11-06"
LAST_WEEK = "2026-10-27"
EM = chr(0x2014)
EN = chr(0x2013)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def up(bid, body, parent=None, pos=1.0, base=None, **fields):
    block = {"id": bid, "parent_id": parent, "position": pos, "body": body, "private": False,
             "collapsed": False, "task_ref": None, "conflict_of": None}
    block.update(fields)
    return {"op": "upsert", "base": base, "block": block}


def ok(response, status=200):
    assert response.status_code == status, (response.request.method, str(response.request.url),
                                            response.status_code, response.text)
    return response.json()


def save(client, day, *ops):
    """One editor save: POST /api/days/<day>/ops. Returns the saved blocks by id."""
    result = ok(client.post(f"/api/days/{day}/ops", json={"ops": list(ops)}))
    assert result["conflicts"] == [] and result["kept"] == []
    return {b["id"]: b for b in result["blocks"]}


def boot(ctx) -> Dict[str, int]:
    """What the startup jobs do on a fresh profile: map vendor folders, seed topics and people."""
    categories.first_run(ctx)
    people.seed(ctx)
    return {c["name"]: c["id"] for c in categories.list_categories(ctx)}


def snapshot(root: Path) -> Dict[str, Tuple]:
    """Every file and folder under root: files with (size, modified time), folders by name."""
    out: Dict[str, Tuple] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames:
            out[(Path(dirpath) / name).relative_to(root).as_posix() + "/"] = ("folder",)
        for name in filenames:
            path = Path(dirpath) / name
            st = path.stat()
            out[path.relative_to(root).as_posix()] = ("file", st.st_size, st.st_mtime_ns)
    return out


def fingerprint(path: Path) -> Tuple[str, int, int]:
    st = path.stat()
    return hashlib.sha256(path.read_bytes()).hexdigest(), st.st_size, st.st_mtime_ns


def pending(jobs) -> Dict[str, float]:
    return {p["key"]: p["in_s"] for p in jobs.status()["pending"]}


def vendor_statuses(client) -> Dict[str, dict]:
    return {v["name"]: v for v in ok(client.get("/api/sync/status"))["vendors"]}


def roots(ctx) -> Tuple[Path, Path]:
    return Path(ctx.settings.get("vendors_root")), Path(ctx.settings.get("mirror_root"))


# ---------------------------------------------------------------------------
# Item 2: three bullets under a @Quillstream heading
# ---------------------------------------------------------------------------

def test_bullets_under_a_tagged_heading_reach_the_record_and_only_the_quillstream_notes_file(ctx, client):
    val = boot(ctx)["Quillstream"]
    vendors, _ = roots(ctx)
    before = snapshot(vendors)

    # typed one block at a time, each save sent after a pause (the editor's 800 ms idle)
    save(client, DAY, up("h", "## @Quillstream renewal call", pos=1.0))
    first = save(client, DAY, up("b1", "Rep confirmed annual", "h", 1.0))["b1"]
    save(client, DAY, up("b1", "Rep confirmed annual invoicing in writing", "h", 1.0, base=first["updated_at"]))
    save(client, DAY, up("b2", "Domain allowance unchanged", "h", 2.0))
    save(client, DAY, up("b3", "Three quotes in; the 36-month one is the anchor", "h", 3.0))

    record = ok(client.get(f"/api/categories/{val}/record"))
    assert [g["day"] for g in record["timeline"]] == [DAY]
    [entry] = record["timeline"][0]["entries"]
    assert entry["block"]["id"] == "h"
    assert [(e["block"]["id"], e["block"]["body"]) for e in entry["children"]] == [
        ("b1", "Rep confirmed annual invoicing in writing"), ("b2", "Domain allowance unchanged"),
        ("b3", "Three quotes in; the 36-month one is the anchor")]
    assert all({"id": val, "inherited": True} in e["block"]["categories"] for e in entry["children"])
    assert snapshot(vendors) == before                  # nothing is written during the request

    result = ctx.sync.sync_one(val)                     # what the "sync:<id>" job runs after 10 s
    assert (result["result"], result["status"]) == ("created", "ok")
    notes = vendors / "Quillstream" / "Quillstream_Notes.md"
    text = notes.read_text(encoding="utf-8")
    assert text.startswith("# Quillstream notes\n\nAs of Nov 3, 2026, 3:42 PM. Generated by SAM Daybook")
    assert ("## Notes, newest first\n### Nov 3, 2026\n- **@Quillstream renewal call**\n"
            "  - Rep confirmed annual invoicing in writing\n  - Domain allowance unchanged\n"
            "  - Three quotes in; the 36-month one is the anchor\n") in text

    after = snapshot(vendors)
    assert sorted(set(after) - set(before)) == ["Quillstream/Quillstream_Notes.md"]
    assert {k: v for k, v in after.items() if k in before} == before      # names, sizes, modified times
    for folder in ("Kestrelware", "Mossgate (Talmere)"):
        assert list((vendors / folder).glob("*_Notes.md")) == []
    assert [p.name for p in vendors.iterdir() if p.is_file()] == []       # nothing at the root

    assert ctx.sync.sync_one(val)["result"] == "identical"                 # no rewrite of the same text
    assert snapshot(vendors) == after
    log_lines = (Path(ctx.profile.logs_dir) / "sync_2026-11.log").read_text(encoding="utf-8").splitlines()
    fields = [line.split("\t") for line in log_lines]   # time, action, result, bytes, hash, path, detail
    assert any(f[1:3] == ["create", "created"] and f[5] == str(notes) and int(f[3]) == len(text.encode())
               for f in fields)


# ---------------------------------------------------------------------------
# Item 3: a waiting task under the same heading, checked off from the Radar
# ---------------------------------------------------------------------------

def test_waiting_task_shows_under_waiting_on_and_checking_it_moves_it_to_closed(ctx, client):
    val = boot(ctx)["Quillstream"]
    caleb = people.find_by_name(ctx, "Caleb Nwosu")
    vendors, _ = roots(ctx)
    notes = vendors / "Quillstream" / "Quillstream_Notes.md"
    save(client, DAY, up("h", "## @Quillstream renewal call", pos=1.0),
         up("b1", "Rep confirmed annual invoicing in writing", "h", 1.0))
    task = save(client, DAY, up("t", "[ ] send revised form due:fri wait:[Caleb Nwosu]", "h", 2.0))["t"]
    assert task["body"] == f"[ ] send revised form due:{FRIDAY} wait:[Caleb Nwosu]"
    assert task["task"]["due"] == FRIDAY and dates.fmt_date_short(FRIDAY) == "Fri, Nov 6"

    radar = ok(client.get("/api/radar"))
    [row] = radar["tasks"]
    assert (row["id"], row["text"], row["due"]) == ("t", "send revised form", FRIDAY)
    assert (row["waiting_name"], row["waiting_on"], row["categories"]) == ("Caleb Nwosu", caleb["id"], [val])
    # a task waiting on someone sits only under Waiting on, not under Next 7 days
    assert radar["counts"] == {"open": 1, "overdue": 0, "waiting": 1, "today": 0, "next7": 0}

    ctx.sync.sync_one(val)
    ino = notes.stat().st_ino
    text = notes.read_text(encoding="utf-8")
    assert ("## Open tasks (1)\n- [ ] send revised form (due Nov 6, 2026; waiting on Caleb Nwosu; "
            "opened Nov 3, 2026)\n") in text

    # checked in the Radar panel (the note is not open in an editor): the note shows it checked
    done = ok(client.post("/api/tasks/t/status", json={"status": "done"}))
    assert (done["task"]["status"], done["task"]["closed_on"]) == ("done", DAY)
    note = {b["id"]: b for b in ok(client.get(f"/api/days/{DAY}"))["blocks"]}
    assert note["t"]["body"] == f"[x] send revised form due:{FRIDAY} wait:[Caleb Nwosu]"
    assert ok(client.get("/api/radar"))["tasks"] == []
    record = ok(client.get(f"/api/categories/{val}/record"))
    assert record["open_tasks"] == [] and [t["id"] for t in record["closed_tasks"]] == ["t"]

    assert ctx.sync.sync_one(val)["result"] == "written"
    text = notes.read_text(encoding="utf-8")
    assert "## Open tasks (0)\nNone\n" in text
    assert "## Closed tasks, last 90 days (1)\n- [x] send revised form (closed Nov 3, 2026)\n" in text
    assert notes.stat().st_ino == ino                   # written in place: the same file

    # and the reverse: unchecking it in the note puts it back on the Radar
    save(client, DAY, up("t", f"[ ] send revised form due:{FRIDAY} wait:[Caleb Nwosu]", "h", 2.0,
                         base=note["t"]["updated_at"]))
    assert [t["id"] for t in ok(client.get("/api/radar"))["tasks"]] == ["t"]
    assert ok(client.get("/api/tasks/t"))["task"]["closed_on"] is None


# ---------------------------------------------------------------------------
# Item 4: private material stays out of the vendor folder file
# ---------------------------------------------------------------------------

def test_private_bullet_shows_in_the_app_and_the_mirror_but_not_in_the_vendor_file(ctx, client):
    ids = boot(ctx)
    val, hyl = ids["Quillstream"], ids["Kestrelware"]
    vendors, mirror = roots(ctx)
    save(client, DAY, up("pub", "@Quillstream quote is in", pos=1.0),
         up("priv", "@Quillstream pricing floor is 48k", pos=2.0, private=True),
         up("kid", "walk-away number stays with me", "priv", 1.0),
         up("pt", "[ ] @Quillstream private follow-up with finance", pos=3.0, private=True),
         up("hp", "@Kestrelware private only note", pos=4.0, private=True))
    update = ok(client.post("/api/tasks/pt/update"))
    save(client, DAY, up(update["id"], "called the CFO", pos=update["position"], task_ref="pt",
                         base=update["updated_at"]))

    blocks = {b["id"]: b for b in ok(client.get(f"/api/days/{DAY}"))["blocks"]}
    assert blocks["priv"]["private"] is True and blocks["kid"]["eff_private"] is True
    assert blocks[update["id"]]["eff_private"] is True                     # update on a private task
    record = ok(client.get(f"/api/categories/{val}/record"))
    shown = {e["block"]["id"] for g in record["timeline"] for e in g["entries"]}
    assert {"pub", "priv", "pt", update["id"]} <= shown                    # the app shows everything

    ctx.sync.sync_one(val)
    text = (vendors / "Quillstream" / "Quillstream_Notes.md").read_text(encoding="utf-8")
    assert "quote is in" in text
    for secret in ("pricing floor", "walk-away", "private follow-up", "called the CFO"):
        assert secret not in text
    assert ctx.sync.sync_one(hyl)["status"] == "none"                      # only private content: no file
    assert list((vendors / "Kestrelware").glob("*_Notes.md")) == []

    ctx.mirror.write_category(val)
    ctx.mirror.write_day(DAY)
    ctx.mirror.write_open_tasks()
    library = (mirror / "Library" / "Vendors" / "Quillstream.md").read_text(encoding="utf-8")
    assert "Includes private blocks." in library
    assert "- @Quillstream pricing floor is 48k (private)\n  - walk-away number stays with me (private)\n" in library
    daily = (mirror / "Daily" / "2026-11" / f"{DAY}.md").read_text(encoding="utf-8")
    assert "- @Quillstream pricing floor is 48k (private)" in daily and "called the CFO (private)" in daily
    open_tasks = (mirror / "Open_Tasks_CURRENT.md").read_text(encoding="utf-8")
    assert "private follow-up with finance (opened Nov 3, 2026) (private)" in open_tasks


# ---------------------------------------------------------------------------
# Item 5: yesterday's notes and its end-of-day radar
# ---------------------------------------------------------------------------

def test_yesterday_shows_its_notes_and_what_was_on_the_radar_at_the_end_of_that_day(ctx, client, clock):
    boot(ctx)
    _, mirror = roots(ctx)
    clock.set(datetime(2026, 10, 30, 9, 0))
    save(client, "2026-10-30", up("old", "[ ] @Quillstream ask for the W-9", pos=1.0))
    clock.set(datetime(2026, 11, 2, 10, 0))
    save(client, YESTERDAY, up("h", "## @Kestrelware population call", pos=1.0),
         up("c", "Counts by school still open", "h", 1.0),
         up("y1", "[ ] pull Finance counts due:2026-11-05", "h", 2.0),
         up("y2", "[ ] chase AP about the invoice", pos=2.0),
         up("y3", "[ ] confirm scope with the owner", pos=3.0))
    ok(client.post("/api/tasks/y3/status", json={"status": "done"}))      # closed that day
    clock.set(datetime(2026, 11, 3, 15, 42))
    ok(client.post("/api/tasks/y2/status", json={"status": "done"}))      # closed today
    save(client, DAY, up("n1", "[ ] new task today", pos=1.0))

    past = ok(client.get(f"/api/days/{YESTERDAY}"))
    assert past["is_today"] is False
    assert [b["id"] for b in past["blocks"]] == ["h", "c", "y1", "y2", "y3"]
    radar = ok(client.get("/api/radar", params={"as_of": YESTERDAY}))
    assert (radar["as_of"], radar["is_now"]) == (YESTERDAY, False)
    ages = {t["id"]: t["age_days"] for t in radar["tasks"]}
    assert ages == {"old": 3, "y1": 0, "y2": 0}          # y3 was closed that day; n1 came later
    assert radar["counts"]["open"] == 3
    assert {t["id"] for t in ok(client.get("/api/radar"))["tasks"]} == {"old", "y1", "n1"}
    history = {d["date"]: d for d in ok(client.get("/api/history", params={"month": "2026-11"}))["days"]}
    assert (history[YESTERDAY]["notes"], history[YESTERDAY]["opened"], history[YESTERDAY]["closed"]) == (5, 3, 1)
    assert history[YESTERDAY]["first_line"] == "Kestrelware population call"

    # editing a past day saves to that day
    note = {b["id"]: b for b in past["blocks"]}
    save(client, YESTERDAY, up("c", "Counts by school still open, Finance to confirm", "h", 1.0,
                               base=note["c"]["updated_at"]))
    assert "Finance to confirm" in ok(client.get(f"/api/days/{YESTERDAY}"))["blocks"][1]["body"]
    assert [b["id"] for b in ok(client.get(f"/api/days/{DAY}"))["blocks"]] == ["n1"]

    ctx.mirror.write_day(YESTERDAY)
    text = (mirror / "Daily" / "2026-11" / f"{YESTERDAY}.md").read_text(encoding="utf-8")
    assert text.startswith("# Mon, Nov 2, 2026\n")
    assert "## Tasks opened (3)" in text and "## Tasks closed (1)" in text
    radar_part = text.split("## On radar at end of day (3)\n", 1)[1]
    for words in ("ask for the W-9", "pull Finance counts", "chase AP about the invoice"):
        assert words in radar_part
    assert "confirm scope" not in radar_part and "new task today" not in radar_part


# ---------------------------------------------------------------------------
# Item 6: search finds a word from last week fast
# ---------------------------------------------------------------------------

def test_search_finds_a_word_from_last_week_in_under_200_ms(ctx, client):
    val = boot(ctx)["Quillstream"]
    words = ["renewal", "quote", "invoice", "receipt", "seats", "contract", "license", "audit"]
    now = dates.now_iso()
    rows = []
    for i in range(20000):                               # a year and more of notes, 50 blocks a day
        day = (date(2025, 9, 1) + timedelta(days=i // 50)).isoformat()
        rows.append((f"bulk{i:05d}", day, None, float(i % 50), "bullet", 0,
                     f"note {i} about the {words[i % 8]} for vendor{i % 300} with PO-{i}", now, now))
    with ctx.db.tx() as c:
        c.executemany("INSERT INTO blocks(id, day, parent_id, position, kind, level, body, created_at, updated_at)"
                      " VALUES(?,?,?,?,?,?,?,?,?)", rows)
        search.index_blocks(c, [{"id": r[0], "day": r[1], "body": r[6], "deleted_at": None} for r in rows])
    save(client, LAST_WEEK, up("lw", "@Quillstream Caleb flagged the zephyrine clause in the order form", pos=99.0))

    timings, found = [], None
    for _ in range(3):
        started = time.perf_counter()
        found = ok(client.get("/api/search", params={"q": "zephyrine"}))
        timings.append((time.perf_counter() - started) * 1000)
    assert [(n["block_id"], n["day"]) for n in found["notes"]] == [("lw", LAST_WEEK)]
    assert "<mark>zephyrine</mark>" in found["notes"][0]["snippet"] and found["notes"][0]["categories"] == [val]
    assert found["took_ms"] < 200 and min(timings) < 200, (found["took_ms"], timings)

    filtered = ok(client.get("/api/search", params={"q": "zephyr", "category": val, "from": "2026-10-26",
                                                    "to": "2026-11-01"}))
    assert [n["block_id"] for n in filtered["notes"]] == ["lw"] and filtered["took_ms"] < 200
    common = ok(client.get("/api/search", params={"q": "renewal"}))
    assert len(common["notes"]) == 50 and common["took_ms"] < 200


# ---------------------------------------------------------------------------
# Item 7: Coming up from the test tracker, which stays untouched
# ---------------------------------------------------------------------------

def test_coming_up_shows_tracker_dates_and_the_tracker_file_is_unchanged(ctx, client):
    ids = boot(ctx)
    val, hyl = ids["Quillstream"], ids["Kestrelware"]
    tracker, matrix = Path(ctx.settings.get("tracker_path")), Path(ctx.settings.get("matrix_path"))
    tmp_dir = Path(ctx.profile.tmp_dir)
    before = {p: fingerprint(p) for p in (tracker, matrix)}

    refreshed = ok(client.post("/api/feed/refresh"))
    assert refreshed["ok"] is True and refreshed["warnings"] == []
    coming = ok(client.get("/api/coming-up"))
    assert coming["as_of"] == refreshed["as_of"]
    items = coming["items"]
    assert [i["date"] for i in items] == sorted(i["date"] for i in items)            # soonest first
    tracker_items = {(i["title"], i["label"]): i for i in items if i["source"] == "tracker"}
    notice = tracker_items[("Quillstream", "Non-renewal notice by")]
    assert (notice["date"], notice["past_due"], notice["category_ids"]) == ("2026-11-13", False, [val])
    end = tracker_items[("Quillstream", "Term ends")]
    assert end["date"] == "2026-12-13" and end["flags"] == ["PO not issued"]
    late = tracker_items[("Kestrelware Archive", "Non-renewal notice by")]
    assert (late["date"], late["past_due"], late["category_ids"]) == ("2026-10-29", True, [hyl])
    assert tracker_items[("Kestrelware Archive", "Term ends")]["date"] == "2026-11-23"
    assert not any(i["title"] == "Mossgate Code Hosting" for i in items)          # status PO Issued is on the done list
    assert any(i["source"] == "matrix" and i["label"] == "Quote expiry" and i["date"] == "2026-11-08"
               for i in items)

    assert {p: fingerprint(p) for p in (tracker, matrix)} == before   # hash, size, and modified time
    assert not tmp_dir.exists() or list(tmp_dir.iterdir()) == []       # every temp copy was deleted

    record = ok(client.get(f"/api/categories/{val}/record"))
    assert {"tracker:quillstream#1|notice", "tracker:quillstream#1|end"} <= {k["key"] for k in record["key_dates"]}
    assert record["feed_as_of"] == refreshed["as_of"]
    made = ok(client.post("/api/feed/make-task", json={"key": notice["feed_key"]}))
    assert made["body"] == "[ ] Quillstream: non-renewal notice by @Quillstream due:2026-11-13" and made["day"] == DAY
    again = ok(client.get("/api/coming-up"))["items"]
    assert any(i["type"] == "task" and i["task_id"] == made["id"] and i["date"] == "2026-11-13" for i in again)

    ok(client.post("/api/feed/refresh"))
    assert {p: fingerprint(p) for p in (tracker, matrix)} == before


# ---------------------------------------------------------------------------
# Item 8: the weekly recap copies as plain text with no em dashes
# ---------------------------------------------------------------------------

def test_weekly_recap_copies_as_plain_text_without_em_dashes(ctx, client, clock):
    boot(ctx)
    ok(client.post("/api/feed/refresh"))
    clock.set(datetime(2026, 10, 28, 11, 0))
    save(client, "2026-10-28", up("h", f"## @Kestrelware population basis {EM} still open", pos=1.0),
         up("t", "[ ] send Finance population counts due:2026-11-06 wait:[Bram de Vries]", "h", 1.0))
    clock.set(datetime(2026, 11, 2, 9, 30))
    save(client, YESTERDAY, up("v", f"@Quillstream quote came in {EM} 3% uplift", pos=1.0),
         up("w", f"[ ] @Quillstream confirm scope {EN} owner sign-off", pos=2.0))
    ok(client.post("/api/tasks/w/status", json={"status": "done"}))
    clock.set(datetime(2026, 11, 3, 15, 42))
    save(client, DAY, up("x", f"[ ] chase invoice {EM} AP due:2026-10-30", pos=1.0))

    recap = ok(client.get("/api/recap"))                                  # Monday of this week to today
    assert (recap["start"], recap["end"]) == (YESTERDAY, DAY)
    text, markdown = recap["text"], recap["markdown"]
    assert text.startswith("Recap, Nov 2, 2026 to Nov 3, 2026\n\nClosed (1)\nQuillstream\n")
    assert "Kestrelware: send Finance population counts, due Nov 6, 2026; waiting on Bram de Vries, 6 days." in text
    assert "chase invoice, AP" in text and "Overdue (1)" in text
    assert "Coming up in the next 14 days" in text and "Quillstream: non-renewal notice by Nov 13, 2026" in text
    for output in (text, markdown):
        assert EM not in output and not has_forbidden_dash(output)
    assert "**" not in text and "#" not in text                           # plain text pastes cleanly
    assert markdown.startswith("# Recap, Nov 2, 2026 to Nov 3, 2026\n")
    path = Path(ok(client.post("/api/recap/save", json={"start": "", "end": "", "include_private": False}))["path"])
    saved = path.read_text(encoding="utf-8")
    assert path.name == f"Recap_{DAY}.md" and saved == markdown and EM not in saved


# ---------------------------------------------------------------------------
# Item 9: a hand edit pauses Quillstream; Overwrite restores the app version
# ---------------------------------------------------------------------------

def test_hand_edit_pauses_quillstream_and_overwrite_restores_the_app_version(ctx, client):
    val = boot(ctx)["Quillstream"]
    vendors, _ = roots(ctx)
    notes = vendors / "Quillstream" / "Quillstream_Notes.md"
    save(client, DAY, up("a", "@Quillstream first note", pos=1.0))
    assert ctx.sync.sync_one(val)["result"] == "created"
    ino = notes.stat().st_ino
    with open(notes, "a", encoding="utf-8", newline="\n") as f:
        f.write("\nA hand edit\n")
    edited = fingerprint(notes)

    save(client, DAY, up("b", "@Quillstream second note", pos=2.0))
    result = ctx.sync.sync_one(val)
    assert (result["result"], result["status"]) == ("edited", "paused_edited")
    assert fingerprint(notes) == edited                                    # the hand edit is left alone
    status = ok(client.get("/api/sync/status"))
    vendor = next(v for v in status["vendors"] if v["category_id"] == val)
    assert (status["global"], vendor["status"], vendor["detail"]) == ("paused", "paused_edited",
                                                                      "Edited outside the app")
    assert any(e["action"] == "pause" and e["result"] == "edited" for e in status["events"])
    record = ok(client.get(f"/api/categories/{val}/record"))
    assert record["sync"]["status"] == "paused_edited"                     # the record page's banner

    save(client, DAY, up("c", "@Quillstream third note", pos=3.0))
    assert ctx.sync.sync_one(val)["status"] == "paused_edited"             # stays paused on later changes
    assert fingerprint(notes) == edited

    restored = ok(client.post(f"/api/sync/{val}/overwrite"))
    assert (restored["status"], restored["detail"]) == ("ok", None)
    text = notes.read_text(encoding="utf-8")
    assert "hand edit" not in text and "third note" in text and "second note" in text
    assert notes.stat().st_ino == ino                                      # same file, written in place
    save(client, DAY, up("d", "@Quillstream fourth note", pos=4.0))
    assert ctx.sync.sync_one(val)["result"] == "written"                   # syncing resumes
    assert "fourth note" in notes.read_text(encoding="utf-8")
    assert vendor_statuses(client)["Quillstream"]["status"] == "ok"


# ---------------------------------------------------------------------------
# Item 10: Quit flushes, a relaunch keeps everything, a dated backup exists
# ---------------------------------------------------------------------------

class FakeServer:
    should_exit = False


def test_quit_flushes_writes_and_a_relaunch_keeps_everything_with_a_dated_backup(ctx, client):
    ids = boot(ctx)
    val = ids["Quillstream"]
    vendors, mirror = roots(ctx)
    notes = vendors / "Quillstream" / "Quillstream_Notes.md"
    server = FakeServer()
    ctx.jobs = Jobs(ctx)                                 # not started: nothing runs until Quit flushes
    ctx.shutdown = make_shutdown(ctx, server)            # what the launcher sets
    save(client, DAY, up("h", "## @Quillstream renewal call", pos=1.0),
         up("t", "[ ] send revised form due:fri wait:[Caleb Nwosu]", "h", 1.0))
    ok(client.patch("/api/settings", json={"theme": "dark"}))
    assert f"sync:{val}" in pending(ctx.jobs) and not notes.exists()

    assert ok(client.post("/api/quit")) == {"ok": True}
    assert server.should_exit is True and pending(ctx.jobs) == {}
    assert "send revised form" in notes.read_text(encoding="utf-8")       # the queued write ran first
    assert (mirror / "Daily" / "2026-11" / f"{DAY}.md").is_file()

    made = ctx.backups.backup_if_due()                                     # on this PC, and a copy for Claude
    backup = Path(made["local"])
    assert (made["result"], made["mirror"]) == ("created", "created")
    assert backup == ctx.profile.data_dir / "backups" / f"daybook_{DAY}.db"
    assert (mirror / "_backups" / f"daybook_{DAY}.db").read_bytes() == backup.read_bytes()
    assert ctx.backups.backup_if_due()["result"] == "exists"              # once a day
    with closing(sqlite3.connect(f"{backup.as_uri()}?mode=ro", uri=True)) as copy:
        assert copy.execute("SELECT COUNT(*) FROM blocks WHERE deleted_at IS NULL").fetchone()[0] == 2
        assert copy.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    ctx.close()

    again = build_context(ctx.profile)                   # relaunch on the same profile
    try:
        relaunched = TestClient(create_app(again), base_url=f"http://127.0.0.1:{again.listen_port}")
        relaunched.headers.update({"X-Daybook": "1", "X-Daybook-Client": "after-relaunch"})
        day = ok(relaunched.get(f"/api/days/{DAY}"))
        assert [b["id"] for b in day["blocks"]] == ["h", "t"]
        assert day["blocks"][1]["task"]["waiting_name"] == "Caleb Nwosu"
        boot_data = ok(relaunched.get("/api/bootstrap"))
        assert boot_data["settings"]["theme"] == "dark"
        assert {"Quillstream", "Kestrelware", "Mossgate"} <= {c["name"] for c in boot_data["categories"]}
        assert "Caleb Nwosu" in {p["name"] for p in boot_data["people"]}
        assert [t["id"] for t in ok(relaunched.get("/api/radar"))["tasks"]] == ["t"]
        assert backup.is_file() and (mirror / "_backups" / f"daybook_{DAY}.db").is_file()
        assert ok(relaunched.get("/api/bootstrap"))["backup"]["last_date"] == DAY
    finally:
        again.close()


# ---------------------------------------------------------------------------
# Jobs: files follow 10 seconds after the last change
# ---------------------------------------------------------------------------

def test_jobs_write_vendor_and_mirror_files_10_seconds_after_the_last_change(ctx, client):
    ids = boot(ctx)
    val, hyl = ids["Quillstream"], ids["Kestrelware"]
    vendors, mirror = roots(ctx)
    notes = vendors / "Quillstream" / "Quillstream_Notes.md"
    jobs = ctx.jobs = Jobs(ctx)
    try:
        save(client, DAY, up("a", "@Quillstream first note", pos=1.0))
        queued = pending(jobs)
        assert 9.0 <= queued[f"sync:{val}"] <= 10.0
        assert {f"mirror:day:{DAY}", f"mirror:cat:{val}", "mirror:open"} <= set(queued)
        vendor = vendor_statuses(client)["Quillstream"]
        assert (vendor["status"], vendor["detail"]) == ("pending", "Writes in a few seconds")

        # a job queued for a vendor with nothing to say does not show as pending
        categories.update_category(ctx, hyl, {"aliases": ["Kestrelware Software"]})
        assert f"sync:{hyl}" in pending(jobs) and vendor_statuses(client)["Kestrelware"]["status"] == "none"

        save(client, DAY, up("b", "@Quillstream second note", pos=2.0))     # coalesces into the same job
        assert sorted(k for k in pending(jobs) if k.startswith("sync:")) == sorted([f"sync:{val}", f"sync:{hyl}"])
        assert not notes.exists()
        jobs.flush()                                                     # what 10 quiet seconds (or Quit) do
        text = notes.read_text(encoding="utf-8")
        assert "first note" in text and "second note" in text
        assert pending(jobs) == {} and not list((vendors / "Kestrelware").glob("*_Notes.md"))
        for rel in (f"Daily/2026-11/{DAY}.md", "Library/Vendors/Quillstream.md", "Open_Tasks_CURRENT.md"):
            assert (mirror / rel).is_file(), rel

        # with the worker running and a short debounce, the file follows on its own
        jobs.sync_delay_s = jobs.mirror_delay_s = 1.0
        jobs.tick_s = 3600.0
        jobs.start()
        save(client, DAY, up("c", "@Quillstream third note", pos=3.0))
        assert "third note" not in notes.read_text(encoding="utf-8")     # never during the request
        deadline = time.monotonic() + 15
        while "third note" not in notes.read_text(encoding="utf-8") and time.monotonic() < deadline:
            time.sleep(0.05)
        assert "third note" in notes.read_text(encoding="utf-8")
        assert vendor_statuses(client)["Quillstream"]["status"] == "ok"
    finally:
        jobs.stop(flush=True, timeout=15)
        ctx.jobs = None


def test_closing_a_task_on_a_day_without_notes_still_updates_that_days_mirror_file(ctx, client, clock):
    boot(ctx)
    _, mirror = roots(ctx)
    clock.set(datetime(2026, 10, 30, 9, 0))
    save(client, "2026-10-30", up("t", "[ ] @Quillstream ask for the W-9", pos=1.0))
    clock.set(datetime(2026, 11, 3, 15, 42))
    jobs = ctx.jobs = Jobs(ctx)
    try:
        ok(client.post("/api/tasks/t/status", json={"status": "done"}))     # from the Radar; nothing typed today
        assert ok(client.get(f"/api/days/{DAY}"))["blocks"] == []
        assert {f"mirror:day:{DAY}", "mirror:day:2026-10-30", "mirror:open"} <= set(pending(jobs))
        jobs.flush()
        today_file = (mirror / "Daily" / "2026-11" / f"{DAY}.md").read_text(encoding="utf-8")
        assert "## Notes\nNone\n" in today_file
        assert "## Tasks closed (1)\n- [x] @Quillstream ask for the W-9 (closed Nov 3, 2026)\n" in today_file
    finally:
        jobs.stop(flush=False, timeout=5)
        ctx.jobs = None


def test_changing_the_user_name_rewrites_the_generated_by_line(ctx, client):
    val = boot(ctx)["Quillstream"]
    vendors, mirror = roots(ctx)
    notes = vendors / "Quillstream" / "Quillstream_Notes.md"
    save(client, DAY, up("a", "@Quillstream first note", pos=1.0))
    ctx.sync.sync_one(val)
    ctx.mirror.startup()
    assert "from Dana Whitlock's daily notes" in notes.read_text(encoding="utf-8")
    ok(client.patch("/api/settings", json={"user_name": "C. Whitlock"}))       # no jobs in tests: runs inline
    for path in (notes, mirror / "README.md", mirror / "Open_Tasks_CURRENT.md"):
        text = path.read_text(encoding="utf-8")
        assert "Dana Whitlock" not in text and "C. Whitlock" in text, path


def test_setting_and_clearing_the_vendors_folder_rewrites_how_to_use(ctx, client):
    """HOW_TO_USE.md in the folder Claude reads names the Vendors folder in its Vendor notes line, and has
    no such line, and no Pausing vendor sync section, while none is set, as on a new install. A change
    of the Vendors folder in Settings rewrites it at once, not at the next start."""
    vendors, folder = roots(ctx)
    how = folder / "HOW_TO_USE.md"
    ctx.settings.set("vendors_root", "")
    ctx.mirror.startup()                                                  # none set: the file the app wrote
    assert "Pausing vendor sync" not in how.read_text(encoding="utf-8")
    line = f"at the top of each vendor folder in {vendors}, about 10 seconds after a change."
    ok(client.patch("/api/settings", json={"vendors_root": str(vendors)}))   # no jobs in tests: runs inline
    text = how.read_text(encoding="utf-8")
    assert line in text and "\n## Pausing vendor sync\n" in text
    ok(client.patch("/api/settings", json={"vendors_root": ""}))
    text = how.read_text(encoding="utf-8")
    assert "Vendor notes" not in text and f"- This folder (the folder Claude reads): {folder}\n" in text
    assert "Pausing vendor sync" not in text


def test_launcher_preload_imports_uvicorn_and_fills_the_platform_cache():
    import platform
    import sys

    from daybook.__main__ import preload_web_server
    thread = preload_web_server()
    thread.join(60)
    assert not thread.is_alive() and "uvicorn.server" in sys.modules
    assert platform._uname_cache is not None


def test_launcher_retries_an_app_import_that_raced_the_preload(ctx, monkeypatch):
    import importlib
    import threading

    from daybook import __main__ as launcher
    real, calls = importlib.import_module, []

    def flaky(name, *args):
        calls.append(name)
        if name == "daybook.app" and calls.count(name) == 1:
            raise RuntimeError("deadlock detected by _ModuleLock('fastapi.routing')")
        return real(name, *args)
    monkeypatch.setattr(launcher.importlib, "import_module", flaky)
    done = threading.Thread(target=lambda: None)
    done.start()
    app = launcher.create_web_app(ctx, done)
    assert calls.count("daybook.app") == 2 and any(getattr(r, "path", "") == "/api/ping" for r in app.routes)

    def broken(name, *args):
        raise RuntimeError("something else")
    monkeypatch.setattr(launcher.importlib, "import_module", broken)
    with pytest.raises(RuntimeError, match="something else"):
        launcher.create_web_app(ctx, done)


def test_launcher_bind_outlasts_a_second_launchers_port_probe():
    import socket
    import threading

    from daybook import __main__ as launcher
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)    # what port_is_free does, held a moment
    probe.bind(("127.0.0.1", port))
    threading.Timer(0.08, probe.close).start()
    sock = launcher.bind_listener(port)
    try:
        assert sock.getsockname() == ("127.0.0.1", port)
        started = time.monotonic()
        with pytest.raises(OSError):
            launcher.bind_listener(port, tries=3)                 # really taken: gives up after the tries
        assert time.monotonic() - started < 2
    finally:
        sock.close()


def test_startup_jobs_on_a_fresh_profile_write_nothing_to_the_vendor_folders(ctx, client):
    vendors, mirror = roots(ctx)
    before = snapshot(vendors)
    jobs = ctx.jobs = Jobs(ctx)
    try:
        jobs.run_startup().join(60)
        steps = {s["name"]: s["result"] for s in jobs.status()["startup"]["steps"]}
        assert steps == {"backup": "ok", "categories": "ok", "people": "ok", "feed": "ok", "vendor sync": "ok",
                         "mirror": "ok", "purge": "ok"}
        assert {"Quillstream", "Kestrelware", "Mossgate", "Helpdesk"} <= {c["name"] for c in categories.list_categories(ctx)}
        assert people.find_by_name(ctx, "Caleb Nwosu")["vendor_category_id"] == ctx.store.category_id_for("Quillstream")
        assert ctx.feed.status()["as_of"] is not None
        for rel in ("README.md", "HOW_TO_USE.md", "Open_Tasks_CURRENT.md", f"_backups/daybook_{DAY}.db"):
            assert (mirror / rel).is_file(), rel
        assert (ctx.profile.data_dir / "backups" / f"daybook_{DAY}.db").is_file()    # and the copy on this PC
        status = ok(client.get("/api/sync/status"))
        assert status["global"] == "ok" and {v["status"] for v in status["vendors"]} == {"none"}
        jobs.stop(flush=True, timeout=15)                 # runs the jobs the first run queued
        assert snapshot(vendors) == before                # no notes yet: no notes file anywhere
    finally:
        jobs.stop(flush=False, timeout=5)
        ctx.jobs = None
