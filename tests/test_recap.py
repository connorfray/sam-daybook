"""Weekly recap (SPEC 11, CONTRACTS 10).

Temp profile only. The clock fixture pins Tue Nov 3, 2026, 3:42 PM, and the feed reads
the profile's synthetic tracker and matrix (temp copies). ctx.mirror is replaced by a
small fake that writes under tmp_path, because mirror.py is built in parallel.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime
from pathlib import Path

import pytest

from daybook import categories, recap, text
from tests import builders

EM = chr(0x2014)
EN = chr(0x2013)
NOW = datetime(2026, 11, 3, 15, 42)
TODAY = "2026-11-03"            # a Tuesday
MONDAY = "2026-11-02"
TITLE = "Recap, Nov 2, 2026 to Nov 3, 2026"
EXAMPLE = "Kestrelware: send Finance population counts, due Nov 6, 2026; waiting on Bram de Vries, 6 days."
OVERDUE = "Quillstream: send revised order form, due Oct 30, 2026, 4 days overdue; waiting on Caleb Nwosu, 6 days."
KEYS = ["closed", "overdue", "due7", "waiting", "coming", "notes"]
TITLES = ["Closed", "Overdue", "Due in the next 7 days", "Waiting on others", "Coming up in the next 14 days",
          "Notes logged"]


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def write(store, day, lines, private=()):
    """Write an outline to a day's note (two spaces per level). Returns block ids in line order."""
    ops, stack, ids = [], [], []
    for i, line in enumerate(lines):
        body = line.lstrip(" ")
        depth = (len(line) - len(body)) // 2
        del stack[depth:]
        bid = str(uuid.uuid4())
        ops.append({"op": "upsert", "base": None, "block": {
            "id": bid, "parent_id": stack[-1] if stack else None, "position": float(i + 1), "body": body,
            "private": i in private, "collapsed": False, "task_ref": None, "conflict_of": None}})
        stack.append(bid)
        ids.append(bid)
    store.apply_ops(day, ops, "test")
    return ids


def at(clock, day, hour=10):
    """Move the pinned clock to a day (waiting_since and closed_on take the real date of an edit)."""
    clock.set(datetime.fromisoformat(day).replace(hour=hour))


def vendors(ctx, *names):
    for name in names:
        categories.create_category(ctx, name, "vendor")


def section(result, key):
    return next(s for s in result["sections"] if s["key"] == key)


def lines(result, key):
    """Every line of a section, groups flattened."""
    return [line for g in section(result, key)["groups"] for line in g["lines"]]


def all_lines(result):
    return [line for s in result["sections"] for g in s["groups"] for line in g["lines"]]


class FakeMirror:
    """Stands in for mirror.Mirror (built in parallel): writes Recaps/Recap_<end>.md under root."""

    def __init__(self, root: Path):
        self.root = root
        self.calls = []

    def save_recap(self, end_day, markdown):
        path = self.root / "Recaps" / f"Recap_{end_day}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(markdown.encode("utf-8"))
        self.calls.append(end_day)
        return path


@pytest.fixture
def week(clock, ctx, store):
    """Tasks written Oct 28; one closed and notes written Nov 2; notes, a closed task, a dropped
    task, and a private block with a task under it written today (Nov 3)."""
    vendors(ctx, "Quillstream", "Kestrelware")
    categories.create_category(ctx, "Cloud suite rollout", "topic")
    at(clock, "2026-10-28")
    ids = write(store, "2026-10-28", [
        "@Kestrelware population basis still open",
        "  [ ] send Finance population counts due:2026-11-06 wait:[Bram de Vries]",
        "@Quillstream renewal",
        "  [ ] send revised order form due:2026-10-30 wait:[Caleb Nwosu]",
        "  [ ] confirm scope with the business owner due:2026-10-29",
        "  [ ] pull the DMARC report due:2026-11-09",
    ])
    at(clock, "2026-11-02")
    store.set_task_status(ids[4], "done")
    write(store, "2026-11-02", [
        "@Quillstream call with the rep",
        "  Rep confirmed annual invoicing in writing",
        "Booked the team offsite room",
        "[ ] @[Cloud suite rollout] seat count for the pilot due:2026-11-04",
    ])
    clock.set(NOW)
    write(store, TODAY, [
        "[x] book travel for the Procurement summit",
        "[-] old idea about the renewal calendar",
        "@Kestrelware pricing call",
        "  Basis still open",
        "Salary notes",
        "  [ ] ask about the band due:2026-11-05",
    ], private={4})
    return ids


