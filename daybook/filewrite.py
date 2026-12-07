"""Safe file writes for vendor notes files and the Daybook mirror (SPEC 8.2 rules 2 to 7, SPEC 12).

write_in_place() is the only function that writes those files. It never deletes,
renames, moves, or replaces a file, and it never creates folders:

- a missing file is created with exclusive create ("xb"), written, flushed, fsynced;
- an existing file is hashed first. Identical content is not rewritten. With
  guard_edits, a file the app did not write (no expected hash) or one that changed
  since the app wrote it is left alone. Otherwise it is opened "r+b", re-hashed
  through that same handle, then written, truncated, flushed, and fsynced, so
  OneDrive keeps the same item and its version history.

SyncLog appends one tab-separated line per write or skip to logs_dir/sync_YYYY-MM.log. Past SyncLog.MAX_BYTES
the month's log becomes sync_YYYY-MM.log.1 (replacing the one before), so a folder that stays out of reach
cannot fill the disk.
"""
from __future__ import annotations

import hashlib
import logging
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from . import dates
from .text import scrub_dashes

log = logging.getLogger("daybook.filewrite")

CHUNK = 1 << 16
RESULTS = ("created", "written", "identical", "edited", "exists", "missing", "locked", "unreachable", "error")
# Windows errors meaning the drive, share, or cloud provider is not there right now
UNREACHABLE_WINERRORS = {3, 21, 53, 64, 67, 362, 1231}


@dataclass
class WriteResult:
    result: str            # one of RESULTS
    path: str
    bytes: int             # bytes written (or the size of identical content), else 0
    hash: Optional[str]    # sha256 of the bytes now on disk when known
    detail: str = ""

    @property
    def ok(self) -> bool:
        """The file now holds the data (created, written, or already identical)."""
        return self.result in ("created", "written", "identical")

    @property
    def retry(self) -> bool:
        """Worth trying again shortly (SPEC 8.2 rule 6)."""
        return self.result in ("locked", "unreachable")


# ---------------------------------------------------------------------------
# Hashing and paths
# ---------------------------------------------------------------------------

def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _hash_handle(f) -> str:
    h = hashlib.sha256()
    for chunk in iter(lambda: f.read(CHUNK), b""):
        h.update(chunk)
    return h.hexdigest()


def file_hash(path: Any) -> Optional[str]:
    """sha256 of the file on disk, or None when it does not exist. Other errors propagate."""
    try:
        with open(os.fspath(path), "rb") as f:
            return _hash_handle(f)
    except FileNotFoundError:
        return None


def real_path(path: Any) -> str:
    """Absolute path with links resolved (falls back to the plain absolute path)."""
    try:
        return os.path.realpath(os.fspath(path))
    except (OSError, ValueError):
        return os.path.abspath(os.fspath(path))


def path_key(path: Any) -> str:
    """Comparable form of a path (case-insensitive on Windows)."""
    return os.path.normcase(os.path.normpath(os.fspath(path)))


def is_within(path: Any, folder: Any) -> bool:
    """True when path is folder itself or anything under it (resolved, case-insensitive)."""
    a, b = path_key(real_path(path)), path_key(real_path(folder))
    try:
        return os.path.commonpath([a, b]) == b
    except ValueError:            # different drives
        return False


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------

def failure_result(path: Any, exc: BaseException) -> WriteResult:
    """Map an OSError to locked, unreachable, or error."""
    p = os.fspath(path)
    if isinstance(exc, PermissionError):
        return WriteResult("locked", p, 0, None, "File locked or access denied")
    if isinstance(exc, FileNotFoundError) or getattr(exc, "winerror", None) in UNREACHABLE_WINERRORS:
        return WriteResult("unreachable", p, 0, None, "Folder or drive not reachable")
    return WriteResult("error", p, 0, None, f"{type(exc).__name__}: {exc}")


