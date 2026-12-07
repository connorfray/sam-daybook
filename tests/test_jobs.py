"""Jobs: debounce by key, change routing, vendor sync retries, startup jobs, periodic loop.

ctx.sync, ctx.mirror, ctx.backups, ctx.feed, ctx.store, categories, and people are
replaced by small recording fakes, so these tests only check what Jobs calls and when.
"""
from __future__ import annotations

import sys
import threading
import time

import pytest

from daybook import dates
from daybook.context import build_context
from daybook.events import Change
from daybook.jobs import Jobs

OK = {"result": "written", "status": "ok", "retry": False}
LOCKED = {"result": "locked", "status": "pending", "retry": True}


class Recorder:
    """Fake module or service: every method call is appended to a shared list as (name, args)."""

    def __init__(self, calls, prefix, returns=None):
        self._calls = calls
        self._prefix = prefix
        self._returns = returns or {}

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)

        def method(*args, **kwargs):
            self._calls.append((f"{self._prefix}.{name}", args))
            value = self._returns.get(name)
            return value(*args) if callable(value) else value
        return method


def raiser(exc):
    def fn(*args):
        raise exc
    return fn


def add_category(ctx, name, kind):
    now = dates.now_iso()
    with ctx.db.tx() as c:
        cur = c.execute("INSERT INTO categories(name, kind, created_at, updated_at) VALUES(?, ?, ?, ?)",
                        (name, kind, now, now))
        return cur.lastrowid


def pending(jobs):
    return {p["key"]: p["in_s"] for p in jobs.status()["pending"]}


def names(calls):
    return [name for name, _args in calls]


@pytest.fixture
def calls():
    return []


@pytest.fixture
def jobs(ctx, calls):
    ctx.sync = Recorder(calls, "sync", {"sync_one": lambda cat_id: dict(OK),
                                        "status": lambda: {"mode": "live", "vendors": []}})
    ctx.mirror = Recorder(calls, "mirror")
    ctx.backups = Recorder(calls, "backups")
    ctx.feed = Recorder(calls, "feed")
    ctx.store = Recorder(calls, "store", {"purge_deleted": lambda: 0})
    j = Jobs(ctx)
    ctx.jobs = j
    yield j
    j.stop(flush=False, timeout=5)


# ---------------------------------------------------------------------------
# queue
# ---------------------------------------------------------------------------

def test_schedule_coalesces_by_key(jobs):
    ran = []
    jobs.schedule("k", 5, lambda: ran.append("first"))
    jobs.schedule("k", 5, lambda: ran.append("second"))
    jobs.schedule("other", 5, lambda: ran.append("other"))
    assert set(pending(jobs)) == {"k", "other"}
    assert jobs.flush() == 2
    assert sorted(ran) == ["other", "second"]
    assert pending(jobs) == {}


def test_worker_runs_once_after_the_last_change(jobs):
    jobs.start()
    ran = []
    done = threading.Event()

    def fn():
        ran.append(time.monotonic())
        done.set()

    t0 = time.monotonic()
    jobs.schedule("k", 0.6, fn)
    time.sleep(0.1)
    jobs.schedule("k", 0.6, fn)          # replaces the first: runs about 0.7 s after t0
    assert done.wait(5)
    time.sleep(0.2)
    assert len(ran) == 1
    assert ran[0] - t0 >= 0.65


def test_failing_job_does_not_stop_the_worker(jobs):
    jobs.start()
    done = threading.Event()
    jobs.schedule("bad", 0, lambda: 1 / 0)
    jobs.schedule("good", 0.05, done.set)
    assert done.wait(5)
    status = jobs.status()
    assert status["failed"] == 1
    assert status["running"] is True


def test_stop_flushes_pending_jobs_and_ends_threads(jobs):
    jobs.start()
    ran = []
    jobs.schedule("late", 60, lambda: ran.append(1))
    jobs.stop(flush=True, timeout=5)
    assert ran == [1]
    assert jobs.status()["running"] is False
    # work queued after stop waits for the next flush (ctx.close runs one)
    jobs.schedule("after", 0, lambda: ran.append(2))
    time.sleep(0.2)
    assert ran == [1]
    jobs.flush()
    assert ran == [1, 2]