WEEK_TEXT = f"""{TITLE}

Closed (3)
Quillstream
- confirm scope with the business owner, closed Nov 2, 2026.
No category
- book travel for the Procurement summit, closed Nov 3, 2026.
- old idea about the renewal calendar, dropped Nov 3, 2026.

Overdue (1)
- {OVERDUE}

Due in the next 7 days (3)
- Cloud suite rollout: seat count for the pilot, due Nov 4, 2026.
- {EXAMPLE}
- Quillstream: pull the DMARC report, due Nov 9, 2026.

Waiting on others (2)
Bram de Vries
- {EXAMPLE}
Caleb Nwosu
- {OVERDUE}

Coming up in the next 14 days (3)
- Quillstream: quote expiry Nov 8, 2026.
- Quillstream: non-renewal notice by Nov 13, 2026.
- Kestrelware: PO cut Nov 15, 2026.

Notes logged (8)
- Kestrelware: 2 notes.
- Quillstream: 2 notes.
- Cloud suite rollout: 1 note.
- No category: 3 notes.
"""

WEEK_MARKDOWN = f"""# {TITLE}

## Closed (3)

### Quillstream
- confirm scope with the business owner, closed Nov 2, 2026.

### No category
- book travel for the Procurement summit, closed Nov 3, 2026.
- old idea about the renewal calendar, dropped Nov 3, 2026.

## Overdue (1)
- {OVERDUE}

## Due in the next 7 days (3)
- Cloud suite rollout: seat count for the pilot, due Nov 4, 2026.
- {EXAMPLE}
- Quillstream: pull the DMARC report, due Nov 9, 2026.

## Waiting on others (2)

### Bram de Vries
- {EXAMPLE}

### Caleb Nwosu
- {OVERDUE}

## Coming up in the next 14 days (3)
- Quillstream: quote expiry Nov 8, 2026.
- Quillstream: non-renewal notice by Nov 13, 2026.
- Kestrelware: PO cut Nov 15, 2026.

## Notes logged (8)
- Kestrelware: 2 notes.
- Quillstream: 2 notes.
- Cloud suite rollout: 1 note.
- No category: 3 notes.
"""


# ---------------------------------------------------------------------------
# title and range
# ---------------------------------------------------------------------------

def test_title_line(ctx):
    r = recap.build(ctx, MONDAY, TODAY)
    assert r["title"] == TITLE
    assert r["text"].splitlines()[0] == TITLE
    assert r["markdown"].splitlines()[0] == "# " + TITLE
    assert (r["start"], r["end"], r["include_private"]) == (MONDAY, TODAY, False)
    assert recap.build(ctx, "2026-10-01", "2026-10-31")["title"] == "Recap, Oct 1, 2026 to Oct 31, 2026"
    assert recap.build(ctx, TODAY, TODAY)["title"] == "Recap, Nov 3, 2026 to Nov 3, 2026"


def test_default_range_is_monday_of_this_week_to_today(ctx):
    assert recap.default_range() == (MONDAY, TODAY)
    assert recap.default_range(MONDAY) == (MONDAY, MONDAY)
    assert recap.default_range(date(2026, 11, 8)) == (MONDAY, "2026-11-08")          # Sunday
    assert recap.default_range("2027-01-01") == ("2026-12-28", "2027-01-01")
    r = recap.build(ctx)
    assert (r["start"], r["end"], r["title"]) == (MONDAY, TODAY, TITLE)
    assert recap.build(ctx, "", "")["title"] == TITLE                                   # empty query values
    assert recap.build(ctx, None, "2026-10-30")["start"] == "2026-10-26"               # Monday of end's week


