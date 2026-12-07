"""Renewal dates feed (SPEC 9, CONTRACTS 8).

Temp profile only (fake tracker and matrix under tmp). Categories, blocks, and
tasks are inserted with plain SQL because the store and categories modules are
built in parallel.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from daybook import dates, parse, text, xlsx_read
from daybook.feed import Feed
from tests import builders

EM = chr(0x2014)
ITEM_KEYS = {"key", "row_key", "source", "kind", "label", "date", "date_text", "title", "category_ids", "link",
             "flags", "status", "past_due", "fields", "as_of"}
NOT_SET = "Notice date not set"
COMING_KEYS = {"key", "type", "date", "label", "title", "category_ids", "flags", "past_due", "source",
               "task_id", "feed_key"}

VALI_QUOTE = "matrix:Q-21219|quote expiry|2026-11-08|quote expiry"
KESTRELWARE_PO_CUT = "matrix:Kestrelware|MSA|2021-07-01|PO cut|2026-11-15|PO cut"
KESTRELWARE_TRUE_UP = "matrix:Kestrelware|MSA|2021-07-01|true-up report|2027-01-12|true-up report"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def day(n: int) -> datetime:
    """Excel-style datetime n days after the pinned today (Tue Nov 3, 2026)."""
    return datetime(2026, 11, 3) + timedelta(days=n)


def tree(root: Path) -> dict:
    return {str(p.relative_to(root)): (p.stat().st_size, p.stat().st_mtime_ns)
            for p in sorted(root.rglob("*")) if p.is_file()}


def tracker_path(ctx) -> Path:
    return Path(ctx.settings.get("tracker_path"))


def matrix_path(ctx) -> Path:
    return Path(ctx.settings.get("matrix_path"))


def write_tracker(ctx, rows, **kwargs) -> Path:
    return builders.make_tracker(tracker_path(ctx), rows, **kwargs)


def row(title: str, cols: dict | None = None) -> dict:
    data = {"Renewal Status": "Within 60 days", "Title": title, "End Date": day(30)}
    data.update(cols or {})
    return data


def add_category(ctx, name: str, kind: str = "vendor", aliases=()) -> int:
    now = dates.now_iso()
    with ctx.db.tx() as c:
        cur = c.execute("INSERT INTO categories(name, kind, aliases, created_at, updated_at) VALUES(?, ?, ?, ?, ?)",
                        (name, kind, json.dumps(list(aliases)), now, now))
        cat_id = cur.lastrowid
        c.execute("INSERT INTO category_names(name_key, category_id, is_alias) VALUES(?, ?, 0)",
                  (text.name_key(name), cat_id))
        for alias in aliases:
            c.execute("INSERT INTO category_names(name_key, category_id, is_alias) VALUES(?, ?, 1)",
                      (text.name_key(alias), cat_id))
    return cat_id


def add_task(ctx, body: str, due, *, status: str = "open", deleted: bool = False, cats=()) -> str:
    block_id = str(uuid.uuid4())
    now = dates.now_iso()
    with ctx.db.tx() as c:
        c.execute("INSERT INTO blocks(id, day, parent_id, position, kind, level, body, created_at, updated_at, "
                  "deleted_at) VALUES(?, '2026-11-02', NULL, 1.0, 'task', 0, ?, ?, ?, ?)",
                  (block_id, body, now, now, now if deleted else None))
        c.execute("INSERT INTO tasks(block_id, status, due, opened_on, closed_on) VALUES(?, ?, ?, '2026-11-02', ?)",
                  (block_id, status, due, None if status == "open" else "2026-11-03"))
        for cat_id, inherited in cats:
            c.execute("INSERT INTO block_categories(block_id, category_id, inherited) VALUES(?, ?, ?)",
                      (block_id, cat_id, inherited))
    return block_id


def by_key(items) -> dict:
    return {i["key"]: i for i in items}


def tracker_titles(feed) -> set:
    return {i["title"] for i in feed.items() if i["source"] == "tracker"}


def spy_reads(monkeypatch) -> list:
    """Record the file name of every workbook the feed reads."""
    read = []
    real = xlsx_read.read_workbook_copy

    def spy(path, tmp_dir, reader):
        read.append(Path(path).name)
        return real(path, tmp_dir, reader)

    monkeypatch.setattr(xlsx_read, "read_workbook_copy", spy)
    return read


# ---------------------------------------------------------------------------
# reading and safety
# ---------------------------------------------------------------------------

def test_constructor_does_no_io_and_status_before_refresh(ctx, monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("no file access expected")

    monkeypatch.setattr(xlsx_read, "read_workbook_copy", boom)
    monkeypatch.setattr(shutil, "copy2", boom)
    feed = Feed(ctx)
    assert feed.status() == {"as_of": None, "last_attempt": None, "warnings": [],
                             "tracker_file": str(tracker_path(ctx)), "tracker_enabled": True,
                             "matrix_enabled": True, "candidates": []}
    assert feed.items() == []
    assert feed.coming_up() == {"items": [], "as_of": None, "warnings": []}


def test_refresh_reads_copies_only_and_leaves_sources_untouched(ctx, monkeypatch):
    import openpyxl
    sources = [tracker_path(ctx), matrix_path(ctx)]
    before = {p: (sha(p), os.stat(p).st_mtime_ns) for p in sources}
    listing = (tree(ctx.profile.root / "sources"), tree(ctx.profile.root / "Vendors"))
    opened = []
    real_load = openpyxl.load_workbook

    def spy(filename, *args, **kwargs):
        opened.append((Path(getattr(filename, "name", filename)), kwargs.get("read_only"), kwargs.get("data_only")))
        return real_load(filename, *args, **kwargs)

    monkeypatch.setattr(openpyxl, "load_workbook", spy)
    res = ctx.feed.refresh()
    assert res["ok"] is True and res["warnings"] == []
    assert res["as_of"] == dates.now_iso()
    assert res["tracker"]["rows"] == 6 and res["matrix"]["rows"] == 3
    tmp = ctx.profile.tmp_dir.resolve()
    assert len(opened) == 2
    assert all(tmp in p.resolve().parents and ro is True and do is True for p, ro, do in opened)
    assert {p: (sha(p), os.stat(p).st_mtime_ns) for p in sources} == before
    assert (tree(ctx.profile.root / "sources"), tree(ctx.profile.root / "Vendors")) == listing
    assert list(ctx.profile.tmp_dir.iterdir()) == []


@pytest.mark.parametrize("header_row", [1, 3])
def test_header_row_found_by_names(ctx, header_row):
    write_tracker(ctx, builders.default_tracker_rows(dates.today()), header_row=header_row)
    res = ctx.feed.refresh()
    assert res["tracker"]["ok"] is True and res["tracker"]["rows"] == 6
    assert tracker_titles(ctx.feed) == {"Quillstream", "Kestrelware Archive", "Tidewell", "Sablepoint", "Talmere Data Fabric"}
    assert by_key(ctx.feed.items())["tracker:quillstream#1|end"]["date"] == "2026-12-13"


def test_missing_header_keeps_cache_and_warns(ctx):
    ctx.feed.refresh()
    before = [(i["key"], i["date"]) for i in ctx.feed.items()]
    headers = [h for h in builders.TRACKER_HEADERS if h != "Title"]
    write_tracker(ctx, builders.default_tracker_rows(dates.today()), headers=headers)
    res = ctx.feed.refresh()
    assert res["ok"] is False and res["tracker"]["ok"] is False and res["matrix"]["ok"] is True
    assert any("tracker" in w and "header" in w for w in res["warnings"])
    assert [(i["key"], i["date"]) for i in ctx.feed.items()] == before


def test_dates_excel_text_and_tbd(ctx):
    rows = builders.default_tracker_rows(dates.today())
    rows.append(row("Tessaly " + EM + " Pro", {"End Date": "Q3 FY27", "Notes / Next Steps": "Quote in " + EM + " 3% uplift"}))
    rows.append(row("Serial", {"End Date": 46387}))                           # a date cell without a date format
    write_tracker(ctx, rows)
    ctx.feed.refresh()
    items = by_key(ctx.feed.items())
    assert items["tracker:serial#1|end"]["date"] == (date(1899, 12, 30) + timedelta(days=46387)).isoformat()
    assert items["tracker:quillstream#1|end"]["date"] == "2026-12-13"          # Excel date
    assert items["tracker:quillstream#1|notice"]["date"] == "2026-11-13"
    assert items["tracker:quillstream#1|end"]["fields"]["Previous $"] == 52000
    talmere = items["tracker:talmere data fabric#1|end"]
    assert talmere["date"] == "2026-12-31"                                     # text 12/31/2026
    assert talmere["fields"]["Start Date"] == "2026-01-01"                     # text 1/1/2026
    assert talmere["fields"]["Non-renewal Notice By"] == "TBD"                 # kept as text
    assert talmere["flags"] == ["PO not issued", NOT_SET] and talmere["date_text"] is None
    notice = items["tracker:talmere data fabric#1|notice"]                    # Notice Required is Yes:
    assert (notice["date"], notice["date_text"], notice["past_due"]) == (None, "TBD", False)   # an item, no date
    tessaly = json.loads(ctx.db.scalar("SELECT fields FROM feed_rows WHERE row_key='tracker:tessaly, pro#1'"))
    assert tessaly["End Date"] == "Q3 FY27"                                      # unparseable date kept as text
    assert tessaly["Notes / Next Steps"] == "Quote in, 3% uplift"                # dashes scrubbed for display
    assert [r["items"] for r in ctx.feed.rows("tessaly")] == [[]]
    assert not text.has_forbidden_dash(json.dumps(ctx.feed.rows(), ensure_ascii=False))


def test_refresh_replaces_rows_and_numbers_duplicates(ctx):
    ctx.feed.refresh()
    rows = [r for r in builders.default_tracker_rows(dates.today()) if r["Title"] != "Tidewell"]
    rows.append(row("quillstream"))
    write_tracker(ctx, rows)
    ctx.feed.refresh()
    assert "Tidewell" not in tracker_titles(ctx.feed)
    assert ctx.db.scalar("SELECT active FROM feed_rows WHERE row_key='tracker:tidewell#1'") == 0
    keys = {r["row_key"] for r in ctx.feed.rows("quillstream") if r["source"] == "tracker"}
    assert keys == {"tracker:quillstream#1", "tracker:quillstream#2"}


# ---------------------------------------------------------------------------
# which dates show
# ---------------------------------------------------------------------------

def test_done_statuses_hide_rows(ctx):
    ctx.feed.refresh()
    assert "Mossgate Code Hosting" not in tracker_titles(ctx.feed)                       # "PO Issued" by default
    ctx.settings.set("feed_done_statuses", [])
    assert "Mossgate Code Hosting" in tracker_titles(ctx.feed)
    ctx.settings.set("feed_done_statuses", ["po issued", "WITHIN 30 DAYS"])
    expected = {"Quillstream", "Sablepoint", "Talmere Data Fabric"}
    assert tracker_titles(ctx.feed) == expected
    assert {r["title"] for r in ctx.feed.rows() if r["source"] == "tracker"} == expected
    assert any(i["source"] == "matrix" for i in ctx.feed.items())            # matrix rows are not affected


def test_done_statuses_with_dashes_hide_their_rows(ctx):
    en = chr(0x2013)
    rows = builders.default_tracker_rows(dates.today())
    rows[0]["Renewal Status"] = "Complete " + EM + " PO Issued"
    rows[1]["Renewal Status"] = "Renewed " + en + " PO Issued"
    write_tracker(ctx, rows)
    ctx.feed.refresh()
    hidden = {rows[0]["Title"], rows[1]["Title"]}
    assert hidden <= tracker_titles(ctx.feed)
    # typed or pasted into Settings exactly as the tracker shows them
    ctx.settings.set("feed_done_statuses", ["Complete " + EM + " PO Issued", "Renewed " + en + " PO Issued"])
    assert not hidden & tracker_titles(ctx.feed)
    # or copied from the app, which shows them with the dashes scrubbed
    ctx.settings.set("feed_done_statuses", ["Complete, PO Issued", "Renewed, PO Issued"])
    assert not hidden & tracker_titles(ctx.feed)


def test_notice_items_need_yes_or_a_date(ctx):
    write_tracker(ctx, [
        row("Alpha", {"Notice Required for Non-renewal?": "Yes", "Non-renewal Notice By": day(17)}),
        row("Bravo", {"Notice Required for Non-renewal?": "No", "Non-renewal Notice By": "11/25/2026"}),
        row("Charlie", {"Notice Required for Non-renewal?": "Yes", "Non-renewal Notice By": "TBD"}),
        row("Delta", {"Notice Required for Non-renewal?": "No", "Non-renewal Notice By": None}),
        row("Echo", {"Notice Required for Non-renewal?": None, "Non-renewal Notice By": None}),
    ])
    ctx.feed.refresh()
    items = ctx.feed.items()
    notices = {i["title"]: (i["date"], i["date_text"], i["label"]) for i in items if i["kind"] == "notice"}
    assert notices == {"Alpha": ("2026-11-20", None, "Non-renewal notice by"),
                       "Bravo": ("2026-11-25", None, "Non-renewal notice by"),
                       "Charlie": (None, "TBD", "Non-renewal notice by")}       # Yes without a date
    ends = {i["title"]: i["label"] for i in items if i["kind"] == "end"}
    assert ends == {t: "Term ends" for t in ("Alpha", "Bravo", "Charlie", "Delta", "Echo")}


def test_notice_required_without_a_date_makes_an_item_without_a_date(ctx):
    """SPEC 9: Notice Required Yes shows the notice date, and an unparseable value stays text. Such an
    item has "date": None and "date_text" as written ("" when the cell is empty), its row's End Date
    item gets the flag "Notice date not set", and it sorts after every dated item."""
    write_tracker(ctx, [
        row("Charlie", {"Notice Required for Non-renewal?": "Yes", "Non-renewal Notice By": "TBD",
                        "PO Issued?": "Yes"}),
        row("Foxtrot", {"Notice Required for Non-renewal?": "Yes", "Non-renewal Notice By": None}),
        row("Golf", {"Notice Required for Non-renewal?": "No", "Non-renewal Notice By": "TBD"}),
        row("Hotel", {"Notice Required for Non-renewal?": "Yes", "End Date": "Q3 FY27"}),
        row("India", {"Notice Required for Non-renewal?": "yes, 60 days",
                      "Non-renewal Notice By": "60 days before " + EM + " end"}),
        row("Alpha", {"Notice Required for Non-renewal?": "Yes", "Non-renewal Notice By": day(17)}),
    ])
    ctx.feed.refresh()
    items = ctx.feed.items()
    assert all(set(i) == ITEM_KEYS for i in items)
    notices = {i["title"]: (i["date"], i["date_text"], i["label"], i["flags"], i["past_due"])
               for i in items if i["kind"] == "notice"}
    assert notices == {
        "Alpha": ("2026-11-20", None, "Non-renewal notice by", [], False),
        "Charlie": (None, "TBD", "Non-renewal notice by", [], False),
        "Foxtrot": (None, "", "Non-renewal notice by", [], False),             # empty cell
        "Hotel": (None, "", "Non-renewal notice by", [], False),
        "India": (None, "60 days before, end", "Non-renewal notice by", [], False),
    }
    assert {i["title"]: i["flags"] for i in items if i["kind"] == "end"} == {
        "Alpha": ["PO not issued"], "Charlie": [NOT_SET], "Foxtrot": ["PO not issued", NOT_SET],
        "Golf": ["PO not issued"], "India": ["PO not issued", NOT_SET]}     # Hotel's End Date is not a date
    assert all(i["date_text"] is None for i in items if i["date"] is not None)
    dated = [i for i in items if i["date"] is not None]
    assert items[:len(dated)] == dated                                        # undated items come last,
    assert [i["title"] for i in items[len(dated):]] == ["Charlie", "Foxtrot", "Hotel", "India"]  # by title
    assert not text.has_forbidden_dash(json.dumps(items, ensure_ascii=False))
    assert [[i["kind"] for i in r["items"]] for r in ctx.feed.rows("foxtrot")] == [["end", "notice"]]


def test_a_tracker_without_the_notice_required_column_says_so(ctx):
    headers = [h for h in builders.TRACKER_HEADERS if h != "Notice Required for Non-renewal?"]
    write_tracker(ctx, builders.default_tracker_rows(dates.today()), headers=headers)
    res = ctx.feed.refresh()
    assert res["tracker"]["ok"] is True
    assert "The tracker has no Notice Required for Non-renewal? column, so those dates are skipped." in res["warnings"]
    items = by_key(ctx.feed.items())
    assert "tracker:talmere data fabric#1|notice" not in items                 # no Yes to go by
    assert items["tracker:quillstream#1|notice"]["date"] == "2026-11-13"         # a date still shows
    assert NOT_SET not in items["tracker:talmere data fabric#1|end"]["flags"]


def test_items_without_a_date_stay_out_of_every_date_window(ctx):
    mossgate = add_category(ctx, "Mossgate", aliases=["Talmere"])
    ctx.feed.refresh()
    notice = ctx.feed.item_by_key("tracker:talmere data fabric#1|notice")
    assert (notice["date"], notice["date_text"], notice["category_ids"], notice["link"]) == (
        None, "TBD", [mossgate], "auto")
    wide = ctx.feed.upcoming(days=3660, past_days=3660)
    assert wide and all(i["date"] for i in wide) and "tracker:talmere data fabric#1|end" in by_key(wide)
    coming = ctx.feed.coming_up(days=3660, past_days=3660)["items"]
    assert coming and all(i["date"] for i in coming)
    assert "tracker:talmere data fabric#1|notice" not in {i["key"] for i in coming}
    assert ctx.feed.next_date_map()[mossgate]["key"] == "tracker:talmere data fabric#1|end"
    assert mossgate not in ctx.feed.next_date_map(base="2027-01-01")              # nothing dated after Dec 31
    assert [(i["kind"], i["date"]) for i in ctx.feed.items_for_category(mossgate)] == [("end", "2026-12-31"),
                                                                                   ("notice", None)]
    assert [[i["kind"] for i in r["items"]] for r in ctx.feed.rows("talmere")] == [["end", "notice"]]


def test_make_task_for_a_notice_without_a_date_has_no_due_date(ctx):
    add_category(ctx, "Mossgate", aliases=["Talmere"])
    write_tracker(ctx, builders.default_tracker_rows(dates.today()) + [
        row("Foxtrot", {"Notice Required for Non-renewal?": "Yes"}),
        row("Kilo", {"Notice Required for Non-renewal?": "Yes", "Non-renewal Notice By": "due:fri"}),
    ])
    ctx.feed.refresh()
    body = ctx.feed.make_task_body("tracker:talmere data fabric#1|notice")
    assert body == "[ ] Talmere Data Fabric: non-renewal notice by TBD @Mossgate"
    parsed = parse.parse_block(body)
    assert parsed.status == "open" and parsed.due_value() is None and parsed.category_values() == ["Mossgate"]
    assert ctx.feed.make_task_body("tracker:foxtrot#1|notice") == "[ ] Foxtrot: non-renewal notice by not set"
    kilo = ctx.feed.make_task_body("tracker:kilo#1|notice")                  # cell text that reads as a token
    assert kilo == "[ ] Kilo: non-renewal notice by not set" and parse.parse_block(kilo).due_value() is None
    assert ctx.feed.item_by_key("tracker:kilo#1|notice")["date_text"] == "due:fri"


def test_po_not_issued_flag(ctx):
    write_tracker(ctx, [
        row("Alpha", {"PO Issued?": "Yes", "Non-renewal Notice By": day(10)}),
        row("Bravo", {"PO Issued?": "No", "Non-renewal Notice By": day(10)}),
        row("Charlie", {"PO Issued?": None}),
        row("Delta", {"PO Issued?": "yes"}),
    ])
    ctx.feed.refresh()
    items = ctx.feed.items()
    assert {i["title"]: i["flags"] for i in items if i["kind"] == "end"} == {
        "Alpha": [], "Bravo": ["PO not issued"], "Charlie": ["PO not issued"], "Delta": []}
    assert all(i["flags"] == [] for i in items if i["kind"] != "end")


def test_matrix_filtering(ctx):
    builders.make_matrix(matrix_path(ctx), [
        ["Quillstream", "A-1", "quote expiry", day(5), "once", "SAM", "Open", "q.pdf"],
        ["Quillstream", "A-1", "term end", day(40), "once", "SAM", "Open", "o.pdf"],
        ["Quillstream", "A-1", "non-renewal notice", day(10), "once", "SAM", "Open", "o.pdf"],
        ["Quillstream", "A-1", "Non-Renewal Notice", day(11), "once", "SAM", "Unknown", "o.pdf"],
        ["Kestrelware", "B-1", "PO cut", day(12), "once", "SAM", "Unknown", "m.pdf"],
        ["Kestrelware", "B-1", "payment due", day(3), "once", "SAM", "Done", "i.pdf"],
        ["Kestrelware", "B-1", "option exercise", day(20), "once", "SAM", "Closed", "m.pdf"],
        ["Kestrelware", "B-1", "rate change notice", day(25), "annual", "SAM", "open", "m.pdf"],
    ], [])
    res = ctx.feed.refresh()
    assert res["matrix"]["rows"] == 3
    m = [i for i in ctx.feed.items() if i["source"] == "matrix"]
    assert [(i["title"], i["kind"], i["label"], i["date"]) for i in m] == [
        ("Quillstream", "quote expiry", "Quote expiry", "2026-11-08"),
        ("Kestrelware", "PO cut", "PO cut", "2026-11-15"),
        ("Kestrelware", "rate change notice", "Rate change notice", "2026-11-28"),
    ]
    assert m[0]["key"] == "matrix:A-1|quote expiry|2026-11-08|quote expiry"
    assert m[0]["row_key"] == "matrix:A-1|quote expiry|2026-11-08"
    assert (m[0]["status"], m[1]["status"]) == ("Open", "Unknown")
    assert m[0]["fields"]["source_file"] == "q.pdf" and m[0]["flags"] == [] and m[0]["past_due"] is False


def test_matrix_rows_without_an_agreement_id_stay_apart(ctx):
    builders.make_matrix(matrix_path(ctx), [
        ["Quillstream", None, "quote expiry", day(9), "once", "SAM", "Open", "v.pdf"],
        ["Kestrelware", None, "quote expiry", day(9), "once", "SAM", "Open", "h.pdf"],
        ["Mossgate", "", "quote expiry", day(9), "once", "SAM", "Open", "q.pdf"],
        ["Mossgate", "", "quote expiry", day(9), "once", "SAM", "Open", "q.pdf"],        # an exact repeat
        ["Tide", "B-7", "quote expiry", day(9), "once", "SAM", "Open", "b.pdf"],
    ], [])
    res = ctx.feed.refresh()
    assert res["matrix"]["rows"] == 4
    m = [i for i in ctx.feed.items() if i["source"] == "matrix"]
    assert sorted(i["title"] for i in m) == ["Kestrelware", "Mossgate", "Quillstream", "Tide"]
    assert [i["row_key"] for i in m if i["title"] == "Quillstream"] == ["matrix:|quote expiry|2026-11-12"]
    assert [i["row_key"] for i in m if i["title"] == "Tide"] == ["matrix:B-7|quote expiry|2026-11-12"]
    assert len({i["key"] for i in m}) == 4


# ---------------------------------------------------------------------------
# matching and links
# ---------------------------------------------------------------------------

def test_word_boundary_matching(ctx):
    box = add_category(ctx, "Tide")
    vali = add_category(ctx, "Quillstream")
    mossgate = add_category(ctx, "Mossgate", aliases=["Talmere"])
    kestrelware = add_category(ctx, "Kestrelware", aliases=["HY"])                     # 2-character alias: ignored
    emberwick = add_category(ctx, "Emberwick " + EM + " Hosting")
    titles = ["Tidewell", "Tide Enterprise", "Tide.io", "Quillstream", "QUILLSTREAM renewal", "Quillstream2 pilot",
              "Talmere Data Fabric", "HY Tools", "Kestrelware Archive", "Emberwick " + EM + " Hosting support"]
    write_tracker(ctx, [row(t) for t in titles])
    ctx.feed.refresh()
    links = {r["title"]: [(link["category_id"], link["mode"]) for link in r["links"]]
             for r in ctx.feed.rows() if r["source"] == "tracker"}
    assert links == {
        "Tidewell": [], "Tide Enterprise": [(box, "auto")], "Tide.io": [(box, "auto")],
        "Quillstream": [(vali, "auto")], "QUILLSTREAM renewal": [(vali, "auto")], "Quillstream2 pilot": [],
        "Talmere Data Fabric": [(mossgate, "auto")], "HY Tools": [], "Kestrelware Archive": [(kestrelware, "auto")],
        "Emberwick, Hosting support": [(emberwick, "auto")],                    # shown scrubbed, still matched
    }
    matrix = {i["key"]: i["category_ids"] for i in ctx.feed.items() if i["source"] == "matrix"}
    assert matrix[VALI_QUOTE] == [vali] and matrix[KESTRELWARE_PO_CUT] == [kestrelware]
    drop = add_category(ctx, "Tidewell")                                        # new categories attach on rematch
    ctx.feed.rematch()
    assert [i["category_ids"] for i in ctx.feed.items() if i["title"] == "Tidewell"] == [[drop]]


def test_manual_link_and_unlink_win_and_survive_refresh(ctx):
    vali = add_category(ctx, "Quillstream")
    box = add_category(ctx, "Tide")
    ctx.feed.refresh()

    def vali_keys():
        return [i["key"] for i in ctx.feed.items_for_category(vali)]

    assert vali_keys() == [VALI_QUOTE, "tracker:quillstream#1|notice", "tracker:quillstream#1|end"]
    assert {i["link"] for i in ctx.feed.items_for_category(vali)} == {"auto"}
    ctx.feed.set_link("tracker:quillstream#1", vali, "unlink")
    ctx.feed.set_link("tracker:tidewell#1", box, "link")                       # Tide never matches Tidewell
    for _ in range(2):
        assert vali_keys() == [VALI_QUOTE]
        assert [(i["key"], i["link"]) for i in ctx.feed.items_for_category(box)] == [
            ("tracker:tidewell#1|end", "manual")]
        ctx.feed.refresh()
        ctx.feed.rematch()
    tracker_row = next(r for r in ctx.feed.rows("quillstream") if r["row_key"] == "tracker:quillstream#1")
    assert tracker_row["links"] == [{"category_id": vali, "mode": "unlink"}]
    item = ctx.feed.item_by_key("tracker:quillstream#1|end")
    assert item["category_ids"] == [] and item["link"] is None
    assert ctx.feed.item_by_key("tracker:tidewell#1|end")["link"] == "manual"
    ctx.feed.set_link("tracker:quillstream#1", vali, "clear")
    assert "tracker:quillstream#1|end" in vali_keys()
    ctx.feed.set_link("tracker:tidewell#1", box, "clear")
    assert ctx.feed.items_for_category(box) == []


def test_items_by_category_gives_each_category_what_items_for_category_gives(ctx):
    """One pass over the cached rows and links gives every category its key dates exactly as
    items_for_category does (the same items, fields, per-category link value and order), for what writes many library
    files at once. Here: rows linked by name (auto), by hand (link) and unlinked by hand, a row in two categories
    whose link differs between them, a done status (Mossgate Code Hosting, PO Issued), a row no category matches (Sablepoint)
    and an item without a date (Talmere's notice, TBD)."""
    vali = add_category(ctx, "Quillstream")
    kestrelware = add_category(ctx, "Kestrelware")
    mossgate = add_category(ctx, "Mossgate", aliases=["Talmere"])
    box = add_category(ctx, "Tide")
    topic = add_category(ctx, "Renewals 2027", kind="topic")
    write_tracker(ctx, builders.default_tracker_rows(dates.today()) + [row("Quillstream and Kestrelware bundle")])
    ctx.feed.refresh()
    ctx.feed.set_link("tracker:tidewell#1", box, "link")                       # by hand: Tide never matches Tidewell
    ctx.feed.set_link("tracker:kestrelware archive#1", vali, "link")                # a second category, by hand
    ctx.feed.set_link("tracker:quillstream#1", vali, "unlink")
    ctx.feed.set_link("tracker:sablepoint#1", topic, "link")
    ctx.feed.set_link("tracker:sablepoint#1", topic, "clear")              # back to no category
    by = ctx.feed.items_by_category()
    ids = [r["id"] for r in ctx.db.all("SELECT id FROM categories")]
    assert {vali, kestrelware, mossgate, box, topic} <= set(ids)
    for cat_id in ids:
        assert by.get(cat_id, []) == ctx.feed.items_for_category(cat_id), cat_id
    assert set(by) == {vali, kestrelware, mossgate, box}                               # the topic has no row now
    links = {cid: {i["row_key"]: i["link"] for i in items} for cid, items in by.items()}
    assert links[vali]["tracker:kestrelware archive#1"] == "manual" and links[kestrelware]["tracker:kestrelware archive#1"] == "auto"
    bundle = "tracker:quillstream and kestrelware bundle#1"                          # one row, two categories by name
    assert links[vali][bundle] == links[kestrelware][bundle] == "auto"
    assert "tracker:quillstream#1" not in links[vali] and links[box] == {"tracker:tidewell#1": "manual"}
    shown = {i["row_key"] for items in by.values() for i in items}
    assert not {"tracker:mossgate code hosting#1", "tracker:sablepoint#1"} & shown
    assert [(i["kind"], i["date"]) for i in by[mossgate]] == [("end", "2026-12-31"), ("notice", None)]


def test_set_link_rejects_bad_input(ctx):
    vali = add_category(ctx, "Quillstream")
    ctx.feed.refresh()
    with pytest.raises(ValueError):
        ctx.feed.set_link("tracker:quillstream#1", vali, "maybe")
    with pytest.raises(LookupError):
        ctx.feed.set_link("tracker:nope#1", vali, "link")
    with pytest.raises(LookupError):
        ctx.feed.set_link("tracker:quillstream#1", vali + 100, "link")


def test_category_views_and_lookups(ctx):
    vali = add_category(ctx, "Quillstream")
    kestrelware = add_category(ctx, "Kestrelware")
    ctx.feed.refresh()
    nxt = ctx.feed.next_date_map()
    assert nxt[vali]["key"] == VALI_QUOTE
    assert nxt[kestrelware]["key"] == KESTRELWARE_PO_CUT                                # the Oct 29 notice is past
    assert ctx.feed.next_date_map(base="2026-11-16")[kestrelware]["key"] == "tracker:kestrelware archive#1|end"
    hy = ctx.feed.items_for_category(kestrelware)
    assert [i["key"] for i in hy] == ["tracker:kestrelware archive#1|notice", KESTRELWARE_PO_CUT,
                                      "tracker:kestrelware archive#1|end", KESTRELWARE_TRUE_UP]
    assert hy[0]["past_due"] is True and all(i["link"] == "auto" for i in hy)
    assert all(i["as_of"] == dates.now_iso() for i in hy)
    rows = ctx.feed.rows("KESTRELWARE")
    assert [r["row_key"] for r in rows] == ["matrix:Kestrelware|MSA|2021-07-01|PO cut|2026-11-15",
                                            "matrix:Kestrelware|MSA|2021-07-01|true-up report|2027-01-12",
                                            "tracker:kestrelware archive#1"]
    assert all(r["links"] == [{"category_id": kestrelware, "mode": "auto"}] for r in rows)
    assert [i["kind"] for i in rows[2]["items"]] == ["notice", "end"]
    assert ctx.feed.item_by_key("tracker:mossgate code hosting#1|end") is None           # PO Issued is a done status
    assert ctx.feed.item_by_key("nope") is None


# ---------------------------------------------------------------------------
# failures and tracker file checks
# ---------------------------------------------------------------------------

def test_failed_copy_keeps_cached_rows_and_old_as_of(ctx, clock, monkeypatch):
    first = ctx.feed.refresh()
    as_of = first["as_of"]
    before = [(i["key"], i["date"]) for i in ctx.feed.items()]
    clock.advance(hours=2)

    def locked(*args, **kwargs):
        raise PermissionError(13, "The process cannot access the file")

    monkeypatch.setattr(shutil, "copy2", locked)
    res = ctx.feed.refresh()
    assert res["ok"] is False and res["as_of"] == as_of
    assert res["tracker"]["ok"] is False and res["tracker"]["as_of"] == as_of and res["tracker"]["rows"] == 6
    assert [(i["key"], i["date"]) for i in ctx.feed.items()] == before
    assert all(i["as_of"] == as_of for i in ctx.feed.items())
    warning = next(w for w in res["warnings"] if "tracker" in w)
    assert warning == ("Could not read the tracker: the file is open or still syncing. Click Refresh now in a minute. "
                       "Showing data as of Nov 3, 2026, 3:42 PM.")
    status = ctx.feed.status()
    assert status["as_of"] == as_of and status["last_attempt"] == dates.now_iso()
    assert status["warnings"] == res["warnings"]
    assert ctx.feed.coming_up()["as_of"] == as_of and ctx.feed.coming_up()["warnings"] == res["warnings"]
    assert list(ctx.profile.tmp_dir.iterdir()) == []


def test_a_file_that_is_not_a_workbook_says_so(ctx):
    tracker_path(ctx).write_bytes(b"this is not a workbook")
    res = ctx.feed.refresh()
    assert res["tracker"]["ok"] is False
    assert "Could not read the tracker: the file is not an Excel workbook (.xlsx)." in res["warnings"]
    assert list(ctx.profile.tmp_dir.iterdir()) == []


def test_one_failed_source_keeps_its_own_as_of(ctx, clock):
    first = ctx.feed.refresh()["as_of"]
    clock.advance(hours=1)
    ctx.settings.set("matrix_path", str(matrix_path(ctx).with_name("Contract_Matrix_MOVED.xlsx")))
    res = ctx.feed.refresh()
    second = dates.now_iso()
    assert res["ok"] is False and res["tracker"]["ok"] is True and res["matrix"]["ok"] is False
    assert res["tracker"]["as_of"] == second and res["matrix"]["as_of"] == first
    assert res["as_of"] == first                                              # the oldest data shown
    assert ("Contract matrix not found: Contract_Matrix_MOVED.xlsx. Pick the file in Settings, Paths, or turn the "
            "matrix off in Settings, Renewal dates. Showing data as of Nov 3, 2026, 3:42 PM.") in res["warnings"]
    by_source = {(i["source"], i["as_of"]) for i in ctx.feed.items()}
    assert by_source == {("tracker", second), ("matrix", first)}
    assert any(i["source"] == "matrix" for i in ctx.feed.upcoming())          # cached matrix rows still shown


def test_missing_tracker_offers_newest_candidate_without_switching(ctx, tmp_path, monkeypatch):
    folder = tmp_path / "renewals"
    rows = builders.default_tracker_rows(dates.today())
    older = builders.make_tracker(folder / "Renewals_Tracker_8.1.26.xlsx", rows)
    newer = builders.make_tracker(folder / "Renewals_Tracker_10.1.26.xlsx", rows)
    (folder / "Budget FY27.xlsx").write_bytes(b"not a tracker")
    os.utime(older, (1_790_000_000, 1_790_000_000))
    os.utime(newer, (1_800_000_000, 1_800_000_000))
    configured = folder / "Renewals_Tracker_9.16.26.xlsx"
    ctx.settings.set("tracker_path", str(configured))
    read = spy_reads(monkeypatch)
    res = ctx.feed.refresh()
    assert res["ok"] is False and res["tracker"]["ok"] is False
    warning = next(w for w in res["warnings"] if "not found" in w)
    assert configured.name in warning and newer.name in warning and older.name not in warning
    assert warning == (f"Tracker file not found: {configured.name}. Pick the file in Settings, Paths, or turn the "
                       f"tracker off in Settings, Renewal dates. A newer file is in the same folder: {newer.name}. "
                       "Click Use this file in Settings, Renewal dates.")
    assert read == [builders.MATRIX_FILE]                                     # no tracker file was opened
    assert ctx.settings.get("tracker_path") == str(configured)                # never switches
    assert [i for i in ctx.feed.items() if i["source"] == "tracker"] == []
    assert ctx.feed.status()["candidates"] == [str(newer), str(older)]


def test_only_newer_tracker_files_are_offered_while_the_configured_file_exists(ctx):
    """SPEC 9: the configured file stays in use with a warning. G5: the warning names the newest
    file and says the configured one is still in use; only a newer file is offered."""
    configured = tracker_path(ctx)
    older = configured.parent / "Renewals_Tracker_6.30.26.xlsx"
    newer = configured.parent / "Renewals_Tracker_12.1.26.xlsx"
    older.write_bytes(b"never opened")
    os.utime(older, (1_700_000_000, 1_700_000_000))
    res = ctx.feed.refresh()
    assert f"More than one tracker file in its folder. Still using {configured.name}, the newest." in res["warnings"]
    assert ctx.feed.status()["candidates"] == []
    newer.write_bytes(b"never opened")
    os.utime(newer, (configured.stat().st_mtime + 60,) * 2)
    res = ctx.feed.refresh()
    assert (f"More than one tracker file in its folder. Still using {configured.name}; the newest is {newer.name}."
            in res["warnings"])
    assert ctx.feed.status()["candidates"] == [str(newer)]
    assert res["tracker"]["ok"] is True and ctx.settings.get("tracker_path") == str(configured)


@pytest.mark.parametrize("extra,word", [
    ("Renewals_Tracker_10.1.26.xlsx", "more than one"),
    ("Renewals_Tracker_TEST-LAPTOP-7.xlsx", "conflict copy"),
    ("Renewals_Tracker_TEST (1).xlsx", "conflict copy"),
])
def test_other_tracker_files_warn_but_configured_file_is_used(ctx, monkeypatch, extra, word):
    configured = tracker_path(ctx)
    (configured.parent / extra).write_bytes(b"never opened")
    read = spy_reads(monkeypatch)
    res = ctx.feed.refresh()
    assert res["tracker"]["ok"] is True
    warning = next(w for w in res["warnings"] if word in w.lower())
    assert configured.name in warning
    assert read == [configured.name, builders.MATRIX_FILE]
    assert "Quillstream" in tracker_titles(ctx.feed)
    assert ctx.settings.get("tracker_path") == str(configured)


# ---------------------------------------------------------------------------
# windows, the Coming up strip, Make task, toggles
# ---------------------------------------------------------------------------

def test_upcoming_window_and_recent_past_due_notices(ctx):
    ctx.feed.refresh()
    up = ctx.feed.upcoming()
    assert [(i["date"], i["key"], i["past_due"]) for i in up] == [
        ("2026-10-29", "tracker:kestrelware archive#1|notice", True),
        ("2026-11-08", VALI_QUOTE, False),
        ("2026-11-13", "tracker:quillstream#1|notice", False),
        ("2026-11-15", KESTRELWARE_PO_CUT, False),
        ("2026-11-23", "tracker:kestrelware archive#1|end", False),
        ("2026-12-03", "tracker:tidewell#1|end", False),
        ("2026-12-13", "tracker:quillstream#1|end", False),
        ("2026-12-31", "tracker:talmere data fabric#1|end", False),
    ]
    assert all(set(i) == ITEM_KEYS for i in up)
    assert by_key(up)["tracker:quillstream#1|end"]["flags"] == ["PO not issued"]
    assert [i["date"] for i in ctx.feed.upcoming(days=10)][-1] == "2026-11-13"
    assert [i for i in ctx.feed.upcoming(past_days=0) if i["past_due"]] == []
    later = ctx.feed.upcoming(base="2026-11-20", days=14)
    assert [(i["key"], i["past_due"]) for i in later] == [
        ("tracker:quillstream#1|notice", True),
        ("tracker:kestrelware archive#1|end", False),
        ("tracker:tidewell#1|end", False),
    ]


def test_past_due_window_is_14_days_and_only_for_notices(ctx):
    write_tracker(ctx, [
        row("Alpha", {"Non-renewal Notice By": day(-14), "End Date": day(-3)}),
        row("Bravo", {"Non-renewal Notice By": day(-15)}),
        row("Charlie", {"Non-renewal Notice By": day(0)}),
    ])
    ctx.feed.refresh()
    up = [(i["title"], i["kind"], i["past_due"]) for i in ctx.feed.upcoming() if i["source"] == "tracker"]
    assert up == [("Alpha", "notice", True), ("Charlie", "notice", False),
                  ("Bravo", "end", False), ("Charlie", "end", False)]


def test_coming_up_merges_open_tasks(ctx):
    vali = add_category(ctx, "Quillstream")
    kestrelware = add_category(ctx, "Kestrelware")
    ctx.feed.refresh()
    soon = add_task(ctx, "[ ] Send revised form @Quillstream due:2026-11-06 wait:[Caleb Nwosu]", "2026-11-06",
                    cats=[(vali, 0)])
    edge = add_task(ctx, "[ ] Check true-up due:2027-01-02", "2027-01-02", cats=[(kestrelware, 1), (vali, 0)])
    add_task(ctx, "[ ] Overdue thing due:2026-11-01", "2026-11-01")
    add_task(ctx, "[x] Done thing due:2026-11-10", "2026-11-10", status="done")
    add_task(ctx, "[ ] Deleted thing due:2026-11-12", "2026-11-12", deleted=True)
    add_task(ctx, "[ ] Far thing due:2027-02-01", "2027-02-01")
    add_task(ctx, "[ ] No date", None)
    res = ctx.feed.coming_up()
    assert set(res) == {"items", "as_of", "warnings"}
    assert res["as_of"] == dates.now_iso() and res["warnings"] == []
    items = res["items"]
    assert all(set(i) == COMING_KEYS for i in items)
    assert [(i["date"], i["type"]) for i in items] == [
        ("2026-10-29", "feed"), ("2026-11-06", "task"), ("2026-11-08", "feed"), ("2026-11-13", "feed"),
        ("2026-11-15", "feed"), ("2026-11-23", "feed"), ("2026-12-03", "feed"), ("2026-12-13", "feed"),
        ("2026-12-31", "feed"), ("2027-01-02", "task"),
    ]
    assert items[1] == {"key": "task:" + soon, "type": "task", "date": "2026-11-06", "label": "Task due",
                        "title": "Send revised form Quillstream", "category_ids": [vali], "flags": [],
                        "past_due": False, "source": "task", "task_id": soon, "feed_key": None}
    assert items[-1]["task_id"] == edge and items[-1]["category_ids"] == [vali, kestrelware]
    notice = items[0]
    assert notice["past_due"] is True and notice["feed_key"] == "tracker:kestrelware archive#1|notice"
    assert notice["key"] == notice["feed_key"] and notice["task_id"] is None
    assert notice["source"] == "tracker" and notice["category_ids"] == [kestrelware]
    assert notice["label"] == "Non-renewal notice by" and notice["title"] == "Kestrelware Archive"
    assert [i["date"] for i in ctx.feed.coming_up(days=5, past_days=0)["items"]] == ["2026-11-06", "2026-11-08"]


def test_make_task_body(ctx):
    add_category(ctx, "Quillstream")
    add_category(ctx, "Kestrelware")
    add_category(ctx, "Tide")
    stock = add_category(ctx, "Stock media", kind="topic")
    ctx.feed.refresh()
    assert ctx.feed.make_task_body("tracker:quillstream#1|end") == "[ ] Quillstream: term ends @Quillstream due:2026-12-13"
    assert ctx.feed.make_task_body("tracker:kestrelware archive#1|notice") == (
        "[ ] Kestrelware Archive: non-renewal notice by @Kestrelware due:2026-10-29")
    assert ctx.feed.make_task_body("tracker:tidewell#1|end") == "[ ] Tidewell: term ends due:2026-12-03"
    assert ctx.feed.make_task_body(KESTRELWARE_PO_CUT) == "[ ] Kestrelware: PO cut @Kestrelware due:2026-11-15"
    ctx.feed.set_link("tracker:sablepoint#1", stock, "link")
    body = ctx.feed.make_task_body("tracker:sablepoint#1|end")
    assert body == "[ ] Sablepoint: term ends @[Stock media] due:2027-08-30"
    parsed = parse.parse_block(body)
    assert parsed.status == "open" and parsed.due_value() == "2027-08-30"
    assert parsed.category_values() == ["Stock media"]
    with pytest.raises(LookupError):
        ctx.feed.make_task_body("tracker:nope#1|end")


def test_source_toggles(ctx, monkeypatch):
    ctx.feed.refresh()

    def sources():
        return {i["source"] for i in ctx.feed.items()}

    assert sources() == {"tracker", "matrix"}
    read = spy_reads(monkeypatch)
    ctx.settings.set("feed_matrix_enabled", False)
    assert sources() == {"tracker"}                                           # applies before a refresh
    res = ctx.feed.refresh()
    assert res["ok"] is True and res["matrix"]["enabled"] is False and read == [builders.TRACKER_FILE]

    ctx.settings.update({"feed_tracker_enabled": False, "feed_matrix_enabled": True})
    assert sources() == {"matrix"}
    assert {i["source"] for i in ctx.feed.coming_up()["items"]} == {"matrix"}
    read.clear()
    res = ctx.feed.refresh()
    assert res["tracker"]["enabled"] is False and read == [builders.MATRIX_FILE]
    status = ctx.feed.status()
    assert status["tracker_enabled"] is False and status["matrix_enabled"] is True

    ctx.settings.set("feed_matrix_enabled", False)
    assert ctx.feed.items() == [] and ctx.feed.rows() == []
    read.clear()
    assert ctx.feed.refresh()["ok"] is True and read == []