def test_status_shape(jobs):
    jobs.schedule("k", 10, lambda: None)
    status = jobs.status()
    assert set(status) >= {"running", "stopping", "current", "pending", "ran", "failed", "startup"}
    assert status["pending"][0]["key"] == "k"
    assert 9 <= status["pending"][0]["in_s"] <= 10
    assert status["startup"] == {"state": "idle", "steps": []}


# ---------------------------------------------------------------------------
# changes from the store
# ---------------------------------------------------------------------------

def test_change_schedules_sync_for_vendor_categories_only(ctx, jobs, calls):
    vendor = add_category(ctx, "Quillstream", "vendor")
    topic = add_category(ctx, "Cloud suite rollout", "topic")
    ctx.events.publish(Change(category_ids={vendor, topic}))
    keys = pending(jobs)
    assert f"sync:{vendor}" in keys
    assert f"sync:{topic}" not in keys
    assert {f"mirror:cat:{vendor}", f"mirror:cat:{topic}"} <= set(keys)
    assert "mirror:open" not in keys
    assert 9 <= keys[f"sync:{vendor}"] <= 10
    assert 9 <= keys[f"mirror:cat:{topic}"] <= 10
    jobs.flush()
    assert ("sync.sync_one", (vendor,)) in calls
    assert ("sync.sync_one", (topic,)) not in calls
    assert ("mirror.write_category", (vendor,)) in calls
    assert ("mirror.write_category", (topic,)) in calls


def test_change_schedules_day_files_and_open_tasks(jobs, calls):
    jobs.on_change(Change(days={"2026-11-03"}, history_days={"2026-11-01", "2026-11-02"}))
    assert set(pending(jobs)) == {"mirror:day:2026-11-01", "mirror:day:2026-11-02", "mirror:day:2026-11-03",
                                  "mirror:open", "mirror:coming"}
    jobs.flush()
    assert sorted(args for name, args in calls if name == "mirror.write_day") == [
        ("2026-11-01",), ("2026-11-02",), ("2026-11-03",)]
    assert names(calls).count("mirror.write_open_tasks") == 1


def test_task_change_alone_refreshes_open_tasks(jobs):
    jobs.on_change(Change(tasks=True))
    assert set(pending(jobs)) == {"mirror:open", "mirror:coming"}      # Coming_Up.md lists open tasks due too


def test_people_change_alone_schedules_nothing(jobs):
    jobs.on_change(Change(people=True, categories_meta=True))
    assert pending(jobs) == {}


def test_burst_of_changes_is_one_write(ctx, jobs, calls):
    vendor = add_category(ctx, "Kestrelware", "vendor")
    for _ in range(5):
        ctx.events.publish(Change(days={"2026-11-03"}, category_ids={vendor}, tasks=True))
    jobs.flush()
    assert names(calls).count("sync.sync_one") == 1
    assert names(calls).count("mirror.write_day") == 1
    assert names(calls).count("mirror.write_category") == 1
    assert names(calls).count("mirror.write_open_tasks") == 1
    assert names(calls).count("mirror.write_coming_up") == 1


def test_coming_up_is_rewritten_after_a_feed_refresh(ctx, jobs, calls):
    jobs.on_change(Change(feed=True))
    assert set(pending(jobs)) == {"mirror:coming"} and 9 <= pending(jobs)["mirror:coming"] <= 10
    jobs.flush()
    assert "mirror.write_coming_up" in names(calls)
    assert names(calls) == ["mirror.write_coming_up"]                   # nothing else: no day, open or library file