def test_bad_ranges_are_refused(ctx):
    with pytest.raises(ValueError):
        recap.build(ctx, "2026-11-05", "2026-11-01")
    with pytest.raises(ValueError):
        recap.build(ctx, "last week", TODAY)
    with pytest.raises(ValueError):
        recap.build(ctx, MONDAY, "2026-13-01")
    assert recap.build(ctx, date(2026, 11, 2), date(2026, 11, 3))["title"] == TITLE


# ---------------------------------------------------------------------------
# sections
# ---------------------------------------------------------------------------

def test_sections_in_order_with_counts(week, ctx, store):
    assert ctx.feed.refresh()["ok"]
    r = recap.build(ctx, MONDAY, TODAY)
    assert [s["key"] for s in r["sections"]] == KEYS
    assert [s["title"] for s in r["sections"]] == TITLES
    assert [s["count"] for s in r["sections"]] == [3, 1, 3, 2, 3, 8]
    for s in r["sections"][:5]:                       # one line per task or date
        assert s["count"] == sum(len(g["lines"]) for g in s["groups"])
    assert r["text"] == WEEK_TEXT
    counts = store.counts()                           # the same numbers as the day header
    assert section(r, "overdue")["count"] == counts["overdue"]
    assert section(r, "waiting")["count"] == counts["waiting"]


def test_markdown_layout(week, ctx):
    assert ctx.feed.refresh()["ok"]
    assert recap.build(ctx, MONDAY, TODAY)["markdown"] == WEEK_MARKDOWN


def test_empty_recap_keeps_every_section(ctx):
    r = recap.build(ctx, MONDAY, TODAY)
    assert [(s["key"], s["count"], s["groups"]) for s in r["sections"]] == [(k, 0, []) for k in KEYS]
    assert r["text"] == (f"{TITLE}\n\nClosed (0)\n\nOverdue (0)\n\nDue in the next 7 days (0)\n\n"
                         "Waiting on others (0)\n\nComing up in the next 14 days (0)\n\nNotes logged (0)\n")
    assert r["markdown"].startswith(f"# {TITLE}\n\n## Closed (0)\n\n## Overdue (0)\n")


def test_lines_follow_the_example_voice(week, ctx):
    r = recap.build(ctx, MONDAY, TODAY)
    assert EXAMPLE in lines(r, "due7")
    assert {"name": "Bram de Vries", "lines": [EXAMPLE]} in section(r, "waiting")["groups"]
    assert lines(r, "overdue") == [OVERDUE]
    for line in all_lines(r):
        assert line.endswith(".") and line == line.strip() and "  " not in line and "!" not in line
    for relative in ("today", "tomorrow", "yesterday", "this week", "next week"):
        assert relative not in r["text"].lower()      # absolute dates only


def test_overdue_and_due_soon_boundaries(ctx, store):
    write(store, TODAY, [
        "[ ] send the W-9 due:2026-11-02",
        "[ ] call AP due:2026-11-03",
        "[ ] renew the cert due:2026-11-10",
        "[ ] book the QBR due:2026-11-11",
        "[ ] tidy the tracker",
        "[ ] due:2026-11-04",                         # nothing to say: left out
    ])
    r = recap.build(ctx, MONDAY, TODAY)
    assert lines(r, "overdue") == ["No category: send the W-9, due Nov 2, 2026, 1 day overdue."]
    assert lines(r, "due7") == ["No category: call AP, due Nov 3, 2026.",
                                "No category: renew the cert, due Nov 10, 2026."]
    assert "book the QBR" not in r["text"] and "tidy the tracker" not in r["text"]


