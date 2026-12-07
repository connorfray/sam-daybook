"""The demo profile and scripts/seed_demo.py: a made-up company's notes under <app>\\_demo, apart from every
other profile. The seed's parts are run here against temp folders; nothing builds or opens the real _demo folder.

The demo's titles, dates, amounts and statuses come from scripts/demo/portfolio.json, a copy of the file SAM
Runway's demo generator writes. The tests that compare with SAM Runway itself (the renewal-runway folder beside
this one) are skipped when that folder is absent; nothing is written into it.
"""
from __future__ import annotations

import importlib.util
import json
import re
from datetime import date, datetime
from pathlib import Path

import pytest

from daybook import categories, config, dates, feed, people
from daybook.context import build_context

ROOT = Path(__file__).resolve().parent.parent
TODAY = date(2026, 11, 3)
SHARED = ("company.json", "portfolio.json", "portfolio_resolve.py")
RUNWAY_DEMO = config.APP_DIR.parent / "renewal-runway" / "tools" / "demo"
COMPANY_MASTER = config.APP_DIR.parent / "sam-demo-company" / "company.json"
NOTES_COLUMN = "Notes / Next Steps"
# figures the notes quote from SAM Runway's demo documents rather than from a tracker cell: quote Q-48213's three
# year option, its three year total and the one year renewals at the cap it is compared with, quote Q-51877, the
# Facilities quote Q-50731, the Sablepoint phone estimate, and the AI seat license's change order point and cap
STORY_FIGURES = {424360, 1311650, 1390000, 189175, 13100, 277200, 468000, 520000}


