"""Source states: a source that is not set up is a state, not a warning.

The five sources are the paths in Settings, Paths. A blank one is "not_set_up": the feed, the people seed,
the vendor rescan and the mirror read nothing, warn about nothing and log nothing for it, and every view can
ask for the states through GET /api/bootstrap and GET or PATCH /api/settings. A source that is set but
missing still warns. Nothing here opens a network path: the share tests replace sources.state_of.
"""
from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import List

import pytest

from daybook import categories, config, dates, people, sources
from tests import builders

DAY = "2026-11-03"
SHARE = r"\\server\share"


def sync_log_lines(ctx) -> List[str]:
    """Every line of the profile's sync logs (logs_dir/sync_YYYY-MM.log)."""
    lines: List[str] = []
    for path in sorted(Path(ctx.profile.logs_dir).glob("sync_*.log")):
        lines += path.read_text(encoding="utf-8").splitlines()
    return lines


# ---------------------------------------------------------------------------
# state_of
# ---------------------------------------------------------------------------

def test_states_for_blank_missing_and_present(tmp_path):
    (tmp_path / "t.xlsx").touch()
    assert sources.state_of("tracker", "") == "not_set_up"
    assert sources.state_of("tracker", str(tmp_path / "t.xlsx")) == "found"
    assert sources.state_of("tracker", str(tmp_path / "no.xlsx")) == "not_found"


def test_a_mirror_whose_parent_exists_will_be_created(tmp_path):
    assert sources.state_of("mirror", str(tmp_path / "new")) == "will_be_created"


def test_each_source_is_checked_for_its_kind(tmp_path):
    folder = tmp_path / "Vendors"
    folder.mkdir()
    book = tmp_path / "t.xlsx"
    book.touch()
    assert sources.NAMES == ("mirror", "vendors", "tracker", "matrix", "people_seed")
    assert sources.state_of("people_seed", "   ") == "not_set_up"
    assert sources.state_of("vendors", str(folder)) == "found"
    assert sources.state_of("vendors", str(book)) == "not_found"                  # a file is not a folder
    assert sources.state_of("vendors", str(tmp_path / "gone")) == "not_found"     # only the mirror is created
    assert sources.state_of("matrix", str(folder)) == "not_found"                 # a folder is not a workbook
    assert sources.state_of("mirror", str(folder)) == "found"
    assert sources.state_of("mirror", str(tmp_path / "missing" / "Daybook")) == "not_found"
    assert sources.state_of("mirror", str(book)) == "not_found"                   # a file is in the way
    with pytest.raises(ValueError):
        sources.state_of("notes", str(folder))


# ---------------------------------------------------------------------------
# not set up: silent
# ---------------------------------------------------------------------------

def test_blank_sources_raise_no_warnings_and_log_nothing(fresh_ctx):
    assert fresh_ctx.feed.refresh()["warnings"] == []
    assert people.seed(fresh_ctx)["warnings"] == []
    assert categories.rescan_vendors(fresh_ctx)["skipped"] == []
    assert {r["result"] for r in fresh_ctx.mirror.write_static().values()} == {"off"}
    assert sync_log_lines(fresh_ctx) == []


def test_blank_sources_put_no_warning_in_the_app_log(fresh_ctx, caplog):
    caplog.set_level(logging.INFO, logger="daybook")
    refreshed = fresh_ctx.feed.refresh()
    assert (refreshed["ok"], refreshed["as_of"]) == (True, None)                 # nothing read, nothing failed
    assert people.seed(fresh_ctx)["sources_read"] == 0
    assert categories.rescan_vendors(fresh_ctx) == {"added": [], "missing": [], "converted": [], "skipped": [],
                                                    "restored": []}
    fresh_ctx.mirror.startup()
    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING] == []
    assert [r.getMessage() for r in caplog.records if r.name == "daybook.categories"] == []


def test_without_a_folder_the_mirror_is_off_and_writes_nothing(fresh_ctx, clock):
    fresh_ctx.store.append_block(DAY, "[ ] call the rep", client_id="w1")
    assert fresh_ctx.mirror.write_open_tasks()["result"] == "off"
    assert fresh_ctx.mirror.write_day(DAY) == {"result": "off", "retry": False, "path": None, "detail": ""}
    # README, HOW_TO_USE, CLAUDE, open tasks, Coming_Up, today
    assert fresh_ctx.mirror.startup() == {"off": 6}
    assert sync_log_lines(fresh_ctx) == [] and fresh_ctx.db.scalar("SELECT COUNT(*) FROM mirror_state") == 0