def test_closed_grouped_by_category(clock, ctx, store):
    vendors(ctx, "Quillstream", "Kestrelware")
    at(clock, "2026-10-28")
    ids = write(store, "2026-10-28", [
        "@Quillstream",
        "  [ ] confirm scope",
        "  [ ] send the form",
        "@Kestrelware",
        "  [ ] pull counts",
        "[ ] book travel",
        "[ ] closed last week",
    ])
    at(clock, "2026-10-30")
    store.set_task_status(ids[6], "done")             # before the range
    at(clock, "2026-11-02")
    store.set_task_status(ids[1], "done")
    store.set_task_status(ids[4], "dropped")
    clock.set(NOW)
    store.set_task_status(ids[2], "done")
    store.set_task_status(ids[5], "done")
    r = recap.build(ctx, MONDAY, TODAY)
    closed = section(r, "closed")
    assert closed["count"] == 4
    assert closed["groups"] == [
        {"name": "Kestrelware", "lines": ["pull counts, dropped Nov 2, 2026."]},
        {"name": "Quillstream", "lines": ["confirm scope, closed Nov 2, 2026.", "send the form, closed Nov 3, 2026."]},
        {"name": "No category", "lines": ["book travel, closed Nov 3, 2026."]},
    ]
    assert ("Closed (4)\nKestrelware\n- pull counts, dropped Nov 2, 2026.\nQuillstream\n"
            "- confirm scope, closed Nov 2, 2026.\n") in r["text"]
    assert "\n### Quillstream\n- confirm scope, closed Nov 2, 2026.\n" in r["markdown"]
    assert lines(recap.build(ctx, "2026-10-26", "2026-10-30"), "closed") == ["closed last week, closed Oct 30, 2026."]
    store.set_task_status(ids[2], "open")             # reopened: no longer closed
    assert section(recap.build(ctx, MONDAY, TODAY), "closed")["count"] == 3


def test_waiting_grouped_by_person_with_days_from_waiting_since(clock, ctx, store):
    vendors(ctx, "Kestrelware")
    at(clock, "2026-10-28")
    ids = write(store, "2026-10-28", [
        "@Kestrelware",
        "  [ ] pull Finance counts wait:[Bram de Vries]",
        "  [ ] send the W-9 wait:[AP]",
    ])
    at(clock, "2026-10-31")
    write(store, "2026-10-31", ["[ ] approve the invoice wait:[AP]"])
    at(clock, "2026-11-02")
    store.set_task_waiting(ids[1], "Priya Raman")     # a new wait starts its own count
    clock.set(NOW)
    waiting = section(recap.build(ctx, MONDAY, TODAY), "waiting")
    assert waiting["count"] == 3
    assert waiting["groups"] == [
        {"name": "AP", "lines": ["Kestrelware: send the W-9, waiting on AP, 6 days.",
                                 "No category: approve the invoice, waiting on AP, 3 days."]},
        {"name": "Priya Raman", "lines": ["Kestrelware: pull Finance counts, waiting on Priya Raman, 1 day."]},
    ]
    # as of Oct 30 the invoice task was not written yet, and the wait on Priya Raman had not begun
    past = section(recap.build(ctx, "2026-10-26", "2026-10-30"), "waiting")
    assert past["groups"] == [{"name": "AP", "lines": ["Kestrelware: send the W-9, waiting on AP, 2 days."]}]


def test_coming_up_lists_feed_dates_after_end(ctx):
    assert ctx.feed.refresh()["ok"]
    r = recap.build(ctx, MONDAY, TODAY)
    assert lines(r, "coming") == [
        "Quillstream: quote expiry Nov 8, 2026.",
        "Quillstream: non-renewal notice by Nov 13, 2026.",
        "Kestrelware: PO cut Nov 15, 2026.",
    ]
    assert section(r, "coming")["count"] == 3
    # flags ride along; a done tracker status (Mossgate Code Hosting, PO Issued) stays hidden
    later = recap.build(ctx, "2026-11-16", "2026-11-20")
    assert lines(later, "coming") == [
        "Kestrelware Archive: term ends Nov 23, 2026; PO not issued.",
        "Tidewell: term ends Dec 3, 2026; PO not issued.",
    ]
    # end < date <= end + 14
    assert "Quillstream: quote expiry Nov 8, 2026." not in lines(recap.build(ctx, MONDAY, "2026-11-08"), "coming")
    assert lines(recap.build(ctx, MONDAY, "2026-11-09"), "coming")[-1] == \
        "Kestrelware Archive: term ends Nov 23, 2026; PO not issued."