def test_library_files_follow_their_key_dates(ctx, jobs, calls):
    """Change.feed_categories (a feed refresh, or a link on a record page) queues those library
    files, and no vendor notes file: it has no key dates."""
    vendor = add_category(ctx, "Quillstream", "vendor")
    jobs.on_change(Change(feed_categories={vendor}))
    assert set(pending(jobs)) == {f"mirror:cat:{vendor}"} and 9 <= pending(jobs)[f"mirror:cat:{vendor}"] <= 10
    jobs.on_change(Change(feed=True, feed_categories={vendor}))
    assert set(pending(jobs)) == {f"mirror:cat:{vendor}", "mirror:coming"}
    jobs.flush()
    assert sorted(names(calls)) == ["mirror.write_category", "mirror.write_coming_up"]
    merged = Change(category_ids={1}).merge(Change(feed_categories={vendor}))
    assert merged.feed_categories == {vendor} and not Change(feed_categories={vendor}).empty()


def test_locked_static_files_are_tried_again(jobs, calls):
    """Mirror hands README.md, HOW_TO_USE.md and CLAUDE.md back with schedule_static when one was
    locked; mirror:static retries them like any mirror file."""
    jobs.schedule_static()
    assert set(pending(jobs)) == {"mirror:static"} and 9 <= pending(jobs)["mirror:static"] <= 10
    jobs.ctx.mirror = Recorder(calls, "mirror", {"write_static_files": lambda: dict(LOCKED)})
    jobs.flush()
    assert names(calls) == ["mirror.write_static_files"] and 9 <= pending(jobs)["mirror:static"] <= 10


def test_a_feed_refresh_publishes_a_feed_change(ctx):
    got = []
    ctx.events.subscribe(got.append)
    ctx.feed.refresh()                                                  # the real feed, on the builders tracker
    assert [change.feed for change in got] == [True]
    merged = Change(days={"2026-11-03"}).merge(Change(feed=True))
    assert merged.feed and merged.days == {"2026-11-03"} and not Change(feed=True).empty() and Change().empty()


# ---------------------------------------------------------------------------
# vendor sync retries
# ---------------------------------------------------------------------------

def test_sync_retries_at_10_and_20_seconds_then_marks_error(ctx, jobs, calls):
    vendor = add_category(ctx, "Quillstream", "vendor")
    ctx.sync = Recorder(calls, "sync", {"sync_one": lambda cat_id: dict(LOCKED)})
    jobs.on_change(Change(category_ids={vendor}))
    key = f"sync:{vendor}"

    jobs.flush()                                   # try 1
    assert 9 <= pending(jobs)[key] <= 10
    jobs.flush()                                   # try 2
    assert 19 <= pending(jobs)[key] <= 20
    assert "sync.mark_error" not in names(calls)
    jobs.flush()                                   # try 3
    assert key not in pending(jobs)
    assert names(calls).count("sync.sync_one") == 3
    marks = [args for name, args in calls if name == "sync.mark_error"]
    assert len(marks) == 1
    assert marks[0][0] == vendor
    assert marks[0][1] == ("The file is open in another program, or OneDrive is syncing it. "
                           "Retrying on the next change or in 10 minutes.")


def test_sync_retry_ends_when_a_try_succeeds(ctx, jobs, calls):
    vendor = add_category(ctx, "Quillstream", "vendor")
    results = [dict(LOCKED), dict(OK)]
    ctx.sync = Recorder(calls, "sync", {"sync_one": lambda cat_id: results.pop(0)})
    jobs.on_change(Change(category_ids={vendor}))
    jobs.flush()
    jobs.flush()
    assert names(calls).count("sync.sync_one") == 2
    assert f"sync:{vendor}" not in pending(jobs)
    assert "sync.mark_error" not in names(calls)


def test_new_change_restarts_the_tries(ctx, jobs, calls):
    vendor = add_category(ctx, "Quillstream", "vendor")
    ctx.sync = Recorder(calls, "sync", {"sync_one": lambda cat_id: dict(LOCKED)})
    jobs.on_change(Change(category_ids={vendor}))
    jobs.flush()
    jobs.flush()                                   # two tries used
    jobs.on_change(Change(category_ids={vendor}))  # fresh change: back to try 1 after 10 s
    assert 9 <= pending(jobs)[f"sync:{vendor}"] <= 10
    jobs.flush()
    jobs.flush()
    assert "sync.mark_error" not in names(calls)
    jobs.flush()
    assert names(calls).count("sync.mark_error") == 1


