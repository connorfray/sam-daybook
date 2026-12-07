"""Writing rules lint (SPEC 14 and 15): no em dash and no spaced en dash in what the app writes.

Two halves:

- Source: every .py, .html, .js, and .css file under daybook/ and web/, plus README.md. These hold
  the UI strings and templates, so they may not contain an em dash (U+2014), a horizontal bar
  (U+2015), or an en dash (U+2013) at all; code builds them with chr() when it must match them.
- Generated: a scenario whose note text, category name, person name, tracker title, and user name
  hold em dashes and spaced en dashes. Every file the app writes (vendor notes file, mirror README,
  HOW_TO_USE, Open_Tasks_CURRENT, daily and library files, saved recap, sync log) and the recap's
  text and Markdown must come out without them, while the database keeps the original text.
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterator, List

import pytest

from daybook import categories, config, people, recap
from daybook.text import has_forbidden_dash
from tests import builders

EM = chr(0x2014)
BAR = chr(0x2015)
EN = chr(0x2013)
DAY = "2026-11-03"
YESTERDAY = "2026-11-02"
SOURCE_DIRS = ("daybook", "web")
SOURCE_SUFFIXES = (".py", ".html", ".js", ".css")


def source_files() -> List[Path]:
    """Every source file the lint covers (web/ may still be partly written: whatever exists)."""
    found: List[Path] = []
    for name in SOURCE_DIRS:
        folder = config.APP_DIR / name
        if folder.is_dir():
            found += [p for p in folder.rglob("*")
                      if p.is_file() and p.suffix.lower() in SOURCE_SUFFIXES and "__pycache__" not in p.parts]
    readme = config.APP_DIR / "README.md"
    if readme.is_file():
        found.append(readme)
    return sorted(found)


def dash_lines(text: str, *, strict: bool) -> List[str]:
    """Lines holding a forbidden dash. strict: any en dash counts, not only a spaced one."""
    out = []
    for number, line in enumerate(text.splitlines(), start=1):
        spaced_en = has_forbidden_dash(f" {line} ")          # padded: an en dash opening a line counts too
        if EM in line or BAR in line or spaced_en or (strict and EN in line):
            out.append(f"{number}: {line.strip()[:120]}")
    return out


def assert_clean(text: str, where: str) -> None:
    bad = dash_lines(text, strict=False)
    assert not bad and not has_forbidden_dash(text), f"{where} holds an em dash or a spaced en dash:\n" + "\n".join(bad)


# ---------------------------------------------------------------------------
# Source files
# ---------------------------------------------------------------------------

def test_lint_covers_the_app_sources():
    files = {p.relative_to(config.APP_DIR).as_posix() for p in source_files()}
    assert {"daybook/app.py", "daybook/mirror.py", "daybook/render_md.py", "daybook/recap.py", "README.md"} <= files
    assert all(not f.startswith(("tests/", "scripts/")) for f in files)


@pytest.mark.parametrize("path", source_files(), ids=lambda p: p.relative_to(config.APP_DIR).as_posix())
def test_source_has_no_em_or_en_dash(path: Path):
    text = path.read_text(encoding="utf-8", errors="replace")
    bad = dash_lines(text, strict=True)
    assert not bad, (f"{path.relative_to(config.APP_DIR)} holds an em dash, horizontal bar, or en dash "
                     f"(build it with chr() if code must match one):\n" + "\n".join(bad))


def test_dash_lines_detects_what_the_lint_rejects():
    assert dash_lines(f"Quote came in {EM} 3% uplift", strict=False)
    assert dash_lines(f"word{EM}word", strict=False)
    assert dash_lines(f"Q1 {EN} Q2", strict=False)
    assert dash_lines(f"{EN} pasted bullet", strict=False)
    assert dash_lines(f"bar {BAR} here", strict=False)
    assert not dash_lines(f"2023{EN}2026", strict=False)                 # a range is fine in output
    assert dash_lines(f"2023{EN}2026", strict=True)                      # but not in source files
    assert not dash_lines("plain - hyphen -- double", strict=True)


# ---------------------------------------------------------------------------
# Generated files and recaps
# ---------------------------------------------------------------------------

def up(bid, body, parent=None, pos=1.0, **fields):
    block = {"id": bid, "parent_id": parent, "position": pos, "body": body, "private": False,
             "collapsed": False, "task_ref": None, "conflict_of": None}
    block.update(fields)
    return {"op": "upsert", "base": None, "block": block}


def ok(response, status=200):
    assert response.status_code == status, (response.request.method, str(response.request.url),
                                            response.status_code, response.text)
    return response.json()


def files_under(root: Path, pattern: str = "*.md") -> Iterator[Path]:
    return (p for p in sorted(root.rglob(pattern)) if p.is_file())


@pytest.fixture
def dashed(ctx, client, clock):
    """A profile whose notes, names, and sources are full of em dashes and spaced en dashes."""
    sources = Path(ctx.profile.root) / "sources"
    rows = builders.default_tracker_rows(clock.today)
    rows[0]["Title"] = f"Quillstream {EM} email security"
    rows[0]["Notes / Next Steps"] = f"Three quotes in {EM} 36-month anchor"
    rows[1]["Title"] = f"Kestrelware Archive {EN} content services"
    builders.make_tracker(sources / builders.TRACKER_FILE, rows)
    ctx.settings.set("user_name", f"Dana {EM} Whitlock")

    categories.first_run(ctx)
    people.seed(ctx)
    assert ok(client.post("/api/feed/refresh"))["ok"] is True
    topic = ok(client.post("/api/categories", json={"name": f"Claude {EM} rollout"}))
    pat = ok(client.post("/api/people", json={"name": f"Pat {EM} AP desk", "role": f"Invoices {EN} AP"}))

    clock.set(clock.now.replace(day=2, hour=10))                          # yesterday
    ok(client.post(f"/api/days/{YESTERDAY}/ops", json={"ops": [
        up("y1", f"## @Kestrelware population call {EM} Finance", pos=1.0),
        up("y2", f"Counts by school {EN} still open", "y1", 1.0),
        up("y3", f"[ ] pull Finance counts {EM} by school due:2026-11-05 wait:[{pat['name']}]", "y1", 2.0),
        up("y4", f"[ ] confirm scope {EN} quickly", "y1", 3.0)]}))
    ok(client.post("/api/tasks/y4/status", json={"status": "done"}))
    clock.set(clock.now.replace(day=3, hour=15))                          # back to today

    ok(client.post(f"/api/days/{DAY}/ops", json={"ops": [
        up("h1", f"## @Quillstream renewal call {EM} notes from Caleb", pos=1.0),
        up("c1", f"Quote came in {EM} 3% uplift", "h1", 1.0),
        up("c2", f"Term options 12 {EN} 36 months", "h1", 2.0),
        up("c3", f"{EN} pasted from Outlook {EM}", "h1", 3.0),
        up("c4", f"Range 2023{EN}2026 stays, word{EM}word too", "h1", 4.0),
        up("t1", f"[ ] send revised form {EM} v3 due:fri wait:[Caleb Nwosu]", "h1", 5.0),
        up("t2", f"[ ] chase invoice {EN} AP due:2026-10-30 wait:[{pat['name']}]", pos=2.0),
        up("t3", f"[x] @[{topic['name']}] pilot list {EM} final", pos=3.0),
        up("p1", f"@Quillstream private floor {EM} 48k", pos=4.0, private=True)]}))
    update = ok(client.post("/api/tasks/t1/update"))
    ok(client.post(f"/api/days/{DAY}/ops", json={"ops": [
        up(update["id"], f"Sent v3 {EM} waiting on legal", pos=update["position"], task_ref="t1",
           base=update["updated_at"])]}))
    return {"topic": topic, "pat": pat}


def test_generated_files_and_recaps_have_no_em_dashes(ctx, client, dashed):
    vendors_root = Path(ctx.settings.get("vendors_root"))
    mirror_root = Path(ctx.settings.get("mirror_root"))
    val = ctx.store.category_id_for("Quillstream")

    # the database keeps the user's original text
    assert ctx.store.get_block("c1")["body"] == f"Quote came in {EM} 3% uplift"
    assert dashed["topic"]["name"] == f"Claude {EM} rollout"

    # every file the app writes
    ctx.sync.reconcile_all()
    ctx.mirror.regenerate(days=[YESTERDAY, DAY], category_ids=[c["id"] for c in categories.list_categories(ctx)],
                          open_tasks=True, static=True)
    saved = Path(recap.save(ctx, YESTERDAY, DAY, include_private=True))

    notes = vendors_root / "Quillstream" / "Quillstream_Notes.md"
    notes_text = notes.read_text(encoding="utf-8")
    assert "Quote came in, 3% uplift" in notes_text and "Term options 12, 36 months" in notes_text
    assert "Range 2023" + EN + "2026 stays, word, word too" in notes_text      # an unspaced range stays
    assert "send revised form, v3 (due Nov 6, 2026; waiting on Caleb Nwosu" in notes_text
    assert "Update on: send revised form, v3" in notes_text and "Sent v3, waiting on legal" in notes_text
    assert "private floor" not in notes_text
    assert "Generated by SAM Daybook from Dana, Whitlock's daily notes" in notes_text

    written = {p.relative_to(mirror_root).as_posix(): p for p in files_under(mirror_root)}
    expected = {"README.md", "HOW_TO_USE.md", "Open_Tasks_CURRENT.md", f"Daily/2026-11/{DAY}.md",
                f"Daily/2026-11/{YESTERDAY}.md", "Library/Vendors/Quillstream.md", "Library/Vendors/Kestrelware.md",
                "Library/Topics/Claude_rollout.md", f"Recaps/Recap_{DAY}.md"}
    assert expected <= set(written), sorted(written)
    library = written["Library/Vendors/Quillstream.md"].read_text(encoding="utf-8")
    assert "private floor, 48k (private)" in library
    open_tasks = written["Open_Tasks_CURRENT.md"].read_text(encoding="utf-8")
    assert "chase invoice, AP (due Oct 30, 2026; waiting on Pat, AP desk" in open_tasks
    assert written["Library/Topics/Claude_rollout.md"].read_text(encoding="utf-8").startswith("# Claude, rollout notes")
    assert saved.is_file() and saved.samefile(written[f"Recaps/Recap_{DAY}.md"])

    generated = list(files_under(vendors_root, "*_Notes.md")) + list(written.values())
    generated += list(files_under(Path(ctx.profile.logs_dir), "sync_*.log"))
    assert notes in generated and len(generated) >= len(expected) + 2
    for path in generated:
        assert_clean(path.read_text(encoding="utf-8"), str(path))

    # recaps, with and without private items, as the page shows and copies them
    for include_private in ("0", "1"):
        built = ok(client.get("/api/recap", params={"start": YESTERDAY, "end": DAY,
                                                    "include_private": include_private}))
        assert_clean(built["text"], "recap text")
        assert_clean(built["markdown"], "recap Markdown")
        assert_clean(built["title"], "recap title")
        for section in built["sections"]:
            assert_clean(section["title"], "recap section title")
            for group in section["groups"]:
                assert_clean(group["name"], "recap group name")
                for line in group["lines"]:
                    assert_clean(line, "recap line")
        assert "Quote came in" not in built["text"]          # notes are counted, not quoted
        assert "Claude, rollout" in built["text"] and "Pat, AP desk" in built["text"]

    # UI strings the server builds: feed dates, sync details, error messages
    coming = ok(client.get("/api/coming-up"))
    for item in coming["items"]:
        assert_clean(item["label"], "coming up label")
        if item["type"] == "feed":
            assert_clean(item["title"], "feed title")
    assert any(i["title"] == "Quillstream, email security" for i in coming["items"])
    for key_date in ok(client.get(f"/api/categories/{val}/record"))["key_dates"]:
        assert_clean(key_date["title"] + " " + key_date["label"], "key date")
        for value in key_date["fields"].values():
            assert_clean(str(value), "key date field")
    status = ok(client.get("/api/sync/status"))
    for vendor in status["vendors"]:
        assert_clean(str(vendor["detail"] or ""), "sync detail")
    for event in status["events"]:
        assert_clean(str(event["detail"] or ""), "sync event")
    taken = client.post("/api/categories", json={"name": f"claude {EM} rollout"})
    assert taken.status_code == 409
    assert_clean(taken.json()["error"], "error message")
    bad = client.post(f"/api/days/{DAY}/ops", json={"ops": [{"op": f"merge {EM} now"}]})
    assert bad.status_code == 400
    assert_clean(bad.json()["error"], "error message")