def load_seed():
    spec = importlib.util.spec_from_file_location("seed_demo", ROOT / "scripts" / "seed_demo.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


seed_demo = load_seed()


def test_the_demo_profile_keeps_everything_under_its_own_folder():
    demo = config.demo_profile()
    assert demo.name == "demo" and demo.root == config.APP_DIR / "_demo"
    settings = demo.default_settings()
    for key in config.PATH_KEYS:
        assert Path(settings[key]).is_relative_to(demo.root), key
    assert demo.data_dir.is_relative_to(demo.root) and demo.logs_dir.is_relative_to(demo.root)
    assert settings["port"] not in (8765, 8766, 8770) and settings["user_name"] == ""
    assert config.resolve_profile("demo").name == "demo" and config.resolve_profile("DEMO ").root == demo.root


def test_git_ignores_the_demo_folder():
    assert "_demo/" in (ROOT / ".gitignore").read_text(encoding="utf-8").split()


def test_the_shared_demo_files_keep_lf_line_ends():
    """git checks the shared copies out unchanged on any PC, so a byte comparison with the sibling holds."""
    attributes = (ROOT / ".gitattributes").read_text(encoding="utf-8").splitlines()
    for name in SHARED:
        assert f"scripts/demo/{name} text eol=lf" in attributes, name
        assert b"\r\n" not in (seed_demo.DEMO_DATA / name).read_bytes(), name


def test_the_seed_uses_only_the_companys_vendors_and_people():
    company = seed_demo.load_company()
    vendors = {v["vendor"] for v in company["vendors"]}
    products = {p for v in company["vendors"] for p in v["products"]}
    names = {p["name"] for p in company["people"]}
    assert set(seed_demo.vendor_folders(company)) <= vendors
    rows = seed_demo.tracker_rows(TODAY)
    assert {r["Title"] for r in rows} <= products
    owners = {name for r in rows if r["Service Owner"] for name in r["Service Owner"].split(" / ")}
    assert owners <= names and {r["Procurement Assignee"] for r in rows} - {None} <= names
    assert {r["SAM Owner"] for r in rows} - {None} == {company["people"][0]["name"]}
    assert {r["Reseller"] for r in rows} - {None} <= set(company["resellers"]) | vendors | {"Purchasing card"}
    assert {row[1] for row in seed_demo.contact_rows(TODAY, company)} <= names
    assert {row[0] for row in seed_demo.deadline_rows(TODAY)} <= vendors
    assert seed_demo.vendor_aliases(company)["Kestrelware"] == ["Kestrel"]


def test_the_tracker_is_the_shared_portfolio_on_the_day():
    """Every row is portfolio_resolve's for the day, in SAM Runway's header order and format."""
    headers = seed_demo.tracker_headers(TODAY)
    assert headers[0] == "Renewal Status" and "FY27 $" in headers and headers[3] == "Title"
    assert all(feed.tracker_alias(h) or h in feed.TRACKER_COLUMNS for h in headers)
    rows = seed_demo.tracker_rows(TODAY)
    doc = json.loads((seed_demo.DEMO_DATA / "portfolio.json").read_text(encoding="utf-8"))
    assert [r["Title"] for r in rows] == [t["title"] for t in doc["titles"]] and len(rows) == 74
    facts = seed_demo.facts(TODAY)
    for r in rows:
        f = facts[r["Title"]]
        assert r["End Date"] == datetime.combine(f["end"], datetime.min.time())
        assert r["Renewal Status"] == f["status"] and r["FY27 $"] == f["fy_dollars"]
        if f["notice_by"]:
            assert r["Non-renewal Notice By"].date() == f["notice_by"]
    tessaly = facts["Tessaly CRM"]          # the title the two demos disagreed on first
    assert (tessaly["end"] - TODAY).days == 110 and tessaly["annual"] == 228000 and tessaly["status"] == "Within 120 days"


def test_the_shared_files_match_sam_runway():
    if not RUNWAY_DEMO.is_dir():
        pytest.skip(f"SAM Runway is not beside this folder ({RUNWAY_DEMO})")
    for name in SHARED:
        assert (seed_demo.DEMO_DATA / name).read_bytes() == (RUNWAY_DEMO / name).read_bytes(), name


def test_the_company_file_matches_the_family_copy():
    if not COMPANY_MASTER.is_file():
        pytest.skip(f"the shared company folder is not beside this folder ({COMPANY_MASTER})")
    assert seed_demo.COMPANY_FILE.read_bytes() == COMPANY_MASTER.read_bytes()


def test_sam_runways_demo_on_the_same_day_has_the_same_tracker_and_deadlines(tmp_path):
    """Runway's generator, run into a temp folder for the pinned day: its tracker rows are the seed's (notes aside
    where the portfolio holds none), and each deadline the seed writes is one of its matrix's."""
    if not RUNWAY_DEMO.is_dir():
        pytest.skip(f"SAM Runway is not beside this folder ({RUNWAY_DEMO})")
    import openpyxl
    from tests.test_feed_runway import generate_runway_demo

    path = generate_runway_demo(tmp_path / "runway_demo", TODAY.isoformat())
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        sheet = [list(r) for r in wb["Renewals"].iter_rows(values_only=True)]
    finally:
        wb.close()
    headers = seed_demo.tracker_headers(TODAY)
    assert sheet[0] == headers
    ours = {r["Title"]: r for r in seed_demo.tracker_rows(TODAY)}
    assert [r[3] for r in sheet[1:]] == list(ours)
    notes = headers.index(NOTES_COLUMN)
    for cells in sheet[1:]:
        mine = [ours[cells[3]][h] for h in headers]
        if mine[notes] is None:
            cells[notes] = None
        assert cells == mine, cells[3]

    wb = openpyxl.load_workbook(tmp_path / "runway_demo" / "contract_matrix" / "Contract_Matrix.xlsx",
                                read_only=True, data_only=True)
    try:
        theirs = {tuple(r) for r in list(wb["Deadlines"].iter_rows(values_only=True))[1:]}
    finally:
        wb.close()
    for row in seed_demo.deadline_rows(TODAY):
        assert tuple(row) in theirs, row


def test_weekdays_back_ends_today_and_skips_weekends():
    days = seed_demo.weekdays_back(TODAY, seed_demo.WEEKDAYS_BACK)                 # a Tuesday
    assert len(days) == 15 and days[-1] == TODAY and days == sorted(days)
    assert all(d.weekday() < 5 for d in days) and (TODAY - days[0]).days == 20
    sunday = date(2026, 11, 8)
    assert seed_demo.weekdays_back(sunday, 3) == [date(2026, 11, 5), date(2026, 11, 6), sunday]


def test_the_seed_fills_a_profile_with_notes_tasks_and_dates(tmp_path, clock):
    """The seed's steps on a temp profile shaped like the demo's: sources, vendors with aliases, people, the feed,
    three weeks of notes with open, closed, waiting and private lines."""
    company = seed_demo.load_company()
    seed_demo.build_sources(tmp_path, clock.today, company)
    profile = config.custom_profile(
        "demo-test", tmp_path, alias_groups=(),
        tracker_path=str(tmp_path / "sources" / config.DEMO_TRACKER_FILE),
        matrix_path=str(tmp_path / "sources" / config.DEMO_MATRIX_FILE),
        people_seed_path=str(tmp_path / "sources" / config.DEMO_PEOPLE_FILE))
    ctx = build_context(profile)
    try:
        seed_demo.set_up_categories(ctx, company)
        people.seed(ctx)
        assert ctx.feed.refresh()["warnings"] == []
        seed_demo.seed_notes(ctx, clock.today)
        dates.set_clock(clock)                                      # seed_notes returns to the real clock
        assert len(ctx.store.days_with_content()) == seed_demo.WEEKDAYS_BACK
        radar = ctx.store.radar()
        counts = radar["counts"]
        assert counts["open"] >= 15 and counts["overdue"] >= 1 and counts["waiting"] >= 8
        assert all(t["categories"] for t in radar["tasks"])                 # every task sits under a vendor or topic
        waiting = {t["waiting_name"] for t in radar["tasks"] if t["waiting_name"]}
        assert waiting <= {p["name"] for p in people.list_people(ctx)} and all(
            t["waiting_on"] for t in radar["tasks"] if t["waiting_name"])
        assert any(t["eff_private"] for t in radar["tasks"])
        closed = ctx.db.scalar("SELECT COUNT(*) FROM tasks WHERE status='done'")
        assert closed >= 6
        assert json.dumps(ctx.store.get_day(dates.today_iso()))             # today's note is there and serializable
        assert ctx.store.get_day(dates.today_iso())["blocks"]

        # every tracker row finds its vendor, Kestrel Backup through the alias Kestrel
        ctx.settings.set("feed_done_statuses", [])                          # show the PO Issued rows too
        items = ctx.feed.items()
        tracker = [i for i in items if i["source"] == "tracker"]
        assert {i["title"] for i in tracker} == {r["Title"] for r in seed_demo.tracker_rows(clock.today)}
        assert all(i["category_ids"] for i in tracker), [i["title"] for i in tracker if not i["category_ids"]]
        kestrel = ctx.store.category_id_for("Kestrelware")
        assert {i["title"] for i in tracker if kestrel in i["category_ids"]} == {
            "Kestrel Backup", "Kestrel Backup (Facilities)", "Kestrel Archive"}
        # the feed shows the portfolio's dates
        facts = seed_demo.facts(clock.today)
        for i in tracker:
            f = facts[i["title"]]
            want = f["end"] if i["kind"] == "end" else f["notice_by"]
            assert i["date"] == (want.isoformat() if want else None), (i["title"], i["kind"])
        assert {i["title"] for i in items if i["source"] == "matrix"} <= set(seed_demo.vendor_folders(company))

        # every dollar figure in the notes is a tracker figure of today or one of the story's documented ones
        allowed = STORY_FIGURES | {round(v) for f in facts.values() for v in (f["annual"], f["fy_dollars"]) if v}
        bodies = [b["body"] for day in ctx.store.days_with_content() for b in ctx.store.get_day(day)["blocks"]]
        quoted = {int(m.replace(",", "")) for body in bodies for m in re.findall(r"\$([\d,]+)", body)}
        assert quoted and quoted <= allowed, quoted - allowed
        text = " ".join(bodies)
        tessaly = facts["Tessaly CRM"]
        assert f"${tessaly['fy_dollars']:,.0f} entered on the tracker" in text and "PO-0073310" not in text
    finally:
        ctx.close()
    assert feed.TRACKER_SHEET == "Renewals"