def test_sync_exception_counts_as_a_failed_try(ctx, jobs, calls):
    vendor = add_category(ctx, "Quillstream", "vendor")
    ctx.sync = Recorder(calls, "sync", {"sync_one": raiser(OSError("share offline"))})
    jobs.on_change(Change(category_ids={vendor}))
    for _ in range(3):
        jobs.flush()
    marks = [args for name, args in calls if name == "sync.mark_error"]
    assert len(marks) == 1
    assert "share offline" in marks[0][1]


def test_an_unreachable_folder_is_named_when_the_tries_run_out(ctx, jobs, calls):
    """The detail is for a locked file; a folder that cannot be reached says that instead, and both say
    when the app tries again."""
    vendor = add_category(ctx, "Quillstream", "vendor")
    unreachable = {"result": "unreachable", "status": "pending", "retry": True}
    ctx.sync = Recorder(calls, "sync", {"sync_one": lambda cat_id: dict(unreachable)})
    jobs.on_change(Change(category_ids={vendor}))
    for _ in range(3):
        jobs.flush()
    marks = [args for name, args in calls if name == "sync.mark_error"]
    assert marks == [(vendor, "The folder cannot be reached. Check that it exists and the drive is connected. "
                              "Retrying on the next change or in 10 minutes.")]


def test_mirror_retry_when_the_mirror_asks(jobs, calls):
    jobs.ctx.mirror = Recorder(calls, "mirror", {"write_day": lambda day: {"result": "locked", "retry": True}})
    jobs.on_change(Change(days={"2026-11-03"}))
    jobs.flush()
    assert 9 <= pending(jobs)["mirror:day:2026-11-03"] <= 10


def test_mirror_file_locked_past_3_tries_is_retried_every_10_minutes(ctx, jobs, calls):
    locked = {"result": "locked", "retry": True, "path": "C:\\mirror\\Daily\\2026-10\\2026-10-28.md"}
    results = [dict(locked) for _ in range(3)] + [{"result": "written", "retry": False}]
    jobs.ctx.mirror = Recorder(calls, "mirror", {"write_day": lambda day: results.pop(0)})
    jobs.on_change(Change(days={"2026-10-28"}))
    for _ in range(3):
        jobs.flush()                                   # tries 1 to 3, all locked
    assert "mirror:day:2026-10-28" not in pending(jobs)
    log = (ctx.profile.logs_dir / "sync_2026-11.log").read_text(encoding="utf-8")
    assert "2026-10-28.md" in log and ("The file is open in another program, or OneDrive is syncing it. "
                                       "Retrying on the next change or in 10 minutes.") in log
    jobs.tick()
    assert "mirror:day:2026-10-28" not in pending(jobs)  # not before the 10 minutes are up
    jobs._last_error_retry_at = time.monotonic() - 601
    jobs.tick()                                        # the 10-minute retry
    jobs.flush()
    assert names(calls).count("mirror.write_day") == 4
    jobs._last_error_retry_at = time.monotonic() - 601
    jobs.tick()                                        # it worked: nothing left to retry
    assert "mirror:day:2026-10-28" not in pending(jobs)


def sync_log_lines(ctx):
    """Every line of the profile's sync logs (logs_dir/sync_YYYY-MM.log)."""
    lines = []
    for path in sorted(ctx.profile.logs_dir.glob("sync_*.log")):
        lines += path.read_text(encoding="utf-8").splitlines()
    return lines


def failed_round(jobs, ten_minutes=False):
    """One round of 3 tries (now, +10 s, +20 s). With ten_minutes, the 10-minute retry starts it."""
    if ten_minutes:
        jobs._last_error_retry_at = time.monotonic() - 601
        jobs.tick()
    for _ in range(3):
        jobs.flush()


