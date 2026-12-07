"""Blocks, tasks, and category content (SPEC sections 5 to 7, CONTRACTS sections 4 to 6).

SQLite is the source of truth. Every write runs in one transaction, recomputes the
derived state of the touched days, and publishes one events.Change after its
transaction block. Derived state (CONTRACTS section 4):

- blocks.kind and level from the body prefix (parse.py);
- block_categories: explicit tags in the body (inherited=0), then every category of
  the parent and, for update blocks, of the referenced task block (inherited=1);
- eff_private: private, or the parent's eff_private, or the referenced task's;
- a tasks row while the body has a task prefix (rules in _sync_task);
- the search index (search.py) and the days table.

Deleted blocks keep their derived rows frozen (categories, eff_private, tasks row) so
a restore brings them back as they were. Every list excludes them.
"""
from __future__ import annotations

import logging
import math
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Sequence, Set, Tuple

from . import dates, parse, search
from .events import Change
from .text import collapse_ws, fix_surrogates, fix_surrogates_deep, name_key, scrub_dashes

log = logging.getLogger("daybook.store")

KEEP_DELETED_DAYS = 30
# the purge trusts the clock only when something was written within this many days (a clock a year ahead
# would otherwise purge everything deleted today) and when it is not earlier than the last purge
CLOCK_JUMP_DAYS = 30
STATUSES = ("open", "done", "dropped")
TASK_ORDER = "t.due IS NULL, t.due, t.opened_on, b.day, b.position, b.created_at"
# closed_on is a date, so within one day the block's last change (the close itself, or an edit
# after it) puts the most recently closed task first
CLOSED_ORDER = "t.closed_on DESC, b.updated_at DESC, b.day DESC, b.position, b.created_at"
CHUNK = 500
_ISO_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_MONTH_RE = re.compile(r"(\d{4})-(\d{2})")

_INSERT_BLOCK = (
    "INSERT INTO blocks(id, day, parent_id, position, kind, level, body, private, eff_private, task_ref,"
    " collapsed, conflict_of, created_at, updated_at, updated_by, deleted_at)"
    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL)")
_TASK_SELECT = (
    "SELECT t.*, b.day AS day, b.body AS body, b.eff_private AS eff_private, b.position AS position,"
    " b.parent_id AS parent_id,"
    " (SELECT COUNT(*) FROM blocks u WHERE u.task_ref = t.block_id AND u.deleted_at IS NULL) AS updates"
    " FROM tasks t JOIN blocks b ON b.id = t.block_id WHERE b.deleted_at IS NULL")
MAX_DEPTH = 100                          # outline levels walked up from a task (parent task, ancestors, outline)

CatList = List[Tuple[int, int]]          # [(category_id, inherited)], explicit first
TaskPath = Tuple[List[Dict[str, Any]], List[float]]   # (ancestors, outline) of one task, both top first


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _marks(n: int) -> str:
    return ",".join("?" * n)


def _chunks(items: Iterable, size: int = CHUNK) -> Iterator[list]:
    items = list(items)
    for i in range(0, len(items), size):
        yield items[i:i + size]


def check_day(day: Any) -> str:
    """'YYYY-MM-DD' (years dates.MIN_YEAR to dates.MAX_YEAR) or ValueError."""
    s = str(day or "").strip()
    if not _ISO_RE.fullmatch(s) or dates.in_range(dates.parse_iso(s)) is None:
        raise ValueError(f"Not a valid date: {scrub_dashes(str(day))}")
    return s


def _iso_or_none(value: Any) -> Optional[str]:
    s = str(value or "")
    return s if _ISO_RE.fullmatch(s) and dates.parse_iso(s) else None


def _flag(value: Any) -> int:
    if isinstance(value, str):
        return 1 if value.strip().lower() in ("1", "true", "yes", "on") else 0
    return 1 if value else 0


def _stamp_after(previous: Optional[str]) -> str:
    """now_iso(), but always later than previous, so every write moves updated_at
    (a coarse or pinned clock must not hide a stale base)."""
    now = dates.now_iso()
    if previous and now <= previous:
        prev = dates.parse_iso_datetime(previous)
        if prev is not None:
            return (prev + timedelta(microseconds=1)).isoformat(timespec="microseconds")
    return now


def _sibling_key(row) -> tuple:
    return (row["position"], row["created_at"] or "", row["id"])


def _children_map(rows: Sequence) -> Dict[Optional[str], list]:
    """parent id -> children sorted by position; parents outside rows map to None (roots)."""
    ids = {r["id"] for r in rows}
    kids: Dict[Optional[str], list] = {}
    for r in rows:
        parent = r["parent_id"] if r["parent_id"] in ids else None
        kids.setdefault(parent, []).append(r)
    for lst in kids.values():
        lst.sort(key=_sibling_key)
    return kids


def _document_order(rows: Sequence) -> list:
    """Parents before children, siblings by position (depth first)."""
    kids = _children_map(rows)
    out, seen = [], set()
    stack = list(reversed(kids.get(None, [])))
    while stack:
        row = stack.pop()
        if row["id"] in seen:
            continue
        seen.add(row["id"])
        out.append(row)
        stack.extend(reversed(kids.get(row["id"], [])))
    for row in sorted(rows, key=_sibling_key):      # rows caught in a parent cycle go last
        if row["id"] not in seen:
            seen.add(row["id"])
            out.append(row)
    return out


def _outermost(rows: Sequence, ids: Set[str]) -> list:
    """Rows whose id is in ids and that have no ancestor in ids (rows: live blocks of one day)."""
    by_id = {r["id"]: r for r in rows}
    out = []
    for r in rows:
        if r["id"] not in ids:
            continue
        cur, seen, nested = r["parent_id"], set(), False
        while cur in by_id and cur not in seen:
            if cur in ids:
                nested = True
                break
            seen.add(cur)
            cur = by_id[cur]["parent_id"]
        if not nested:
            out.append(r)
    return out


def _category_index(conn) -> Dict[str, Tuple[int, str]]:
    """name_key of every category name and alias -> (category id, canonical name)."""
    rows = conn.execute(
        "SELECT n.name_key, c.id, c.name FROM category_names n JOIN categories c ON c.id = n.category_id")
    return {r[0]: (r[1], r[2]) for r in rows}


def _resolve_category(index: Dict[str, Tuple[int, str]], value: str) -> Optional[int]:
    """Token value -> category id, with the possessive fallback ("Quillstream's")."""
    def lookup(v: str) -> Optional[str]:
        hit = index.get(name_key(v))
        return hit[1] if hit else None
    canonical, _ = parse.resolve_category_value(value or "", lookup)
    hit = index.get(name_key(canonical)) if canonical else None
    return hit[0] if hit else None


def _task_state(t) -> Dict[str, Any]:
    return {"status": t["status"], "due": t["due"], "waiting_on": t["waiting_on"],
            "waiting_name": t["waiting_name"], "waiting_since": t["waiting_since"],
            "opened_on": t["opened_on"], "closed_on": t["closed_on"]}


def _block_dict(row, cats: CatList, task, ref: Optional[dict]) -> Dict[str, Any]:
    return {
        "id": row["id"], "day": row["day"], "parent_id": row["parent_id"], "position": float(row["position"]),
        "kind": row["kind"], "level": int(row["level"]), "body": row["body"],
        "private": bool(row["private"]), "eff_private": bool(row["eff_private"]),
        "task_ref": row["task_ref"], "collapsed": bool(row["collapsed"]), "conflict_of": row["conflict_of"],
        "created_at": row["created_at"], "updated_at": row["updated_at"], "deleted_at": row["deleted_at"],
        "categories": [{"id": c, "inherited": bool(i)} for c, i in cats],
        "task": _task_state(task) if task is not None else None,
        "ref_task": ref,
    }


def _task_dict(row, cats: CatList, ref_date, path: TaskPath) -> Dict[str, Any]:
    """Task (CONTRACTS section 5). path: the task's (ancestors, outline) from Store._task_paths."""
    ancestors, outline = path
    parent = ancestors[-1] if ancestors else None
    return {
        "id": row["block_id"], "day": row["day"], "body": row["body"], "text": parse.display_text(row["body"]),
        "status": row["status"], "due": row["due"], "waiting_on": row["waiting_on"],
        "waiting_name": row["waiting_name"], "waiting_since": row["waiting_since"],
        "opened_on": row["opened_on"], "closed_on": row["closed_on"],
        "categories": [c for c, _ in cats], "eff_private": bool(row["eff_private"]),
        # a task written on a future day's note shows age 0, not a negative age
        "age_days": max(0, dates.days_between(row["opened_on"], ref_date)),
        "updates": int(row["updates"]),
        # the nearest task above is the parent, so the three fields always agree
        "parent_task": {"id": parent["id"], "text": parent["text"]} if parent else None,
        "ancestors": ancestors,
        "outline": outline,
    }


