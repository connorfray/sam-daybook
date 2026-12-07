"""HTTP API (CONTRACTS section 12) against the temp profile.

test_scenario_calls_every_endpoint walks one realistic day through every endpoint
(the test fails if a route was never called). Smaller tests cover the error mapping,
settings rules, background work through jobs, and a real Uvicorn server on port 8781, plus
one on a free port that Windows PowerShell 5.1 reads accented notes from.
"""
from __future__ import annotations

import errno
import http.client
import json
import logging
import os
import re
import socket
import sqlite3
import subprocess
import threading
import time
from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from daybook import __version__, categories, config, people, places, shortcuts
from daybook.app import NO_TELEMETRY, SERVER_ERROR, create_app, page_title
from daybook.context import build_context
from daybook.db import Database
from daybook.mirror import MARKER
from daybook.text import has_forbidden_dash
from tests import builders

DAY = "2026-11-03"
SMOKE_PORT = 8781
EM = chr(0x2014)


def up(bid, body, parent=None, pos=1.0, base=None, **fields):
    block = {"id": bid, "parent_id": parent, "position": pos, "body": body, "private": False,
             "collapsed": False, "task_ref": None, "conflict_of": None}
    block.update(fields)
    return {"op": "upsert", "base": base, "block": block}


def ok(response, status=200):
    assert response.status_code == status, (response.request.method, str(response.request.url),
                                            response.status_code, response.text)
    return response.json()


def same(a, b) -> bool:
    return os.path.samefile(str(a), str(b))


@pytest.fixture
def seen(client):
    """(method, path) of every request the client sends."""
    calls = []
    client.event_hooks["request"].append(lambda request: calls.append((request.method, request.url.path)))
    return calls


# ---------------------------------------------------------------------------
# One realistic day, every endpoint
# ---------------------------------------------------------------------------

