"""Daily backups of the database: a copy on this PC every day, plus a copy in the folder Claude reads.

The copy on this PC is made whether or not a folder for Claude (the mirror) is set, so a new install with no
mirror still has backups, and it never depends on a network or OneDrive folder. When a mirror is set, the
same file is copied there too (Mirror.copy_backup), as before.

    <data folder>\\backups\\daybook_YYYY-MM-DD.db   VACUUM INTO a staging file in tmp_dir, fsync, then moved into
                                                   place (never over an existing file); the newest KEEP are kept
    <mirror>\\_backups\\daybook_YYYY-MM-DD.db       Mirror.copy_backup: exclusive create, fsync, newest KEEP kept

jobs runs backup_if_due() at startup and after midnight, and every 10 minutes while due() says a copy for
today is still missing (a try failed, or the folder Claude reads could not be reached). The copy for Claude
follows the mirror's backoff: after 3 failed tries in a row, due() asks for it once an hour; the copy
on this PC never waits on it, and startup and midnight still try both. Only files named
daybook_YYYY-MM-DD.db count as backups: nothing else in either folder is touched.

Settings (internal keys, not shown in Settings):
    last_local_backup_date    ISO date of the newest copy on this PC
    last_local_backup_error   why the last try on this PC failed ("" once one works)
    last_backup_date          ISO date of the newest copy in the folder Claude reads. Older code kept its only
                              backup there under this key, so code rolled back after an upgrade still makes (or
                              skips) that copy the same day
    mirror_backup_error       why the last copy in the folder Claude reads failed ("" once one works)

status() is what Settings, App and the Today banner show. It is stale when the newest copy on this PC is more
than STALE_DAYS days old, or there is none and the last try failed. An old copy counts as stale only once this
run of the app has tried, or an earlier try failed: the window asks at launch, seconds before the startup
backup, so a Friday backup read on Monday morning would otherwise warn about a backup that is about to be made.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import dates
from .jobs import MIRROR_BACKOFF_ROUNDS, MIRROR_BACKOFF_S

log = logging.getLogger("daybook.backups")

KEEP = 30                       # newest backups kept in each folder
STALE_DAYS = 2                  # an older newest backup on this PC is stale
FOLDER_NAME = "backups"         # under profile.data_dir
BACKUP_RE = re.compile(r"^daybook_(\d{4}-\d{2}-\d{2})\.db$")

LOCAL_DATE = "last_local_backup_date"
LOCAL_ERROR = "last_local_backup_error"
MIRROR_DATE = "last_backup_date"
MIRROR_ERROR = "mirror_backup_error"


def backup_name(day: str) -> str:
    """daybook_YYYY-MM-DD.db"""
    return f"daybook_{day}.db"


def describe(exc: BaseException) -> str:
    """A failure in words, for Settings and the logs: the system's reason and the path, else the message."""
    if isinstance(exc, OSError) and exc.strerror:
        return f"{exc.strerror} ({exc.filename})" if exc.filename else str(exc.strerror)
    return str(exc) or type(exc).__name__


def prune(folder: Path, keep: int = KEEP) -> List[Path]:
    """Delete all but the newest `keep` daybook_YYYY-MM-DD.db files in folder; nothing else is touched.
    Returns the files deleted (one that cannot be deleted stays, and is logged)."""
    try:
        found = sorted(name for name in os.listdir(folder) if BACKUP_RE.match(name))
    except OSError:
        return []
    gone: List[Path] = []
    for name in found[:max(0, len(found) - keep)]:
        path = Path(folder) / name
        try:
            os.remove(path)
        except OSError:
            log.warning("could not remove old backup %s", path, exc_info=True)
        else:
            gone.append(path)
    return gone


def _fsync(path: Path) -> None:
    with open(path, "r+b") as f:          # Windows flushes only a handle that is open for writing
        os.fsync(f.fileno())


