"""The demo profile and scripts/seed_demo.py: a made-up company's notes under <app>\\_demo, apart from every
other profile. The seed's parts are run here against temp folders; nothing builds or opens the real _demo folder.
"""
from __future__ import annotations

import importlib.util
import json
from datetime import date
from pathlib import Path

from daybook import categories, config, feed, people
from daybook.context import build_context

ROOT = Path(__file__).resolve().parent.parent
TODAY = date(2026, 11, 3)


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


def test_the_seed_uses_only_the_companys_vendors_and_people():
    company = seed_demo.load_company()
    vendors = {v["vendor"] for v in company["vendors"]}
    products = {p for v in company["vendors"] for p in v["products"]}
    names = {p["name"] for p in company["people"]}
    assert set(seed_demo.VENDOR_FOLDERS) <= vendors
    rows = seed_demo.tracker_rows(TODAY)
    assert {r["Title"] for r in rows} <= products
    assert {r["Business Owner"] for r in rows} <= names and {r["Buyer"] for r in rows} - {None} <= names
    assert {r["Reseller"] for r in rows} - {None} <= set(company["resellers"])
    assert {row[1] for row in seed_demo.contact_rows(TODAY, company)} <= names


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
        categories.first_run(ctx)
        for cat in categories.list_categories(ctx):
            first = cat["name"].split()[0]
            if cat["kind"] == "vendor" and first != cat["name"]:
                categories.update_category(ctx, cat["id"], {"aliases": [first]})
        for name in seed_demo.TOPICS:
            categories.create_category(ctx, name, "topic")
        people.seed(ctx)
        assert ctx.feed.refresh()["warnings"] == []
        seed_demo.seed_notes(ctx, clock.today)
        from daybook import dates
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
        linked = [i for i in ctx.feed.items() if i["source"] == "tracker" and i["category_ids"]]
        assert len({i["title"] for i in linked}) >= 12                      # tracker rows find their vendors
        assert json.dumps(ctx.store.get_day(dates.today_iso()))             # today's note is there and serializable
        assert ctx.store.get_day(dates.today_iso())["blocks"]
    finally:
        ctx.close()
    assert feed.TRACKER_SHEET == "Renewals"