def test_scenario_calls_every_endpoint(client, ctx, seen, monkeypatch, tmp_path):
    vendors_root = Path(ctx.settings.get("vendors_root"))
    mirror_root = Path(ctx.settings.get("mirror_root"))

    # -- the app shell --------------------------------------------------------
    assert ok(client.get("/api/ping")) == {"app": "sam-daybook", "profile": "test", "version": __version__,
                                           "pid": os.getpid(), "install_id": ctx.db.install_id()}
    page = client.get("/")
    assert page.status_code == 200 and 'id="app"' in page.text
    assert client.head("/").status_code == 200
    assert client.get("/static/js/api.js").status_code == 200
    assert set(ok(client.get("/api/help"))) == {"typing", "note_keys", "app_keys", "radar_keys", "claude",
                                                "without_claude"}         # Help and shortcuts (tests/test_help.py)

    # first run, as the startup jobs do it: map the fake vendor folders, seed people
    categories.first_run(ctx)
    people.seed(ctx)
    ctx.settings.set("fiscal_year_start_month", 7)          # a fiscal year that starts in July

    boot = ok(client.get("/api/bootstrap"))
    assert (boot["app"], boot["today"], boot["fy_quarter"], boot["profile"]) == ("sam-daybook", DAY, "FY27 Q2", "test")
    assert boot["now"].startswith(DAY + "T15:42")
    assert boot["sync"] == {"mode": "live", "global": "ok"} and boot["feed"] == {"as_of": None, "warnings": []}
    assert boot["settings"]["user_name"] == "Dana Whitlock" and "seed_v1_done" not in boot["settings"]
    names = {c["name"]: c for c in boot["categories"]}
    assert {"Quillstream", "Kestrelware", "Mossgate", "Helpdesk"} <= set(names)
    val, hyl, mossgate, sn = (names[n]["id"] for n in ("Quillstream", "Kestrelware", "Mossgate", "Helpdesk"))
    caleb = next(p for p in boot["people"] if p["name"] == "Caleb Nwosu")

    # -- categories -----------------------------------------------------------
    listed = ok(client.get("/api/categories"))["items"]
    assert [c["name"] for c in listed] == sorted((c["name"] for c in listed), key=str.casefold)
    topic = ok(client.post("/api/categories", json={"name": "Runehall"}))
    assert (topic["kind"], topic["source"], topic["token"]) == ("topic", "user", "@Runehall")
    assert client.post("/api/categories", json={"name": "runehall"}).status_code == 409
    assert client.post("/api/categories", json={"name": "Osprey"}).status_code == 409     # Quillstream's alias
    assert client.post("/api/categories", json={"name": "bad [name]"}).status_code == 400
    runehall = ok(client.patch(f"/api/categories/{topic['id']}", json={"aliases": ["Runehall Workforce"], "pinned": True}))
    assert runehall["aliases"] == ["Runehall Workforce"] and runehall["pinned"] is True
    assert client.patch("/api/categories/999", json={"pinned": True}).status_code == 404
    (vendors_root / "Runehall").mkdir()
    runehall = ok(client.post(f"/api/categories/{topic['id']}/remap", json={"folder_path": str(vendors_root / "Runehall")}))
    assert (runehall["kind"], runehall["folder_name"], runehall["sync_enabled"]) == ("vendor", "Runehall", True)
    outside = client.post(f"/api/categories/{topic['id']}/remap", json={"folder_path": str(tmp_path)})
    assert outside.status_code == 400
    rescan = ok(client.post("/api/categories/rescan"))
    assert rescan["added"] == [] and rescan["missing"] == []
    ok(client.patch(f"/api/categories/{sn}", json={"hidden": True}))
    assert sn not in [r["id"] for r in ok(client.get("/api/library", params={"kind": "topic"}))["items"]]
    topics = ok(client.get("/api/library", params={"kind": "topic", "include_hidden": "1"}))["items"]
    assert sn in [r["id"] for r in topics] and all(r["sync_status"] is None for r in topics)

    # -- a day of notes -------------------------------------------------------
    ops = [up("h1", "## @Quillstream renewal call", pos=1.0),
           up("c1", "Rep confirmed annual invoicing in writing", "h1", 1.0),
           up("c2", "Domain allowance unchanged", "h1", 2.0),
           up("c3", "Three quotes in; the 36-month one is the anchor", "h1", 3.0),
           up("t1", "[ ] send revised form due:fri wait:[Caleb Nwosu]", "h1", 4.0)]
    saved = ok(client.post(f"/api/days/{DAY}/ops", json={"ops": ops}))
    blocks = {b["id"]: b for b in saved["blocks"]}
    assert set(blocks) == {"h1", "c1", "c2", "c3", "t1"} and saved["conflicts"] == [] and saved["tasks_changed"]
    task = blocks["t1"]
    assert task["body"] == "[ ] send revised form due:2026-11-06 wait:[Caleb Nwosu]"
    assert task["task"]["due"] == "2026-11-06" and task["task"]["waiting_on"] == caleb["id"]
    for bid in ("c1", "c2", "c3", "t1"):
        assert {"id": val, "inherited": True} in blocks[bid]["categories"]
    assert ctx.db.one("SELECT updated_by FROM blocks WHERE id='t1'")["updated_by"] == "test-client"
    day = ok(client.get(f"/api/days/{DAY}"))
    assert [b["id"] for b in day["blocks"]] == ["h1", "c1", "c2", "c3", "t1"] and day["is_today"] is True

    radar = ok(client.get("/api/radar"))
    row = next(t for t in radar["tasks"] if t["id"] == "t1")
    assert (row["due"], row["waiting_name"], row["waiting_on"]) == ("2026-11-06", "Caleb Nwosu", caleb["id"])
    assert radar["is_now"] is True and radar["counts"]["waiting"] == 1
    past = ok(client.get("/api/radar", params={"as_of": "2026-11-02"}))
    assert past["is_now"] is False and past["tasks"] == [] and past["closed"] == []
    assert radar["closed"] == []
    assert client.get("/api/radar", params={"as_of": "11/02"}).status_code == 400

    # -- task actions ---------------------------------------------------------
    detail = ok(client.get("/api/tasks/t1"))
    assert detail["task"]["text"] == "send revised form" and detail["updates"] == []
    update = ok(client.post("/api/tasks/t1/update"))
    assert (update["task_ref"], update["day"], update["ref_task"]["text"]) == ("t1", DAY, "send revised form")
    ok(client.post(f"/api/days/{DAY}/ops", json={"ops": [
        up(update["id"], "Sent the form to Caleb", pos=update["position"], task_ref="t1", base=update["updated_at"])]}))
    detail = ok(client.get("/api/tasks/t1"))
    assert detail["task"]["updates"] == 1 and [g["day"] for g in detail["updates"]] == [DAY]
    moved = ok(client.post("/api/tasks/t1/due", json={"due": "2026-11-09"}))
    assert moved["task"]["due"] == "2026-11-09"
    assert client.post("/api/tasks/t1/due", json={"due": "fri"}).status_code == 400
    ok(client.post("/api/tasks/t1/due", json={"due": "2026-11-06"}))
    assert ok(client.post("/api/tasks/t1/waiting", json={"name": "Hannah Lindqvist"}))["task"]["waiting_name"] == "Hannah Lindqvist"
    back = ok(client.post("/api/tasks/t1/waiting", json={"name": "caleb nwosu"}))
    assert back["task"]["waiting_name"] == "Caleb Nwosu" and back["task"]["waiting_on"] == caleb["id"]
    quick = ok(client.post("/api/tasks/quick", json={"text": "call AP about the invoice @kestrelware due:tomorrow"}))
    assert quick["body"] == "[ ] call AP about the invoice @Kestrelware due:2026-11-04" and quick["day"] == DAY
    assert client.post("/api/tasks/quick", json={"text": "  "}).status_code == 400
    private = ok(client.post(f"/api/days/{DAY}/append", json={"body": "@Quillstream private pricing view", "private": True}))
    assert private["private"] is True and private["eff_private"] is True and private["parent_id"] is None

    done = ok(client.post("/api/tasks/t1/status", json={"status": "done"}))
    assert done["body"].startswith("[x] ") and (done["task"]["status"], done["task"]["closed_on"]) == ("done", DAY)
    radar = ok(client.get("/api/radar"))
    assert "t1" not in [t["id"] for t in radar["tasks"]] and [t["id"] for t in radar["closed"]] == ["t1"]
    assert radar["closed"][0]["status"] == "done" and radar["closed"][0]["closed_on"] == DAY
    assert client.post("/api/tasks/t1/status", json={"status": "finished"}).status_code == 400

    # -- the Quillstream record --------------------------------------------------
    rec = ok(client.get(f"/api/categories/{val}/record"))
    assert rec["category"]["name"] == "Quillstream" and rec["sync"]["category_id"] == val
    assert "t1" in [t["id"] for t in rec["closed_tasks"]] and "t1" not in [t["id"] for t in rec["open_tasks"]]
    entries = rec["timeline"][0]["entries"]
    assert rec["timeline"][0]["day"] == DAY and entries[0]["block"]["id"] == "h1"
    assert [e["block"]["id"] for e in entries[0]["children"]] == ["c1", "c2", "c3", "t1"]
    assert {update["id"], private["id"]} <= {e["block"]["id"] for e in entries}     # the app shows private notes
    assert {"Caleb Nwosu", "Hannah Lindqvist", "Marcus Oyelaran"} <= {p["name"] for p in rec["people"]}
    assert rec["key_dates"] == [] and rec["feed_as_of"] is None                      # before the first refresh
    assert ok(client.get(f"/api/categories/{sn}/record"))["sync"] is None
    assert client.get("/api/categories/999/record").status_code == 404

    note = ok(client.post(f"/api/categories/{val}/note", json={"text": "Quote came in at 3% uplift"}))
    assert note["body"] == "@Quillstream Quote came in at 3% uplift" and note["parent_id"] is None
    note = ok(client.post(f"/api/categories/{val}/note", json={"text": "[ ] chase the PO due:+2"}))
    assert note["body"] == "[ ] @Quillstream chase the PO due:2026-11-05" and note["kind"] == "task"
    note = ok(client.post(f"/api/categories/{val}/note", json={"text": "Renewal call with @osprey"}))
    assert note["body"] == "Renewal call with @Quillstream"
    assert client.post(f"/api/categories/{val}/note", json={"text": " "}).status_code == 400

    # -- search, dates, history -----------------------------------------------
    found = ok(client.get("/api/search", params={"q": "revised"}))
    assert [t["id"] for t in found["tasks"]] == ["t1"] and "<mark>" in found["tasks"][0]["snippet"]
    found = ok(client.get("/api/search", params={"q": "invoicing", "category": val, "from": "2026-11-01", "to": DAY}))
    assert [n["block_id"] for n in found["notes"]] == ["c1"]
    assert ok(client.get("/api/search", params={"q": "invoice", "open_only": "1"}))["notes"] == []
    for q in ("PO-1234", "due:fri", '"', 'a"b', "NEAR(", "*", "x" * 5000):
        assert ok(client.get("/api/search", params={"q": q}))["q"] == q
    assert ok(client.get("/api/dates/parse", params={"q": "oct 28"})) == {"date": "2026-10-28",
                                                                         "label": "Wed, Oct 28, 2026"}
    assert ok(client.get("/api/dates/parse", params={"q": "someday"})) == {"date": None, "label": None}
    history = ok(client.get("/api/history", params={"month": "2026-11"}))
    assert [d["date"] for d in history["days"]] == [DAY] and history["days"][0]["closed"] == 1
    assert client.get("/api/history", params={"month": "2026-13"}).status_code == 400

    # -- renewal dates feed ---------------------------------------------------
    assert ok(client.get("/api/feed/status"))["as_of"] is None
    refreshed = ok(client.post("/api/feed/refresh"))
    assert refreshed["ok"] is True and refreshed["tracker"]["rows"] > 0
    assert ok(client.get("/api/feed/status"))["as_of"] == refreshed["as_of"]
    coming = ok(client.get("/api/coming-up", params={"days": 60, "past": 14}))
    by_key = {i["key"]: i for i in coming["items"]}
    notice = by_key["tracker:quillstream#1|notice"]
    assert notice["date"] == "2026-11-13" and val in notice["category_ids"] and notice["feed_key"] == notice["key"]
    assert by_key["tracker:kestrelware archive#1|notice"]["past_due"] is True
    assert by_key[f"task:{quick['id']}"]["date"] == "2026-11-04"
    assert client.get("/api/coming-up", params={"days": "soon"}).status_code == 400
    rows = ok(client.get("/api/feed/rows", params={"q": "quillstream"}))["rows"]
    row_key = next(r["row_key"] for r in rows if r["source"] == "tracker")
    unlinked = ok(client.post(f"/api/categories/{val}/feed-links", json={"row_key": row_key, "action": "unlink"}))
    assert row_key not in {i["row_key"] for i in unlinked["key_dates"]}
    cleared = ok(client.post(f"/api/categories/{val}/feed-links", json={"row_key": row_key, "action": "clear"}))
    assert row_key in {i["row_key"] for i in cleared["key_dates"]}
    assert client.post(f"/api/categories/{val}/feed-links", json={"row_key": row_key, "action": "x"}).status_code == 400
    assert client.post(f"/api/categories/{val}/feed-links",
                       json={"row_key": "tracker:nope#1", "action": "link"}).status_code == 404
    made = ok(client.post("/api/feed/make-task", json={"key": notice["feed_key"]}))
    assert made["body"] == "[ ] Quillstream: non-renewal notice by @Quillstream due:2026-11-13" and made["day"] == DAY
    assert client.post("/api/feed/make-task", json={"key": "tracker:nope#1|end"}).status_code == 404
    rec = ok(client.get(f"/api/categories/{val}/record"))
    assert rec["key_dates"] and rec["feed_as_of"] == refreshed["as_of"]

    vendors = {r["name"]: r for r in ok(client.get("/api/library", params={"kind": "vendor"}))["items"]}
    assert vendors["Quillstream"]["next_date"]["date"] == "2026-11-08"          # matrix quote expiry
    assert vendors["Quillstream"]["open_tasks"] == 2 and vendors["Quillstream"]["last_note_day"] == DAY
    assert isinstance(vendors["Quillstream"]["sync_status"], str)
    assert client.get("/api/library", params={"kind": "people"}).status_code == 400

    # -- people ---------------------------------------------------------------
    everyone = ok(client.get("/api/people"))["items"]
    assert {"Caleb Nwosu", "Priyanka Raman", "Corvane orders and billing"} <= {p["name"] for p in everyone}
    pat = ok(client.post("/api/people", json={"name": "Pat Jones", "role": "AP specialist", "side": "internal"}))
    assert (pat["side"], pat["source"], pat["active"]) == ("Internal", "manual", True)
    assert client.post("/api/people", json={"name": "pat  jones"}).status_code == 409
    assert ok(client.post("/api/people", json={"name": "Vendor Desk", "source": "inline"}))["source"] == "inline"
    pat = ok(client.patch(f"/api/people/{pat['id']}", json={"role": "AP lead"}))
    assert pat["role"] == "AP lead" and pat["locked_fields"] == ["role"]
    assert client.patch(f"/api/people/{pat['id']}", json={"name": "Caleb Nwosu"}).status_code == 409
    profile_page = ok(client.get(f"/api/people/{caleb['id']}/page"))
    assert "t1" in [t["id"] for t in profile_page["closed_tasks"]] and profile_page["vendor"]["id"] == val
    assert client.get("/api/people/9999/page").status_code == 404
    reseeded = ok(client.post("/api/people/refresh-seed"))
    assert reseeded["added"] == 0 and reseeded["warnings"] == []

    # -- recap ----------------------------------------------------------------
    recap = ok(client.get("/api/recap", params={"start": "2026-11-02", "end": DAY}))
    assert recap["title"] == "Recap, Nov 2, 2026 to Nov 3, 2026"
    assert [s["key"] for s in recap["sections"]] == ["closed", "overdue", "due7", "waiting", "coming", "notes"]
    assert recap["sections"][0]["count"] == 1 and "send revised form" in recap["sections"][0]["groups"][0]["lines"][0]
    assert not has_forbidden_dash(recap["text"]) and not has_forbidden_dash(recap["markdown"])
    with_private = ok(client.get("/api/recap", params={"start": "2026-11-02", "end": DAY, "include_private": "1"}))
    assert with_private["include_private"] is True
    assert with_private["sections"][5]["count"] > recap["sections"][5]["count"]
    default = ok(client.get("/api/recap"))
    assert (default["start"], default["end"]) == ("2026-11-02", DAY)
    assert client.get("/api/recap", params={"start": DAY, "end": "2026-11-01"}).status_code == 400
    saved_recap = ok(client.post("/api/recap/save", json={"start": "2026-11-02", "end": DAY, "include_private": False}))
    recap_path = Path(saved_recap["path"])
    assert same(recap_path, mirror_root / "Recaps" / f"Recap_{DAY}.md")
    assert recap_path.read_text(encoding="utf-8").startswith("# Recap, Nov 2, 2026 to Nov 3, 2026")

    # -- vendor sync on the fake Vendors root ---------------------------------
    notes_file = vendors_root / "Quillstream" / "Quillstream_Notes.md"
    status = ok(client.get("/api/sync/status"))
    assert status["mode"] == "live" and {"Quillstream", "Kestrelware", "Mossgate", "Runehall"} <= {v["name"] for v in status["vendors"]}
    planned = ok(client.get("/api/sync/planned"))
    plan = {p["name"]: p for p in planned["items"]}
    assert planned["mode"] == "live" and planned["generated_at"].startswith(DAY)
    assert plan["Quillstream"]["action"] == "create" and Path(plan["Quillstream"]["path"]).name == "Quillstream_Notes.md"
    assert plan["Mossgate"]["action"] == "skip" and not notes_file.exists()

    dry = ok(client.post("/api/sync/mode", json={"mode": "dry_run"}))
    assert (dry["mode"], dry["global"]) == ("dry_run", "dry_run")
    assert {v["name"]: v["status"] for v in dry["vendors"]}["Quillstream"] == "planned" and not notes_file.exists()
    refused = client.post(f"/api/sync/{val}/overwrite")
    assert refused.status_code == 403 and "Live" in refused.json()["error"]
    live = ok(client.post("/api/sync/mode", json={"mode": "live"}))
    assert {v["name"]: v["status"] for v in live["vendors"]}["Quillstream"] == "ok"
    text = notes_file.read_text(encoding="utf-8")
    assert text.startswith("# Quillstream notes") and "Rep confirmed annual invoicing in writing" in text
    assert "private pricing" not in text and not (vendors_root / "Mossgate (Talmere)" / "Mossgate_Notes.md").exists()
    notes_file.write_text(text + "\nHand edit\n", encoding="utf-8")
    assert ok(client.post(f"/api/sync/{val}/resume"))["status"] == "paused_edited"
    assert ok(client.post(f"/api/sync/{val}/overwrite"))["status"] == "ok"
    assert "Hand edit" not in notes_file.read_text(encoding="utf-8")
    assert ok(client.post(f"/api/sync/{val}/stop"))["status"] == "off" and notes_file.exists()
    assert categories.get_category(ctx, val)["sync_enabled"] is False
    assert client.post("/api/sync/mode", json={"mode": "sometimes"}).status_code == 400
    assert client.post(f"/api/sync/{sn}/resume").status_code == 400          # a topic has no vendor file
    assert client.post("/api/sync/999/stop").status_code == 404

    # -- Open folder and Open file: paths come from the server only ----------
    opened = []
    monkeypatch.setattr(os, "startfile", lambda path: opened.append(path), raising=False)
    sneaky = {"target": "folder", "category_id": val, "path": r"C:\Windows", "folder_path": r"C:\Windows"}
    assert same(ok(client.post("/api/open", json=sneaky))["path"], vendors_root / "Quillstream")
    ok(client.post("/api/open", json={"target": "notes_file", "category_id": val}))
    for target in ("mirror", "logs", "data"):
        ok(client.post("/api/open", json={"target": target}))
    expected = [vendors_root / "Quillstream", notes_file, mirror_root, ctx.profile.logs_dir, ctx.profile.data_dir]
    assert len(opened) == len(expected) and all(same(a, b) for a, b in zip(opened, expected))
    for body, code in (({"target": r"C:\Windows\System32\cmd.exe"}, 400), ({"target": "file", "path": str(notes_file)}, 400),
                       ({"path": str(notes_file)}, 400), ({"target": "folder"}, 400),
                       ({"target": "folder", "category_id": sn}, 404), ({"target": "folder", "category_id": 999}, 404),
                       ({"target": "notes_file", "category_id": mossgate}, 404), ({"target": "backups"}, 404)):
        assert client.post("/api/open", json=body).status_code == code, body
    assert len(opened) == len(expected)

    # -- settings ---------------------------------------------------------------
    login = []
    monkeypatch.setattr(shortcuts, "set_start_at_login", lambda enabled, name: login.append((enabled, name)))
    current = ok(client.get("/api/settings"))
    assert current["profile"]["name"] == "test" and current["restart_required"] == []
    assert same(current["profile"]["db_path"], ctx.profile.db_path) and "feed_state" not in current["settings"]
    changed = ok(client.patch("/api/settings", json={"theme": "dark", "start_at_login": True, "port": 8800}))
    assert changed["settings"]["theme"] == "dark" and changed["restart_required"] == ["port"]
    assert login == [(True, "test")]
    new_root = tmp_path / "Vendors2"
    (new_root / "Tessaly").mkdir(parents=True)
    changed = ok(client.patch("/api/settings", json={"vendors_root": str(new_root), "port": 8799}))
    assert changed["settings"]["vendors_root"] == str(new_root) and changed["settings"]["sync_mode"] == "dry_run"
    assert changed["restart_required"] == []
    after = {c["name"]: c for c in ok(client.get("/api/categories"))["items"]}
    assert after["Tessaly"]["kind"] == "vendor" and after["Quillstream"]["folder_missing"] is True

    # -- recently deleted ---------------------------------------------------------
    c3 = next(b for b in ok(client.get(f"/api/days/{DAY}"))["blocks"] if b["id"] == "c3")
    gone = ok(client.post(f"/api/days/{DAY}/ops", json={"ops": [{"op": "delete", "id": "c3", "base": c3["updated_at"]}]}))
    assert gone["deleted"] == ["c3"]
    deleted = ok(client.get("/api/deleted"))["items"]
    assert deleted[0]["id"] == "c3" and deleted[0]["text"].startswith("Three quotes")
    restored = ok(client.post("/api/deleted/c3/restore"))
    assert restored["deleted_at"] is None and restored["parent_id"] == "h1"
    assert client.post("/api/deleted/nope/restore").status_code == 404

    # -- Quit ---------------------------------------------------------------------
    stops = []
    ctx.shutdown = lambda: stops.append("stop")
    assert ok(client.post("/api/quit")) == {"ok": True}
    assert stops == ["stop"]

    # every route was called at least once
    missing = [f"{method} {route.path}" for route in client.app.routes if isinstance(route, APIRoute)
               for method in sorted(route.methods)
               if not any(m == method and route.path_regex.match(p) for m, p in seen)]
    assert missing == []


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