def test_a_missing_tracker_still_warns(ctx):
    ctx.settings.set("tracker_path", str(Path(ctx.profile.root) / "gone.xlsx"))
    assert ctx.feed.refresh()["warnings"][0].startswith("Tracker file not found")


def test_a_cleared_tracker_hides_its_dates_without_a_warning(ctx):
    ctx.feed.refresh()
    assert {i["source"] for i in ctx.feed.items()} == {"tracker", "matrix"}
    ctx.settings.set("tracker_path", "")                                          # Clear in Settings, Paths
    assert {i["source"] for i in ctx.feed.items()} == {"matrix"}                  # at once, like the toggle
    res = ctx.feed.refresh()
    assert (res["ok"], res["warnings"]) == (True, [])
    assert {i["source"] for i in ctx.feed.items()} == {"matrix"}


# ---------------------------------------------------------------------------
# every view can ask
# ---------------------------------------------------------------------------

def test_bootstrap_and_settings_carry_source_states(fresh_client):
    boot = fresh_client.get("/api/bootstrap").json()
    assert {v["state"] for v in boot["sources"].values()} == {"not_set_up"}
    assert fresh_client.get("/api/settings").json()["sources"] == boot["sources"]


def test_a_set_up_profile_reports_its_paths_and_the_last_mirror_write(ctx):
    states = sources.source_states(ctx)
    assert list(states) == list(sources.NAMES)
    assert {name: s["state"] for name, s in states.items()} == {
        "mirror": "will_be_created", "vendors": "found", "tracker": "found", "matrix": "found",
        "people_seed": "found"}
    assert states["tracker"] == {"state": "found", "path": ctx.settings.get("tracker_path")}
    assert states["mirror"]["last_written_at"] is None
    ctx.mirror.write_static()
    mirror = sources.source_states(ctx)["mirror"]
    assert mirror == {"state": "found", "path": ctx.settings.get("mirror_root"), "last_written_at": dates.now_iso()}


def test_saving_a_path_answers_with_its_new_state(fresh_client, tmp_path, clock):
    book = builders.make_tracker(tmp_path / "Renewals.xlsx", builders.default_tracker_rows(clock.today))
    saved = fresh_client.patch("/api/settings", json={"tracker_path": str(book)}).json()
    assert saved["sources"]["tracker"] == {"state": "found", "path": str(book)}
    cleared = fresh_client.patch("/api/settings", json={"tracker_path": ""}).json()
    assert cleared["sources"]["tracker"] == {"state": "not_set_up", "path": ""}


# ---------------------------------------------------------------------------
# a share that does not answer
# ---------------------------------------------------------------------------

def test_an_unreachable_share_answers_within_a_second(fresh_ctx, monkeypatch):
    def slow(name, path):
        if path:
            time.sleep(5)
        return "found" if path else "not_set_up"
    fresh_ctx.settings.set("tracker_path", r"\\server\share\t.xlsx")
    monkeypatch.setattr(sources, "state_of", slow)
    began = time.monotonic()
    states = sources.source_states(fresh_ctx)
    assert time.monotonic() - began < 1.5 and states["tracker"]["state"] == "not_reachable"


def test_every_check_shares_the_one_second_deadline(fresh_ctx, monkeypatch):
    def slow(name, path):
        time.sleep(5)
        return "found"
    fresh_ctx.settings.update({key: SHARE + "\\" + key for key in config.PATH_KEYS})
    monkeypatch.setattr(sources, "state_of", slow)
    began = time.monotonic()
    states = sources.source_states(fresh_ctx)
    assert time.monotonic() - began < 1.5                                         # 1 s in all, not 1 s each
    assert {name: s["state"] for name, s in states.items()} == dict.fromkeys(sources.NAMES, "not_reachable")
    assert states["tracker"]["path"] == SHARE + "\\tracker_path"
    waiting = [t for t in threading.enumerate() if t.name.startswith("daybook-source")]
    assert waiting and all(t.daemon for t in waiting)                             # never delays Quit