def _counts(tasks: Iterable, day: str) -> Dict[str, int]:
    """Radar counts as of day. overdue includes waiting tasks; today and next7 follow the
    radar groups, where a task with a waiting name sits only under Waiting on."""
    week = dates.add_days(day, 7).isoformat()
    out = {"open": 0, "overdue": 0, "waiting": 0, "today": 0, "next7": 0}
    for t in tasks:
        out["open"] += 1
        due, waiting = t["due"], bool(t["waiting_name"])
        if waiting:
            out["waiting"] += 1
        if due and due < day:
            out["overdue"] += 1
        elif due and not waiting:
            if due == day:
                out["today"] += 1
            elif due <= week:
                out["next7"] += 1
    return out


def _non_empty(body: Optional[str]) -> bool:
    return bool(parse.strip_prefix(body or "").strip())


@dataclass
class _Batch:
    """Bookkeeping for one apply_ops call."""
    client: str
    written: Set[str] = field(default_factory=set)       # rows inserted or updated
    presence: Set[str] = field(default_factory=set)      # deleted or restored in this batch
    returned: List[str] = field(default_factory=list)
    check_parent: List[str] = field(default_factory=list)
    deleted: List[str] = field(default_factory=list)
    conflicts: List[Dict[str, str]] = field(default_factory=list)
    kept: List[str] = field(default_factory=list)
    # privacy never drops as a side effect (SPEC 6): blocks that must still be eff_private after
    # the batch, live blocks moved away from their parent (id -> parent before the batch), and
    # blocks deleted in this batch that were private
    keep_private: Set[str] = field(default_factory=set)
    moved_from: Dict[str, str] = field(default_factory=dict)
    deleted_private: Set[str] = field(default_factory=set)
    # live blocks whose parent or position changed: the blocks under them change place in the
    # day's document order, which orders their categories' files
    moved: Set[str] = field(default_factory=set)


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------

