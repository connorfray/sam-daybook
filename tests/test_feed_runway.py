"""The feed reads a SAM Runway tracker as is (CONTRACTS 8): Runway's header names and file name pattern.

Two halves:

- A small workbook built here with Runway's headers, so the test never depends on the sibling folder.
- Runway's own demo tracker, made by its generator (tools/demo/make_demo.py in the renewal-runway folder
  beside this one) into a temp folder. Skipped when that folder is absent. Nothing is written into it:
  the generator runs with --out and --data-dir under tmp, without snapshots and without bytecode files.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from daybook import config, dates, feed
from daybook.text import collapse_ws, scrub_dashes
from tests import builders

RUNWAY_DIR = config.APP_DIR.parent / "renewal-runway"
RUNWAY_GENERATOR = RUNWAY_DIR / "tools" / "demo" / "make_demo.py"
RUNWAY_FILE = "Renewals Tracker FY27_2026-11-03.xlsx"

# Runway's header row, columns A to R; each stands for the tracker column at the same place
RUNWAY_HEADERS = [
    "Renewal Status", "FY Qtr Due", "Service Owner", "Title", "Reseller", "PO", "PO Issued?",
    "Start Date", "End Date", "Notice Required for Non-renewal?", "Non-renewal Notice By",
    "Previous $", "FY27 $", "Procurement Assignee", "SAM Owner", "Procurement Case #",
    "Notes / Next Steps", "Updated in SN?",
]
DATE_COLUMNS = ("Start Date", "End Date", "Non-renewal Notice By")
MONEY_COLUMNS = ("Previous $", "Renewal $")
DETAIL_COLUMNS = ("Quarter Due", "Business Owner", "Reseller", "PO", "Buyer", "Contract Owner", "Intake Ticket",
                  "Notes / Next Steps", "Ticket Updated?")


def day(n: int) -> datetime:
    """Excel-style datetime n days after the pinned today (Tue Nov 3, 2026)."""
    return datetime(2026, 11, 3) + timedelta(days=n)


def runway_rows() -> list:
    return [
        {"Renewal Status": "Within 90 days", "FY Qtr Due": "FY27 Q3", "Service Owner": "Ingrid Solheim",
         "Title": "Quillstream Docs Enterprise", "Reseller": "Corvane Licensing", "PO": "REQ-20417",
         "PO Issued?": None, "Start Date": day(-285), "End Date": day(80),
         "Notice Required for Non-renewal?": "Yes", "Non-renewal Notice By": day(50),
         "Previous $": 183335.39, "FY27 $": 191000, "Procurement Assignee": "Priya Raman",
         "SAM Owner": "Dana Whitlock", "Procurement Case #": "PRC0030413",
         "Notes / Next Steps": "Seat usage review started with the service desk", "Updated in SN?": "No"},
        {"Renewal Status": "Within 60 days", "FY Qtr Due": "FY27 Q2", "Service Owner": "Tomas Reyes",
         "Title": "Brightwater ERP Cloud", "Reseller": "Brightwater Software", "PO": None,
         "PO Issued?": None, "Start Date": day(-315), "End Date": day(50),
         "Notice Required for Non-renewal?": "Yes", "Non-renewal Notice By": None,
         "Previous $": 404357.26, "FY27 $": 436720, "Procurement Assignee": None,
         "SAM Owner": "Dana Whitlock", "Procurement Case #": None,
         "Notes / Next Steps": None, "Updated in SN?": None},
        {"Renewal Status": "PO Issued", "FY Qtr Due": "FY27 Q1", "Service Owner": "Ingrid Solheim",
         "Title": "Quillstream Sign", "Reseller": "Quillstream", "PO": "PO-1048213",
         "PO Issued?": "Yes", "Start Date": day(-434), "End Date": day(-70),
         "Notice Required for Non-renewal?": None, "Non-renewal Notice By": None,
         "Previous $": 27500, "FY27 $": 28900, "Procurement Assignee": "Priya Raman",
         "SAM Owner": "Dana Whitlock", "Procurement Case #": "PRC0030421",
         "Notes / Next Steps": "PO issued and sent to the vendor", "Updated in SN?": "Yes"},
    ]


def use_tracker(ctx, path: Path) -> dict:
    """Point the feed at path alone (no matrix) and refresh."""
    ctx.settings.update({"tracker_path": str(path), "feed_matrix_enabled": False})
    return ctx.feed.refresh()


def cached_rows(ctx) -> dict:
    """{title: fields} for every active tracker row, done statuses included."""
    rows = ctx.db.all("SELECT title, fields FROM feed_rows WHERE source='tracker' AND active=1 ORDER BY rowid")
    return {r["title"]: json.loads(r["fields"]) for r in rows}


# ---------------------------------------------------------------------------
# the alias list
# ---------------------------------------------------------------------------

def test_every_runway_header_is_a_tracker_column():
    """Column for column: a Runway header is the tracker column at its place, by name or by alias."""
    assert len(RUNWAY_HEADERS) == len(feed.TRACKER_COLUMNS)
    for header, column in zip(RUNWAY_HEADERS, feed.TRACKER_COLUMNS):
        assert header == column or feed.tracker_alias(header) == column, header
    assert set(feed.TRACKER_ALIASES) | set(feed.TRACKER_ALIAS_PATTERNS) <= set(feed.TRACKER_COLUMNS)


@pytest.mark.parametrize("header,column", [
    ("FY27 $", "Renewal $"), ("FY28 $", "Renewal $"), ("fy2027 $", "Renewal $"), (" FY27  $ ", "Renewal $"),
    ("FY Qtr Due", "Quarter Due"), ("sam owner", "Contract Owner"), ("Procurement Case #", "Intake Ticket"),
    ("Updated in SN?", "Ticket Updated?"),
    ("Previous $", None), ("FY27", None), ("FY27 PO", None), ("FY $", None), ("Renewal $", None), ("Title", None),
    ("", None), (None, None),
])
def test_tracker_alias(header, column):
    assert feed.tracker_alias(header) == column


def test_the_daybook_header_wins_when_a_sheet_has_both(ctx, tmp_path):
    headers = ["Title", "End Date", "FY27 $", "Renewal $", "SAM Owner", "Contract Owner"]
    row = {"Title": "Quillstream Docs Enterprise", "End Date": day(80), "FY27 $": 1, "Renewal $": 191000,
           "SAM Owner": "Priya Raman", "Contract Owner": "Dana Whitlock"}
    use_tracker(ctx, builders.make_tracker(tmp_path / "both" / builders.TRACKER_FILE, [row], headers=headers))
    fields = cached_rows(ctx)["Quillstream Docs Enterprise"]
    assert fields["Renewal $"] == 191000 and fields["Contract Owner"] == "Dana Whitlock"


# ---------------------------------------------------------------------------
# a workbook with Runway's headers, built here
# ---------------------------------------------------------------------------

def test_runway_headers_are_read_in_full(ctx, tmp_path):
    path = builders.make_tracker(tmp_path / "runway" / RUNWAY_FILE, runway_rows(), headers=RUNWAY_HEADERS)
    res = use_tracker(ctx, path)
    assert res["ok"] is True and res["warnings"] == [] and res["tracker"]["rows"] == 3

    rows = cached_rows(ctx)
    assert all(set(fields) == set(feed.TRACKER_COLUMNS) for fields in rows.values())     # no column is lost
    docs = rows["Quillstream Docs Enterprise"]
    assert docs == {
        "Renewal Status": "Within 90 days", "Quarter Due": "FY27 Q3", "Business Owner": "Ingrid Solheim",
        "Title": "Quillstream Docs Enterprise", "Reseller": "Corvane Licensing", "PO": "REQ-20417",
        "PO Issued?": None, "Start Date": "2026-01-22", "End Date": "2027-01-22",
        "Notice Required for Non-renewal?": "Yes", "Non-renewal Notice By": "2026-12-23",
        "Previous $": 183335.39, "Renewal $": 191000, "Buyer": "Priya Raman", "Contract Owner": "Dana Whitlock",
        "Intake Ticket": "PRC0030413", "Notes / Next Steps": "Seat usage review started with the service desk",
        "Ticket Updated?": "No"}
    erp = rows["Brightwater ERP Cloud"]
    assert (erp["Previous $"], erp["Renewal $"], erp["Buyer"], erp["Intake Ticket"]) == (404357.26, 436720, None, None)

    items = {(i["title"], i["kind"]): i for i in ctx.feed.items()}
    assert set(items) == {("Quillstream Docs Enterprise", "end"), ("Quillstream Docs Enterprise", "notice"),
                          ("Brightwater ERP Cloud", "end"), ("Brightwater ERP Cloud", "notice")}   # PO Issued is done
    assert items[("Quillstream Docs Enterprise", "end")]["date"] == "2027-01-22"
    assert items[("Quillstream Docs Enterprise", "end")]["flags"] == ["PO not issued"]
    assert items[("Quillstream Docs Enterprise", "notice")]["date"] == "2026-12-23"
    assert items[("Brightwater ERP Cloud", "end")]["date"] == "2026-12-23"
    assert items[("Brightwater ERP Cloud", "end")]["flags"] == ["PO not issued", "Notice date not set"]
    notice = items[("Brightwater ERP Cloud", "notice")]
    assert notice["date"] is None and notice["date_text"] == ""
    assert items[("Quillstream Docs Enterprise", "notice")]["fields"]["Renewal $"] == 191000


def test_a_runway_file_name_is_a_tracker_file_in_a_folder(ctx, tmp_path):
    """The configured file is missing: a Runway tracker beside it is offered like a Daybook one."""
    folder = tmp_path / "trackers"
    runway = builders.make_tracker(folder / RUNWAY_FILE, runway_rows(), headers=RUNWAY_HEADERS)
    own = builders.make_tracker(folder / "Renewals_Tracker_10.1.26.xlsx", builders.default_tracker_rows(dates.today()))
    archived = folder / "Archive" / "Renewals Tracker FY27_2026-10-01.xlsx"   # Runway keeps these under Archive
    archived.parent.mkdir()
    archived.write_bytes(b"never opened")
    (folder / "Budget FY27.xlsx").write_bytes(b"not a tracker")
    os.utime(own, (1_790_000_000, 1_790_000_000))
    os.utime(runway, (1_800_000_000, 1_800_000_000))
    configured = folder / "Renewals Tracker FY27_2026-10-20.xlsx"
    res = use_tracker(ctx, configured)
    assert res["tracker"]["ok"] is False
    assert f"A newer file is in the same folder: {RUNWAY_FILE}." in " ".join(res["warnings"])
    assert ctx.feed.status()["candidates"] == [str(runway), str(own)]
    assert ctx.settings.get("tracker_path") == str(configured)                # never switches

    res = use_tracker(ctx, runway)
    assert res["tracker"]["ok"] is True and res["tracker"]["rows"] == 3
    assert res["warnings"] == [f"More than one tracker file in its folder. Still using {RUNWAY_FILE}, the newest."]


# ---------------------------------------------------------------------------
# Runway's own demo tracker
# ---------------------------------------------------------------------------

def generate_runway_demo(out: Path, today: str) -> Path:
    """Run Runway's generator into out and return the tracker it wrote."""
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    done = subprocess.run(
        [sys.executable, "-B", str(RUNWAY_GENERATOR), "--out", str(out), "--data-dir", str(out.parent / "runway_data"),
         "--no-snapshots", "--today", today],
        cwd=str(out.parent), env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stderr[-2000:]
    found = [p for p in (out / "tracker").iterdir() if p.is_file() and feed._is_tracker_name(p.name)]
    assert len(found) == 1, [p.name for p in (out / "tracker").iterdir()]
    return found[0]


def expected_fields(path: Path) -> dict:
    """{title: {tracker column: value}} read straight from the workbook, by column place."""
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        rows = [tuple(r) for r in wb["Renewals"].iter_rows(values_only=True)]
    finally:
        wb.close()
    assert len(rows[0]) == len(feed.TRACKER_COLUMNS)
    out = {}
    for raw in rows[1:]:
        fields = {}
        for column, value in zip(feed.TRACKER_COLUMNS, raw):
            if isinstance(value, datetime):
                value = value.date().isoformat()
            elif isinstance(value, str):
                value = scrub_dashes(collapse_ws(value)) or None
            fields[column] = value
        out[fields["Title"]] = fields
    return out


def test_the_runway_demo_tracker_is_read_in_full(ctx, tmp_path):
    if not RUNWAY_GENERATOR.is_file():
        pytest.skip(f"SAM Runway is not beside this folder ({RUNWAY_DIR})")
    path = generate_runway_demo(tmp_path / "runway_demo", dates.today().isoformat())
    assert path.name == RUNWAY_FILE

    ctx.settings.set("feed_done_statuses", [])                               # show every row
    res = use_tracker(ctx, path)
    assert res["ok"] is True and res["warnings"] == []

    want = expected_fields(path)
    got = cached_rows(ctx)
    assert len(want) > 20 and set(got) == set(want) and res["tracker"]["rows"] == len(want)
    for title, fields in want.items():
        assert set(got[title]) == set(feed.TRACKER_COLUMNS), title
        for column in DATE_COLUMNS + DETAIL_COLUMNS:
            assert got[title][column] == fields[column], (title, column)
        for column in MONEY_COLUMNS:
            assert got[title][column] == pytest.approx(fields[column]), (title, column)
    # the generator fills every column this test is about, so none is compared as empty only
    for column in DATE_COLUMNS + MONEY_COLUMNS + DETAIL_COLUMNS:
        assert any(fields[column] is not None for fields in got.values()), column

    items = ctx.feed.items()
    ends = {i["title"]: i["date"] for i in items if i["kind"] == "end"}
    assert ends == {t: f["End Date"] for t, f in want.items() if f["End Date"]}
    notices = {i["title"]: i["date"] for i in items if i["kind"] == "notice"}
    dated = {t: f["Non-renewal Notice By"] for t, f in want.items() if f["Non-renewal Notice By"]}
    assert dated and {t: d for t, d in notices.items() if d} == dated
    unset = {t for t, f in want.items() if f["Notice Required for Non-renewal?"] == "Yes" and not f["Non-renewal Notice By"]}
    assert {t for t, d in notices.items() if d is None} == unset
    renewal = [i["fields"]["Renewal $"] for i in items if i["fields"]["Renewal $"] is not None]
    assert renewal and all(isinstance(v, (int, float)) for v in renewal)