def write_in_place(path: Any, data: bytes, *, expected_hash: Optional[str], allow_create: bool,
                   guard_edits: bool) -> WriteResult:
    """Write data to path without ever deleting, renaming, or recreating it (module docstring)."""
    p = os.fspath(path)
    new_hash = sha256_bytes(data)
    try:
        disk_hash = file_hash(p)
    except OSError as exc:
        return failure_result(p, exc)
    if disk_hash is None:
        if not allow_create:
            return WriteResult("missing", p, 0, None, "File not found")
        if not os.path.isdir(os.path.dirname(p)):
            return WriteResult("unreachable", p, 0, None, "Folder not found")
        return _create(p, data, new_hash)
    if disk_hash == new_hash:
        return WriteResult("identical", p, len(data), new_hash, "Content unchanged")
    if guard_edits and expected_hash is None:
        return WriteResult("exists", p, 0, disk_hash, "File exists and was not written by the app")
    if guard_edits and disk_hash != expected_hash:
        return WriteResult("edited", p, 0, disk_hash, "Edited outside the app")
    return _update(p, data, new_hash, disk_hash if guard_edits else None)


def _create(path: str, data: bytes, new_hash: str) -> WriteResult:
    try:
        with open(path, "xb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
    except FileExistsError:
        return WriteResult("exists", path, 0, None, "File appeared before it could be created")
    except OSError as exc:
        return failure_result(path, exc)
    return WriteResult("created", path, len(data), new_hash)


def _update(path: str, data: bytes, new_hash: str, check_hash: Optional[str]) -> WriteResult:
    try:
        with open(path, "r+b") as f:
            if check_hash is not None:
                current = _hash_handle(f)
                if current != check_hash:     # changed between the check and the open
                    return WriteResult("edited", path, 0, current, "Edited outside the app")
            f.seek(0)
            f.write(data)
            f.truncate()
            f.flush()
            os.fsync(f.fileno())
    except FileNotFoundError:
        return WriteResult("unreachable", path, 0, None, "File or folder disappeared")
    except OSError as exc:
        return failure_result(path, exc)
    return WriteResult("written", path, len(data), new_hash)


# ---------------------------------------------------------------------------
# Sync log
# ---------------------------------------------------------------------------

def _field(value: Any) -> str:
    text = scrub_dashes("" if value is None else str(value))
    return " ".join(text.replace("\t", " ").split("\n")).replace("\r", " ")


class SyncLog:
    """One line per write or skip: time, action, result, bytes, hash, path, detail (tab separated)."""

    MAX_BYTES = 5_000_000           # a line that would take the month's log past this starts a new one (.1 kept)
    _lock = threading.Lock()

    def __init__(self, logs_dir: Any) -> None:
        self.logs_dir = Path(logs_dir)

    def path(self) -> Path:
        return self.logs_dir / f"sync_{dates.now():%Y-%m}.log"

    def log(self, action: str, path: Any, result: str, bytes: int = 0, hash: Optional[str] = None,
            detail: str = "") -> None:
        fields = [dates.now().isoformat(timespec="seconds"), action, result, int(bytes or 0), hash or "",
                  "" if path is None else os.fspath(path), detail or ""]
        line = "\t".join(_field(f) for f in fields) + "\n"
        try:
            with self._lock:
                if not self.logs_dir.is_dir():
                    self.logs_dir.mkdir(parents=True, exist_ok=True)
                target = self.path()
                self._roll(target, len(line.encode("utf-8")))
                with open(target, "a", encoding="utf-8", newline="\n") as f:
                    f.write(line)
        except OSError:
            log.warning("could not write the sync log", exc_info=True)

    def _roll(self, target: Path, adding: int) -> None:
        """Move target to <name>.1 (replacing it) when adding bytes would take it past MAX_BYTES. A log that cannot
        be moved (the .1 file held open, say) keeps growing until the next try; the line is still written."""
        try:
            size = target.stat().st_size
        except OSError:
            return
        if size == 0 or size + adding <= self.MAX_BYTES:
            return
        try:
            os.replace(target, target.with_name(target.name + ".1"))
        except OSError:
            log.warning("could not move %s aside", target, exc_info=True)