def test_coming_up_never_lists_a_notice_date_that_is_not_set(ctx):
    """The test tracker's Talmere Data Fabric row has Notice Required Yes and notice date TBD: its notice
    item has no date, so it is never in Coming up; its End Date line carries the flag instead."""
    assert ctx.feed.refresh()["ok"]
    assert any(i["date"] is None for i in ctx.feed.items())
    r = recap.build(ctx, "2026-12-14", "2026-12-20")
    assert lines(r, "coming") == ["Talmere Data Fabric: term ends Dec 31, 2026; PO not issued; notice date not set."]
    for start, end in ((MONDAY, TODAY), ("2026-11-16", "2026-11-20"), ("2026-12-28", "2027-01-08")):
        assert not any("TBD" in line or "Talmere Data Fabric: non-renewal" in line
                       for line in lines(recap.build(ctx, start, end), "coming"))


def test_notes_logged_top_ten_by_category(ctx, store):
    names = [f"Topic {c}" for c in "ABCDEFGHIJKL"]
    for name in names:
        categories.create_category(ctx, name)
    outline = []
    for i, name in enumerate(names):                  # Topic A gets 12 notes, Topic L gets 1
        outline += [f"@[{name}] note {k}" for k in range(12 - i)]
    outline += ["untagged one", "untagged two"]
    write(store, TODAY, outline)
    notes = section(recap.build(ctx, MONDAY, TODAY), "notes")
    assert notes["count"] == 78 + 2
    assert notes["groups"] == [{"name": "", "lines": [
        "Topic A: 12 notes.", "Topic B: 11 notes.", "Topic C: 10 notes.", "Topic D: 9 notes.", "Topic E: 8 notes.",
        "Topic F: 7 notes.", "Topic G: 6 notes.", "Topic H: 5 notes.", "Topic I: 4 notes.", "Topic J: 3 notes.",
        "No category: 2 notes.",
    ]}]


def test_notes_count_every_category_a_block_carries(ctx, store):
    vendors(ctx, "Quillstream", "Kestrelware")
    ids = write(store, TODAY, [
        "## @Quillstream call with Procurement",
        "  pricing basis",
        "  @Kestrelware overlap on capture",
        "    detail for both",
        "  ",                                         # blank: not a note
        "[ ] ",                                       # an empty task: not a note
        "unrelated",
    ])
    write(store, "2026-11-01", ["@Quillstream weekend note"])      # the Sunday before the range
    notes = section(recap.build(ctx, MONDAY, TODAY), "notes")
    assert notes["count"] == 5
    assert notes["groups"][0]["lines"] == ["Quillstream: 4 notes.", "Kestrelware: 2 notes.", "No category: 1 note."]
    base = store.get_block(ids[1])["updated_at"]
    store.apply_ops(TODAY, [{"op": "delete", "id": ids[1], "base": base}], "test")
    notes = section(recap.build(ctx, MONDAY, TODAY), "notes")
    assert notes["count"] == 4
    assert notes["groups"][0]["lines"][0] == "Quillstream: 3 notes."


# ---------------------------------------------------------------------------
# private, dashes, plain text
# ---------------------------------------------------------------------------