def test_an_unreachable_mirror_backs_off_to_an_hour(ctx, jobs, calls):
    failing = {"result": "error", "retry": True}
    jobs.ctx.mirror = Recorder(calls, "mirror", {"write_open_tasks": lambda: dict(failing)})
    jobs.on_change(Change(tasks=True))
    failed_round(jobs)                                 # round 1, after the change
    failed_round(jobs, ten_minutes=True)               # round 2
    assert "mirror:open" not in pending(jobs)          # still on the 10-minute retry
    failed_round(jobs, ten_minutes=True)               # round 3
    assert names(calls).count("mirror.write_open_tasks") == 9
    assert pending(jobs)["mirror:open"] >= 3500        # the next try is an hour out, not 10 minutes
    jobs._last_error_retry_at = time.monotonic() - 601
    jobs.tick()                                        # the 10-minute retry leaves it waiting
    assert pending(jobs)["mirror:open"] >= 3500
    failed_round(jobs)                                 # the hourly round fails too: an hour again
    assert names(calls).count("mirror.write_open_tasks") == 12 and pending(jobs)["mirror:open"] >= 3500
    jobs.ctx.mirror = Recorder(calls, "mirror", {"write_open_tasks": lambda: {"result": "written", "retry": False}})
    jobs.flush()                                       # it works: back to the usual tries
    assert "mirror:open" not in pending(jobs) and not jobs._mirror_rounds and not jobs._mirror_errors
    jobs.ctx.mirror = Recorder(calls, "mirror", {"write_open_tasks": lambda: dict(failing)})
    jobs.on_change(Change(tasks=True))
    failed_round(jobs)
    assert "mirror:open" not in pending(jobs)          # one failed round after it worked: 10 minutes, not an hour
    log = "\n".join(sync_log_lines(ctx))
    assert "Retrying on the next change or in an hour." in log and "in 10 minutes." in log


def test_the_log_says_unreachable_once_and_reachable_again_once(ctx, jobs, tmp_path):
    unreachable = {"result": "unreachable", "retry": True, "path": str(tmp_path / "gone" / "Open_Tasks_CURRENT.md")}
    results = [dict(unreachable) for _ in range(15)] + [{"result": "written", "retry": False}]
    jobs.ctx.mirror = Recorder([], "mirror", {"write_open_tasks": lambda: results.pop(0)})
    jobs.on_change(Change(tasks=True))
    failed_round(jobs)
    failed_round(jobs, ten_minutes=True)
    failed_round(jobs, ten_minutes=True)
    failed_round(jobs)                                 # rounds 4 and 5 are the hourly ones
    failed_round(jobs)
    assert results == [{"result": "written", "retry": False}]
    jobs.flush()                                       # one that writes
    lines = sync_log_lines(ctx)
    assert sum("unreachable since" in l for l in lines) == 1 and sum("reachable again" in l for l in lines) == 1
    since = next(l for l in lines if "unreachable since" in l).split("\t")
    assert since[1:3] == ["mirror", "unreachable"] and "Nov 3, 2026, 3:42 PM" in since[6]
    assert since[5] == ctx.settings.get("mirror_root")
    # the folder is named once: no line per file each round
    assert not any(l.split("\t")[1] == "error" for l in lines)


def test_a_locked_file_does_not_say_the_folder_is_reachable_again(ctx, jobs):
    locked = {"result": "locked", "retry": True}
    results = [dict(locked) for _ in range(3)] + [{"result": "written", "retry": False}]
    jobs.ctx.mirror = Recorder([], "mirror", {"write_open_tasks": lambda: results.pop(0)})
    jobs.on_change(Change(tasks=True))
    failed_round(jobs)
    jobs.flush()
    lines = sync_log_lines(ctx)
    assert not any("reachable" in l for l in lines) and sum(l.split("\t")[1] == "error" for l in lines) == 1