def error_of(response, status) -> str:
    assert response.status_code == status, (response.status_code, response.text)
    message = response.json()["error"]
    assert message and not has_forbidden_dash(message)
    return message


def test_errors_map_to_status_codes(client, ctx, monkeypatch):
    error_of(client.get("/api/days/2026-02-30"), 400)                                    # ValueError
    error_of(client.get("/api/tasks/missing"), 404)                                      # LookupError
    error_of(client.post("/api/days/2026-11-03/ops", content=b"{nope", headers={"Content-Type": "application/json"}), 400)
    error_of(client.post("/api/days/2026-11-03/ops", json=[1, 2]), 400)
    error_of(client.post("/api/days/2026-11-03/ops", json={"ops": "nope"}), 400)
    ok(client.post("/api/categories", json={"name": "Runehall"}))
    assert "already used" in error_of(client.post("/api/categories", json={"name": "RUNEHALL"}), 409)   # NameTaken
    ok(client.post("/api/people", json={"name": "Pat Jones"}))
    error_of(client.post("/api/people", json={"name": "pat jones"}), 409)               # people.NameTaken
    categories.rescan_vendors(ctx)
    ctx.settings.set("sync_mode", "dry_run")
    val = next(c["id"] for c in categories.list_categories(ctx) if c["name"] == "Quillstream")
    error_of(client.post(f"/api/sync/{val}/overwrite"), 403)                             # PermissionError
    assert error_of(client.get("/api/nothing"), 404) == "Not found"
    assert error_of(client.delete("/api/ping"), 405) == "Method not allowed"
    assert error_of(client.get("/api/categories/abc/record"), 404) == "Category not found"

    monkeypatch.setattr(ctx.store, "get_day", lambda day: (_ for _ in ()).throw(ValueError(f"bad {EM} day")))
    assert error_of(client.get("/api/days/2026-11-03"), 400) == "bad, day"
    monkeypatch.setattr(ctx.store, "get_day", lambda day: (_ for _ in ()).throw(LookupError()))
    assert error_of(client.get("/api/days/2026-11-03"), 404) == "Not found"
    monkeypatch.setattr(ctx.mirror, "save_recap", lambda end, md: (_ for _ in ()).throw(RuntimeError("Disk is full")))
    assert error_of(client.post("/api/recap/save", json={}), 500) == "Disk is full"

    loose = TestClient(client.app, base_url=str(client.base_url), raise_server_exceptions=False)
    loose.headers.update(client.headers)
    monkeypatch.setattr(ctx.store, "radar", lambda as_of=None: 1 / 0)
    assert error_of(loose.get("/api/radar"), 500) == SERVER_ERROR
    assert SERVER_ERROR == "Something went wrong. Details are in app.log (Settings, App, Open logs folder)."
    monkeypatch.setattr(ctx.store, "task_detail", lambda bid: {}["missing"])
    assert error_of(loose.get("/api/tasks/t1"), 500) == SERVER_ERROR               # a KeyError is a bug, not a 404