def test_private_items_left_out_unless_included(ctx, store):
    vendors(ctx, "Quillstream")
    ids = write(store, TODAY, [
        "@Quillstream renewal",
        "  [ ] send the public form due:2026-11-05",
        "  [ ] check the salary band due:2026-11-05",
        "Personal",
        "  [x] booked the doctor",
    ], private={2, 3})
    update = store.add_task_update(ids[2])            # an update on a private task is private too
    store.apply_ops(TODAY, [{"op": "upsert", "base": update["updated_at"],
                             "block": {"id": update["id"], "body": "band confirmed"}}], "test")

    r = recap.build(ctx, MONDAY, TODAY)
    assert r["include_private"] is False
    assert lines(r, "due7") == ["Quillstream: send the public form, due Nov 5, 2026."]
    assert section(r, "closed")["count"] == 0
    assert section(r, "notes")["count"] == 2
    assert lines(r, "notes") == ["Quillstream: 2 notes."]
    for word in ("salary", "doctor", "band", "Personal"):
        assert word not in r["text"] and word not in r["markdown"]
    assert recap.build(ctx, MONDAY, TODAY, include_private="0")["text"] == r["text"]

    p = recap.build(ctx, MONDAY, TODAY, include_private=True)
    assert p["include_private"] is True
    assert lines(p, "due7") == ["Quillstream: send the public form, due Nov 5, 2026.",
                                "Quillstream: check the salary band, due Nov 5, 2026."]
    assert section(p, "closed")["groups"] == [{"name": "No category", "lines": ["booked the doctor, closed Nov 3, 2026."]}]
    assert section(p, "notes")["count"] == 6
    assert lines(p, "notes") == ["Quillstream: 4 notes.", "No category: 2 notes."]


def test_em_dashes_in_notes_never_reach_the_recap(clock, ctx, store):
    vendors(ctx, "Quillstream", f"Emberwick {EM} Hosting")
    rows = builders.default_tracker_rows(clock.today) + [
        {"Renewal Status": "Within 30 days", "Title": f"Kestrelware {EM} Archive add-on", "End Date": datetime(2026, 11, 10)}]
    builders.make_tracker(Path(ctx.settings.get("tracker_path")), rows)
    assert ctx.feed.refresh()["ok"]
    at(clock, "2026-10-28")
    write(store, "2026-10-28", [
        f"@Quillstream renewal {EM} pricing",
        f"  [ ] send counts {EM} population basis due:2026-11-05 wait:[Caleb {EM} Nwosu]",
        f"  [ ] quote came in {EN} 3% uplift due:2026-10-30",
    ])
    clock.set(NOW)
    ids = write(store, TODAY, [
        f"@[Emberwick {EM} Hosting] call {EM} notes",
        f"  [x] signed the order form {EM}",
        f"{EM} pasted from Outlook {EM} with dashes",
    ])
    r = recap.build(ctx, "2026-10-26", TODAY, include_private=True)
    assert not text.has_forbidden_dash(r["text"])
    assert not text.has_forbidden_dash(r["markdown"])
    assert not text.has_forbidden_dash(r["title"])
    for s in r["sections"]:
        assert not text.has_forbidden_dash(s["title"])
        for g in s["groups"]:
            assert not text.has_forbidden_dash(g["name"])
            assert not any(text.has_forbidden_dash(line) for line in g["lines"])
    assert lines(r, "overdue") == ["Quillstream: quote came in, 3% uplift, due Oct 30, 2026, 4 days overdue."]
    assert lines(r, "due7") == ["Quillstream: send counts, population basis, due Nov 5, 2026; waiting on Caleb, Nwosu, 6 days."]
    assert section(r, "closed")["groups"] == [
        {"name": "Emberwick, Hosting", "lines": ["signed the order form, closed Nov 3, 2026."]}]
    assert "Kestrelware, Archive add-on: term ends Nov 10, 2026; PO not issued." in lines(r, "coming")
    assert "Emberwick, Hosting: 2 notes." in lines(r, "notes")
    assert EM in store.get_block(ids[0])["body"]     # the database keeps the original text


def test_plain_text_has_no_markdown_markers(ctx, store):
    vendors(ctx, "Quillstream")
    write(store, TODAY, [
        "## @Quillstream renewal call",
        "  [ ] review the **urgent** `PO-1234` notes _draft_ due:2026-11-05 wait:[Caleb Nwosu]",
        "  [x] filed the W-9 in the ServiceNow ticket",
    ])
    r = recap.build(ctx, MONDAY, TODAY)
    plain = r["text"]
    assert ("- Quillstream: review the urgent PO-1234 notes draft, due Nov 5, 2026; waiting on Caleb Nwosu, 0 days."
            in plain.splitlines())
    for marker in ("**", "`", "_draft_", "@", "[ ]", "[x]", "wait:", "due:", "#"):
        assert marker not in plain
    assert all(line == "" or line[0].isalnum() or line.startswith("- ") for line in plain.splitlines())
    md = r["markdown"]
    assert md.startswith(f"# {TITLE}\n\n## Closed (1)\n\n### Quillstream\n- filed the W-9 in the ServiceNow ticket")
    assert "\n## Notes logged (3)\n- Quillstream: 3 notes.\n" in md