def test_files_backed_off_to_an_hour_are_written_when_the_folder_is_back(ctx, jobs, calls):
    up = [False]

    def result(*args):
        return {"result": "written", "retry": False} if up[0] else {"result": "unreachable", "retry": True}
    jobs.ctx.mirror = Recorder(calls, "mirror", {"write_open_tasks": result, "write_day": result})
    jobs.on_change(Change(tasks=True, days=["2026-11-02"]))
    failed_round(jobs)
    failed_round(jobs, ten_minutes=True)
    failed_round(jobs, ten_minutes=True)
    assert pending(jobs)["mirror:day:2026-11-02"] >= 3500 and pending(jobs)["mirror:open"] >= 3500
    up[0] = True
    jobs.on_change(Change(tasks=True))             # a change today: mirror:open reaches the folder again
    for job in jobs._take(lambda j, now: j.key == "mirror:open"):
        jobs._execute(job)
    assert pending(jobs)["mirror:day:2026-11-02"] == 0   # the outage is over: the backed-off file goes now
    calls.clear()
    due = jobs._take(lambda j, now: j.due <= now)
    assert [j.key for j in due] == ["mirror:day:2026-11-02"]
    for job in due:
        jobs._execute(job)
    assert calls == [("mirror.write_day", ("2026-11-02",))]
    assert not jobs._mirror_rounds and not jobs._mirror_errors
    assert sum("reachable again" in l for l in sync_log_lines(ctx)) == 1


# ---------------------------------------------------------------------------
# startup
# ---------------------------------------------------------------------------

# the backup comes after the steps that overlap the first page load (SPEC 4), before the purge
STARTUP_FIRST = ["categories.first_run", "people.seed", "feed.refresh", "sync.reconcile_all", "mirror.startup",
                 "backups.backup_if_due", "store.purge_deleted"]


def test_startup_first_run_seeds_categories_and_people(ctx, jobs, calls, monkeypatch):
    monkeypatch.setitem(sys.modules, "daybook.categories", Recorder(calls, "categories"))
    monkeypatch.setitem(sys.modules, "daybook.people",
                        Recorder(calls, "people", {"seed": lambda c: {"added": 2, "sources_read": 2}}))
    thread = jobs.run_startup()
    thread.join(10)
    assert names(calls) == STARTUP_FIRST
    assert ctx.settings.get("people_seeded") is True
    startup = jobs.status()["startup"]
    assert startup["state"] == "done"
    assert [s["result"] for s in startup["steps"]] == ["ok"] * 7
    assert jobs.run_startup() is thread              # runs once


def test_startup_later_runs_rescan_and_skips_people(ctx, jobs, calls, monkeypatch):
    ctx.settings.update({"seed_v1_done": True, "people_seeded": True})
    monkeypatch.setitem(sys.modules, "daybook.categories", Recorder(calls, "categories"))
    monkeypatch.setitem(sys.modules, "daybook.people", Recorder(calls, "people"))
    jobs.run_startup().join(10)
    assert names(calls) == ["categories.rescan_vendors", "feed.refresh", "sync.reconcile_all", "mirror.startup",
                            "backups.backup_if_due", "store.purge_deleted"]
    steps = {s["name"]: s["result"] for s in jobs.status()["startup"]["steps"]}
    assert steps["people"] == "skipped"


def test_startup_step_failure_does_not_stop_the_rest(ctx, jobs, calls, monkeypatch, caplog):
    ctx.backups = Recorder(calls, "backups", {"backup_if_due": raiser(RuntimeError("disk full"))})
    monkeypatch.setitem(sys.modules, "daybook.categories", Recorder(calls, "categories"))
    monkeypatch.setitem(sys.modules, "daybook.people",
                        Recorder(calls, "people", {"seed": lambda c: {"sources_read": 1}}))
    with caplog.at_level("INFO", logger="daybook.jobs"):
        jobs.run_startup().join(10)
    assert names(calls) == STARTUP_FIRST
    steps = {s["name"]: s for s in jobs.status()["startup"]["steps"]}
    assert steps["backup"]["result"] == "error"
    assert "disk full" in steps["backup"]["detail"]
    assert steps["mirror"]["result"] == "ok"
    assert "startup backup failed" in caplog.text
    assert "startup mirror ok" in caplog.text
    assert ctx.settings.get("people_seeded") is True