def _remove(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        log.warning("could not remove %s", path, exc_info=True)


class Backups:
    """Daily backups for one profile (ctx.backups). Thread-safe: one backup at a time."""

    def __init__(self, ctx) -> None:
        self.ctx = ctx
        self._lock = threading.Lock()
        self._tried = False                # backup_if_due ran in this run of the app (status, stale)
        # the copy for Claude follows the mirror's backoff (jobs.MIRROR_BACKOFF_ROUNDS failed tries in a row, then
        # hourly): due() leaves it out until time.monotonic() reaches _mirror_retry_at
        self._mirror_failures = 0
        self._mirror_retry_at = 0.0

    def folder(self) -> Path:
        """<data folder>\\backups, on this PC."""
        return Path(self.ctx.profile.data_dir) / FOLDER_NAME

    def _mirror_set(self) -> bool:
        return bool(str(self.ctx.settings.get("mirror_root") or "").strip())

    def due(self) -> bool:
        """True while today's copy on this PC is missing, or a folder for Claude is set and today's copy there
        is not made yet (after MIRROR_BACKOFF_ROUNDS failed tries in a row, only once an hour has passed since
        the last; the copy on this PC never waits). Reads the local folder and settings only, so it never waits
        on a network folder."""
        today = dates.today_iso()
        if not (self.folder() / backup_name(today)).is_file():
            return True
        return (self._mirror_set() and self.ctx.settings.get(MIRROR_DATE) != today
                and time.monotonic() >= self._mirror_retry_at)

    def backup_if_due(self) -> Dict[str, Any]:
        """Make what is missing for today: the copy on this PC (once a day), then, when a folder for Claude is
        set, the copy there. A failure is reported, not raised:

            {"result": "created" | "exists" | "failed", "local": path of today's copy or None,
             "mirror": "created" | "exists" | "off" | "failed", "detail": why it failed, else ""}

        When the copy on this PC fails there is nothing to copy, so a set mirror reads "failed" too (its own
        error stays as it was)."""
        today = dates.today_iso()
        with self._lock:
            self._tried = True
            result, local, detail = self._local(today)
            if local is None:
                mirror = "failed" if self._mirror_set() else "off"
            else:
                mirror, why = self._mirror(local, today)
                detail = detail or why
        return {"result": result, "local": None if local is None else str(local), "mirror": mirror,
                "detail": detail}

    def _local(self, today: str) -> Tuple[str, Optional[Path], str]:
        """(result, path, detail) for today's copy on this PC."""
        folder = self.folder()
        dest = folder / backup_name(today)
        if dest.is_file():
            self._remember({LOCAL_DATE: today, LOCAL_ERROR: ""})
            return "exists", dest, ""
        staging = Path(self.ctx.profile.tmp_dir) / f"backup_{today}.db"
        made = False
        try:
            folder.mkdir(parents=True, exist_ok=True)
            staging.parent.mkdir(parents=True, exist_ok=True)
            _remove(staging)                          # left by a try that was cut short
            self.ctx.db.vacuum_into(staging)          # a consistent copy, which SQLite does not flush to disk
            _fsync(staging)
            try:
                os.rename(staging, dest)              # complete or absent; on Windows never over a file
            except FileExistsError:
                if not dest.is_file():
                    raise
            else:
                made = True
        except Exception as exc:
            detail = describe(exc)
            log.warning("daily backup to %s failed: %s", dest, detail, exc_info=True)
            self._remember({LOCAL_ERROR: detail})
            return "failed", None, detail
        finally:
            _remove(staging)
        self._remember({LOCAL_DATE: today, LOCAL_ERROR: ""})
        if not made:
            return "exists", dest, ""
        log.info("daily backup %s (%d bytes)", dest, dest.stat().st_size)
        for gone in prune(folder):
            log.info("removed %s (the newest %d backups are kept)", gone, KEEP)
        return "created", dest, ""

    def _mirror(self, local: Path, today: str) -> Tuple[str, str]:
        """(result, detail) for today's copy in the folder Claude reads ("off" when none is set)."""
        try:
            result, detail = self.ctx.mirror.copy_backup(local, today)
        except Exception as exc:
            detail = describe(exc)
            log.warning("backup copy to the folder Claude reads failed: %s", detail, exc_info=True)
            result = "failed"
        if result in ("created", "exists"):
            self._mirror_failures, self._mirror_retry_at = 0, 0.0
            self._remember({MIRROR_DATE: today, MIRROR_ERROR: ""})
        elif result == "failed":
            self._mirror_failures += 1
            if self._mirror_failures >= MIRROR_BACKOFF_ROUNDS:
                self._mirror_retry_at = time.monotonic() + MIRROR_BACKOFF_S
            self._remember({MIRROR_ERROR: detail or "The copy was not made."})
        return result, detail

    def _remember(self, values: Dict[str, Any]) -> None:
        """Store the status keys that changed. A database that cannot take the write is logged, not raised:
        the backup files are what counts (due() reads the folder)."""
        settings = self.ctx.settings
        try:
            changed = {key: value for key, value in values.items() if settings.get(key) != value}
            if changed:
                settings.update(changed)
        except Exception:
            log.warning("could not store the backup status %s", sorted(values), exc_info=True)

    def status(self) -> Dict[str, Any]:
        """{"last_date", "folder", "error", "mirror_last_date", "mirror_error", "stale"}: dates are ISO or None,
        errors a sentence or None (module docstring for stale). Reads settings only."""
        settings = self.ctx.settings
        last = settings.get(LOCAL_DATE) or None
        error = settings.get(LOCAL_ERROR) or None
        day = dates.parse_iso(last)
        if day is not None:
            stale = (dates.today() - day).days > STALE_DAYS and (self._tried or bool(error))
        else:
            stale = bool(error)
        return {"last_date": last, "folder": str(self.folder()), "error": error,
                "mirror_last_date": settings.get(MIRROR_DATE) or None,
                "mirror_error": settings.get(MIRROR_ERROR) or None, "stale": stale}