# ---------------------------------------------------------------------------
# Storage failures (BE-F13): 503 with the data folder and the cause; a SQL bug stays a 500
# ---------------------------------------------------------------------------

def raiser(exc):
    def fn(*args):
        raise exc
    return fn


def sqlite_error(message, name=None):
    exc = sqlite3.OperationalError(message)
    if name is not None:
        exc.sqlite_errorname = name             # what sqlite3 sets on an error SQLite itself reports
    return exc


def test_a_full_disk_is_a_503_that_names_the_folder(client, ctx, monkeypatch):
    monkeypatch.setattr(ctx.store, "apply_ops", raiser(sqlite3.OperationalError("database or disk is full")))
    r = client.post("/api/days/2026-11-03/ops", json={"ops": []})
    assert r.status_code == 503 and str(ctx.profile.data_dir) in r.json()["error"]
    assert error_of(r, 503) == (f"SAM Daybook could not write to its data folder ({ctx.profile.data_dir}): "
                                "database or disk is full. Check that the disk has space, then try again.")


def test_a_read_only_database_is_a_503(client, ctx, monkeypatch):
    monkeypatch.setattr(ctx.store, "apply_ops", raiser(sqlite3.OperationalError("attempt to write a readonly database")))
    assert client.post("/api/days/2026-11-03/ops", json={"ops": []}).status_code == 503


def test_a_sql_bug_stays_a_500(client, ctx, monkeypatch):
    monkeypatch.setattr(ctx.store, "apply_ops", raiser(sqlite3.OperationalError("no such column: nope")))
    assert client.post("/api/days/2026-11-03/ops", json={"ops": []}).status_code == 500


def test_a_sql_bug_keeps_its_traceback_in_the_log(client, ctx, monkeypatch, caplog):
    monkeypatch.setattr(ctx.store, "get_day", raiser(sqlite3.OperationalError("no such column: nope")))
    with caplog.at_level(logging.ERROR, logger="daybook.app"):
        assert error_of(client.get("/api/days/2026-11-03"), 500) == SERVER_ERROR
    assert any(r.exc_info and "no such column" in str(r.exc_info[1]) for r in caplog.records)


def test_a_disk_error_from_windows_is_a_503(client, ctx, monkeypatch):
    # winerror 112: not enough space; 19: write protected (Windows makes that a PermissionError, else a 403); 21: not ready
    for exc in (OSError(errno.ENOSPC, "No space left on device"),
                OSError(None, "There is not enough space on the disk.", "x.tmp", 112),
                OSError(None, "The media is write protected.", "x.tmp", 19),
                OSError(None, "The device is not ready.", "x.tmp", 21)):
        monkeypatch.setattr(ctx.store, "apply_ops", raiser(exc))
        message = error_of(client.post("/api/days/2026-11-03/ops", json={"ops": []}), 503)
        assert message.startswith(f"SAM Daybook could not write to its data folder ({ctx.profile.data_dir}): ")
        assert message.endswith(". Check that the disk has space, then try again.") and ".." not in message
        assert exc.strerror.rstrip(".") in message
    monkeypatch.setattr(ctx.store, "apply_ops", raiser(PermissionError("Dry run is on")))
    assert error_of(client.post("/api/days/2026-11-03/ops", json={"ops": []}), 403) == "Dry run is on"


def test_storage_failure_reads_sqlite_names_messages_and_windows_errors():
    from daybook.app import storage_failure
    for name in ("SQLITE_FULL", "SQLITE_IOERR", "SQLITE_IOERR_WRITE", "SQLITE_READONLY_DBMOVED", "SQLITE_CANTOPEN",
                 "SQLITE_CORRUPT", "SQLITE_NOTADB"):
        assert storage_failure(sqlite_error("some text", name)), name
    for message in ("database or disk is full", "disk I/O error", "attempt to write a readonly database",
                    "unable to open database file", "database disk image is malformed", "file is not a database"):
        assert storage_failure(sqlite3.DatabaseError(message)), message
    for exc in (sqlite_error("no such column: nope", "SQLITE_ERROR"), sqlite3.OperationalError("no such table: x"),
                sqlite3.IntegrityError("UNIQUE constraint failed: blocks.id"), sqlite_error("full", "SQLITE_FULLY"),
                OSError(errno.ENOENT, "missing"), FileNotFoundError("x"), OSError(None, "Access is denied", "x", 5),
                ValueError("database or disk is full"), RuntimeError("disk I/O error")):
        assert not storage_failure(exc), exc
    for winerror in (19, 21, 39, 112):
        assert storage_failure(OSError(None, "Windows says no", "x", winerror)), winerror
    assert storage_failure(OSError(errno.ENOSPC, "No space left on device"))


def test_a_notice_date_that_is_not_set_reaches_every_endpoint_safely(client, ctx):
    """The test tracker's Talmere Data Fabric row: Notice Required Yes, notice date TBD (matched to Mossgate
    through the alias Talmere from the folder "Mossgate (Talmere)")."""
    categories.first_run(ctx)
    ok(client.post("/api/feed/refresh"))
    mossgate = next(c for c in categories.list_categories(ctx) if c["name"] == "Mossgate")
    record = ok(client.get(f"/api/categories/{mossgate['id']}/record"))
    assert [(i["kind"], i["date"], i["date_text"]) for i in record["key_dates"]] == [
        ("end", "2026-12-31", None), ("notice", None, "TBD")]                   # dated first
    end, notice = record["key_dates"]
    assert end["flags"] == ["PO not issued", "Notice date not set"]
    assert (notice["label"], notice["flags"], notice["past_due"]) == ("Non-renewal notice by", [], False)
    coming = ok(client.get("/api/coming-up", params={"days": 3660, "past": 3660}))["items"]
    assert coming and all(i["date"] for i in coming) and notice["key"] not in {i["key"] for i in coming}
    library = {r["name"]: r for r in ok(client.get("/api/library", params={"kind": "vendor"}))["items"]}
    assert library["Mossgate"]["next_date"]["key"] == end["key"]
    rows = ok(client.get("/api/feed/rows", params={"q": "talmere"}))["rows"]
    assert [(i["kind"], i["date"]) for i in rows[0]["items"]] == [("end", "2026-12-31"), ("notice", None)]
    assert ok(client.post(f"/api/categories/{mossgate['id']}/feed-links",
                          json={"row_key": notice["row_key"], "action": "link"}))["key_dates"][-1]["date"] is None
    made = ok(client.post("/api/feed/make-task", json={"key": notice["key"]}))
    assert made["body"] == "[ ] Talmere Data Fabric: non-renewal notice by TBD @Mossgate" and made["day"] == DAY
    assert (made["task"]["status"], made["task"]["due"]) == ("open", None)
    radar = ok(client.get("/api/radar"))
    assert [t["due"] for t in radar["tasks"] if t["id"] == made["id"]] == [None]
    recap = ok(client.get("/api/recap", params={"start": "2026-12-14", "end": "2026-12-20"}))
    coming_lines = [line for s in recap["sections"] if s["key"] == "coming" for g in s["groups"] for line in g["lines"]]
    assert coming_lines == ["Talmere Data Fabric: term ends Dec 31, 2026; PO not issued; notice date not set."]


def test_far_future_dates_are_a_400(client):
    error_of(client.get("/api/radar", params={"as_of": "9999-12-31"}), 400)
    error_of(client.get("/api/recap", params={"start": "9999-12-01", "end": "9999-12-20"}), 400)
    error_of(client.get("/api/recap", params={"start": "0001-01-01", "end": "2026-11-03"}), 400)
    error_of(client.get("/api/days/9999-12-31"), 400)
    assert ok(client.get("/api/dates/parse", params={"q": "12/31/9999"})) == {"date": None, "label": None}
    assert ok(client.get("/api/dates/parse", params={"q": "12/31/2999"}))["date"] == "2999-12-31"


def json_escape(code: int) -> str:
    """The JSON escape for one UTF-16 code unit (built here, so this file stays plain text)."""
    return chr(92) + "u" + format(code, "04x")


def send_raw(client, method: str, path: str, raw: str):
    return client.request(method, path, content=raw.encode("ascii"), headers={"Content-Type": "application/json"})


def test_half_an_emoji_in_the_raw_json_is_replaced_and_the_batch_saves(client, ctx):
    """E2: a lone surrogate escaped in the JSON (half an emoji, the escape for U+D83D) made the
    batch a 400 ('surrogates not allowed'), so nothing in it was stored. Every string the API
    accepts, keys included, now has each lone surrogate replaced with U+FFFD."""
    half, bad = json_escape(0xD83D), chr(0xFFFD)
    raw = ('{"ops": [{"op": "upsert", "base": null, "block": {"id": "a", "position": 1, "body": "plain note"}},'
           ' {"op": "upsert", "base": null, "block": {"id": "b", "position": 2, "body": "smile ' + half + ' here"}}]}')
    saved = ok(send_raw(client, "POST", f"/api/days/{DAY}/ops", raw))
    assert {b["id"]: b["body"] for b in saved["blocks"]} == {"a": "plain note", "b": "smile " + bad + " here"}
    day = ok(client.get(f"/api/days/{DAY}"))
    assert [b["body"] for b in day["blocks"]] == ["plain note", "smile " + bad + " here"]
    whole = json_escape(0xD83D) + json_escape(0xDE00)                    # a whole emoji stays whole
    grin = ok(send_raw(client, "POST", f"/api/days/{DAY}/append", '{"body": "grin ' + whole + '"}'))
    assert grin["body"] == "grin " + chr(0x1F600)
    # every route and every key: a setting, a person, an unknown setting named in an error
    patched = ok(send_raw(client, "PATCH", "/api/settings", '{"user_name": "Dana ' + half + '"}'))
    assert patched["settings"]["user_name"] == "Dana " + bad
    assert ok(client.get("/api/settings"))["settings"]["user_name"] == "Dana " + bad
    person = ok(send_raw(client, "POST", "/api/people", '{"name": "Pat ' + json_escape(0xDE00) + ' Jones"}'))
    assert person["name"] == "Pat " + bad + " Jones"
    message = error_of(send_raw(client, "PATCH", "/api/settings", '{"user' + half + '": "x"}'), 400)
    assert message == "Unknown setting: user" + bad