def test_a_failed_startup_backup_is_recorded_as_error(ctx, jobs, calls, monkeypatch, caplog):
    monkeypatch.setitem(sys.modules, "daybook.categories", Recorder(calls, "categories"))
    monkeypatch.setitem(sys.modules, "daybook.people", Recorder(calls, "people"))
    monkeypatch.setattr(ctx.backups, "backup_if_due", lambda: {"result": "failed", "local": None, "mirror": "off",
                                                              "detail": "database or disk is full"})
    with caplog.at_level("INFO", logger="daybook.jobs"):
        jobs._startup_main()
    step = next(s for s in jobs._startup_steps if s["name"] == "backup")
    assert step["result"] == "error"
    assert "database or disk is full" in step["detail"] and "startup backup failed" in caplog.text
    assert {s["name"]: s["result"] for s in jobs._startup_steps}["purge"] == "ok"    # the rest still ran


def test_startup_skips_remaining_steps_when_stopping(jobs, calls, monkeypatch):
    monkeypatch.setitem(sys.modules, "daybook.categories", Recorder(calls, "categories"))
    monkeypatch.setitem(sys.modules, "daybook.people", Recorder(calls, "people"))
    jobs.stop(flush=False)
    jobs.run_startup().join(10)
    assert calls == []
    assert {s["result"] for s in jobs.status()["startup"]["steps"]} == {"skipped"}


# ---------------------------------------------------------------------------
# periodic loop
# ---------------------------------------------------------------------------

def test_tick_rolls_over_when_the_date_changes(ctx, jobs, calls, clock):
    jobs.tick()
    assert ctx.settings.get("last_rollover_day") == "2026-11-03"
    assert "rollover" not in pending(jobs)
    jobs.flush()
    calls.clear()

    clock.advance(days=1)
    jobs.tick()
    assert "rollover" in pending(jobs)
    jobs.flush()
    assert ("mirror.rollover", ("2026-11-03",)) in calls
    assert ("backups.backup_if_due", ()) in calls
    assert ctx.settings.get("last_rollover_day") == "2026-11-04"

    jobs.tick()
    assert "rollover" not in pending(jobs)


def test_rollover_ignores_a_date_that_went_back(ctx, jobs, calls, clock, caplog):
    jobs.tick()
    jobs.flush()
    calls.clear()
    clock.advance(days=-1)                         # the clock went back a day: Nov 3 has already been rolled over
    with caplog.at_level("WARNING", logger="daybook.jobs"):
        jobs.tick()
        jobs.tick()
    assert "rollover" not in pending(jobs)
    jobs.flush()
    assert "mirror.rollover" not in names(calls)
    assert ctx.settings.get("last_rollover_day") == "2026-11-02"   # no rollover, but today is stored
    assert sum("date went back" in r.getMessage() for r in caplog.records) == 1
    clock.advance(days=2)                          # Nov 4: the next real date change rolls over from Nov 2
    jobs.tick()
    jobs.flush()
    assert ("mirror.rollover", ("2026-11-02",)) in calls
    assert ctx.settings.get("last_rollover_day") == "2026-11-04"


def test_rollover_resumes_the_next_real_day_after_a_year_ahead_and_back(ctx, jobs, calls, clock):
    jobs.tick()
    jobs.flush()
    clock.advance(days=365)                        # the clock ran a year ahead for a while: that day rolls over
    jobs.tick()
    jobs.flush()
    assert ctx.settings.get("last_rollover_day") == "2027-11-03"
    clock.advance(days=-365)                       # the clock is right again: no rollover, today is stored
    calls.clear()
    jobs.tick()
    jobs.flush()
    assert "mirror.rollover" not in names(calls)
    assert ctx.settings.get("last_rollover_day") == "2026-11-03"
    for day in ("2026-11-03", "2026-11-04", "2026-11-05"):
        clock.advance(days=1)                      # each real date change rolls over again
        jobs.tick()
        jobs.flush()
        assert ("mirror.rollover", (day,)) in calls
    assert names(calls).count("mirror.rollover") == 3
    assert ctx.settings.get("last_rollover_day") == "2026-11-06"