class Store:
    """Blocks, tasks, and category content. Thread-safe through ctx.db."""

    def __init__(self, ctx) -> None:
        self.ctx = ctx

    @property
    def db(self):
        return self.ctx.db

    def _publish(self, change: Change) -> None:
        self.ctx.events.publish(change)

    # -- lookups --------------------------------------------------------------

    def category_lookup(self) -> Callable[[str], Optional[str]]:
        """Name or alias -> canonical category name (case-insensitive)."""
        with self.db.read() as conn:
            index = _category_index(conn)

        def lookup(name: str) -> Optional[str]:
            hit = index.get(name_key(name or ""))
            return hit[1] if hit else None
        return lookup

    def category_id_for(self, name: str) -> Optional[int]:
        with self.db.read() as conn:
            return _resolve_category(_category_index(conn), name or "")

    def person_lookup(self) -> Callable[[str], Optional[str]]:
        """Person name -> canonical name (case-insensitive)."""
        with self.db.read() as conn:
            index = {name_key(r[0]): r[0] for r in conn.execute("SELECT name FROM people")}
        return lambda name: index.get(name_key(name or ""))

    def _normalizer(self, conn) -> Callable[[str], str]:
        """parse.normalize_body with the category and person lookups, relative to today."""
        cats = _category_index(conn)
        people = {name_key(r[0]): r[0] for r in conn.execute("SELECT name FROM people")}
        base = dates.today()

        def category(value: str) -> Optional[str]:
            hit = cats.get(name_key(value))
            return hit[1] if hit else None

        def person(value: str) -> Optional[str]:
            return people.get(name_key(value))

        return lambda body: parse.normalize_body(body, canonical_category=category,
                                                 canonical_person=person, base=base)

    # -- reading blocks -------------------------------------------------------

    def _rows_by_ids(self, conn, ids: Iterable[str]) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        for chunk in _chunks(ids):
            for r in conn.execute(f"SELECT * FROM blocks WHERE id IN ({_marks(len(chunk))})", chunk):
                out[r["id"]] = r
        return out

    def _live_rows(self, conn, days: Iterable[str]) -> list:
        rows: list = []
        for chunk in _chunks(sorted(set(days))):
            rows += conn.execute(
                f"SELECT * FROM blocks WHERE day IN ({_marks(len(chunk))}) AND deleted_at IS NULL", chunk).fetchall()
        return rows

    def _category_rows(self, conn, ids: Iterable[str]) -> Dict[str, CatList]:
        """block id -> [(category id, inherited)], explicit first, then in stored order."""
        out: Dict[str, CatList] = {}
        for chunk in _chunks(ids):
            sql = (f"SELECT block_id, category_id, inherited FROM block_categories"
                   f" WHERE block_id IN ({_marks(len(chunk))}) ORDER BY inherited, rowid")
            for r in conn.execute(sql, chunk):
                out.setdefault(r[0], []).append((r[1], r[2]))
        return out

    def _task_rows(self, conn, ids: Iterable[str]) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        for chunk in _chunks(ids):
            for r in conn.execute(f"SELECT * FROM tasks WHERE block_id IN ({_marks(len(chunk))})", chunk):
                out[r["block_id"]] = r
        return out

    def _assemble(self, conn, rows: Sequence) -> List[Dict[str, Any]]:
        """Block dicts (CONTRACTS section 5) for rows, in the given order."""
        ids = [r["id"] for r in rows]
        cats = self._category_rows(conn, ids)
        tasks = self._task_rows(conn, ids)
        refs: Dict[str, dict] = {}
        for chunk in _chunks(sorted({r["task_ref"] for r in rows if r["task_ref"]})):
            # a deleted task is not shown: its text leaves the files with it (ref_task null)
            sql = (f"SELECT b.id, b.day, b.body, t.status FROM blocks b LEFT JOIN tasks t ON t.block_id = b.id"
                   f" WHERE b.id IN ({_marks(len(chunk))}) AND b.deleted_at IS NULL")
            for r in conn.execute(sql, chunk):
                refs[r["id"]] = {"id": r["id"], "day": r["day"], "text": parse.display_text(r["body"]),
                                 "status": r["status"]}
        return [_block_dict(r, cats.get(r["id"], []), tasks.get(r["id"]),
                            refs.get(r["task_ref"]) if r["task_ref"] else None) for r in rows]

    def _blocks(self, conn, ids: Iterable[str]) -> List[Dict[str, Any]]:
        ids = [str(i) for i in dict.fromkeys(ids) if i]
        rows = self._rows_by_ids(conn, ids)
        return self._assemble(conn, [rows[i] for i in ids if i in rows])

    def get_block(self, block_id: str) -> Optional[Dict[str, Any]]:
        """A block, live or deleted, or None."""
        found = self.blocks_by_ids([block_id])
        return found[0] if found else None

    def blocks_by_ids(self, ids: Iterable[str]) -> List[Dict[str, Any]]:
        """Blocks in the order given (missing ids are skipped)."""
        with self.db.read() as conn:
            return self._blocks(conn, ids)

    def get_day(self, day: str) -> Dict[str, Any]:
        """Live blocks of the day in display order, plus counts for now."""
        day = check_day(day)
        with self.db.read() as conn:
            rows = conn.execute("SELECT * FROM blocks WHERE day=? AND deleted_at IS NULL", (day,)).fetchall()
            blocks = self._assemble(conn, _document_order(rows))
        return {"date": day, "blocks": blocks, "counts": self.counts(), "is_today": day == dates.today_iso()}

    # -- saving ---------------------------------------------------------------

    def apply_ops(self, day: str, ops: List[Dict[str, Any]], client_id: str) -> Dict[str, Any]:
        """Apply a batch of upsert and delete ops for one day in one transaction (CONTRACTS section 6)."""
        day = check_day(day)
        with self.db.tx() as conn:
            batch, change = self._apply(conn, day, ops, str(client_id or "unknown"))
        self._publish(change)
        with self.db.read() as conn:
            blocks = [b for b in self._blocks(conn, batch.returned) if b["deleted_at"] is None]
            gone = self._rows_by_ids(conn, batch.deleted)
        deleted = [i for i in dict.fromkeys(batch.deleted) if i in gone and gone[i]["deleted_at"]]
        return {"blocks": blocks, "deleted": deleted, "conflicts": batch.conflicts,
                "kept": list(dict.fromkeys(batch.kept)), "counts": self.counts(),
                "tasks_changed": bool(change.tasks)}

    def _apply(self, conn, day: str, ops: Any, client: str) -> Tuple[_Batch, Change]:
        """apply_ops inside an open transaction: write, recompute, and return the Change unpublished.

        Half an emoji (a lone UTF-16 surrogate) in any string of the batch becomes U+FFFD
        first: SQLite cannot store it as UTF-8, and one such character must not fail the
        whole batch (the API does the same to every request body).
        """
        if not isinstance(ops, (list, tuple)):
            raise ValueError("Send the ops as a list")
        ops = fix_surrogates_deep(ops)
        client = fix_surrogates(client)
        batch = _Batch(client=client)
        normalize = self._normalizer(conn)
        for op in ops:
            if not isinstance(op, dict):
                raise ValueError("Each op must be an object")
            if op.get("op") == "upsert":
                self._upsert(conn, day, op, batch, normalize)
            elif op.get("op") == "delete":
                self._delete(conn, day, op, batch)
            else:
                raise ValueError(f"Unknown op: {scrub_dashes(str(op.get('op')))}")
        for bid in dict.fromkeys(batch.check_parent):
            self._fix_parent(conn, day, bid, batch)
        for bid, old_parent in batch.moved_from.items():
            if old_parent in batch.deleted_private:
                batch.keep_private.add(bid)     # moved out of a private block deleted in this batch
        change = self._recompute(conn, {day}, batch.written, batch.presence) if batch.written else Change()
        lost = self._keep_private(conn, batch.keep_private)
        if lost:
            change.merge(self._recompute(conn, {day}, lost))
        if batch.moved:
            change.category_ids |= self._categories_under(conn, day, batch.moved)
        return batch, change

    def _categories_under(self, conn, day: str, ids: Iterable[str]) -> Set[int]:
        """Categories of the live blocks under ids on day. A moved block takes them along, so
        their place in a category's file changes though their own rows did not."""
        kids = _children_map(self._live_rows(conn, [day]))
        stack, seen = list(ids), set()
        while stack:
            for child in kids.get(stack.pop(), []):
                if child["id"] not in seen:
                    seen.add(child["id"])
                    stack.append(child["id"])
        return {c for cats in self._category_rows(conn, seen).values() for c, _ in cats}

    def _keep_private(self, conn, ids: Iterable[str]) -> List[str]:
        """Live blocks among ids that are no longer eff_private get their own private flag.

        Privacy never drops as a side effect: a stale window, a deleted private parent,
        or a restore must not make private text public (SPEC 6). Returns the ids changed;
        the caller recomputes them.
        """
        rows = self._rows_by_ids(conn, ids)
        lost = sorted(bid for bid, r in rows.items() if r["deleted_at"] is None and not r["eff_private"])
        for chunk in _chunks(lost):
            conn.execute(f"UPDATE blocks SET private=1 WHERE id IN ({_marks(len(chunk))})", chunk)
        return lost

    def _end_position(self, conn, day: str, parent_id: Optional[str]) -> float:
        top = conn.execute(
            "SELECT MAX(position) FROM blocks WHERE day=? AND parent_id IS ? AND deleted_at IS NULL",
            (day, parent_id)).fetchone()[0]
        return float(top) + 1.0 if top is not None else 1.0

    def _upsert(self, conn, day: str, op: dict, batch: _Batch, normalize: Callable[[str], str]) -> None:
        data = op.get("block")
        if not isinstance(data, dict) or not data.get("id"):
            raise ValueError("An upsert needs a block with an id")
        bid = str(data["id"])
        stored = conn.execute("SELECT * FROM blocks WHERE id=?", (bid,)).fetchone()
        if stored is not None and stored["day"] != day:
            raise ValueError("That block belongs to another day")

        def pick(key: str, default: Any = None) -> Any:
            """Client value when sent, else the stored value (partial upserts), else default."""
            if key in data:
                return data[key]
            return stored[key] if stored is not None else default

        raw = pick("body", "")
        raw = "" if raw is None else str(raw)
        body = normalize(raw)
        parent_id = str(pick("parent_id")) if pick("parent_id") else None
        position = data.get("position")
        if position is None:
            position = stored["position"] if stored is not None else self._end_position(conn, day, parent_id)
        try:
            position = float(position)
        except (TypeError, ValueError):
            raise ValueError("Position must be a number") from None
        if not math.isfinite(position):
            raise ValueError("Position must be a number")
        private, collapsed = _flag(pick("private", 0)), _flag(pick("collapsed", 0))
        task_ref = str(pick("task_ref")) if pick("task_ref") else None
        if task_ref == bid:
            task_ref = None
        conflict_of = str(pick("conflict_of")) if pick("conflict_of") else None
        # A stale save (another window wrote the block since this one loaded it) never lowers
        # privacy: that window never saw the flag, so its private=false means nothing (SPEC 6).
        # Nor does any save built on an older copy, even from the editor that wrote the block
        # last: a closing window sends the same ops twice (on hide, then the pagehide keepalive)
        # and its crash journal may send them again, after the first send kept the privacy.
        old_base = stored is not None and op.get("base") != stored["updated_at"]
        stale = old_base and stored["updated_by"] != batch.client
        if old_base and stored["private"]:
            private = 1
        values = (parent_id, position, body, private, collapsed, task_ref, conflict_of)
        parsed = parse.parse_block(body)
        now = dates.now_iso()

        if stored is None:
            conn.execute(_INSERT_BLOCK, (bid, day, parent_id, position, parsed.kind, parsed.level, body, private,
                                         private, task_ref, collapsed, conflict_of, now, now, batch.client))
        elif stored["deleted_at"] is None:
            current = (stored["parent_id"], stored["position"], stored["body"], stored["private"],
                       stored["collapsed"], stored["task_ref"], stored["conflict_of"])
            if stale and body != stored["body"] and raw != stored["body"]:
                self._conflict_copy(conn, stored, body, private, task_ref or stored["task_ref"], batch)
                return
            if current == values:
                batch.returned.append(bid)      # nothing changed: skip the write
                return
            if stale and stored["eff_private"]:
                batch.keep_private.add(bid)     # e.g. a stale move out from under a private parent
            if stored["parent_id"] and stored["parent_id"] != parent_id:
                batch.moved_from.setdefault(bid, stored["parent_id"])
            if (stored["parent_id"], stored["position"]) != (parent_id, position):
                batch.moved.add(bid)
        else:
            batch.presence.add(bid)             # an upsert restores a soft-deleted block
            if stored["private"] or stored["eff_private"]:
                batch.keep_private.add(bid)     # it comes back as private as it was deleted
        if stored is not None:
            conn.execute(
                "UPDATE blocks SET parent_id=?, position=?, kind=?, level=?, body=?, private=?, collapsed=?,"
                " task_ref=?, conflict_of=?, updated_at=?, updated_by=?, deleted_at=NULL WHERE id=?",
                (parent_id, position, parsed.kind, parsed.level, body, private, collapsed, task_ref,
                 conflict_of, _stamp_after(stored["updated_at"]), batch.client, bid))
        batch.written.add(bid)
        batch.returned.append(bid)
        batch.check_parent.append(bid)

    def _next_sibling_position(self, conn, row) -> Optional[float]:
        return conn.execute(
            "SELECT MIN(position) FROM blocks WHERE day=? AND parent_id IS ? AND deleted_at IS NULL"
            " AND position > ? AND id != ?",
            (row["day"], row["parent_id"], row["position"], row["id"])).fetchone()[0]

    def _conflict_copy(self, conn, stored, body: str, private: int, task_ref: Optional[str], batch: _Batch) -> None:
        """Keep the stored block; put the client's text in a new sibling right after it.

        The copy is a version of the same block: it keeps the update link (task_ref), so it
        takes the task's categories and privacy, and it is private whenever the stored
        block is (SPEC 6), whatever flag the stale window sent.
        """
        private = 1 if private or stored["private"] else 0
        # The same text sent again (the pagehide keepalive after the save on hide, a retry, the
        # crash journal replayed) is already kept: report that copy instead of making another.
        same = conn.execute("SELECT id FROM blocks WHERE conflict_of=? AND day=? AND body=? AND private>=?"
                            " AND deleted_at IS NULL ORDER BY created_at LIMIT 1",
                            (stored["id"], stored["day"], body, private)).fetchone()
        if same is not None:
            if stored["eff_private"]:
                batch.keep_private.add(same["id"])
            batch.conflicts.append({"id": stored["id"], "copy_id": same["id"]})
            batch.returned += [stored["id"], same["id"]]
            return
        nxt = self._next_sibling_position(conn, stored)
        position = (stored["position"] + nxt) / 2.0 if nxt is not None else stored["position"] + 1.0
        copy_id = str(uuid.uuid4())
        parsed = parse.parse_block(body)
        now = dates.now_iso()
        conn.execute(_INSERT_BLOCK, (copy_id, stored["day"], stored["parent_id"], position, parsed.kind,
                                     parsed.level, body, private, private, task_ref, 0, stored["id"], now, now,
                                     batch.client))
        if stored["eff_private"]:
            batch.keep_private.add(copy_id)
        batch.conflicts.append({"id": stored["id"], "copy_id": copy_id})
        batch.written.add(copy_id)
        batch.returned += [stored["id"], copy_id]

    def _delete(self, conn, day: str, op: dict, batch: _Batch) -> None:
        bid = str(op.get("id") or "")
        if not bid:
            raise ValueError("A delete needs an id")
        stored = conn.execute("SELECT * FROM blocks WHERE id=?", (bid,)).fetchone()
        if stored is None:
            return                              # unknown id: ignored
        if stored["day"] != day:
            raise ValueError("That block belongs to another day")
        if stored["deleted_at"] is not None:
            batch.deleted.append(bid)
            return
        if op.get("base") != stored["updated_at"] and stored["updated_by"] != batch.client:
            batch.kept.append(bid)              # stale delete from another window: keep the text
            batch.returned.append(bid)
            return
        now = _stamp_after(stored["updated_at"])
        conn.execute("UPDATE blocks SET deleted_at=?, updated_at=?, updated_by=? WHERE id=?",
                     (now, now, batch.client, bid))
        children = conn.execute(
            "SELECT * FROM blocks WHERE parent_id=? AND day=? AND deleted_at IS NULL", (bid, day)).fetchall()
        if stored["private"] or stored["eff_private"]:
            # children private through this block stay private after it is gone (SPEC 6)
            batch.deleted_private.add(bid)
            batch.keep_private.update(child["id"] for child in children)
        if children:                            # live children move up, between it and its next sibling
            children.sort(key=_sibling_key)
            start = float(stored["position"])
            nxt = self._next_sibling_position(conn, stored)
            end = float(nxt) if nxt is not None else start + len(children) + 1
            step = (end - start) / (len(children) + 1)
            for i, child in enumerate(children, start=1):
                conn.execute("UPDATE blocks SET parent_id=?, position=?, updated_at=?, updated_by=? WHERE id=?",
                             (stored["parent_id"], start + step * i, _stamp_after(child["updated_at"]),
                              batch.client, child["id"]))
                batch.written.add(child["id"])
                batch.returned.append(child["id"])
        batch.written.add(bid)
        batch.presence.add(bid)
        batch.deleted.append(bid)

    def _fix_parent(self, conn, day: str, bid: str, batch: Optional[_Batch] = None) -> None:
        """The parent must be a live block of the same day and must not make a cycle; else top level.

        A block dropped from a private parent (one another window deleted) stays private.
        """
        row = conn.execute("SELECT parent_id, deleted_at FROM blocks WHERE id=?", (bid,)).fetchone()
        if row is None or row["deleted_at"] is not None or row["parent_id"] is None:
            return
        parent = conn.execute("SELECT day, deleted_at, private, eff_private FROM blocks WHERE id=?",
                              (row["parent_id"],)).fetchone()
        ok = parent is not None and parent["deleted_at"] is None and parent["day"] == day
        cur, seen = row["parent_id"], set()
        while ok and cur is not None and cur not in seen:
            if cur == bid:
                ok = False
                break
            seen.add(cur)
            up = conn.execute("SELECT parent_id FROM blocks WHERE id=?", (cur,)).fetchone()
            cur = up["parent_id"] if up is not None else None
        if not ok:
            conn.execute("UPDATE blocks SET parent_id=NULL WHERE id=?", (bid,))
            if batch is not None:
                batch.moved.add(bid)
            if (batch is not None and parent is not None and parent["day"] == day
                    and (parent["private"] or parent["eff_private"])):
                batch.keep_private.add(bid)

    def append_block(self, day: str, body: str, *, private: bool = False, task_ref: Optional[str] = None,
                     parent_id: Optional[str] = None, client_id: str = "system") -> Dict[str, Any]:
        """New block at the end of the top level (or last child of parent_id), saved like any edit."""
        day = check_day(day)
        bid = str(uuid.uuid4())
        with self.db.tx() as conn:
            parent = None
            if parent_id:
                ok = conn.execute("SELECT 1 FROM blocks WHERE id=? AND day=? AND deleted_at IS NULL",
                                  (parent_id, day)).fetchone()
                parent = str(parent_id) if ok else None
            block = {"id": bid, "parent_id": parent, "position": self._end_position(conn, day, parent),
                     "body": body or "", "private": bool(private), "collapsed": False,
                     "task_ref": task_ref or None, "conflict_of": None}
            _, change = self._apply(conn, day, [{"op": "upsert", "base": None, "block": block}],
                                    str(client_id or "system"))
        self._publish(change)
        return self.get_block(bid)

    # -- derived state --------------------------------------------------------

    def _with_update_days(self, conn, days: Set[str]) -> Set[str]:
        """Add the days of live update blocks whose task lives on one of days (repeated; loop guard)."""
        days, frontier = set(days), set(days)
        for _ in range(100):
            if not frontier:
                break
            found: Set[str] = set()
            for chunk in _chunks(sorted(frontier)):
                sql = (f"SELECT DISTINCT u.day FROM blocks t JOIN blocks u ON u.task_ref = t.id"
                       f" WHERE t.day IN ({_marks(len(chunk))}) AND u.deleted_at IS NULL")
                found |= {r[0] for r in conn.execute(sql, chunk)}
            frontier = found - days
            days |= frontier
        return days

    def _resolve(self, conn, live: Dict[str, Any], index) -> Dict[str, Tuple[CatList, bool]]:
        """Categories (explicit first, then inherited) and eff_private for every block in live.

        One pass in document order settles parent inheritance. task_ref links can point
        anywhere (another day, a later block, even in a loop), so the pass repeats until
        nothing changes; inheritance only adds, so this always settles (with a cap).
        """
        def explicit(body: str) -> List[int]:
            out: List[int] = []
            for tok in parse.parse_block(body).tokens:
                if tok.type == "category":
                    cid = _resolve_category(index, tok.value)
                    if cid is not None and cid not in out:
                        out.append(cid)
            return out

        outside: Dict[str, Tuple[CatList, bool]] = {}

        def stored(ref: str) -> Tuple[CatList, bool]:
            """State of a referenced block outside the recomputed days (deleted blocks keep theirs)."""
            if ref not in outside:
                row = conn.execute("SELECT eff_private FROM blocks WHERE id=?", (ref,)).fetchone()
                cats = self._category_rows(conn, [ref]).get(ref, []) if row is not None else []
                outside[ref] = (cats, bool(row["eff_private"]) if row is not None else False)
            return outside[ref]

        order = [r["id"] for r in _document_order(list(live.values()))]
        own = {bid: explicit(live[bid]["body"]) for bid in order}
        linked = any(r["task_ref"] in live for r in live.values())
        state: Dict[str, Tuple[CatList, bool]] = {}
        for _ in range(50):
            changed = False
            for bid in order:
                row = live[bid]
                p_cats, p_eff = state.get(row["parent_id"], ([], False)) if row["parent_id"] in live else ([], False)
                r_cats, r_eff = [], False
                ref = row["task_ref"]
                if ref and ref != bid:
                    r_cats, r_eff = state.get(ref, ([], False)) if ref in live else stored(ref)
                inherited: List[int] = []
                for c, _ in list(p_cats) + list(r_cats):
                    if c not in own[bid] and c not in inherited:
                        inherited.append(c)
                new = ([(c, 0) for c in own[bid]] + [(c, 1) for c in inherited],
                       bool(row["private"]) or p_eff or r_eff)
                if state.get(bid) != new:
                    state[bid] = new
                    changed = True
            if not changed or not linked:
                break
        return state

    def _person_id(self, conn, name: Optional[str]) -> Optional[int]:
        if not name:
            return None
        row = conn.execute("SELECT id FROM people WHERE name = ? COLLATE NOCASE", (name,)).fetchone()
        return row[0] if row is not None else None

    def _sync_task(self, conn, row, parsed: parse.ParsedBlock, old, today: str) -> Optional[List[str]]:
        """Bring the tasks row in line with the body.

        Returns None when nothing changed, else the opened_on / closed_on values that
        changed (old and new), which drive history_days.
        """
        bid = row["id"]
        if parsed.kind != "task":
            if old is None:
                return None
            conn.execute("DELETE FROM tasks WHERE block_id=?", (bid,))
            return [old["opened_on"]]
        status = parsed.status
        due = _iso_or_none(parsed.due_value())
        wname = parsed.wait_value()
        wid = self._person_id(conn, wname)
        if old is None:
            closed = None if status == "open" else min(row["day"], today)
            conn.execute(
                "INSERT INTO tasks(block_id, status, due, waiting_on, waiting_name, waiting_since, opened_on,"
                " closed_on) VALUES(?,?,?,?,?,?,?,?)",
                (bid, status, due, wid, wname, today if wname else None, row["day"], closed))
            return [row["day"]]
        closed = old["closed_on"]
        if status == "open":
            closed = None                       # reopening clears closed_on
        elif old["status"] == "open" or closed is None:
            closed = today                      # the real date it was closed; done <-> dropped keeps it
        since = old["waiting_since"]
        if not wname:
            since = None
        elif name_key(wname) != name_key(old["waiting_name"] or "") or since is None:
            since = today
        new = (status, due, wid, wname, since, closed)
        cur = (old["status"], old["due"], old["waiting_on"], old["waiting_name"], old["waiting_since"],
               old["closed_on"])
        if new == cur:
            return None
        conn.execute("UPDATE tasks SET status=?, due=?, waiting_on=?, waiting_name=?, waiting_since=?, closed_on=?"
                     " WHERE block_id=?", (*new, bid))
        return [d for d in (old["closed_on"], closed) if d] if closed != old["closed_on"] else []

    def _update_days(self, conn, days: Iterable[str], bump: Set[str]) -> None:
        """A days row exists while the day has a live block; updated_at moves when the day changed."""
        now = dates.now_iso()
        for d in days:
            if conn.execute("SELECT 1 FROM blocks WHERE day=? AND deleted_at IS NULL LIMIT 1", (d,)).fetchone():
                if d in bump:
                    conn.execute("INSERT INTO days(date, created_at, updated_at) VALUES(?,?,?)"
                                 " ON CONFLICT(date) DO UPDATE SET updated_at=excluded.updated_at", (d, now, now))
                else:
                    conn.execute("INSERT OR IGNORE INTO days(date, created_at, updated_at) VALUES(?,?,?)",
                                 (d, now, now))
            else:
                conn.execute("DELETE FROM days WHERE date=?", (d,))

    def _recompute(self, conn, days: Iterable[str], written: Iterable[str] = (), presence: Iterable[str] = (),
                   *, full_index: bool = False) -> Change:
        """Recompute derived state for days, plus days of update blocks on their tasks. No publish.

        written: ids whose rows were written in this transaction (their text is reindexed and
        their categories before and after go into the Change). presence: ids deleted or restored.
        """
        days = self._with_update_days(conn, {d for d in days if d})
        written, presence = set(written), set(presence)
        today = dates.today_iso()
        rows = self._live_rows(conn, days)
        live = {r["id"]: r for r in rows}
        known = set(live) | written
        old_cats = self._category_rows(conn, known)
        old_tasks = self._task_rows(conn, known)
        state = self._resolve(conn, live, _category_index(conn))

        changed: Set[str] = set(written)
        task_dates: List[str] = []
        tasks_changed = False
        for bid, row in live.items():
            parsed = parse.parse_block(row["body"])
            cats, eff = state[bid]
            if (row["kind"], row["level"], row["eff_private"]) != (parsed.kind, parsed.level, int(eff)):
                conn.execute("UPDATE blocks SET kind=?, level=?, eff_private=? WHERE id=?",
                             (parsed.kind, parsed.level, int(eff), bid))
                changed.add(bid)
            if old_cats.get(bid, []) != cats:
                conn.execute("DELETE FROM block_categories WHERE block_id=?", (bid,))
                conn.executemany("INSERT INTO block_categories(block_id, category_id, inherited) VALUES(?,?,?)",
                                 [(bid, c, i) for c, i in cats])
                changed.add(bid)
            moved = self._sync_task(conn, row, parsed, old_tasks.get(bid), today)
            if moved is not None:
                tasks_changed = True
                changed.add(bid)
                task_dates.extend(moved)
        for bid in written:
            old_task = old_tasks.get(bid)
            if old_task is not None or (bid in live and live[bid]["kind"] == "task"):
                tasks_changed = True            # task text, deletion, or restore changes the radar
            if old_task is not None and bid in presence:
                task_dates.append(old_task["opened_on"])

        if full_index:
            search.index_blocks(conn, rows)
        elif written:
            search.index_blocks(conn, [live[b] for b in written if b in live])
        search.remove_blocks(conn, [b for b in written if b not in live])

        written_days = {r["day"] for r in self._rows_by_ids(conn, written - set(live)).values()}
        changed_days = {live[b]["day"] for b in changed if b in live} | written_days
        self._update_days(conn, days | written_days, changed_days)

        cat_ids: Set[int] = set()
        for bid in changed:
            cat_ids.update(c for c, _ in old_cats.get(bid, []))
            if bid in state:
                cat_ids.update(c for c, _ in state[bid][0])
        # an update block shows its task's text ("Update on: ..."), so a written task (edited,
        # deleted, or restored) also changes the files of every category its live update blocks
        # carry, and the mirror files of their days; their own rows did not change
        ref_days: Set[str] = set()
        if written:
            for row in live.values():
                if row["task_ref"] in written and row["id"] in state:
                    cat_ids.update(c for c, _ in state[row["id"]][0])
                    ref_days.add(row["day"])
        history: Set[str] = set()
        if task_dates:
            history = set(self._days_with_content(conn, min(task_dates), today))
            # a task closed (or reopened) on a day with no notes still changes that day's
            # mirror file ("Tasks closed"), so the changed dates themselves count too
            history |= {d for d in task_dates if d <= today}
        return Change(days=changed_days | ref_days, category_ids=cat_ids, tasks=tasks_changed,
                      history_days=history)

    def recompute_in_tx(self, conn, days: Iterable[str], written: Iterable[str] = ()) -> Change:
        """Recompute inside an already open transaction, without publishing (categories.py, people.py)."""
        return self._recompute(conn, days, written)

    def recompute_days(self, days: Iterable[str]) -> Change:
        """Recompute days (and dependent update-block days), reindex their text, publish the Change."""
        days = {check_day(d) for d in days}
        with self.db.tx() as conn:
            change = self._recompute(conn, days, full_index=True)
        self._publish(change)
        return change

    def recompute_all(self) -> None:
        with self.db.tx() as conn:
            days = {r[0] for r in conn.execute("SELECT DISTINCT day FROM blocks")}
            days |= {r[0] for r in conn.execute("SELECT date FROM days")}
            change = self._recompute(conn, days)
            search.rebuild(conn)
        self._publish(change)

    # -- tasks ----------------------------------------------------------------

    def tasks_where(self, sql_where: str, params: Sequence = (), ref_date: Optional[str] = None,
                    order: Optional[str] = None) -> List[Dict[str, Any]]:
        """Tasks of live blocks matching a WHERE clause over aliases t (tasks) and b (blocks)."""
        ref = dates.to_date(ref_date) or dates.today()
        sql = f"{_TASK_SELECT} AND ({sql_where or '1'}) ORDER BY {order or TASK_ORDER}"
        with self.db.read() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
            cats = self._category_rows(conn, [r["block_id"] for r in rows])
            paths = self._task_paths(conn, rows)
        return [_task_dict(r, cats.get(r["block_id"], []), ref, paths[r["block_id"]]) for r in rows]

    def _task_paths(self, conn, rows: Sequence) -> Dict[str, TaskPath]:
        """Task id -> (ancestors, outline): what lies above each task in its note, top first.

        Walks up parent_id within the task's day for every task at once, level by level: one query
        for every CHUNK (500) blocks it reaches on each outline level, never one per task. A missing
        or deleted ancestor, or one on another day, ends the walk and nothing at or above it counts
        (the note shows the block at the top level from there), so a deleted task is never a
        parent. ancestors: {"id", "text", "status", "closed_on"} of every task block reached (any
        status, its task state now); the last one is the parent task. outline: the position of every
        block reached, then the task's own, so comparing the outlines of two tasks under the same
        top block gives their order in the note.
        """
        day_of = {r["block_id"]: r["day"] for r in rows}
        # both lists grow nearest first and are reversed at the end
        ancestors: Dict[str, List[Dict[str, Any]]] = {tid: [] for tid in day_of}
        outline = {r["block_id"]: [float(r["position"])] for r in rows}
        # a block already on the walk ends it. Only a parent cycle leads back to one (saves never
        # write one, see _fix_parent); then no block counts twice and no task is its own parent.
        on_walk = {tid: {tid} for tid in day_of}
        at = {r["block_id"]: r["parent_id"] for r in rows if r["parent_id"]}   # task id -> block to check next
        known: Dict[str, Any] = {}
        entries: Dict[str, Dict[str, Any]] = {}      # task block id -> its ancestors entry, parsed once
        for _ in range(MAX_DEPTH):
            if not at:
                break
            for chunk in _chunks(sorted({a for a in at.values() if a not in known})):
                sql = (f"SELECT b.id, b.day, b.parent_id, b.position, b.kind, b.body, b.deleted_at,"
                       f" t.status, t.closed_on FROM blocks b LEFT JOIN tasks t ON t.block_id = b.id"
                       f" WHERE b.id IN ({_marks(len(chunk))})")
                for r in conn.execute(sql, chunk):
                    known[r["id"]] = r
            up: Dict[str, str] = {}
            for tid, aid in at.items():
                a = known.get(aid)
                if a is None or a["deleted_at"] is not None or a["day"] != day_of[tid] or aid in on_walk[tid]:
                    continue
                on_walk[tid].add(aid)
                outline[tid].append(float(a["position"]))
                if a["kind"] == "task":
                    if aid not in entries:
                        entries[aid] = {"id": aid, "text": parse.display_text(a["body"]),
                                        "status": a["status"], "closed_on": a["closed_on"]}
                    # a copy per Task, so a caller that changes one Task never changes another
                    ancestors[tid].append(dict(entries[aid]))
                if a["parent_id"]:
                    up[tid] = a["parent_id"]
            at = up
        return {tid: (ancestors[tid][::-1], outline[tid][::-1]) for tid in day_of}

    def open_tasks_as_of(self, day: str) -> List[Dict[str, Any]]:
        """opened_on <= day and (closed_on is null or closed_on > day); ages counted to day."""
        day = check_day(day)
        return self.tasks_where("t.opened_on <= ? AND (t.closed_on IS NULL OR t.closed_on > ?)", (day, day), day)

    def tasks_opened_on(self, day: str) -> List[Dict[str, Any]]:
        day = check_day(day)
        return self.tasks_where("t.opened_on = ?", (day,), day)

    def tasks_closed_on(self, day: str) -> List[Dict[str, Any]]:
        day = check_day(day)
        return self.tasks_where("t.closed_on = ?", (day,), day)

    def radar(self, as_of: Optional[str] = None) -> Dict[str, Any]:
        """Open tasks now (status open) or as of a past day (open-as-of-day logic), with counts.

        "closed" lists the tasks closed on the reference day (as_of, or today for now): done
        and dropped, private included (the radar is in-app), newest first, ages counted to
        that day. A reopened task has no closed_on, so it is not listed.
        """
        today = dates.today_iso()
        day = check_day(as_of) if as_of else today
        is_now = day == today
        tasks = self.tasks_where("t.status = 'open'", (), today) if is_now else self.open_tasks_as_of(day)
        closed = self.tasks_where("t.closed_on = ? AND t.status IN ('done', 'dropped')", (day,), day,
                                  order=CLOSED_ORDER)
        return {"today": today, "as_of": day, "is_now": is_now, "tasks": tasks, "closed": closed,
                "counts": _counts(tasks, day)}

    def counts(self, as_of: Optional[str] = None) -> Dict[str, int]:
        today = dates.today_iso()
        day = check_day(as_of) if as_of else today
        if day == today:
            where, params = "t.status = 'open'", ()
        else:
            where, params = "t.opened_on <= ? AND (t.closed_on IS NULL OR t.closed_on > ?)", (day, day)
        rows = self.db.all("SELECT t.due, t.waiting_name FROM tasks t JOIN blocks b ON b.id = t.block_id"
                           f" WHERE b.deleted_at IS NULL AND {where}", params)
        return _counts(rows, day)

    def _edit_body(self, block_id: str, edit: Callable[[str], str], client_id: str) -> Dict[str, Any]:
        with self.db.tx() as conn:
            row = conn.execute("SELECT * FROM blocks WHERE id=?", (block_id,)).fetchone()
            if row is None or row["deleted_at"] is not None:
                raise LookupError("Task not found")
            op = {"op": "upsert", "base": row["updated_at"], "block": {"id": row["id"], "body": edit(row["body"])}}
            _, change = self._apply(conn, row["day"], [op], str(client_id or "system"))
        self._publish(change)
        return self.get_block(block_id)

    def set_task_status(self, block_id: str, status: str, client_id: str = "system") -> Dict[str, Any]:
        """Rewrite the body prefix ([ ] / [x] / [-]) and save."""
        if status not in STATUSES:
            raise ValueError("Status must be open, done, or dropped")
        return self._edit_body(block_id, lambda body: parse.set_task_status(body, status), client_id)

    def set_task_due(self, block_id: str, due_iso: Optional[str], client_id: str = "system") -> Dict[str, Any]:
        due = check_day(due_iso) if due_iso else None
        return self._edit_body(block_id, lambda body: parse.set_due(body, due), client_id)

    def set_task_waiting(self, block_id: str, name: Optional[str], client_id: str = "system") -> Dict[str, Any]:
        name = collapse_ws(name) if name else None
        if name and not parse.valid_name(name):
            raise ValueError("Names must be 1 to 120 characters without brackets")
        return self._edit_body(block_id, lambda body: parse.set_wait(body, name), client_id)

    def add_task_update(self, block_id: str, client_id: str = "system") -> Dict[str, Any]:
        """New empty top-level bullet at the end of today's note, linked to the task."""
        task = self.get_block(block_id)
        if task is None or task["deleted_at"] is not None:
            raise LookupError("Task not found")
        return self.append_block(dates.today_iso(), "", task_ref=task["id"], client_id=client_id)

    def task_detail(self, block_id: str) -> Dict[str, Any]:
        """The task, its block, and its update blocks (with children) grouped by day, newest first."""
        found = self.tasks_where("t.block_id = ?", (block_id,))
        if not found:
            raise LookupError("Task not found")
        with self.db.read() as conn:
            days = sorted({r[0] for r in conn.execute(
                "SELECT day FROM blocks WHERE task_ref=? AND deleted_at IS NULL", (block_id,))}, reverse=True)
            groups = []
            for day in days:
                rows = _document_order(self._live_rows(conn, [day]))
                ids = {r["id"] for r in rows if r["task_ref"] == block_id}
                groups.append({"day": day, "entries": self._entries(conn, rows, _outermost(rows, ids), True)})
            block = self._blocks(conn, [block_id])[0]
        return {"task": found[0], "block": block, "updates": groups}

    # -- entries, outlines, category content ----------------------------------

    def _entries(self, conn, rows: Sequence, roots: Sequence, include_private: bool) -> List[Dict[str, Any]]:
        """Entry trees for roots (already in order); children come from rows (live blocks)."""
        kids = _children_map(rows)

        def keep(r) -> bool:
            return include_private or not r["eff_private"]

        picked, seen = [], set()
        stack = [r for r in reversed(list(roots)) if keep(r)]
        while stack:
            r = stack.pop()
            if r["id"] in seen:
                continue
            seen.add(r["id"])
            picked.append(r)
            stack.extend(c for c in reversed(kids.get(r["id"], [])) if keep(c))
        blocks = {b["id"]: b for b in self._assemble(conn, picked)}

        def build(root) -> Dict[str, Any]:
            top = {"block": blocks[root["id"]], "children": []}
            todo, done = [(root, top)], {root["id"]}
            while todo:
                row, entry = todo.pop()
                for child in kids.get(row["id"], []):
                    if child["id"] in blocks and child["id"] not in done:
                        done.add(child["id"])
                        sub = {"block": blocks[child["id"]], "children": []}
                        entry["children"].append(sub)
                        todo.append((child, sub))
            return top

        return [build(r) for r in roots if r["id"] in blocks]

    def day_outline(self, day: str, *, include_private: bool = True) -> List[Dict[str, Any]]:
        """The whole day as a forest of entries in document order."""
        day = check_day(day)
        with self.db.read() as conn:
            rows = self._live_rows(conn, [day])
            ids = {r["id"] for r in rows}
            roots = [r for r in _document_order(rows) if r["parent_id"] not in ids]
            return self._entries(conn, rows, roots, include_private)

    def category_content(self, category_id: int, *, include_private: bool,
                         closed_within_days: Optional[int] = None) -> Dict[str, Any]:
        """Record page, vendor notes file, and mirror library file content for one category.

        Timeline roots are live blocks carrying the category whose parent does not carry it
        (update blocks count), each with its live descendants; days newest first. Without
        include_private, every eff_private block (and so its subtree) and private task is left out.
        """
        from .categories import get_category
        cat = get_category(self.ctx, category_id)
        if cat is None:
            raise LookupError("Category not found")
        cid = cat["id"]
        with self.db.read() as conn:
            members = conn.execute(
                "SELECT b.* FROM block_categories bc JOIN blocks b ON b.id = bc.block_id"
                " WHERE bc.category_id=? AND b.deleted_at IS NULL", (cid,)).fetchall()
            if not include_private:
                members = [r for r in members if not r["eff_private"]]
            ids = {r["id"] for r in members}
            by_day: Dict[str, list] = {}
            for r in members:
                by_day.setdefault(r["day"], []).append(r)
            order = {r["id"]: i for i, r in enumerate(_document_order(self._live_rows(conn, by_day)))}
            timeline = []
            for day in sorted(by_day, reverse=True):
                roots = sorted((r for r in by_day[day] if r["parent_id"] not in ids), key=lambda r: order[r["id"]])
                timeline.append({"day": day, "entries": self._entries(conn, by_day[day], roots, include_private)})
            last_change = max((r["updated_at"] for r in members), default=None)
        member = "EXISTS (SELECT 1 FROM block_categories bc WHERE bc.block_id = t.block_id AND bc.category_id = ?)"
        private = "" if include_private else " AND b.eff_private = 0"
        open_tasks = self.tasks_where(f"t.status = 'open' AND {member}{private}", (cid,))
        closed_where, params = f"t.status IN ('done', 'dropped') AND {member}{private}", [cid]
        if closed_within_days is not None:
            closed_where += " AND t.closed_on >= ?"
            params.append(dates.add_days(dates.today(), -int(closed_within_days)).isoformat())
        closed_tasks = self.tasks_where(closed_where, params, order="t.closed_on DESC, b.day DESC, b.position")
        return {"category": cat, "open_tasks": open_tasks, "timeline": timeline,
                "closed_tasks": closed_tasks, "last_change": last_change}

    def library(self, kind: str) -> List[Dict[str, Any]]:
        """Library rows for vendors or topics (hidden ones included; the API filters)."""
        if kind not in ("vendor", "topic"):
            raise ValueError("Kind must be vendor or topic")
        from .categories import list_categories
        cats = [c for c in list_categories(self.ctx) if c["kind"] == kind]
        with self.db.read() as conn:
            open_counts = {r[0]: r[1] for r in conn.execute(
                "SELECT bc.category_id, COUNT(*) FROM block_categories bc JOIN tasks t ON t.block_id = bc.block_id"
                " JOIN blocks b ON b.id = bc.block_id WHERE b.deleted_at IS NULL AND t.status = 'open'"
                " GROUP BY bc.category_id")}
            last_days = {r[0]: r[1] for r in conn.execute(
                "SELECT bc.category_id, MAX(b.day) FROM block_categories bc JOIN blocks b ON b.id = bc.block_id"
                " WHERE b.deleted_at IS NULL AND trim(b.body) != '' GROUP BY bc.category_id")}
        return [{"id": c["id"], "name": c["name"], "kind": c["kind"], "aliases": c["aliases"], "color": c["color"],
                 "pinned": c["pinned"], "hidden": c["hidden"], "folder_missing": c["folder_missing"],
                 "open_tasks": int(open_counts.get(c["id"], 0)), "last_note_day": last_days.get(c["id"])}
                for c in cats]

    # -- history --------------------------------------------------------------

    def _days_with_content(self, conn, start: Optional[str] = None, end: Optional[str] = None) -> List[str]:
        sql, params = "SELECT date FROM days WHERE 1=1", []
        if start:
            sql += " AND date >= ?"
            params.append(start)
        if end:
            sql += " AND date <= ?"
            params.append(end)
        return [r[0] for r in conn.execute(sql + " ORDER BY date", params)]

    def days_with_content(self, start: Optional[str] = None, end: Optional[str] = None) -> List[str]:
        """Days that have a live block, ascending."""
        with self.db.read() as conn:
            return self._days_with_content(conn, start, end)

    def _stats(self, conn, days: Sequence[str]) -> Dict[str, Dict[str, Any]]:
        out = {d: {"notes": 0, "opened": 0, "closed": 0, "first_line": ""} for d in days}
        by_day: Dict[str, list] = {}
        for r in self._live_rows(conn, days):
            by_day.setdefault(r["day"], []).append(r)
        for day, rows in by_day.items():
            for r in _document_order(rows):
                if _non_empty(r["body"]):
                    out[day]["notes"] += 1
                    if not out[day]["first_line"]:
                        out[day]["first_line"] = parse.display_text(r["body"])
        for column, key in (("opened_on", "opened"), ("closed_on", "closed")):
            for chunk in _chunks(days):
                sql = (f"SELECT t.{column}, COUNT(*) FROM tasks t JOIN blocks b ON b.id = t.block_id"
                       f" WHERE b.deleted_at IS NULL AND t.{column} IN ({_marks(len(chunk))}) GROUP BY t.{column}")
                for r in conn.execute(sql, chunk):
                    out[r[0]][key] = r[1]
        return out

    def day_stats(self, day: str) -> Dict[str, Any]:
        """notes = live non-empty blocks; first_line = display text of the first one; tasks opened and closed."""
        day = check_day(day)
        with self.db.read() as conn:
            return self._stats(conn, [day])[day]

    def history_month(self, month: str) -> Dict[str, Any]:
        m = _MONTH_RE.fullmatch(str(month or "").strip())
        if not m or not 1 <= int(m.group(2)) <= 12:
            raise ValueError("Month must look like 2026-11")
        month = m.group(0)
        start, end = month + "-01", month + "-31"
        with self.db.read() as conn:
            days = set(self._days_with_content(conn, start, end))
            # a day whose only activity is a task closed from the Radar still counts (SPEC 2.1, 7.4)
            days |= {r[0] for r in conn.execute(
                "SELECT DISTINCT t.closed_on FROM tasks t JOIN blocks b ON b.id = t.block_id"
                " WHERE b.deleted_at IS NULL AND t.closed_on >= ? AND t.closed_on <= ?", (start, end))}
            days = sorted(days)
            stats = self._stats(conn, days)
        return {"month": month, "days": [{"date": d, **stats[d]} for d in days]}

    # -- deleted blocks -------------------------------------------------------

    def recently_deleted(self) -> List[Dict[str, Any]]:
        """Blocks deleted within the last 30 days, newest first (blank blocks left out)."""
        cutoff = (dates.now() - timedelta(days=KEEP_DELETED_DAYS)).isoformat(timespec="microseconds")
        rows = self.db.all("SELECT id, day, body, kind, deleted_at FROM blocks WHERE deleted_at IS NOT NULL"
                           " AND deleted_at >= ? ORDER BY deleted_at DESC", (cutoff,))
        return [{"id": r["id"], "day": r["day"], "text": parse.display_text(r["body"]) or collapse_ws(r["body"]),
                 "kind": r["kind"], "deleted_at": r["deleted_at"]} for r in rows if _non_empty(r["body"])]

    def restore_block(self, block_id: str) -> Dict[str, Any]:
        """Undelete in place. A missing or deleted parent makes it top level at the end of its day.

        A block that was private when it was deleted (through a parent or a task that is now
        gone, too) comes back private.
        """
        change = Change()
        with self.db.tx() as conn:
            row = conn.execute("SELECT * FROM blocks WHERE id=?", (block_id,)).fetchone()
            if row is None:
                raise LookupError("Block not found")
            if row["deleted_at"] is not None:
                parent_ok = row["parent_id"] is None or conn.execute(
                    "SELECT 1 FROM blocks WHERE id=? AND day=? AND deleted_at IS NULL",
                    (row["parent_id"], row["day"])).fetchone() is not None
                parent = row["parent_id"] if parent_ok else None
                position = row["position"] if parent_ok else self._end_position(conn, row["day"], None)
                conn.execute("UPDATE blocks SET parent_id=?, position=?, deleted_at=NULL, updated_at=?,"
                             " updated_by='system' WHERE id=?",
                             (parent, position, _stamp_after(row["updated_at"]), block_id))
                change = self._recompute(conn, {row["day"]}, {block_id}, {block_id})
                if row["private"] or row["eff_private"]:
                    lost = self._keep_private(conn, [block_id])
                    if lost:
                        change.merge(self._recompute(conn, {row["day"]}, lost))
        self._publish(change)
        return self.get_block(block_id)

    def purge_deleted(self, older_than_days: int = KEEP_DELETED_DAYS) -> int:
        """Remove blocks deleted more than older_than_days ago. Returns how many.

        Skipped (and logged) when the clock looks wrong (_clock_doubt); otherwise the setting last_purge_at
        records when it ran."""
        now = dates.now()
        doubt = self._clock_doubt(now)
        if doubt:
            log.warning("purge skipped: %s", doubt)
            return 0
        self.ctx.settings.set("last_purge_at", now.isoformat(timespec="microseconds"))
        cutoff = (now - timedelta(days=int(older_than_days))).isoformat(timespec="microseconds")
        change = Change()
        with self.db.tx() as conn:
            rows = conn.execute("SELECT id, eff_private FROM blocks WHERE deleted_at IS NOT NULL AND deleted_at < ?",
                                (cutoff,)).fetchall()
            ids = [r["id"] for r in rows]
            if not ids:
                return 0
            private_ids = {r["id"] for r in rows if r["eff_private"]}
            gone, written = set(ids), set()
            for chunk in _chunks(ids):
                refs = conn.execute(f"SELECT id, task_ref, updated_at FROM blocks"
                                    f" WHERE task_ref IN ({_marks(len(chunk))}) AND deleted_at IS NULL",
                                    chunk).fetchall()
                for r in refs:
                    if r["id"] in gone:
                        continue
                    written.add(r["id"])
                    if r["task_ref"] in private_ids:
                        # updates to a private task stay private once the task is gone
                        conn.execute("UPDATE blocks SET private=1, updated_at=?, updated_by='system' WHERE id=?",
                                     (_stamp_after(r["updated_at"]), r["id"]))
                hidden = [i for i in chunk if i in private_ids]
                if hidden:
                    # deleted updates too, so a restore after the purge brings them back private
                    conn.execute(f"UPDATE blocks SET private=1 WHERE deleted_at IS NOT NULL"
                                 f" AND task_ref IN ({_marks(len(hidden))})", hidden)
                conn.execute(f"UPDATE blocks SET parent_id=NULL WHERE parent_id IN ({_marks(len(chunk))})"
                             " AND deleted_at IS NULL", chunk)
            search.remove_blocks(conn, ids)
            for chunk in _chunks(ids):
                conn.execute(f"DELETE FROM blocks WHERE id IN ({_marks(len(chunk))})", chunk)
            if written:
                days = {r["day"] for r in self._rows_by_ids(conn, written).values()}
                change = self._recompute(conn, days, written)
        self._publish(change)
        log.info("purged %d deleted blocks", len(ids))
        return len(ids)

    def _clock_doubt(self, now: datetime) -> Optional[str]:
        """Why the clock cannot be trusted for a purge, or None: now is earlier than the last purge, or more
        than CLOCK_JUMP_DAYS after the newest updated_at of any block."""
        last = dates.parse_iso_datetime(self.ctx.settings.get("last_purge_at"))
        if last is not None and now < last:
            return (f"the clock says {dates.fmt_datetime(now)}, earlier than the last purge"
                    f" ({dates.fmt_datetime(last)})")
        newest = dates.parse_iso_datetime(self.db.scalar("SELECT MAX(updated_at) FROM blocks"))
        if newest is not None and now > newest + timedelta(days=CLOCK_JUMP_DAYS):
            return (f"the clock says {dates.fmt_datetime(now)}, more than {CLOCK_JUMP_DAYS} days after the last"
                    f" change to a line ({dates.fmt_datetime(newest)})")
        return None

    # -- maintenance: token rewrites, people links ------------------------------

    def _token_candidates(self, conn, names: Iterable[str], marker: str, live_only: bool) -> list:
        """Blocks whose body may hold a token for any of names (callers confirm by parsing)."""
        needles = set()
        for n in names:
            words = re.findall(r"[A-Za-z0-9]+", n or "")
            needles.add(max(words, key=len) if words else marker)
        if not needles:
            return []
        clause = " OR ".join("body LIKE ?" for _ in needles)
        sql = f"SELECT id, day, body, deleted_at, updated_at FROM blocks WHERE body LIKE ? AND ({clause})"
        if live_only:
            sql += " AND deleted_at IS NULL"
        return conn.execute(sql, ["%" + marker + "%"] + ["%" + w + "%" for w in sorted(needles)]).fetchall()

    def days_with_token_in(self, conn, names: Iterable[str]) -> Set[str]:
        """days_with_token inside an open transaction."""
        names = [n for n in names if n and name_key(n)]
        keys = {name_key(n) for n in names}
        out: Set[str] = set()
        if not keys:
            return out
        for r in self._token_candidates(conn, names, "@", live_only=True):
            for tok in parse.parse_block(r["body"]).tokens:
                value = tok.value
                if tok.type == "category" and (name_key(value) in keys or (
                        value.lower().endswith("'s") and name_key(value[:-2]) in keys)):
                    out.add(r["day"])
                    break
        return out

    def days_with_token(self, names: Iterable[str]) -> Set[str]:
        """Days whose live bodies hold a category token for any of names (case-insensitive)."""
        with self.db.read() as conn:
            return self.days_with_token_in(conn, list(names))

    def rewrite_category_bodies(self, conn, old_names: Iterable[str], new_name: str) -> Set[str]:
        """Rewrite category tokens for old_names to new_name in every stored body (live and deleted).

        Runs inside an open transaction; returns the ids written. No recompute, no publish.
        """
        old_names = [n for n in old_names if n and name_key(n)]
        written: Set[str] = set()
        for r in self._token_candidates(conn, old_names, "@", live_only=False):
            body = parse.rewrite_category_tokens(r["body"], old_names, new_name)
            if body != r["body"]:
                conn.execute("UPDATE blocks SET body=?, updated_at=?, updated_by='system' WHERE id=?",
                             (body, _stamp_after(r["updated_at"]), r["id"]))
                written.add(r["id"])
        return written

    def live_written(self, conn, ids: Iterable[str]) -> Tuple[Set[str], Set[str]]:
        """(live ids, their days) among ids."""
        rows = [r for r in self._rows_by_ids(conn, ids).values() if r["deleted_at"] is None]
        return {r["id"] for r in rows}, {r["day"] for r in rows}

    def rewrite_category_tokens(self, old_names: Iterable[str], new_name: str) -> Set[str]:
        """Rewrite category tokens everywhere; returns the days changed (live blocks)."""
        if not new_name:
            raise ValueError("A new name is needed")
        with self.db.tx() as conn:
            written = self.rewrite_category_bodies(conn, list(old_names), new_name)
            live, days = self.live_written(conn, written)
            change = self._recompute(conn, days, live) if live else Change()
        self._publish(change)
        return days

    def rewrite_wait_tokens(self, old_name: str, new_name: str) -> Set[str]:
        """Rewrite wait tokens naming old_name; the wait keeps its waiting_since. Returns days changed."""
        if not old_name or not new_name:
            raise ValueError("Both names are needed")
        with self.db.tx() as conn:
            written: Set[str] = set()
            for r in self._token_candidates(conn, [old_name], "wait:", live_only=False):
                body = parse.rewrite_wait_tokens(r["body"], old_name, new_name)
                if body != r["body"]:
                    conn.execute("UPDATE blocks SET body=?, updated_at=?, updated_by='system' WHERE id=?",
                                 (body, _stamp_after(r["updated_at"]), r["id"]))
                    written.add(r["id"])
            key = name_key(old_name)
            for t in conn.execute("SELECT block_id, waiting_name FROM tasks WHERE waiting_name IS NOT NULL").fetchall():
                if name_key(t["waiting_name"]) == key:
                    conn.execute("UPDATE tasks SET waiting_name=? WHERE block_id=?", (new_name, t["block_id"]))
            live, days = self.live_written(conn, written)
            change = self._recompute(conn, days, live) if live else Change()
        self._publish(change)
        return days

    def relink_waiting(self) -> None:
        """Re-resolve tasks.waiting_on from waiting_name (people names, case-insensitive)."""
        with self.db.tx() as conn:
            rows = conn.execute(
                "SELECT t.block_id, t.waiting_on,"
                " (SELECT p.id FROM people p WHERE p.name = t.waiting_name COLLATE NOCASE) AS person_id"
                " FROM tasks t").fetchall()
            changed = [r for r in rows if r["waiting_on"] != r["person_id"]]
            for r in changed:
                conn.execute("UPDATE tasks SET waiting_on=? WHERE block_id=?", (r["person_id"], r["block_id"]))
        if changed:
            self._publish(Change(tasks=True))
