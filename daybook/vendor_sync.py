"""Vendor notes files: one <Slug>_Notes.md per mapped vendor folder (SPEC 8.2, CONTRACTS 9).

Other tools and people read the file beside the vendor's contracts, so it never holds
private material. Hard rules, all enforced here:

1. Only <Slug>_Notes.md (never another tool's file), only directly inside an
   existing immediate subfolder of the Vendors root (resolved paths compared
   case-insensitively). Nothing else is created, renamed, moved, or deleted; nothing
   is written at the root; no folder is ever created.
2. Writes go through filewrite.write_in_place: in place, first creation with "xb".
3. The file is hashed before every write. If it differs from what the app last wrote,
   the vendor pauses (paused_edited) until Overwrite with app version or Stop.
4. A file the app did not write pauses the vendor (paused_exists).
5. A OneDrive conflict copy beside the file pauses the vendor (paused_conflict).
6. Locked or unreachable returns retry=True (jobs retries, then calls mark_error).
7. Every write and every skip goes to the sync log and sync_events.

Dry run computes and reports only. Mode off, or sync off for a vendor, does nothing.
"As of" is content_changed_at, which moves only when the content basis (the text with
render_md.STAMP) changes, so unchanged content gives a byte-identical file.
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from . import categories, dates, render_md
from .filewrite import SyncLog, file_hash, path_key, real_path, sha256_bytes, write_in_place
from .text import scrub_dashes, slug

log = logging.getLogger("daybook.vendor_sync")

SKILL_PATTERNS = [r".*_Brief_\d{4}-\d{2}-\d{2}\.md", r".*_Brief_\d{4}-\d{2}-\d{2}_appendix\.md",
                  r"Log_\d{4}-\d{2}-\d{2}_.*", r"Portfolio_Summary_.*"]
_SKILL_RES = [re.compile(p, re.IGNORECASE) for p in SKILL_PATTERNS]
NOTES_NAME_RE = re.compile(r"^[A-Za-z0-9_]+_Notes\.md$")
MODES = ("live", "dry_run", "off")
KEEP_EVENTS = 500
RECENT_EVENTS = 20
CLOSED_WINDOW_DAYS = render_md.CLOSED_WINDOW_DAYS

EDITED = "Edited outside the app"
NOTHING = "Nothing to write yet"


# ---------------------------------------------------------------------------
# Names and paths
# ---------------------------------------------------------------------------

def notes_filename(cat: Dict[str, Any]) -> str:
    """The stored file name, or <Slug>_Notes.md before the first write."""
    return cat.get("notes_filename") or f"{slug(cat.get('name') or '')}_Notes.md"


def allowed_name(name: Optional[str]) -> bool:
    """<Slug>_Notes.md only, and never a name matching the brief, log and summary patterns that other tools write in a vendor folder."""
    if not name or not NOTES_NAME_RE.fullmatch(name):
        return False
    return not any(p.fullmatch(name) for p in _SKILL_RES)


def conflict_copies(folder: Any, name: str) -> List[str]:
    """OneDrive conflict copies beside name: '<stem>-<anything>.md' or '<stem> (n).md' (any case)."""
    stem = name[:-3] if name.lower().endswith(".md") else name
    pattern = re.compile(re.escape(stem) + r"(?:-.+| \(\d+\))\.md", re.IGNORECASE)
    try:
        entries = os.listdir(folder)
    except OSError:
        return []
    return sorted(e for e in entries if pattern.fullmatch(e))


def _outcome(result: str, status: str, detail: Optional[str] = None, retry: bool = False) -> Dict[str, Any]:
    return {"result": result, "status": status, "retry": retry, "detail": detail}


@dataclass
class _Prep:
    """Everything sync_one and plan need for one vendor, computed without side effects."""
    cat: Dict[str, Any]
    name: str                              # notes file name
    display_path: Optional[str]            # folder + name, unchecked (status and logs)
    state: Optional[Dict[str, Any]]        # sync_state row
    has_content: bool = False
    written_before: bool = False
    basis_hash: Optional[str] = None
    as_of: Optional[str] = None
    data: Optional[bytes] = None
    path: Optional[Path] = None            # safety-checked target
    blocked: Optional[Tuple[str, str]] = None   # (status, detail) when a check failed
    as_of_from_clock: bool = False         # "As of" is the current time (no remembered or newer edit)


@dataclass
class _Plan:
    """A PlanItem and the key of everything it was computed from (planned_writes reuses it)."""
    key: Tuple[Any, ...]
    item: Dict[str, Any]
    minute: Optional[str] = None           # "As of" came from the clock: valid in this minute only


def _stat_key(path: Any, *, follow: bool = True) -> Optional[Tuple[int, ...]]:
    """Type, identity, size, and modified time of a file or folder (None when it is not there).

    A folder's modified time moves when an entry is added, removed, or renamed in it (a
    OneDrive conflict copy appearing); a file's when it is written.
    """
    try:
        st = os.stat(path) if follow else os.lstat(path)
    except (OSError, ValueError):
        return None
    return (st.st_mode, st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)


# Those modified times come from a clock that moves every few milliseconds (up to about 16 ms on
# Windows): a second change within the same tick leaves the time as the first one set it.
RACY_NS = 100_000_000


def _settled(key: Tuple[Any, ...], now_ns: int) -> bool:
    """The vendor folder and the notes file (the last two parts of a plan key) last changed more
    than RACY_NS before now_ns (wall clock, as the file system stamps them). A plan keyed on a
    fresher time is not kept: a change later in the same tick would not move the key."""
    return all(st is None or now_ns - st[4] > RACY_NS for st in key[-2:])


class VendorSync:
    """Keeps each vendor's notes file current. Thread-safe: one vendor file write at a time."""

    def __init__(self, ctx) -> None:
        self.ctx = ctx
        self._lock = threading.RLock()
        # Planned writes preview: each vendor's PlanItem is reused while its key matches. The
        # content part of the key is a generation that every committed Change naming the
        # category moves (CONTRACTS 6), so a stale plan is never shown after a change.
        self._plans: Dict[int, _Plan] = {}
        self._plans_lock = threading.Lock()
        self._generation = 0
        self._content_gen: Dict[int, int] = {}
        ctx.events.subscribe(self._on_change)

    # -- mode -----------------------------------------------------------------

    def mode(self) -> str:
        value = self.ctx.settings.get("sync_mode")
        return value if value in MODES else "dry_run"

    def set_mode(self, mode: str) -> Dict[str, Any]:
        """live | dry_run | off. A switch to live or dry run reconciles every vendor (through jobs when present)."""
        if mode not in MODES:
            raise ValueError("Sync mode must be live, dry_run, or off")
        previous = self.mode()
        self.ctx.settings.set("sync_mode", mode)
        self.forget_plans()
        log.info("sync mode %s -> %s", previous, mode)
        if mode != previous and mode in ("live", "dry_run"):
            jobs = self.ctx.jobs
            if jobs is not None:
                jobs.schedule("sync:reconcile", 0, self.reconcile_all)
            else:
                self.reconcile_all()
        return self.status()

    # -- target ---------------------------------------------------------------

    def target_path(self, cat: Any) -> Optional[Path]:
        """Safety-checked path of the vendor's notes file, or None."""
        if not isinstance(cat, dict):
            cat = categories.get_category(self.ctx, cat)
        if cat is None:
            return None
        return self._target(cat)[0]

    def _target(self, cat: Dict[str, Any]) -> Tuple[Optional[Path], str, str]:
        """(path, "ok", "") or (None, status, reason). Reads folder metadata only."""
        if cat.get("kind") != "vendor" or not cat.get("folder_path"):
            return None, "none", "No vendor folder"
        name = notes_filename(cat)
        if not allowed_name(name):
            return None, "error", f"Notes file name not allowed: {name}"
        if cat.get("folder_missing"):
            return None, "folder_missing", "Folder missing"
        setting = str(self.ctx.settings.get("vendors_root") or "").strip()
        if not setting:
            return None, "error", "Set the Vendors folder in Settings"
        root = real_path(setting)
        if not os.path.isdir(root):
            return None, "unreachable", "Vendors folder not reachable"
        folder = real_path(cat["folder_path"])
        if path_key(os.path.dirname(folder)) != path_key(root) or path_key(folder) == path_key(root):
            return None, "folder_missing", "Folder is not directly inside the Vendors folder"
        if not os.path.isdir(folder):
            return None, "folder_missing", "Folder missing"
        target = os.path.join(folder, name)
        if os.path.islink(target) or (os.path.lexists(target) and not os.path.isfile(target)):
            return None, "error", f"{name} is not a regular file"
        if path_key(os.path.dirname(real_path(target))) != path_key(folder):
            return None, "error", f"{name} points outside the vendor folder"
        return Path(target), "ok", ""

    def _display_path(self, cat: Dict[str, Any]) -> Optional[str]:
        if not cat.get("folder_path"):
            return None
        return os.path.join(cat["folder_path"], notes_filename(cat))

    # -- state and events -----------------------------------------------------

    def _state(self, cat_id: int) -> Optional[Dict[str, Any]]:
        row = self.ctx.db.one("SELECT * FROM sync_state WHERE category_id=?", (cat_id,))
        return dict(row) if row is not None else None

    def _set(self, cat_id: int, **fields: Any) -> None:
        cols = ", ".join(f"{k}=?" for k in fields)
        with self.ctx.db.tx() as c:
            c.execute("INSERT OR IGNORE INTO sync_state(category_id) VALUES(?)", (cat_id,))
            if fields:
                c.execute(f"UPDATE sync_state SET {cols} WHERE category_id=?", (*fields.values(), cat_id))

    def _event(self, cat: Dict[str, Any], path: Any, action: str, result: str, nbytes: int = 0,
               hash: Optional[str] = None, detail: Optional[str] = "") -> None:
        """One sync log line and one sync_events row (the newest 500 are kept)."""
        detail = scrub_dashes(detail or "")
        path_text = None if path is None else os.fspath(path)
        SyncLog(self.ctx.profile.logs_dir).log(action, path_text, result, nbytes, hash, detail)
        with self.ctx.db.tx() as c:
            c.execute("INSERT INTO sync_events(at, category_id, path, action, result, bytes, hash, detail)"
                      " VALUES(?,?,?,?,?,?,?,?)", (dates.now_iso(), cat["id"], path_text, action, result,
                                                   int(nbytes or 0), hash, detail or None))
            c.execute("DELETE FROM sync_events WHERE id <= (SELECT id FROM sync_events ORDER BY id DESC"
                      " LIMIT 1 OFFSET ?)", (KEEP_EVENTS,))

    def _fix_name(self, cat: Dict[str, Any], name: str) -> None:
        """Store the notes file name at the first successful write; it never changes after that."""
        if not cat.get("notes_filename"):
            with self.ctx.db.tx() as c:
                c.execute("UPDATE categories SET notes_filename=? WHERE id=? AND notes_filename IS NULL",
                          (name, cat["id"]))

    def _expected_hash(self, prep: _Prep) -> Optional[str]:
        """The hash the app last wrote (None: the app never wrote this file).

        After a Remap or a moved Vendors root the path changes but the file moved with its
        folder: a file there with exactly the bytes the app last wrote is the app's own.
        Any other file at a new path was not written by the app.
        """
        state = prep.state or {}
        if not state.get("written_hash") or not state.get("file_path") or prep.path is None:
            return None
        if path_key(state["file_path"]) != path_key(prep.path):
            try:
                disk = file_hash(prep.path)
            except OSError:
                return None
            return state["written_hash"] if disk == state["written_hash"] else None
        return state["written_hash"]

    # -- content --------------------------------------------------------------

    def _prepare(self, cat: Dict[str, Any]) -> _Prep:
        """Content, basis, as-of, bytes, and the checked target. No writes of any kind."""
        state = self._state(cat["id"])
        prep = _Prep(cat=cat, name=notes_filename(cat), display_path=self._display_path(cat), state=state)
        prep.written_before = bool(state and state.get("written_hash"))
        content = self.ctx.store.category_content(cat["id"], include_private=False,
                                                  closed_within_days=CLOSED_WINDOW_DAYS)
        prep.has_content = render_md.category_has_content(content)
        if not prep.has_content and not prep.written_before:
            return prep                    # nothing to say: no file, and no disk access
        basis = render_md.render_category(content, user_name=self.ctx.settings.get("user_name"))
        prep.basis_hash = sha256_bytes(basis.encode("utf-8"))
        before = (state or {}).get("content_changed_at")
        if state and state.get("basis_hash") == prep.basis_hash and before:
            prep.as_of = before
        elif content.get("last_change") and (not before or content["last_change"] > before):
            # the last edit of the content, not the time this runs (sync was off, or a topic
            # just became a vendor); a delete or an aged-out task leaves no newer edit: now
            prep.as_of = content["last_change"]
        else:
            prep.as_of = dates.now_iso()
            prep.as_of_from_clock = True
        prep.data = basis.replace(render_md.STAMP, dates.fmt_datetime(prep.as_of)).encode("utf-8")
        path, status, detail = self._target(cat)
        if path is None:
            prep.blocked = (status, detail)
        prep.path = path
        return prep

    def _remember_basis(self, prep: _Prep) -> None:
        state = prep.state or {}
        if state.get("basis_hash") != prep.basis_hash or state.get("content_changed_at") != prep.as_of:
            self._set(prep.cat["id"], basis_hash=prep.basis_hash, content_changed_at=prep.as_of)

    def _classify(self, prep: _Prep) -> Tuple[str, str, str]:
        """(action, reason, status) a live write would take now. Reads the folder listing and the file."""
        copies = conflict_copies(prep.path.parent, prep.name)
        if copies:
            return "pause", f"OneDrive conflict copy beside the file: {', '.join(copies)}", "paused_conflict"
        try:
            disk = file_hash(prep.path)
        except OSError:
            return "skip", "File locked or unreadable", "pending"
        if disk is None:
            if not prep.has_content:            # the app's file is gone and there is nothing to say
                return "skip", NOTHING, "none"
            return "create", "First notes for this vendor", "planned"
        if disk == sha256_bytes(prep.data):
            return "skip", "No change", "ok"
        expected = self._expected_hash(prep)
        if expected is None:
            return "pause", f"{prep.name} was already there, not written by the app", "paused_exists"
        if disk != expected:
            return "pause", EDITED, "paused_edited"
        return "update", "Content changed", "planned"

    # -- sync -----------------------------------------------------------------

    def sync_one(self, cat_id: int, *, overwrite: bool = False) -> Dict[str, Any]:
        """Bring one vendor's notes file up to date. Returns {"result", "status", "retry", "detail"}."""
        with self._lock:
            cat = categories.get_category(self.ctx, cat_id)
            if cat is None or cat["kind"] != "vendor":
                return _outcome("skip", "none", "Not a vendor category")
            mode = self.mode()
            if mode == "off" or not cat["sync_enabled"]:
                # logged (SPEC 8.2 rule 7), but no sync_events row: the last-20 list stays useful
                detail = "Sync is off" if mode == "off" else "Sync is off for this vendor"
                SyncLog(self.ctx.profile.logs_dir).log("skip", self._display_path(cat), "off", detail=detail)
                return _outcome("off", "off", "Sync is off")
            try:
                prep = self._prepare(cat)
            except LookupError:
                return _outcome("skip", "none", "Not a vendor category")
            if not prep.has_content and not prep.written_before:
                return self._nothing_to_say(prep)
            self._remember_basis(prep)
            if prep.blocked is not None:
                return self._blocked(prep)
            if mode == "dry_run":
                return self._dry_run(prep)
            return self._write(prep, overwrite)

    def _nothing_to_say(self, prep: _Prep) -> Dict[str, Any]:
        previous = (prep.state or {}).get("status")
        self._set(prep.cat["id"], status="none", detail=NOTHING)
        if previous != "none":                     # one sync_events row, not one per reconcile
            self._event(prep.cat, prep.display_path, "skip", "empty", detail=NOTHING)
        else:                                      # every skip still reaches the sync log
            SyncLog(self.ctx.profile.logs_dir).log("skip", prep.display_path, "empty", detail=NOTHING)
        return _outcome("empty", "none", NOTHING)

    def _blocked(self, prep: _Prep) -> Dict[str, Any]:
        status, detail = prep.blocked
        cid = prep.cat["id"]
        if status == "unreachable":
            self._set(cid, status="pending", detail=f"{detail}, will retry")
            self._event(prep.cat, prep.display_path, "skip", "unreachable", detail=detail)
            return _outcome("unreachable", "pending", None, retry=True)
        if status == "none":
            self._set(cid, status="none", detail=detail)
            return _outcome("skip", "none", detail)
        result = "missing" if status == "folder_missing" else "error"
        self._set(cid, status=status, detail=detail, last_error=detail if status == "error" else None)
        self._event(prep.cat, prep.display_path, "skip", result, detail=detail)
        return _outcome(result, status, detail)

    def _dry_run(self, prep: _Prep) -> Dict[str, Any]:
        action, reason, status = self._classify(prep)
        if status == "none":
            return self._nothing_to_say(prep)
        size = len(prep.data)
        if action in ("create", "update"):
            detail, result, nbytes = f"Would {action} {prep.name} ({size:,} bytes)", "planned", size
        elif status == "ok":
            detail, result, nbytes = "No change", "identical", 0
        elif status == "pending":
            detail, result, nbytes = reason, "locked", 0
        else:
            detail, result, nbytes = reason, status.replace("paused_", ""), 0
        self._set(prep.cat["id"], status=status, detail=detail, file_path=str(prep.path))
        self._event(prep.cat, prep.path, "plan", result, nbytes, sha256_bytes(prep.data) if nbytes else None,
                    detail)
        return _outcome(result, status, None if status == "pending" else detail, retry=status == "pending")

    def _write(self, prep: _Prep, overwrite: bool) -> Dict[str, Any]:
        cat, cid, path = prep.cat, prep.cat["id"], prep.path
        copies = conflict_copies(path.parent, prep.name)
        if copies:
            detail = f"OneDrive conflict copy beside the file: {', '.join(copies)}. Remove it, then resume."
            self._set(cid, status="paused_conflict", detail=detail, file_path=str(path))
            self._event(cat, path, "pause", "conflict", detail=detail)
            return _outcome("conflict", "paused_conflict", detail)
        expected = self._expected_hash(prep)
        # a file is created only when there is something to say (SPEC 8.2); an existing app
        # file is still rewritten to drop material that went private or was deleted
        res = write_in_place(path, prep.data, expected_hash=expected, allow_create=prep.has_content,
                             guard_edits=not overwrite)
        if res.result == "missing":
            return self._nothing_to_say(prep)
        if res.ok:
            fields: Dict[str, Any] = {"status": "ok", "detail": None, "written_hash": res.hash,
                                      "file_path": str(path), "last_error": None, "attempts": 0}
            if res.result != "identical":
                fields["last_written_at"] = dates.now_iso()
            self._set(cid, **fields)
            self._fix_name(cat, prep.name)
            action = {"created": "create", "written": "write"}.get(res.result, "skip")
            self._event(cat, path, action, res.result, res.bytes, res.hash, res.detail)
            return _outcome(res.result, "ok")
        if res.result in ("edited", "exists"):
            status = "paused_edited" if res.result == "edited" else "paused_exists"
            detail = EDITED if res.result == "edited" else f"{prep.name} was already there, not written by the app"
            self._set(cid, status=status, detail=detail, file_path=str(path))
            self._event(cat, path, "pause", res.result, 0, res.hash, detail)
            return _outcome(res.result, status, detail)
        if res.retry:
            what = "File locked" if res.result == "locked" else "Folder not reachable"
            self._event(cat, path, "write", res.result, 0, None, res.detail)
            if overwrite:                        # keep the pause; the user can try again
                self._set(cid, detail=f"{what}. Try again in a moment.")
                status = (self._state(cid) or {}).get("status") or "none"
                return _outcome(res.result, status, f"{what}. Try again in a moment.")
            attempts = int((prep.state or {}).get("attempts") or 0) + 1
            self._set(cid, status="pending", detail=f"{what}, will retry", attempts=attempts)
            return _outcome(res.result, "pending", None, retry=True)
        detail = res.detail or "Write failed"
        self._set(cid, status="error", detail=detail, last_error=detail)
        self._event(cat, path, "write", res.result, 0, None, detail)
        return _outcome(res.result, "error", detail)

    def reconcile_all(self) -> Dict[str, int]:
        """Sync every vendor with a folder and sync on (startup and mode switches)."""
        counts = {"written": 0, "identical": 0, "paused": 0, "errors": 0, "planned": 0, "skipped": 0}
        if self.mode() == "off":
            return counts
        retry: List[int] = []
        for cat in self._vendor_categories():
            if not cat["sync_enabled"] or not cat["folder_path"]:
                continue
            try:
                out = self.sync_one(cat["id"])
            except Exception:
                log.exception("vendor %s reconcile failed", cat["id"])
                counts["errors"] += 1
                continue
            status, result = out["status"], out["result"]
            if out.get("retry"):
                retry.append(cat["id"])
                counts["errors"] += 1
            elif status == "ok":
                counts["written" if result in ("created", "written") else "identical"] += 1
            elif status.startswith("paused"):
                counts["paused"] += 1
            elif status == "planned":
                counts["planned"] += 1
            elif status in ("error", "folder_missing"):
                counts["errors"] += 1
            else:
                counts["skipped"] += 1
        if retry and self.ctx.jobs is not None:
            for cid in retry:            # "sync:<id>" in 10 s, with the usual retries and mark_error at the end
                self.ctx.jobs.schedule_sync(cid)
        log.info("vendor reconcile: %s", counts)
        return counts

    def mark_error(self, cat_id: int, detail: Optional[str]) -> None:
        """Retries ran out (jobs): status error until the next change or the 10-minute retry."""
        cat = categories.get_category(self.ctx, cat_id)
        if cat is None:
            return
        detail = scrub_dashes(detail or "Write failed")
        self._set(cat["id"], status="error", detail=detail, last_error=detail)
        self._event(cat, self._display_path(cat), "error", "error", detail=detail)

    # -- user actions ---------------------------------------------------------

    def _vendor(self, cat_id: Any) -> Dict[str, Any]:
        cat = categories.get_category(self.ctx, cat_id)
        if cat is None:
            raise LookupError("Category not found")
        if cat["kind"] != "vendor":
            raise ValueError("Only vendor categories sync to a vendor folder")
        return cat

    def overwrite(self, cat_id: Any) -> Dict[str, Any]:
        """'Overwrite with app version': writes past the edit guard, even when paused. Live mode only."""
        cat = self._vendor(cat_id)
        if self.mode() != "live":
            raise PermissionError("Vendor files are written only in Live mode. Turn on live sync first.")
        if not cat["sync_enabled"]:
            raise PermissionError("Sync is off for this vendor. Turn it on first.")
        self.sync_one(cat["id"], overwrite=True)
        return self.vendor_status(cat["id"])

    def resume(self, cat_id: Any) -> Dict[str, Any]:
        """Check again (after a conflict copy was removed) and write if it is safe now."""
        cat = self._vendor(cat_id)
        self.sync_one(cat["id"])
        return self.vendor_status(cat["id"])

    def stop(self, cat_id: Any) -> Dict[str, Any]:
        """'Stop syncing this vendor': sync_enabled=0. The file stays exactly as it is."""
        cat = self._vendor(cat_id)
        categories.update_category(self.ctx, cat["id"], {"sync_enabled": False})
        self._event(cat, self._display_path(cat), "skip", "off",
                    detail="Sync turned off for this vendor. The file stays in place.")
        return self.vendor_status(cat["id"])

    # -- reporting ------------------------------------------------------------

    def plan(self, cat_id: Any) -> Dict[str, Any]:
        """PlanItem: what a live sync would do now for one vendor (no writes of any kind)."""
        cat = categories.get_category(self.ctx, cat_id)
        if cat is None:
            raise LookupError("Category not found")
        return self._plan(cat, self._state(cat["id"]), self._plan_env())

    def planned_writes(self) -> List[Dict[str, Any]]:
        """PlanItems for every vendor with a folder, by name (the Settings preview).

        Rendering every vendor's file, listing its folder, and hashing its file took about
        2 s per call on 20,000 blocks and 40 vendors (more on OneDrive), so each vendor's plan
        is reused while nothing it depends on changed (see _plan_key). sync_one never uses
        these plans: it always hashes the file before it writes.
        """
        env = self._plan_env()
        states = {r["category_id"]: dict(r) for r in self.ctx.db.all("SELECT * FROM sync_state")}
        return [self._plan(c, states.get(c["id"]), env) for c in self._vendor_categories() if c["folder_path"]]

    def forget_plans(self) -> None:
        """Drop every reused plan (a sync mode or settings change, a rescan)."""
        with self._plans_lock:
            self._generation += 1
            self._plans.clear()

    def _on_change(self, change: Any) -> None:
        """A committed change (events.Change): the categories it names may have new content.
        Names, aliases, folders, or people changing can touch any vendor: all plans go."""
        with self._plans_lock:
            if change.categories_meta or change.people:
                self._generation += 1
                self._plans.clear()
            for cid in change.category_ids:
                self._content_gen[cid] = self._content_gen.get(cid, 0) + 1
                self._plans.pop(cid, None)

    def _plan_env(self) -> Tuple[Any, ...]:
        """What every vendor's plan shares: the date (the 90-day closed window), the user name
        (the generated-by line), the Vendors folder setting and the folder itself, the mode."""
        root = str(self.ctx.settings.get("vendors_root") or "").strip()
        found = _stat_key(root) if root else None
        # type and identity only: its modified time moves with every vendor folder added
        root_key = found[:3] if found else None
        return (dates.today_iso(), self.ctx.settings.get("user_name"), root, root_key, self.mode())

    def _plan_key(self, cat: Dict[str, Any], state: Optional[Dict[str, Any]],
                  env: Tuple[Any, ...]) -> Tuple[Any, ...]:
        """Everything one vendor's plan depends on: the content generation, env, the category
        row, the sync_state fields the plan reads, the vendor folder (its entries show as its
        modified time), and the notes file (identity, size, modified time).

        Read before the plan is computed: a plan computed from older inputs lands under an
        older key and is never matched again.
        """
        with self._plans_lock:
            generation = (self._generation, self._content_gen.get(cat["id"], 0))
        state = state or {}
        folder = cat["folder_path"]
        return (generation, env,
                tuple(cat.get(k) for k in ("name", "kind", "folder_path", "notes_filename", "sync_enabled",
                                           "folder_missing")),
                tuple(state.get(k) for k in ("written_hash", "file_path", "basis_hash", "content_changed_at")),
                _stat_key(folder), _stat_key(os.path.join(folder, notes_filename(cat)), follow=False))

    def _plan(self, cat: Dict[str, Any], state: Optional[Dict[str, Any]], env: Tuple[Any, ...]) -> Dict[str, Any]:
        item = {"category_id": cat["id"], "name": cat["name"], "path": self._display_path(cat), "bytes": 0,
                "reason": "", "action": "skip"}
        if cat["kind"] != "vendor" or not cat["folder_path"]:
            item["reason"] = "No vendor folder"
            return item
        if not cat["sync_enabled"]:
            item["reason"] = "Sync is off for this vendor"
            return item
        now_ns = time.time_ns()             # before the stats: a time stamped after this reads as fresh
        key = self._plan_key(cat, state, env)
        with self._plans_lock:
            cached = self._plans.get(cat["id"])
        if cached is not None and cached.key == key and (
                cached.minute is None or cached.minute == dates.fmt_datetime(dates.now_iso())):
            return dict(cached.item)
        prep = self._prepare(cat)
        if not prep.has_content and not prep.written_before:
            item["reason"] = NOTHING
        elif prep.blocked is not None:
            item["reason"] = prep.blocked[1]
        else:
            action, reason, _status = self._classify(prep)
            item.update(path=str(prep.path), bytes=len(prep.data), reason=reason, action=action)
        minute = dates.fmt_datetime(prep.as_of) if prep.as_of_from_clock else None
        if _settled(key, now_ns):
            with self._plans_lock:
                self._plans[cat["id"]] = _Plan(key, dict(item), minute)
        return item

    def _vendor_categories(self) -> List[Dict[str, Any]]:
        return [c for c in categories.list_categories(self.ctx) if c["kind"] == "vendor"]

    def _pending_ids(self) -> set:
        jobs = self.ctx.jobs
        if jobs is None:
            return set()
        try:
            keys = [p["key"] for p in (jobs.status() or {}).get("pending", [])]
        except Exception:
            return set()
        return {int(k[5:]) for k in keys if re.fullmatch(r"sync:\d+", str(k))}

    def _has_material(self, cat_id: int) -> bool:
        """A live, non-private, non-blank block carries the category (cheap check for the status).

        A queued job for a vendor with nothing to say (a new folder, a new alias) is not
        shown as pending; it would only end as "Nothing to write yet".
        """
        return self.ctx.db.one(
            "SELECT 1 FROM block_categories bc JOIN blocks b ON b.id = bc.block_id WHERE bc.category_id=?"
            " AND b.deleted_at IS NULL AND b.eff_private = 0 AND trim(b.body) != '' LIMIT 1", (cat_id,)) is not None

    def _vendor_dict(self, cat: Dict[str, Any], state: Optional[Dict[str, Any]], mode: str,
                     pending: Iterable[int]) -> Dict[str, Any]:
        state = state or {}
        path = state.get("file_path")
        if not path or not cat["folder_path"] or path_key(os.path.dirname(path)) != path_key(cat["folder_path"]):
            path = self._display_path(cat)          # never written, or the folder was remapped since
        if not cat["sync_enabled"]:
            status, detail = "off", "Sync is off for this vendor"
        elif mode == "off":
            status, detail = "off", "Sync is off"
        elif not cat["folder_path"]:
            status, detail = "none", "No vendor folder"
        elif cat["folder_missing"]:
            status, detail = "folder_missing", "Folder missing"
        else:
            status, detail = state.get("status") or "none", state.get("detail")
            if status == "folder_missing" and self._target(cat)[0] is not None:
                # stale: the folder is fine again (a Remap, or a Rescan found it back); the
                # stored status only changes at the vendor's next sync, about 10 s later
                status, detail = "none", None
            if (mode == "live" and cat["id"] in pending and status in ("ok", "none", "planned", "pending")
                    and (status != "none" or self._has_material(cat["id"]))):
                status, detail = "pending", "Writes in a few seconds"
        return {"category_id": cat["id"], "name": cat["name"], "status": status, "path": path, "detail": detail,
                "last_written_at": state.get("last_written_at"), "last_error": state.get("last_error")}

    def vendor_status(self, cat_id: Any) -> Optional[Dict[str, Any]]:
        """SyncVendor for a vendor; None for a topic; LookupError for an unknown id."""
        cat = categories.get_category(self.ctx, cat_id)
        if cat is None:
            raise LookupError("Category not found")
        if cat["kind"] != "vendor":
            return None
        return self._vendor_dict(cat, self._state(cat["id"]), self.mode(), self._pending_ids())

    def events(self, limit: int = RECENT_EVENTS) -> List[Dict[str, Any]]:
        rows = self.ctx.db.all(
            "SELECT e.*, c.name AS name FROM sync_events e LEFT JOIN categories c ON c.id = e.category_id"
            " ORDER BY e.id DESC LIMIT ?", (int(limit),))
        return [{"at": r["at"], "category_id": r["category_id"], "name": r["name"], "path": r["path"],
                 "action": r["action"], "result": r["result"], "bytes": int(r["bytes"] or 0),
                 "detail": r["detail"]} for r in rows]

    def status(self) -> Dict[str, Any]:
        """{"mode", "global", "vendors": [SyncVendor], "events": last 20, "counts": {status: n}}."""
        mode = self.mode()
        states = {r["category_id"]: dict(r) for r in self.ctx.db.all("SELECT * FROM sync_state")}
        pending = self._pending_ids() if mode == "live" else set()
        vendors = [self._vendor_dict(c, states.get(c["id"]), mode, pending) for c in self._vendor_categories()]
        counts: Dict[str, int] = {}
        for v in vendors:
            counts[v["status"]] = counts.get(v["status"], 0) + 1
        return {"mode": mode, "global": _global_status(mode, counts), "vendors": vendors,
                "events": self.events(RECENT_EVENTS), "counts": counts}


def _global_status(mode: str, counts: Dict[str, int]) -> str:
    """off | error | paused | dry_run | pending | ok (the nav's global sync indicator)."""
    if mode == "off":
        return "off"
    if counts.get("error") or counts.get("folder_missing"):
        return "error"
    if any(n for k, n in counts.items() if k.startswith("paused")):
        return "paused"
    if mode == "dry_run":
        return "dry_run"
    if counts.get("pending"):
        return "pending"
    return "ok"
