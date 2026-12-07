"""Background work: debounced file writes, startup jobs, and the periodic loop.

One worker thread runs scheduled jobs one at a time; a timer thread wakes every
60 seconds for the periodic checks and only queues work for the worker. Jobs
are keyed: scheduling a key that is already pending replaces it (debounce), so
a burst of saves becomes one vendor-file write 10 seconds after the last change.

    sync:<id>           vendor notes file (ctx.sync.sync_one); retried at +10 s and +20 s, then marked error
    mirror:day:<date>   Daybook mirror day file (ctx.mirror.write_day)
    mirror:cat:<id>     mirror library file (ctx.mirror.write_category): after a change to its notes, and after a
                        feed refresh or a link set by hand that may change its key dates (Change.feed_categories)
    mirror:open         Open_Tasks_CURRENT.md (ctx.mirror.write_open_tasks)
    mirror:coming       Coming_Up.md (ctx.mirror.write_coming_up): after a feed refresh (Change.feed), a task or
                        note change (it lists open tasks due), and at rollover (its 60 days move with the date)
    mirror:static       README.md, HOW_TO_USE.md and CLAUDE.md (ctx.mirror.write_static_files), when one was locked
                        (schedule_static)
                        mirror files retry like vendor files; still locked after 3 tries, every 10 minutes;
                        after 3 such rounds in a row (the first, after a change, counts), every hour
                        (MIRROR_BACKOFF_ROUNDS, MIRROR_BACKOFF_S): the key waits in the queue an hour out, and a
                        change still tries it after 10 s. A folder that cannot be reached gets one sync-log line
                        when the first round gives up ("unreachable since") and one when a file there is reached
                        again, not a line per file each round.
    rollover, feed:refresh, sync:retry-errors, purge    periodic work (the daily backup, ctx.backups, is
                        tried again every 10 minutes while today's is missing)

Requests start background work the same way, schedule(key, 0, fn), for example
feed:refresh (coalesces with the periodic refresh), categories:rescan, sync:reconcile, and
for the folder Claude reads after a settings save: mirror:folder, mirror:private or
mirror:fiscal_year (ctx.mirror.rewrite_all), mirror:startup (ctx.mirror.startup, after a
change of the name) or mirror:vendors. A key names one kind of job, since scheduling it
again replaces the job still waiting.
Nothing here blocks a request: on_change reads category kinds and queues jobs.
Startup work runs in its own background thread; it and the worker take a shared
lock so file writes never run two at a time.
"""
from __future__ import annotations

import importlib
import logging
import threading
import time
from dataclasses import dataclass
from functools import partial
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from . import dates
from .events import Change

log = logging.getLogger("daybook.jobs")

SYNC_DELAY_S = 10.0             # vendor notes file: 10 s after the last change (SPEC 8.2)
MIRROR_DELAY_S = 10.0           # mirror files use the same debounce (SPEC 12)
RETRY_DELAYS_S = (10.0, 20.0)   # 3 tries over 30 s, then error (SPEC 8.2 rule 6)
TICK_S = 60.0                   # periodic loop
ERROR_RETRY_S = 600.0           # vendors in error are retried every 10 minutes
MIRROR_BACKOFF_ROUNDS = 3       # a mirror key (and the backup copy for Claude) failing this many rounds in a row
MIRROR_BACKOFF_S = 3600.0       # is then tried every hour, not every 10 minutes
SKIPPED = "skipped"
# the detail of a vendor or mirror file still not written after its tries: what happened, then when the app tries again
LOCKED_DETAIL = "The file is open in another program, or OneDrive is syncing it."
UNREACHABLE_DETAIL = "The folder cannot be reached. Check that it exists and the drive is connected."
RETRY_DETAIL = "Retrying on the next change or in 10 minutes."
RETRY_HOURLY_DETAIL = "Retrying on the next change or in an hour."
# the two sync-log lines for a folder Claude reads that cannot be reached (one each per outage, not per file)
MIRROR_UNREACHABLE = "The folder Claude reads has been unreachable since {since}. {retry}"
MIRROR_UNREACHABLE_RETRY = "Its files are tried again on the next change, every 10 minutes, then every hour."
MIRROR_REACHABLE = "The folder Claude reads is reachable again. It could not be reached from {since}."
# write results that show the folder was reached (a locked file is in a folder that answered)
REACHED = frozenset({"created", "written", "identical", "unchanged", "exists", "edited", "locked"})