def test_page_when_interface_is_not_built(ctx, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "WEB_DIR", tmp_path / "no-web")
    tc = TestClient(create_app(ctx), base_url=f"http://127.0.0.1:{ctx.listen_port}")
    page = tc.get("/")
    assert page.status_code == 200
    assert "A file is missing from the SAM Daybook folder (web\\index.html). Run Set up SAM Daybook again." in page.text
    assert page.headers["cache-control"] == "no-cache" and not has_forbidden_dash(page.text)
    assert titles(page.text) == ["SAM Daybook (test)"]
    assert tc.get("/static/js/main.js").status_code == 404
    assert tc.get("/api/ping").json()["app"] == "sam-daybook"


def titles(page: str) -> list:
    return re.findall(r"<title>(.*?)</title>", page, re.IGNORECASE | re.DOTALL)


def test_the_window_title_names_every_profile_but_the_real_one(ctx, client, clock, tmp_path):
    """The Edge app window takes its title from the page: "SAM Daybook" for the real profile,
    "SAM Daybook (<profile>)" for every other one, so a script looking for the acceptance window
    ("SAM Daybook (acceptance)") can never find the real one."""
    page = client.get("/")
    assert page.status_code == 200 and page.headers["content-type"].startswith("text/html")
    assert page.headers["cache-control"] == "no-cache"
    assert titles(page.text) == ["SAM Daybook (test)"]
    shipped = (config.WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert re.sub(r"<title>.*?</title>", "", page.text) == re.sub(r"<title>.*?</title>", "", shipped)
    head = client.head("/")
    assert head.status_code == 200 and head.headers["cache-control"] == "no-cache"
    assert titles(client.get("/static/index.html").text) == titles(shipped)       # the file itself is untouched
    assert (page_title("real"), page_title("acceptance"), page_title("e2e")) == (
        "SAM Daybook", "SAM Daybook (acceptance)", "SAM Daybook (e2e)")
    # a temp profile named real (nothing real is touched) gets the plain title
    root = tmp_path / "named-real"
    builders.build_profile_sources(root, today=clock.today)
    real = build_context(config.custom_profile("real", root))
    try:
        tc = TestClient(create_app(real), base_url=f"http://127.0.0.1:{real.listen_port}")
        assert titles(tc.get("/").text) == ["SAM Daybook"]
    finally:
        real.close()
    # a name with markup characters stays text
    odd = build_context(config.custom_profile("a<b>&c", tmp_path / "odd"))
    try:
        tc = TestClient(create_app(odd), base_url=f"http://127.0.0.1:{odd.listen_port}")
        assert titles(tc.get("/").text) == ["SAM Daybook (a&lt;b&gt;&amp;c)"]
    finally:
        odd.close()


def test_create_app_and_static_files_never_read_the_windows_mime_registry(ctx, monkeypatch):
    import mimetypes
    monkeypatch.setattr(mimetypes, "inited", False)
    monkeypatch.setattr(mimetypes, "_db", None)
    reads = []
    monkeypatch.setattr(mimetypes.MimeTypes, "read_windows_registry", lambda self, strict=True: reads.append(strict))
    tc = TestClient(create_app(ctx), base_url=f"http://127.0.0.1:{ctx.listen_port}")
    for path, kind in (("/static/js/main.js", "text/javascript"), ("/static/css/app.css", "text/css"),
                       ("/static/icons/daybook.png", "image/png")):
        r = tc.get(path)
        assert r.status_code == 200 and r.headers["content-type"].startswith(kind), (path, r.headers)
    assert reads == [], "the launch path read the Windows MIME registry"


def test_json_says_utf8(client):
    """LLM-F5: JSON answers name their charset. Windows PowerShell 5.1 reads JSON that names none as Latin-1, so a
    note with accents came back garbled (test_windows_powershell_reads_accented_notes)."""
    assert client.get("/api/ping").headers["content-type"] == "application/json; charset=utf-8"
    missing = client.get("/api/categories/999/record")                                  # an error answer
    assert missing.status_code == 404 and missing.headers["content-type"] == "application/json; charset=utf-8"
    added = client.post("/api/tasks/quick", json={"text": "call AP"})                    # the answer to a write
    assert added.status_code == 200 and added.headers["content-type"] == "application/json; charset=utf-8"
    assert client.get("/").headers["content-type"] == "text/html; charset=utf-8"         # other types as before
    assert client.get("/static/js/api.js").headers["content-type"] == "text/javascript; charset=utf-8"


def test_quit_without_launcher_answers(client, ctx):
    assert ctx.shutdown is None
    assert ok(client.post("/api/quit")) == {"ok": True}
    calls = []

    def failing():
        calls.append(1)
        raise RuntimeError("server already gone")
    ctx.shutdown = failing
    assert ok(client.post("/api/quit", json={})) == {"ok": True}
    assert calls == [1]


# ---------------------------------------------------------------------------
# Install id: each database has its own, so copies of the app on one PC are told apart
# ---------------------------------------------------------------------------

def test_install_id_is_made_once_per_database(ctx, tmp_path):
    stored = ctx.db.scalar("SELECT value FROM meta WHERE key='install_id'")      # build_context made it
    a = ctx.db.install_id()
    assert a == stored == ctx.db.install_id() and len(a) == 32 and set(a) <= set("0123456789abcdef")
    again = Database(ctx.profile.db_path)           # the next launch opens the same file: the same id
    try:
        assert again.install_id() == a
    finally:
        again.close()
    other = Database(tmp_path / "another copy" / "daybook.db")        # another copy's database: its own id
    try:
        other.migrate()
        assert other.install_id() != a and len(other.install_id()) == 32
    finally:
        other.close()


def test_ping_and_bootstrap_carry_the_install_id(client, ctx):
    ping, boot = ok(client.get("/api/ping")), ok(client.get("/api/bootstrap"))
    assert ping["install_id"] == ctx.db.install_id() == boot["install_id"]


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

def test_settings_values_are_checked(client, ctx, monkeypatch, caplog):
    for body in ({"theme": "neon"}, {"sync_mode": "always"}, {"radar_mode": "list"}, {"port": 80}, {"port": "abc"},
                 {"port": None}, {"feed_refresh_minutes": 4}, {"feed_refresh_minutes": True}, {"nav_collapsed": "yes"},
                 {"hidden_folders": {"a": 1}}, {"user_name": "  "}, {"servicenow_base_url": "larkfield.service-now.example"},
                 {"mirror_root": 5}, {"vendors_root": "Vendors"}, {"tracker_path": "C:tracker.xlsx"},
                 {"day_template": "x" * 20001}, {"feed_state": {}}, {"seed_v1_done": False},
                 {"people_former_names": {}}, {"mirror_root": str(Path(ctx.settings.get("vendors_root")) / "Quillstream")}):
        error_of(client.patch("/api/settings", json=body), 400)
    assert ctx.settings.get("theme") == "system" and not ctx.settings.is_stored("seed_v1_done")

    done = ok(client.patch("/api/settings", json={
        "port": "8800", "feed_refresh_minutes": 30, "hidden_folders": "_old, Archive, archive",
        "servicenow_base_url": "https://larkfield.service-now.example/", "user_name": "  Dana   Whitlock ",
        "people_seed_path": '"C:\\Temp\\core.md"', "nav_collapsed": True, "day_template": "## Plan\n  - first\n"}))
    values = done["settings"]
    assert values["port"] == 8800 and done["restart_required"] == ["port"]
    assert values["feed_refresh_minutes"] == 30 and values["hidden_folders"] == ["_old", "Archive"]
    assert values["servicenow_base_url"] == "https://larkfield.service-now.example" and values["user_name"] == "Dana Whitlock"
    assert values["people_seed_path"] == "C:\\Temp\\core.md" and values["nav_collapsed"] is True
    assert values["day_template"] == "## Plan\n  - first\n"
    assert set(values) == set(ctx.settings.defaults())

    assert ok(client.patch("/api/settings", json={"sync_mode": "off"}))["settings"]["sync_mode"] == "off"
    assert ctx.sync.mode() == "off"

    def broken(enabled, name):
        raise OSError("PowerShell failed with exit code 1")
    monkeypatch.setattr(shortcuts, "set_start_at_login", broken)
    message = error_of(client.patch("/api/settings", json={"start_at_login": True, "theme": "light"}), 500)
    assert message == "Could not change Start at login: Windows refused the Startup shortcut. Details are in app.log."
    assert "PowerShell failed with exit code 1" in caplog.text                  # the details it points at
    assert ctx.settings.get("start_at_login") is False and ctx.settings.get("theme") == "system"


def test_error_labels_use_the_names_on_screen(client):
    r = client.patch("/api/settings", json={"tracker_path": "notes"})
    assert r.status_code == 400 and r.json()["error"].startswith("Renewals tracker: use a full path")
    # every path and the name use the label Settings shows, not the setting's key
    for key, label in (("mirror_root", "Folder Claude reads"), ("vendors_root", "Vendors folder"),
                       ("matrix_path", "Contract matrix"), ("people_seed_path", "People file")):
        assert error_of(client.patch("/api/settings", json={key: "notes"}), 400).startswith(f"{label}: use a full path")
    assert error_of(client.patch("/api/settings", json={"user_name": 5}), 400) == "Your name must be text"
    assert error_of(client.patch("/api/settings", json={"theme": 5}), 400).startswith("Theme must be")


# What ships assumes no organization: a new install's defaults are neutral.
FY_MONTH_ERROR = "The fiscal year must start in a month from 1 (January) to 12 (December)"
ORG_TOO_LONG = "Organization can be at most 120 characters"
ORG_IS_A_SIDE = "Organization cannot be Vendor or Reseller"


def test_a_new_install_has_no_servicenow_link_a_january_fiscal_year_and_no_organization(fresh_client):
    values = ok(fresh_client.get("/api/settings"))["settings"]
    assert (values["servicenow_base_url"], values["fiscal_year_start_month"], values["organization_name"]) == ("", 1, "")
    boot = ok(fresh_client.get("/api/bootstrap"))
    assert boot["fy_quarter"] == "FY26 Q4" and boot["settings"]["fiscal_year_start_month"] == 1


def test_the_servicenow_address_may_stay_blank_and_a_typed_one_is_tidied(fresh_client):
    for typed, stored in (("", ""), ("  ", ""), (None, ""), ("https://acme.service-now.com/", "https://acme.service-now.com"),
                          (" http://sn.example.org// ", "http://sn.example.org")):
        answer = ok(fresh_client.patch("/api/settings", json={"servicenow_base_url": typed}))
        assert answer["settings"]["servicenow_base_url"] == stored, typed
    message = error_of(fresh_client.patch("/api/settings", json={"servicenow_base_url": "acme.service-now.com"}), 400)
    assert message == "Use a full address that starts with https://"


@pytest.mark.parametrize("value", [0, 13, -1, "abc", "", None, True, 1.5, "7.5", [7]])
def test_the_fiscal_year_start_month_is_a_month_from_1_to_12(fresh_client, fresh_ctx, value):
    assert error_of(fresh_client.patch("/api/settings", json={"fiscal_year_start_month": value}), 400) == FY_MONTH_ERROR
    assert not fresh_ctx.settings.is_stored("fiscal_year_start_month")


def test_a_saved_fiscal_year_start_month_moves_the_bootstrap_quarter(fresh_client):
    """The bootstrap's fy_quarter (the day header's first answer) follows the stored month at once, no restart."""
    for typed, stored, quarter in ((7, 7, "FY27 Q2"), ("10", 10, "FY27 Q1"), (12, 12, "FY26 Q4"), (1, 1, "FY26 Q4")):
        answer = ok(fresh_client.patch("/api/settings", json={"fiscal_year_start_month": typed}))
        assert answer["settings"]["fiscal_year_start_month"] == stored
        assert ok(fresh_client.get("/api/bootstrap"))["fy_quarter"] == quarter, typed


def test_the_organization_is_trimmed_and_limited_like_your_name(fresh_client, fresh_ctx):
    """Blank is allowed (People then shows Internal), and a name that is one of the other sides is refused, so the side
    filter never offers two sides with one name."""
    for typed, stored in (("  Acme   Health  ", "Acme Health"), ("", ""), ("   ", ""), (None, ""), ("x" * 120, "x" * 120)):
        answer = ok(fresh_client.patch("/api/settings", json={"organization_name": typed}))
        assert answer["settings"]["organization_name"] == stored, typed
    assert error_of(fresh_client.patch("/api/settings", json={"organization_name": "x" * 121}), 400) == ORG_TOO_LONG
    assert error_of(fresh_client.patch("/api/settings", json={"organization_name": 5}), 400) == "Organization must be text"
    for taken in ("Vendor", " reseller "):
        assert error_of(fresh_client.patch("/api/settings", json={"organization_name": taken}), 400) == ORG_IS_A_SIDE
    assert fresh_ctx.settings.get("organization_name") == "x" * 120


def test_open_errors_say_how_to_fix(client, ctx, monkeypatch):
    """Open buttons: no folder for Claude, a vendor with no folder, and a folder Windows will not open."""
    ctx.settings.set("mirror_root", "")
    message = error_of(client.post("/api/open", json={"target": "mirror"}), 404)
    assert message == "No folder for Claude is set. Pick one in Settings, Paths."
    lowmoor = ok(client.post("/api/categories", json={"name": "Lowmoor", "kind": "vendor"}))
    message = error_of(client.post("/api/open", json={"target": "folder", "category_id": lowmoor["id"]}), 404)
    assert message == "Lowmoor has no vendor folder. Use Remap folder on its page to link one."

    def refused(path):
        raise PermissionError(13, "Access is denied")
    monkeypatch.setattr(os, "startfile", refused, raising=False)
    message = error_of(client.post("/api/open", json={"target": "logs"}), 500)
    assert message == (f"Could not open {ctx.profile.logs_dir}: Access is denied. Check that the folder exists and "
                       "the drive is connected.")


def test_a_vendor_can_be_made_without_a_folder(client):
    cat = client.post("/api/categories", json={"name": "Lowmoor", "kind": "vendor"}).json()
    assert cat["kind"] == "vendor" and cat["folder_path"] is None


def test_a_vendor_with_a_folder_cannot_become_a_topic(client):
    """PATCH kind: a topic becomes a vendor, a vendor with no folder goes back to topic, and a vendor with a folder
    stays a vendor (the answer says to hide it instead); anything else is refused."""
    ok(client.post("/api/categories/rescan"))
    val = next(c for c in ok(client.get("/api/categories"))["items"] if c["name"] == "Quillstream")
    assert val["kind"] == "vendor" and val["folder_path"]
    message = error_of(client.patch(f"/api/categories/{val['id']}", json={"kind": "topic"}), 400)
    assert message == "A vendor with a folder stays a vendor. Hide it instead."
    assert next(c for c in ok(client.get("/api/categories"))["items"] if c["id"] == val["id"])["kind"] == "vendor"
    runehall = ok(client.post("/api/categories", json={"name": "Runehall"}))
    assert runehall["kind"] == "topic"
    assert ok(client.patch(f"/api/categories/{runehall['id']}", json={"kind": "vendor"}))["kind"] == "vendor"
    assert ok(client.patch(f"/api/categories/{runehall['id']}", json={"kind": "topic"}))["kind"] == "topic"
    assert error_of(client.patch(f"/api/categories/{runehall['id']}", json={"kind": "Vendor"}), 400) == (
        "Kind must be vendor or topic")


def test_radar_mode_takes_each_radar_tab(client, ctx):
    """The Radar's tabs By date, By category, and By task: radar_mode is date, category, or task, read back by
    Settings and by the next window's bootstrap; anything else is refused and changes nothing."""
    for mode in ("task", "category", "date", "task"):
        assert ok(client.patch("/api/settings", json={"radar_mode": mode}))["settings"]["radar_mode"] == mode
        assert ok(client.get("/api/settings"))["settings"]["radar_mode"] == mode
    assert ok(client.get("/api/bootstrap"))["settings"]["radar_mode"] == "task"
    message = error_of(client.patch("/api/settings", json={"radar_mode": "list"}), 400)
    assert message == "Radar mode must be date, category, or task"
    assert ctx.settings.get("radar_mode") == "task"


def test_start_at_login_is_refused_on_a_removable_drive(client, monkeypatch):
    monkeypatch.setattr(places, "drive_type", lambda p: "removable")
    assert client.get("/api/settings").json()["app_on_removable_drive"] is True
    assert client.patch("/api/settings", json={"start_at_login": True}).status_code == 400


def test_a_copy_on_a_removable_drive_says_so_and_start_at_login_can_still_go_off(client, ctx, monkeypatch):
    """Only the folder the code runs from counts (its notes are on this PC), and only the drives that
    places.storage_problem calls removable. Bootstrap says what Settings says. The refusal is the 
    sentence, saves nothing in the same request and writes no shortcut; turning Start at login off (it may be on
    from an installed copy) still works."""
    calls = []
    monkeypatch.setattr(shortcuts, "set_start_at_login", lambda enabled, name: calls.append(enabled))
    for kind, removable in (("fixed", False), ("remote", False), ("cdrom", True)):
        monkeypatch.setattr(places, "drive_type", lambda p, kind=kind: kind)
        assert ok(client.get("/api/settings"))["app_on_removable_drive"] is removable, kind
        assert ok(client.get("/api/bootstrap"))["app_on_removable_drive"] is removable, kind
    monkeypatch.setattr(places, "drive_type", lambda p: "removable" if Path(p) == config.APP_DIR else "fixed")
    assert ok(client.get("/api/settings"))["app_on_removable_drive"] is True
    assert ok(client.get("/api/bootstrap"))["app_on_removable_drive"] is True
    message = error_of(client.patch("/api/settings", json={"start_at_login": True, "theme": "dark"}), 400)
    assert message == "Not available while SAM Daybook runs from a removable drive."
    assert (ctx.settings.get("start_at_login"), ctx.settings.get("theme"), calls) == (False, "system", [])
    ctx.settings.set("start_at_login", True)
    assert ok(client.patch("/api/settings", json={"start_at_login": False}))["settings"]["start_at_login"] is False
    assert calls == [False]


def test_a_port_another_program_listens_on_is_refused(client, ctx):
    before = ok(client.get("/api/settings"))["settings"]["port"]
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        busy = other.getsockname()[1]
        message = error_of(client.patch("/api/settings", json={"port": busy}), 400)
    assert f"Port {busy} is in use by another program" in message
    assert ok(client.get("/api/settings"))["settings"]["port"] == before
    assert ok(client.patch("/api/settings", json={"port": ctx.listen_port}))["restart_required"] == []


def test_choosing_a_folder_with_other_files_is_refused(client, tmp_path):
    busy = tmp_path / "busy"
    busy.mkdir()
    (busy / "notes.txt").touch()
    assert client.patch("/api/settings", json={"mirror_root": str(busy)}).status_code == 400
    assert client.patch("/api/settings", json={"mirror_root": str(tmp_path / "empty")}).status_code == 200


def test_a_refused_folder_for_claude_says_why_and_changes_nothing(client, ctx, tmp_path):
    before = ctx.settings.get("mirror_root")
    busy = tmp_path / "busy"
    busy.mkdir()
    (busy / "notes.txt").touch()
    message = error_of(client.patch("/api/settings", json={"mirror_root": str(busy), "theme": "dark"}), 400)
    assert message == f"{busy} already has other files in it. Pick an empty folder or a new one."
    assert (ctx.settings.get("mirror_root"), ctx.settings.get("theme")) == (before, "system")
    assert [p.name for p in busy.iterdir()] == ["notes.txt"]                    # nothing was written there
    inside = "The folder Claude reads cannot be inside the Vendors folder. Pick another folder."
    vendors = Path(ctx.settings.get("vendors_root"))
    assert error_of(client.patch("/api/settings", json={"mirror_root": str(vendors / "Daybook")}), 400) == inside
    # a Vendors folder around the folder Claude reads is refused the same way
    assert error_of(client.patch("/api/settings", json={"vendors_root": str(Path(before).parent)}), 400) == inside
    assert ctx.settings.get("vendors_root") == str(vendors)

    earlier = tmp_path / "an earlier folder"          # this database's earlier folder, with a file the user added
    ok(client.patch("/api/settings", json={"mirror_root": str(earlier)}))          # new: made with its marker
    ok(client.patch("/api/settings", json={"mirror_root": before}))
    (earlier / "my notes.txt").write_text("mine\n", encoding="utf-8")
    chosen = ok(client.patch("/api/settings", json={"mirror_root": str(earlier)}))["settings"]["mirror_root"]
    assert chosen == str(earlier) and (earlier / MARKER).is_file() and (earlier / "README.md").is_file()
    assert (earlier / "my notes.txt").read_text(encoding="utf-8") == "mine\n"
    assert ok(client.patch("/api/settings", json={"mirror_root": ""}))["settings"]["mirror_root"] == ""   # Clear


def test_the_folder_in_use_can_be_set_again(client, ctx, tmp_path):
    """Clear, then its Undo, or the same folder typed with a trailing backslash: the folder this database writes
    to is set again, even when it holds the user's own files, so it was never adopted (no marker)."""
    shared = tmp_path / "Claude Cowork" / "Daybook"
    shared.mkdir(parents=True)
    (shared / "notes from me.txt").write_text("mine\n", encoding="utf-8")
    ctx.settings.set("mirror_root", str(shared))                 # set before, as the pin stores a folder
    assert {v["result"] for v in ctx.mirror.write_static().values()} == {"created"}
    assert not (shared / MARKER).exists()
    assert ok(client.patch("/api/settings", json={"mirror_root": ""}))["settings"]["mirror_root"] == ""   # Clear
    undo = ok(client.patch("/api/settings", json={"mirror_root": str(shared)}))                         # Undo
    assert undo["settings"]["mirror_root"] == str(shared) and "mirror_roots_used" not in undo["settings"]
    spelled = str(shared) + "\\"
    assert ok(client.patch("/api/settings", json={"mirror_root": spelled}))["settings"]["mirror_root"] == spelled
    ok(client.patch("/api/settings", json={"mirror_root": str(tmp_path / "Another")}))     # another folder, then back
    assert ok(client.patch("/api/settings", json={"mirror_root": str(shared)}))["settings"]["mirror_root"] == str(shared)
    assert (shared / "notes from me.txt").read_text(encoding="utf-8") == "mine\n"
    busy = tmp_path / "busy"                                      # a folder this database never had: refused
    busy.mkdir()
    (busy / "notes.txt").touch()
    message = error_of(client.patch("/api/settings", json={"mirror_root": str(busy)}), 400)
    assert message == f"{busy} already has other files in it. Pick an empty folder or a new one."


def test_a_folder_another_copy_writes_to_is_refused(fresh_client, fresh_ctx, tmp_path):
    """A colleague's new PC: OneDrive brings back Documents\\SAM Daybook, marked by the copy they had before. The
    new database never wrote those files, so it would leave every one of them as it is: the folder is refused."""
    folder = tmp_path / "Documents" / "SAM Daybook"
    folder.parent.mkdir()
    other = build_context(config.custom_profile("other", tmp_path / "other", sync_mode="dry_run", user_name="Pat Doe",
                                                mirror_root=str(folder)))
    try:
        assert {v["result"] for v in other.mirror.write_static().values()} == {"created"}
    finally:
        other.close()
    assert (folder / MARKER).is_file()
    body = {"user_name": "Pat Doe", "mirror_root": str(folder)}             # Start on the first-run card
    message = error_of(fresh_client.patch("/api/settings", json=body), 400)
    assert message == f"{folder} already has files from another copy of SAM Daybook. Pick an empty folder or a new one."
    assert (fresh_ctx.settings.get("user_name"), fresh_ctx.settings.get("mirror_root")) == ("", "")
    for path in folder.iterdir():                                 # emptied but for the marker: fine
        if path.name != MARKER:
            path.unlink()
    assert ok(fresh_client.patch("/api/settings", json=body))["settings"]["mirror_root"] == str(folder)


class FakeJobs:
    """Records what the API hands to the jobs worker."""

    def __init__(self):
        self.scheduled = []

    def schedule(self, key, delay_s, fn):
        self.scheduled.append((key, delay_s, fn))

    def status(self):
        return {"pending": [{"key": key} for key, _, _ in self.scheduled]}

    def on_change(self, change):
        pass

    def stop(self, flush=True, timeout=30):
        pass

    def run_all(self):
        for _, _, fn in self.scheduled:
            fn()


def test_background_work_goes_through_jobs(client, ctx, tmp_path):
    jobs = ctx.jobs = FakeJobs()
    new_root = tmp_path / "Vendors2"
    (new_root / "Tessaly").mkdir(parents=True)
    changed = ok(client.patch("/api/settings", json={"vendors_root": str(new_root)}))
    assert changed["settings"]["sync_mode"] == "dry_run"
    assert [(k, d) for k, d, _ in jobs.scheduled] == [("categories:rescan", 0), ("sync:reconcile", 0),
                                                      ("mirror:vendors", 0)]
    assert categories.list_categories(ctx) == []                 # nothing ran in the request
    jobs.run_all()
    assert [c["name"] for c in categories.list_categories(ctx)] == ["Tessaly"]

    jobs.scheduled.clear()
    ok(client.patch("/api/settings", json={"feed_matrix_enabled": False, "tracker_path": str(tmp_path / "t.xlsx")}))
    assert [k for k, _, _ in jobs.scheduled] == ["feed:refresh"]
    jobs.scheduled.clear()
    ok(client.patch("/api/settings", json={"mirror_root": str(tmp_path / "Mirror2")}))
    # a folder change's rewrite has its own key (it was mirror:startup, which a name saved later replaced)
    assert [k for k, _, _ in jobs.scheduled] == ["mirror:folder"]
    jobs.run_all()
    assert (tmp_path / "Mirror2" / "README.md").is_file()
    jobs.scheduled.clear()
    ok(client.patch("/api/settings", json={"theme": "dark", "vendors_root": str(new_root)}))   # unchanged root
    assert jobs.scheduled == []


def test_a_vendors_folder_change_queues_the_files_for_claude_once(client, ctx, tmp_path):
    """HOW_TO_USE.md names the Vendors folder, so a change of it queues README.md, HOW_TO_USE.md and
    CLAUDE.md (mirror:vendors; each is skipped when unchanged). A change saved with it whose rewrite writes them
    anyway (the name, the folder Claude reads, the switch for private lines) queues nothing more."""
    jobs = ctx.jobs = FakeJobs()
    other = str(tmp_path / "Vendors2")
    ok(client.patch("/api/settings", json={"vendors_root": ""}))
    assert [k for k, _, _ in jobs.scheduled] == ["categories:rescan", "sync:reconcile", "mirror:vendors"]
    for body, keys in (({"vendors_root": other, "user_name": "Pat Doe"},
                        ["categories:rescan", "sync:reconcile", "mirror:startup"]),
                       ({"vendors_root": "", "mirror_root": str(tmp_path / "Claude")},
                        ["categories:rescan", "mirror:folder"]),           # its own key, not mirror:startup
                       ({"vendors_root": other, "claude_include_private": False},
                        ["categories:rescan", "mirror:private"])):
        jobs.scheduled.clear()
        ok(client.patch("/api/settings", json=body))
        assert [k for k, _, _ in jobs.scheduled] == keys, body


def test_the_settings_that_rewrite_the_folder_claude_reads_queue_one_rewrite(client, ctx, tmp_path):
    """Every Daily file names its quarter, so a change of Fiscal year starts in
    queues mirror.rewrite_all, as the folder Claude reads and the switch for private lines do. Saved together, they
    queue one rewrite, not one each, and no mirror.startup (Your name) or mirror:vendors beside it: rewrite_all writes
    what those write. Organization queues nothing: no file the app writes holds a side."""
    jobs = ctx.jobs = FakeJobs()
    bodies = ({"fiscal_year_start_month": 7},
              {"fiscal_year_start_month": "7"},                                   # stored already: nothing changed
              {"fiscal_year_start_month": 10, "claude_include_private": False},
              {"fiscal_year_start_month": 1, "claude_include_private": True, "mirror_root": str(tmp_path / "Claude2")},
              {"fiscal_year_start_month": 7, "user_name": "Pat Doe", "vendors_root": ""},
              {"organization_name": "Acme Health"})
    queued = []
    for body in bodies:
        jobs.scheduled.clear()
        ok(client.patch("/api/settings", json=body))
        queued.append([(key, fn == ctx.mirror.rewrite_all) for key, _, fn in jobs.scheduled
                       if key.startswith("mirror:")])
    # the rewrite for the folder Claude reads has its own key, mirror:folder (it was mirror:startup, the key
    # of mirror.startup after a name change, so a name saved in a later request replaced it)
    assert queued == [[("mirror:fiscal_year", True)], [], [("mirror:private", True)], [("mirror:folder", True)],
                      [("mirror:fiscal_year", True)], []], queued
    assert ctx.settings.get("fiscal_year_start_month") == 7 and jobs.scheduled == []


# ---------------------------------------------------------------------------
# First run: the card on Today asks for a name and suggests a folder for Claude
# ---------------------------------------------------------------------------

def test_bootstrap_asks_for_a_name_on_a_fresh_profile(fresh_client):
    setup = fresh_client.get("/api/bootstrap").json()["setup"]
    assert setup["needs_name"] is True and setup["suggested_mirror"].endswith("SAM Daybook")


def test_bootstrap_does_not_ask_once_a_name_is_set(client):
    assert client.get("/api/bootstrap").json()["setup"]["needs_name"] is False


def test_the_first_run_card_saves_the_name_and_the_suggested_folder(fresh_client, monkeypatch, tmp_path):
    docs = tmp_path / "Documents"               # a Documents folder of its own: nothing is made in the real one
    docs.mkdir()
    monkeypatch.setattr(places, "documents_folder", lambda: docs)
    setup = ok(fresh_client.get("/api/bootstrap"))["setup"]
    assert setup == {"needs_name": True, "suggested_mirror": str(docs / "SAM Daybook")}
    # Start on the card: one PATCH with both; no jobs in tests, so the mirror's first write runs inside it
    saved = ok(fresh_client.patch("/api/settings", json={"user_name": "Pat Doe",
                                                         "mirror_root": setup["suggested_mirror"]}))
    assert saved["settings"]["user_name"] == "Pat Doe"
    assert saved["sources"]["mirror"]["state"] == "found" and (docs / "SAM Daybook" / MARKER).is_file()
    assert ok(fresh_client.get("/api/bootstrap"))["setup"] == {"needs_name": False, "suggested_mirror": ""}


def test_a_folder_for_claude_that_is_set_is_never_offered_again(fresh_client, monkeypatch, tmp_path):
    ok(fresh_client.patch("/api/settings", json={"mirror_root": str(tmp_path / "Mine")}))

    def no_shell_call():
        raise AssertionError("Documents is looked up only to suggest a folder")
    monkeypatch.setattr(places, "documents_folder", no_shell_call)
    # the card still asks for the name, but never offers to replace the folder that is set
    assert ok(fresh_client.get("/api/bootstrap"))["setup"] == {"needs_name": True, "suggested_mirror": ""}


# ---------------------------------------------------------------------------
# A real server
# ---------------------------------------------------------------------------

def _request(method, path, headers=None, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", SMOKE_PORT, timeout=10)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        return response.status, {k.lower(): v for k, v in response.getheaders()}, response.read()
    finally:
        conn.close()


def test_uvicorn_smoke(tmp_path, clock):
    import uvicorn

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(("127.0.0.1", SMOKE_PORT))
        except OSError:
            pytest.fail(f"port {SMOKE_PORT} is in use; stop whatever is listening there")
    root = tmp_path / "smoke"
    builders.build_profile_sources(root, today=clock.today)
    ctx = build_context(config.custom_profile("smoke", root, port=SMOKE_PORT))
    server = uvicorn.Server(uvicorn.Config(create_app(ctx), host="127.0.0.1", port=SMOKE_PORT, log_config=None,
                                           access_log=False, lifespan="off"))
    thread = threading.Thread(target=server.run, name="smoke-server", daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 20
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert server.started, "Uvicorn did not start"

        status, _, data = _request("GET", "/api/ping")
        assert status == 200 and json.loads(data) == {"app": "sam-daybook", "profile": "smoke",
                                                      "version": __version__, "pid": os.getpid(),
                                                      "install_id": ctx.db.install_id()}
        status, headers, data = _request("GET", "/")
        assert status == 200 and b'id="app"' in data and headers["cache-control"] == "no-cache"
        assert not any(k.startswith("access-control-") for k in headers)

        body = json.dumps({"text": "call AP"}).encode()
        status, _, data = _request("POST", "/api/tasks/quick", {"Content-Type": "application/json"}, body)
        assert status == 403 and "X-Daybook" in json.loads(data)["error"]
        status, _, _ = _request("GET", "/api/ping", {"Host": "evil.example"})
        assert status == 403
        assert ctx.store.get_day(clock.today.isoformat())["blocks"] == []
        status, _, data = _request("POST", "/api/tasks/quick", {"Content-Type": "application/json", "X-Daybook": "1"}, body)
        assert status == 200 and json.loads(data)["body"] == "[ ] call AP"

        # Quit answers first, then stops the server
        ctx.shutdown = lambda: setattr(server, "should_exit", True)
        status, _, data = _request("POST", "/api/quit", {"X-Daybook": "1"})
        assert status == 200 and json.loads(data) == {"ok": True}
        thread.join(15)
        assert not thread.is_alive(), "the server kept running after Quit"
    finally:
        server.should_exit = True
        thread.join(15)
        ctx.close()


POWERSHELL = (Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0"
              / "powershell.exe")                # Windows PowerShell 5.1, whatever else is on PATH
ACCENTED = "Caf\u00e9 call, S\u00e3o Paulo"
# the version first, then the body of each line of the day, as Claude Code on Windows would read it (Level 2)
READ_DAY_PS = "; ".join([
    "$ErrorActionPreference = 'Stop'",
    "$ProgressPreference = 'SilentlyContinue'",
    "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8",
    "$PSVersionTable.PSVersion.Major",
    "(Invoke-RestMethod -Uri $env:DAYBOOK_URL).blocks | ForEach-Object { $_.body }",
])


def test_windows_powershell_reads_accented_notes(tmp_path, clock):
    """LLM-F5: Invoke-RestMethod in Windows PowerShell 5.1 reads a note with accents back unchanged. A real server
    on a free port and a temp profile; powershell.exe runs with no window, and its LOCALAPPDATA (where it keeps a
    module cache) is a temp folder."""
    import uvicorn

    root = tmp_path / "accents"
    builders.build_profile_sources(root, today=clock.today)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))                   # a free port, held until Uvicorn serves on this socket
    port = sock.getsockname()[1]
    ctx = build_context(config.custom_profile("accents", root, port=port))
    server = uvicorn.Server(uvicorn.Config(create_app(ctx), host="127.0.0.1", port=port, log_config=None,
                                           access_log=False, lifespan="off"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, name="accents-server", daemon=True)
    try:
        ctx.store.apply_ops(DAY, [up("a", ACCENTED)], "test-client")
        thread.start()
        deadline = time.monotonic() + 20
        while not server.started and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert server.started, "Uvicorn did not start"

        env = dict(os.environ, LOCALAPPDATA=str(tmp_path / "LocalAppData"),
                   DAYBOOK_URL=f"http://127.0.0.1:{port}/api/days/{DAY}")
        done = subprocess.run([str(POWERSHELL), "-NoProfile", "-NonInteractive", "-Command", READ_DAY_PS],
                              env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=90,
                              creationflags=subprocess.CREATE_NO_WINDOW)
        assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
        assert done.stdout.decode("utf-8").splitlines() == ["5", ACCENTED]
    finally:
        server.should_exit = True
        if thread.is_alive():
            thread.join(15)
        sock.close()
        ctx.close()


def test_fastapi_telemetry_stays_off_whatever_the_environment(ctx, monkeypatch):
    """SPEC 4: no outbound network calls. FastAPI 0.162 adds OTLP exporters when these are set."""
    monkeypatch.setenv("FASTAPI_OTEL_AUTO_CONFIGURE", "true")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:9/")
    app = create_app(ctx)
    for key, value in NO_TELEMETRY.items():
        assert app._telemetry[key] is value, key
    assert not app._native_telemetry.enabled()
    with TestClient(app, base_url=f"http://127.0.0.1:{ctx.listen_port}") as tc:
        assert tc.get("/api/bootstrap").status_code == 200