def test_rollover_also_reconciles_vendor_files(jobs, calls, clock):
    jobs.tick()
    jobs.flush()
    calls.clear()
    clock.advance(days=1)                          # a task closed 90 days ago leaves "last 90 days" today
    jobs.tick()
    jobs.flush()
    assert names(calls).count("sync.reconcile_all") == 1


def test_coming_up_is_rewritten_at_rollover(jobs, calls, clock):
    jobs.tick()
    jobs.flush()
    calls.clear()
    clock.advance(days=1)                          # the next 60 days and the past due notice dates move with the date
    jobs.tick()
    jobs.flush()
    assert names(calls).count("mirror.write_coming_up") == 1
    assert names(calls).index("mirror.rollover") < names(calls).index("mirror.write_coming_up")


def test_a_failed_daily_backup_is_retried_every_10_minutes(ctx, jobs, calls):
    due = [True]
    ctx.backups = Recorder(calls, "backups", {"due": lambda: due[0]})
    jobs.tick()
    assert "backup" not in pending(jobs)                        # not before the 10 minutes are up
    jobs._last_error_retry_at = time.monotonic() - 601
    jobs.tick()
    jobs.flush()
    assert names(calls).count("backups.backup_if_due") == 1    # today's backup is still missing: try again
    due[0] = False
    jobs._last_error_retry_at = time.monotonic() - 601
    jobs.tick()
    jobs.flush()
    assert names(calls).count("backups.backup_if_due") == 1    # made: no more tries today


def test_start_records_today_for_rollover(ctx, jobs):
    assert not ctx.settings.is_stored("last_rollover_day")
    jobs.start()
    assert ctx.settings.get("last_rollover_day") == "2026-11-03"


def test_tick_purges_once_a_day(jobs, calls, clock):
    jobs.tick()
    jobs.flush()
    jobs.tick()
    jobs.flush()
    assert names(calls).count("store.purge_deleted") == 1
    clock.advance(days=1)
    jobs.tick()
    jobs.flush()
    assert names(calls).count("store.purge_deleted") == 2


def test_tick_refreshes_the_feed_on_its_interval(ctx, jobs, calls):
    ctx.settings.set("feed_refresh_minutes", 30)
    jobs._last_feed_at = time.monotonic() - 29 * 60
    jobs.tick()
    assert "feed:refresh" not in pending(jobs)
    jobs._last_feed_at = time.monotonic() - 31 * 60
    jobs.tick()
    assert "feed:refresh" in pending(jobs)
    jobs.flush()
    assert names(calls).count("feed.refresh") == 1


def test_tick_retries_vendors_in_error_every_10_minutes(ctx, jobs, calls):
    vendors = [{"category_id": 7, "status": "error"}, {"category_id": 8, "status": "ok"}]
    ctx.sync = Recorder(calls, "sync", {"status": lambda: {"vendors": vendors}, "sync_one": lambda cid: dict(OK)})
    jobs.tick()
    assert "sync:retry-errors" not in pending(jobs)
    jobs._last_error_retry_at = time.monotonic() - 601
    jobs.tick()
    jobs.flush()
    assert ("sync.sync_one", (7,)) in calls
    assert ("sync.sync_one", (8,)) not in calls


def test_timer_thread_runs_ticks(jobs, calls):
    jobs.tick_s = 0.05
    jobs.start()
    deadline = time.monotonic() + 5
    while "store.purge_deleted" not in names(calls) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert "store.purge_deleted" in names(calls)


# ---------------------------------------------------------------------------
# context wiring
# ---------------------------------------------------------------------------

def test_build_context_with_jobs_is_cheap_and_subscribed(profile):
    ctx = build_context(profile, with_jobs=True)
    try:
        assert isinstance(ctx.jobs, Jobs)
        assert ctx.jobs.status()["running"] is False
        ctx.events.publish(Change(days={"2026-11-03"}))
        assert {p["key"] for p in ctx.jobs.status()["pending"]} == {"mirror:day:2026-11-03", "mirror:open",
                                                                    "mirror:coming"}
    finally:
        ctx.jobs.stop(flush=False)
        ctx.db.close()