@dataclass
class _Job:
    key: str
    due: float                  # time.monotonic() when it may run
    seq: int                    # scheduling order (tie-breaker)
    fn: Callable[[], Any]


def _module(name: str):
    """Import a sibling module lazily (categories and people are only needed at startup)."""
    return importlib.import_module(f"{__package__}.{name}")


def _gave_up(outcome: Any, hourly: bool = False) -> str:
    """The detail for a file whose last try ended in outcome (a write result): an unreachable folder, else a
    locked file; then when the app tries again (hourly: a mirror file past its 10-minute rounds)."""
    retry = RETRY_HOURLY_DETAIL if hourly else RETRY_DETAIL
    return f"{UNREACHABLE_DETAIL if outcome == 'unreachable' else LOCKED_DETAIL} {retry}"


def _brief(value: Any, limit: int = 200) -> str:
    text = "" if value is None or value == SKIPPED else repr(value)
    return text if len(text) <= limit else text[:limit] + "..."


class Jobs:
    def __init__(self, ctx) -> None:
        self.ctx = ctx
        # timings are attributes so tests can shrink them
        self.sync_delay_s = SYNC_DELAY_S
        self.mirror_delay_s = MIRROR_DELAY_S
        self.retry_delays_s: Tuple[float, ...] = RETRY_DELAYS_S
        self.tick_s = TICK_S
        self.error_retry_s = ERROR_RETRY_S
        self.backoff_rounds = MIRROR_BACKOFF_ROUNDS
        self.backoff_s = MIRROR_BACKOFF_S

        self._cond = threading.Condition()       # guards the queue and the counters below
        self._work_lock = threading.RLock()      # one job or startup step at a time
        self._pending: Dict[str, _Job] = {}
        self._seq = 0
        self._stopping = False
        self._stop_event = threading.Event()
        self._worker: Optional[threading.Thread] = None
        self._timer: Optional[threading.Thread] = None
        self._startup_thread: Optional[threading.Thread] = None
        self._current: Optional[str] = None
        self._ran = 0
        self._failed = 0
        self._startup_state = "idle"             # idle | running | done
        self._startup_steps: List[Dict[str, Any]] = []
        now = time.monotonic()
        self._last_feed_at = now
        self._last_error_retry_at = now
        self._last_purge_day: Optional[str] = None
        # mirror files still locked after 3 tries: key -> (method, args), retried every 10 minutes
        self._mirror_errors: Dict[str, Tuple[str, tuple]] = {}
        self._mirror_rounds: Dict[str, int] = {}             # key -> failed rounds in a row (backoff)
        self._unreachable: Optional[Tuple[str, str]] = None  # (folder, since) while the folder cannot be reached
        ctx.events.subscribe(self.on_change)

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------
    def start(self) -> None:
        """Start the worker and timer threads (once)."""
        with self._cond:
            if self._worker is not None or self._stopping:
                return
            self._worker = threading.Thread(target=self._worker_loop, name="daybook-jobs", daemon=True)
            self._timer = threading.Thread(target=self._timer_loop, name="daybook-timer", daemon=True)
        now = time.monotonic()
        self._last_feed_at = now
        self._last_error_retry_at = now
        self._remember_today()
        self._worker.start()
        self._timer.start()
        log.info("jobs started")

    def stop(self, flush: bool = True, timeout: float = 30) -> None:
        """Stop the threads; with flush, run every pending job first (Quit). Safe to call twice."""
        deadline = time.monotonic() + timeout
        with self._cond:
            self._stopping = True
            self._cond.notify_all()
        self._stop_event.set()
        if flush:
            self.flush(timeout=max(0.0, deadline - time.monotonic()))
        me = threading.current_thread()
        for thread in (self._worker, self._timer, self._startup_thread):
            if thread is not None and thread is not me and thread.is_alive():
                thread.join(max(0.05, deadline - time.monotonic()))
        with self._cond:
            left = sorted(self._pending)
        if left:
            log.info("jobs stopped with %d pending: %s", len(left), ", ".join(left))

    # ------------------------------------------------------------------
    # queue
    # ------------------------------------------------------------------
    def schedule(self, key: str, delay_s: float, fn: Callable[[], Any]) -> None:
        """Run fn on the worker after delay_s seconds. A pending job with the same key is replaced."""
        with self._cond:
            self._seq += 1
            self._pending[key] = _Job(key, time.monotonic() + max(0.0, float(delay_s)), self._seq, fn)
            self._cond.notify_all()

    def flush(self, timeout: float = 30) -> int:
        """Run every pending job now in the calling thread. Returns how many ran.

        Follow-up jobs queued with no delay run too; retries queued for later stay pending.
        """
        deadline = time.monotonic() + timeout
        ran = 0
        batch = self._take(lambda job, now: True)
        while batch:
            for i, job in enumerate(batch):
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not self._work_lock.acquire(timeout=remaining):
                    self._requeue(batch[i:])
                    log.warning("flush timed out with %d jobs left", len(batch) - i)
                    return ran
                try:
                    self._execute(job)
                finally:
                    self._work_lock.release()
                ran += 1
            batch = self._take(lambda job, now: job.due <= now)
        return ran

    def status(self) -> Dict[str, Any]:
        now = time.monotonic()
        with self._cond:
            pending = sorted(self._pending.values(), key=lambda j: (j.due, j.seq))
            return {
                "running": bool(self._worker is not None and self._worker.is_alive()),
                "stopping": self._stopping,
                "current": self._current,
                "pending": [{"key": j.key, "in_s": round(max(0.0, j.due - now), 1)} for j in pending],
                "ran": self._ran,
                "failed": self._failed,
                "startup": {"state": self._startup_state, "steps": [dict(s) for s in self._startup_steps]},
            }

    def _take(self, pick: Callable[[_Job, float], bool]) -> List[_Job]:
        with self._cond:
            now = time.monotonic()
            jobs = sorted((j for j in self._pending.values() if pick(j, now)), key=lambda j: (j.due, j.seq))
            for job in jobs:
                del self._pending[job.key]
            return jobs

    def _requeue(self, jobs: Iterable[_Job]) -> None:
        with self._cond:
            for job in jobs:
                self._pending.setdefault(job.key, job)   # a newer job with the same key wins

    def _worker_loop(self) -> None:
        while True:
            with self._cond:
                job = None
                while job is None:
                    if self._stopping:
                        return
                    job = self._pop_due()
                    if job is None:
                        self._cond.wait(self._wait_s())
            with self._work_lock:
                self._execute(job)

    def _pop_due(self) -> Optional[_Job]:
        if not self._pending:
            return None
        job = min(self._pending.values(), key=lambda j: (j.due, j.seq))
        if job.due > time.monotonic():
            return None
        del self._pending[job.key]
        return job

    def _wait_s(self) -> Optional[float]:
        if not self._pending:
            return None
        return max(0.0, min(j.due for j in self._pending.values()) - time.monotonic())

    def _execute(self, job: _Job) -> None:
        self._current = job.key
        began = time.monotonic()
        try:
            job.fn()
        except Exception:
            with self._cond:
                self._failed += 1
            log.exception("job %s failed", job.key)
        else:
            with self._cond:
                self._ran += 1
            log.debug("job %s done in %.2f s", job.key, time.monotonic() - began)
        finally:
            self._current = None

    # ------------------------------------------------------------------
    # changes from the store
    # ------------------------------------------------------------------
    def on_change(self, change: Change) -> None:
        """Queue vendor-file and mirror writes for one committed change (10 s debounce)."""
        for cat_id in self._vendor_ids(change.category_ids):
            self._schedule_sync(cat_id, self.sync_delay_s)
        for day in sorted(set(change.days) | set(change.history_days)):
            self._schedule_mirror(f"mirror:day:{day}", "write_day", day)
        # a library file also shows its key dates (feed_categories); a vendor notes file does not, so no sync for those
        for cat_id in sorted(set(change.category_ids) | set(change.feed_categories)):
            self._schedule_mirror(f"mirror:cat:{cat_id}", "write_category", cat_id)
        if change.tasks or change.days:
            self._schedule_mirror("mirror:open", "write_open_tasks")
        if change.feed or change.tasks or change.days:
            self._schedule_mirror("mirror:coming", "write_coming_up")

    def _vendor_ids(self, category_ids: Iterable[int]) -> List[int]:
        ids = sorted({int(i) for i in category_ids})
        if not ids:
            return []
        marks = ",".join("?" * len(ids))
        rows = self.ctx.db.all(
            f"SELECT id FROM categories WHERE kind='vendor' AND id IN ({marks}) ORDER BY id", ids)
        return [int(r["id"]) for r in rows]

    def schedule_sync(self, cat_id: int, delay_s: Optional[float] = None) -> None:
        """Queue one vendor's notes file ("sync:<id>", default 10 s) with the usual retries and mark_error.

        VendorSync.reconcile_all hands back vendors whose file was locked or unreachable this way.
        """
        self._schedule_sync(int(cat_id), self.sync_delay_s if delay_s is None else float(delay_s))

    def _schedule_sync(self, cat_id: int, delay_s: float, attempt: int = 1) -> None:
        self.schedule(f"sync:{cat_id}", delay_s, partial(self._sync_job, cat_id, attempt))

    def _sync_job(self, cat_id: int, attempt: int) -> None:
        try:
            result = self.ctx.sync.sync_one(cat_id)
        except Exception as exc:
            log.exception("vendor %s sync raised", cat_id)
            result = {"result": "error", "retry": True, "detail": f"{type(exc).__name__}: {exc}"}
        if not (isinstance(result, dict) and result.get("retry")):
            return
        outcome = result.get("result") or "error"
        if attempt <= len(self.retry_delays_s):
            delay = self.retry_delays_s[attempt - 1]
            log.info("vendor %s sync %s; try %d in %g s", cat_id, outcome, attempt + 1, delay)
            self._schedule_sync(cat_id, delay, attempt + 1)
            return
        detail = result.get("detail") or _gave_up(outcome)
        log.warning("vendor %s sync gave up after %d tries: %s", cat_id, attempt, detail)
        mark_error = getattr(self.ctx.sync, "mark_error", None)
        if mark_error is None:
            log.warning("vendor sync has no mark_error(); vendor %s not marked", cat_id)
            return
        mark_error(cat_id, detail)

    def schedule_static(self) -> None:
        """Queue README.md, HOW_TO_USE.md and CLAUDE.md again (mirror:static, 10 s) with the usual retries: the
        mirror hands them back this way when one was locked (Mirror._summary)."""
        self._schedule_mirror("mirror:static", "write_static_files")

    def _schedule_mirror(self, key: str, method: str, *args: Any, attempt: int = 1,
                         delay_s: Optional[float] = None) -> None:
        delay = self.mirror_delay_s if delay_s is None else delay_s
        self.schedule(key, delay, partial(self._mirror_job, key, method, args, attempt))

    def _mirror_job(self, key: str, method: str, args: tuple, attempt: int) -> None:
        result = getattr(self.ctx.mirror, method)(*args)
        outcome = result.get("result") if isinstance(result, dict) else None
        if outcome in REACHED:
            self._mirror_reached(key)
        if not (isinstance(result, dict) and result.get("retry")):
            with self._cond:
                self._mirror_errors.pop(key, None)
                self._mirror_rounds.pop(key, None)
            return
        if attempt <= len(self.retry_delays_s):
            self._schedule_mirror(key, method, *args, attempt=attempt + 1,
                                  delay_s=self.retry_delays_s[attempt - 1])
            return
        # SPEC 12 applies section 8 rule 6 to mirror files: mark the error, then retry on the next change
        # (which schedules the key again) or every 10 minutes (tick); after backoff_rounds failed rounds in a
        # row, every hour: the key waits in the queue, so the 10-minute retry passes it by
        with self._cond:
            rounds = self._mirror_rounds[key] = self._mirror_rounds.get(key, 0) + 1
            hourly = rounds >= self.backoff_rounds
            if hourly:
                self._mirror_errors.pop(key, None)
            else:
                self._mirror_errors[key] = (method, args)
        if hourly:
            self._schedule_mirror(key, method, *args, delay_s=self.backoff_s)
        log.warning("%s gave up after %d tries (round %d): %s", key, attempt, rounds, outcome)
        if outcome == "unreachable":
            self._mirror_unreachable()
            return
        self._sync_log("error", result.get("path") or key, "error", _gave_up(outcome, hourly))

    def _mirror_unreachable(self) -> None:
        """The first round to give up on an unreachable folder writes the one "unreachable since" line."""
        folder = str(self.ctx.settings.get("mirror_root") or "").strip()
        since = dates.fmt_datetime(dates.now())
        with self._cond:
            if self._unreachable is not None:
                return
            self._unreachable = (folder, since)
        self._sync_log("mirror", folder or None, "unreachable",
                       MIRROR_UNREACHABLE.format(since=since, retry=MIRROR_UNREACHABLE_RETRY))

    def _mirror_reached(self, reached_key: str) -> None:
        """A write reached the folder: after an outage, the one "reachable again" line, and every other file
        that was backed off to an hour goes now instead of waiting out its hour."""
        with self._cond:
            if self._unreachable is None:
                return
            folder, since = self._unreachable
            self._unreachable = None
            now = time.monotonic()
            waiting = [key for key, rounds in self._mirror_rounds.items()
                       if rounds >= self.backoff_rounds and key != reached_key and key in self._pending]
            for key in waiting:
                self._seq += 1
                self._pending[key] = _Job(key, now, self._seq, self._pending[key].fn)
            if waiting:
                self._cond.notify_all()
        if waiting:
            log.info("the folder Claude reads is back: writing %d waiting files now", len(waiting))
        self._sync_log("mirror", folder or None, "reachable", MIRROR_REACHABLE.format(since=since))

    def _sync_log(self, action: str, path: Any, result: str, detail: str) -> None:
        try:
            from .filewrite import SyncLog
            SyncLog(self.ctx.profile.logs_dir).log(action, path, result, detail=detail)
        except Exception:
            log.exception("could not write the sync log line for %s", path)

    def _retry_mirror_errors(self) -> None:
        """Queue the mirror files that were still locked after 3 tries (the 10-minute retry). Keys past their
        10-minute rounds are not here: they wait in the queue an hour out."""
        with self._cond:
            failed = dict(self._mirror_errors)
            queued = set(self._pending)
        for key, (method, args) in sorted(failed.items()):
            if key not in queued:               # a newer change already queued it
                self._schedule_mirror(key, method, *args, delay_s=0)
        if failed:
            log.info("retrying %d mirror files that were locked", len(failed))

    # ------------------------------------------------------------------
    # startup
    # ------------------------------------------------------------------
    def run_startup(self) -> threading.Thread:
        """Run the startup jobs in a background thread and return it (a second call returns the same thread)."""
        with self._cond:
            if self._startup_thread is not None:
                return self._startup_thread
            self._startup_state = "running"
            self._startup_thread = threading.Thread(target=self._startup_main, name="daybook-startup",
                                                    daemon=True)
        self._startup_thread.start()
        return self._startup_thread

    def _startup_plan(self) -> List[Tuple[str, Callable[[], Any]]]:
        """Startup steps in order. The daily backup (VACUUM INTO holds the database for a moment
        on a large database) runs after the steps that cover the first page load, so Today is not
        kept waiting (SPEC 4), and before the purge of old deleted blocks."""
        ctx = self.ctx
        return [
            ("categories", self._startup_categories),
            ("people", self._startup_people),
            ("feed", lambda: ctx.feed.refresh()),
            ("vendor sync", lambda: ctx.sync.reconcile_all()),
            ("mirror", lambda: ctx.mirror.startup()),
            ("backup", lambda: ctx.backups.backup_if_due()),
            ("purge", self._purge),
        ]

    def _startup_main(self) -> None:
        began = time.monotonic()
        for name, step in self._startup_plan():
            if self._stopping:
                self._record_step(name, SKIPPED, 0.0, "stopping")
                continue
            t = time.monotonic()
            try:
                with self._work_lock:
                    outcome = step()
            except Exception as exc:
                self._record_step(name, "error", time.monotonic() - t, f"{type(exc).__name__}: {exc}")
                log.exception("startup %s failed", name)
            else:
                seconds = time.monotonic() - t
                if isinstance(outcome, dict) and outcome.get("result") == "failed":
                    # a step that reports its own failure (the daily backup) is an error, like one that raised
                    self._record_step(name, "error", seconds, _brief(outcome))
                    log.warning("startup %s failed in %.2f s %s", name, seconds, _brief(outcome))
                    continue
                result = SKIPPED if outcome == SKIPPED else "ok"
                self._record_step(name, result, seconds, _brief(outcome))
                log.info("startup %s %s in %.2f s %s", name, result, seconds, _brief(outcome))
        with self._cond:
            self._startup_state = "done"
        log.info("startup jobs finished in %.2f s", time.monotonic() - began)

    def _record_step(self, name: str, result: str, seconds: float, detail: str) -> None:
        with self._cond:
            self._startup_steps.append(
                {"name": name, "result": result, "seconds": round(seconds, 3), "detail": detail})

    def _startup_categories(self) -> Any:
        categories = _module("categories")
        if self.ctx.settings.get("seed_v1_done"):
            return categories.rescan_vendors(self.ctx)
        return categories.first_run(self.ctx)

    def _startup_people(self) -> Any:
        """The first people seed. It counts as done only once a people file or contract matrix was read:
        on a new database with neither, it runs again at the next start, or when Settings sets one (app.py)."""
        if self.ctx.settings.get("people_seeded"):
            return SKIPPED
        result = _module("people").seed(self.ctx)
        if isinstance(result, dict) and (result.get("sources_read") or 0) > 0:
            self.ctx.settings.set("people_seeded", True)
        return result

    def _purge(self) -> Any:
        self._last_purge_day = dates.today_iso()
        return self.ctx.store.purge_deleted()

    # ------------------------------------------------------------------
    # periodic loop
    # ------------------------------------------------------------------
    def _timer_loop(self) -> None:
        while not self._stop_event.wait(self.tick_s):
            try:
                self.tick()
            except Exception:
                log.exception("periodic check failed")

    def tick(self) -> None:
        """One pass of the periodic loop (the timer thread runs it every 60 s); it only queues jobs."""
        today = dates.today_iso()
        last = self.ctx.settings.get("last_rollover_day")
        if not last:
            self.ctx.settings.set("last_rollover_day", today)
        elif last > today:
            # the clock went back (or ran ahead and was put right): no rollover for that, but store today, so
            # the next real date change rolls over again (and this warning is written once)
            self.ctx.settings.set("last_rollover_day", today)
            log.warning("the date went back from %s to %s: no rollover now; the next one is when the date "
                        "changes", last, today)
        elif last != today:
            self.schedule("rollover", 0, partial(self._rollover, last))
        now = time.monotonic()
        if now - self._last_feed_at >= self._feed_interval_s():
            self._last_feed_at = now
            self.schedule("feed:refresh", 0, lambda: self.ctx.feed.refresh())
        if now - self._last_error_retry_at >= self.error_retry_s:
            self._last_error_retry_at = now
            self.schedule("sync:retry-errors", 0, self._retry_error_vendors)
            self._retry_mirror_errors()
            if self.ctx.backups.due():
                # today's backup on this PC, or its copy in the folder Claude reads, is still missing (a try
                # failed, or the folder was not reachable at launch or midnight): backup_if_due makes only that
                self.schedule("backup", 0, lambda: self.ctx.backups.backup_if_due())
        if self._last_purge_day != today:
            self._last_purge_day = today
            self.schedule("purge", 0, self._purge)

    def _remember_today(self) -> None:
        try:
            if not self.ctx.settings.get("last_rollover_day"):
                self.ctx.settings.set("last_rollover_day", dates.today_iso())
        except Exception:
            log.exception("could not record last_rollover_day")

    def _rollover(self, previous_day: str) -> None:
        """The date changed: refresh open tasks, the previous day's file, and the library files, then
        Coming_Up.md (mirror:coming), the daily backup, then the vendor files ("Closed tasks, last 90 days"
        moves with the date; unchanged files are not rewritten)."""
        log.info("date changed from %s to %s", previous_day, dates.today_iso())
        try:
            self.ctx.mirror.rollover(previous_day)
        except Exception:
            log.exception("mirror rollover failed")
        self._schedule_mirror("mirror:coming", "write_coming_up", delay_s=0)
        try:
            self.ctx.backups.backup_if_due()
        except Exception:
            log.exception("backup failed")
        self.ctx.settings.set("last_rollover_day", dates.today_iso())
        self.schedule("sync:reconcile", 0, lambda: self.ctx.sync.reconcile_all())

    def _feed_interval_s(self) -> float:
        try:
            minutes = float(self.ctx.settings.get("feed_refresh_minutes") or 60)
        except (TypeError, ValueError):
            minutes = 60.0
        return max(1.0, minutes) * 60.0

    def _retry_error_vendors(self) -> None:
        status = self.ctx.sync.status() or {}
        ids = [int(v["category_id"]) for v in status.get("vendors", []) if v.get("status") == "error"]
        for cat_id in ids:
            self._schedule_sync(cat_id, 0)
        if ids:
            log.info("retrying %d vendor files in error", len(ids))