# ---------------------------------------------------------------------------
# as of end, labels, save
# ---------------------------------------------------------------------------

def test_past_range_uses_open_as_of_end(week, ctx):
    r = recap.build(ctx, "2026-10-26", "2026-10-30")
    assert section(r, "closed")["count"] == 0
    # closed on Nov 2, so still open (and a day overdue) as of Oct 30
    assert lines(r, "overdue") == ["Quillstream: confirm scope with the business owner, due Oct 29, 2026, 1 day overdue."]
    assert lines(r, "due7") == [
        "Quillstream: send revised order form, due Oct 30, 2026; waiting on Caleb Nwosu, 2 days.",
        "Kestrelware: send Finance population counts, due Nov 6, 2026; waiting on Bram de Vries, 2 days.",
    ]
    assert section(r, "waiting")["count"] == 2
    assert section(r, "notes")["count"] == 6


def test_end_today_matches_the_radar_now(ctx, store):
    write(store, "2026-11-10", ["[ ] prep for the QBR due:2026-11-05"])     # written on a future day's note
    assert lines(recap.build(ctx, MONDAY, TODAY), "due7") == ["No category: prep for the QBR, due Nov 5, 2026."]
    assert lines(recap.build(ctx, "2026-10-26", MONDAY), "due7") == []       # not written yet as of Nov 2


def test_tags_naming_the_label_are_not_repeated(ctx, store):
    vendors(ctx, "Quillstream", "Kestrelware")
    assert ctx.feed.refresh()["ok"]
    key = next(i["key"] for i in ctx.feed.items() if i["source"] == "matrix" and i["title"] == "Quillstream")
    write(store, TODAY, [
        "[ ] @Quillstream: send the W-9 due:2026-11-05",
        "[ ] ask @Quillstream about the @Kestrelware overlap due:2026-11-06",
        "[ ] @Quillstream's renewal form due:2026-11-07",
        "[ ] @Quillstream due:2026-11-09",
        "@Quillstream renewal",
        "  [ ] quillstream: confirm the term due:2026-11-10",           # the label inherited from the parent
    ])
    store.append_block(TODAY, ctx.feed.make_task_body(key))      # Make task on the quote expiry date
    assert lines(recap.build(ctx, MONDAY, TODAY), "due7") == [
        "Quillstream: send the W-9, due Nov 5, 2026.",
        "Quillstream: ask Quillstream about the Kestrelware overlap, due Nov 6, 2026.",
        "Quillstream: renewal form, due Nov 7, 2026.",
        "Quillstream: quote expiry, due Nov 8, 2026.",
        "Quillstream: Quillstream, due Nov 9, 2026.",
        "Quillstream: confirm the term, due Nov 10, 2026.",
    ]


def test_save_writes_the_markdown_through_the_mirror(week, ctx, monkeypatch, tmp_path):
    fake = FakeMirror(tmp_path / "Daybook")
    monkeypatch.setattr(ctx, "mirror", fake)
    path = recap.save(ctx, MONDAY, TODAY)
    assert isinstance(path, str)
    assert Path(path) == tmp_path / "Daybook" / "Recaps" / "Recap_2026-11-03.md"
    assert Path(path).read_bytes().decode("utf-8") == recap.build(ctx, MONDAY, TODAY)["markdown"]
    assert fake.calls == [TODAY]
    assert "ask about the band" not in Path(path).read_text(encoding="utf-8")
    recap.save(ctx, MONDAY, TODAY, include_private=True)
    assert "ask about the band" in Path(path).read_text(encoding="utf-8")
    assert fake.calls == [TODAY, TODAY]
