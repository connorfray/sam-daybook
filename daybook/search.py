"""Full-text search (SPEC section 7.6, CONTRACTS section 6).

One FTS5 table, search_fts(kind, ref, day, text):
    kind 'block'     ref = block id, day = block day, text = parse.search_text(body)
    kind 'category'  ref = category id, text = name and aliases
    kind 'person'    ref = person id, text = name, role, org, email

Rows carry fixed rowids so they can be replaced without scanning the table:
blocks use 60 bits of sha1(block id) (positive), categories use -id, people use
-(PERSON_ROWID_BASE + id).

User input never reaches FTS5 raw: fts_query() quotes every term, so input like
PO-1234, due:fri, a lone double quote, *, OR, or NEAR( is plain text, and search()
never raises.
"""
from __future__ import annotations

import hashlib
import html
import json
import logging
import re
import time
from typing import Any, Dict, Iterable, List, Optional

from . import parse
from .dates import parse_iso

log = logging.getLogger("daybook.search")

PERSON_ROWID_BASE = 10 ** 12
MAX_LIMIT = 200
MAX_TERMS = 12                  # a pasted paragraph is searched by its first terms only
LONG_TEXT = 20000               # longer rows get a snippet cut in Python (snippet() grows with the square)
SNIPPET = "snippet(search_fts, 3, char(2), char(3), '...', 12)"
SNIPPET_CHARS = 90              # Python snippets: about this much text either side of the first hit
_CHUNK = 500


# ---------------------------------------------------------------------------
# Index upkeep
# ---------------------------------------------------------------------------

def block_rowid(block_id: str) -> int:
    """Stable FTS rowid for a block id (positive; categories and people use negative rowids)."""
    return int(hashlib.sha1(str(block_id).encode("utf-8")).hexdigest()[:15], 16) + 1


def category_rowid(cat_id: Any) -> int:
    return -int(cat_id)


def person_rowid(person_id: Any) -> int:
    return -(PERSON_ROWID_BASE + int(person_id))


def _get(row: Any, key: str, default: Any = None) -> Any:
    try:
        value = row[key]
    except (KeyError, IndexError):
        return default
    return default if value is None else value


def index_blocks(conn, rows: Iterable[Any]) -> None:
    """(Re)index blocks. rows have id, day, body, deleted_at; deleted rows are removed instead."""
    rows = list(rows)
    conn.executemany("DELETE FROM search_fts WHERE rowid=?", [(block_rowid(_get(r, "id")),) for r in rows])
    fresh = []
    for r in rows:
        if _get(r, "deleted_at"):
            continue
        text = parse.search_text(_get(r, "body", ""))
        if text:
            fresh.append((block_rowid(r["id"]), "block", str(r["id"]), _get(r, "day", ""), text))
    conn.executemany("INSERT INTO search_fts(rowid, kind, ref, day, text) VALUES(?,?,?,?,?)", fresh)


def remove_blocks(conn, ids: Iterable[str]) -> None:
    conn.executemany("DELETE FROM search_fts WHERE rowid=?", [(block_rowid(i),) for i in ids])


def _aliases(value: Any) -> List[str]:
    if isinstance(value, (list, tuple)):
        return [str(a) for a in value]
    try:
        loaded = json.loads(value or "[]")
    except (TypeError, ValueError):
        return []
    return [str(a) for a in loaded] if isinstance(loaded, list) else []


def index_category(conn, row: Any) -> None:
    """row has id, name, aliases (JSON text or list)."""
    rowid = category_rowid(row["id"])
    conn.execute("DELETE FROM search_fts WHERE rowid=?", (rowid,))
    text = " ".join([_get(row, "name", "")] + _aliases(_get(row, "aliases"))).strip()
    if text:
        conn.execute("INSERT INTO search_fts(rowid, kind, ref, day, text) VALUES(?,?,?,?,?)",
                     (rowid, "category", str(row["id"]), "", text))


def remove_category(conn, cat_id: Any) -> None:
    conn.execute("DELETE FROM search_fts WHERE rowid=?", (category_rowid(cat_id),))


def index_person(conn, row: Any) -> None:
    """row has id, name, role, org, email."""
    rowid = person_rowid(row["id"])
    conn.execute("DELETE FROM search_fts WHERE rowid=?", (rowid,))
    text = " ".join(str(_get(row, k, "")) for k in ("name", "role", "org", "email") if _get(row, k)).strip()
    if text:
        conn.execute("INSERT INTO search_fts(rowid, kind, ref, day, text) VALUES(?,?,?,?,?)",
                     (rowid, "person", str(row["id"]), "", text))


def remove_person(conn, person_id: Any) -> None:
    conn.execute("DELETE FROM search_fts WHERE rowid=?", (person_rowid(person_id),))


def rebuild(conn) -> None:
    """Drop and rebuild every FTS row (live blocks, categories, people)."""
    conn.execute("DELETE FROM search_fts")
    index_blocks(conn, conn.execute("SELECT id, day, body, deleted_at FROM blocks WHERE deleted_at IS NULL"))
    for row in conn.execute("SELECT id, name, aliases FROM categories").fetchall():
        index_category(conn, row)
    for row in conn.execute("SELECT id, name, role, org, email FROM people").fetchall():
        index_person(conn, row)


# ---------------------------------------------------------------------------
# Query building
# ---------------------------------------------------------------------------

def _has_word(text: str) -> bool:
    return any(ch.isalnum() for ch in text)


def _segments(q: Any) -> List[tuple]:
    """(is_phrase, text) pieces of the user's text: balanced "double-quoted" segments are phrases.

    NUL characters count as spaces: FTS5 reads a query string only up to a NUL.
    """
    s = ("" if q is None else str(q)).replace("\x00", " ")
    segments = []
    pos = 0
    while pos < len(s):
        start = s.find('"', pos)
        end = s.find('"', start + 1) if start >= 0 else -1
        if start < 0 or end < 0:        # no quote left, or an unmatched one: the rest is plain terms
            segments.append((False, s[pos:]))
            break
        segments.append((False, s[pos:start]))
        segments.append((True, s[start + 1:end]))
        pos = end + 1
    return segments


def _terms(q: Any) -> List[tuple]:
    """(text, is_phrase) of the first MAX_TERMS searchable terms and phrases."""
    out: List[tuple] = []
    for is_phrase, text in _segments(q):
        pieces = [" ".join(text.split())] if is_phrase else text.split()
        for piece in pieces:
            if len(out) >= MAX_TERMS:
                return out
            if _has_word(piece):
                out.append((piece, is_phrase))
    return out


def fts_query(q: Any) -> Optional[str]:
    """User text -> safe FTS5 query, or None when nothing searchable is left.

    Balanced "double-quoted" segments become one phrase; every other whitespace
    separated term is quoted on its own with a trailing * ("PO-1234"*). Inner quotes
    are doubled. Terms with no letters or digits are dropped. The work stays bounded
    (SPEC 7.6, under 200 ms): only the first MAX_TERMS terms count, so a pasted
    paragraph is not a thousand-term query, and a one-letter term matches that word
    only instead of every word starting with the letter.
    """
    parts = []
    for text, is_phrase in _terms(q):
        if is_phrase:
            parts.append('"' + text + '"')
        else:
            short = sum(ch.isalnum() for ch in text) <= 1
            parts.append('"' + text.replace('"', '""') + '"' + ("" if short else "*"))
    return " ".join(parts) or None


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------

def _marks(n: int) -> str:
    return ",".join("?" * n)


def _chunks(items: List[Any]) -> Iterable[List[Any]]:
    for i in range(0, len(items), _CHUNK):
        yield items[i:i + _CHUNK]


def _mark(snippet: Optional[str]) -> str:
    """HTML-escape a snippet, then turn the \\x02 / \\x03 markers into <mark> tags."""
    return html.escape(snippet or "", quote=True).replace("\x02", "<mark>").replace("\x03", "</mark>")


def _int_or_none(value: Any) -> Optional[int]:
    try:
        return int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _iso_or_none(value: Any) -> Optional[str]:
    d = parse_iso(value) if value else None
    return d.isoformat() if d else None


def _term_pattern(terms: List[tuple]) -> Optional["re.Pattern[str]"]:
    """A regex finding the query's terms in plain text, close to how FTS5 matched them."""
    alternatives = []
    for text, is_phrase in terms:
        words = re.findall(r"\w+", text)
        if not words:
            continue
        joined = r"\W+".join(re.escape(w) for w in words)
        short = not is_phrase and sum(ch.isalnum() for ch in text) <= 1
        tail = r"(?!\w)" if is_phrase or short else r"\w*"
        alternatives.append(r"(?<!\w)" + joined + tail)
    return re.compile("|".join(alternatives), re.IGNORECASE) if alternatives else None


def _cut_snippet(text: str, terms: List[tuple]) -> str:
    """snippet() for a very long row: a window of text around the first hit, hits marked."""
    text = text or ""
    pattern = _term_pattern(terms)
    first = pattern.search(text) if pattern else None
    hit_start, hit_end = (first.start(), first.end()) if first else (0, 0)
    start, end = max(0, hit_start - SNIPPET_CHARS), min(len(text), hit_end + SNIPPET_CHARS)
    if start > 0:                                   # whole words only
        space = text.find(" ", start, hit_start)
        start = space + 1 if space >= 0 else start
    if end < len(text):
        space = text.rfind(" ", hit_end, end)
        end = space if space >= 0 else end
    window = text[start:end]
    out, pos = [], 0
    for m in (pattern.finditer(window) if pattern else ()):
        out += [window[pos:m.start()], "\x02", m.group(0), "\x03"]
        pos = m.end()
    out.append(window[pos:])
    return ("..." if start > 0 else "") + "".join(out) + ("..." if end < len(text) else "")


def _snippets(conn, match: str, fts_rowids: List[int], terms: Optional[List[tuple]] = None) -> Dict[int, str]:
    """Snippets for chosen rows. '+rowid' keeps FTS5 from re-running the MATCH once per id.

    snippet() takes time that grows with the square of a row's length (about 250 ms for
    one 200 KB pasted block), so rows longer than LONG_TEXT get a window cut in Python.
    """
    out: Dict[int, str] = {}
    long_rows: List[int] = []
    for chunk in _chunks(fts_rowids):
        for r in conn.execute(f"SELECT rowid, length(text) FROM search_fts WHERE rowid IN ({_marks(len(chunk))})",
                              chunk):
            if (r[1] or 0) > LONG_TEXT:
                long_rows.append(r[0])
    skip = set(long_rows)
    short = [i for i in fts_rowids if i not in skip]
    for chunk in _chunks(short):
        sql = f"SELECT rowid, {SNIPPET} FROM search_fts WHERE search_fts MATCH ? AND +rowid IN ({_marks(len(chunk))})"
        for r in conn.execute(sql, [match] + chunk):
            out[r[0]] = _mark(r[1])
    for chunk in _chunks(long_rows):
        for r in conn.execute(f"SELECT rowid, text FROM search_fts WHERE rowid IN ({_marks(len(chunk))})", chunk):
            out[r[0]] = _mark(_cut_snippet(r[1], terms or []))
    return out


def _document_keys(conn, ids: List[str]) -> Dict[str, tuple]:
    """block id -> its place in the day's outline: the (position, created_at, id) chain from
    its top-level ancestor down, so sorting by it gives parents before children and
    siblings by position, as store._document_order does."""
    cache: Dict[str, Any] = {}

    def row(bid: str) -> Any:
        if bid not in cache:
            cache[bid] = conn.execute("SELECT id, day, parent_id, position, created_at, deleted_at FROM blocks"
                                      " WHERE id=?", (bid,)).fetchone()
        return cache[bid]

    keys: Dict[str, tuple] = {}
    for bid in ids:
        chain, seen, cur = [], set(), row(bid)
        day = cur["day"] if cur is not None else None
        while cur is not None and cur["id"] not in seen:
            seen.add(cur["id"])
            chain.append((float(cur["position"]), cur["created_at"] or "", cur["id"]))
            parent = row(cur["parent_id"]) if cur["parent_id"] else None
            # a deleted parent, or one on another day, makes the block a root (as in the store)
            cur = parent if parent is not None and parent["deleted_at"] is None and parent["day"] == day else None
        keys[bid] = tuple(reversed(chain))
    return keys


def _block_hits(conn, match: str, *, tasks: bool, category_id: Optional[int], date_from: Optional[str],
                date_to: Optional[str], open_only: bool, limit: int) -> List[Dict[str, Any]]:
    """Matching live blocks (task blocks, or the rest), newest day first.

    Candidates come from the FTS table alone (block rowids are positive; the tasks
    primary key tells task blocks apart), so only the rows kept are joined to blocks.
    """
    task_test = "EXISTS (SELECT 1 FROM tasks t WHERE t.block_id = search_fts.ref{})"
    where = ["search_fts MATCH ?", "search_fts.rowid > 0", "search_fts.kind = 'block'",
             task_test.format(" AND t.status = 'open'" if open_only else "") if tasks
             else "NOT " + task_test.format("")]
    params: List[Any] = [match]
    if date_from:
        where.append("search_fts.day >= ?")
        params.append(date_from)
    if date_to:
        where.append("search_fts.day <= ?")
        params.append(date_to)
    if category_id is not None:
        where.append("EXISTS (SELECT 1 FROM block_categories bc WHERE bc.block_id = search_fts.ref"
                     " AND bc.category_id = ?)")
        params.append(category_id)
    sql = (f"SELECT search_fts.rowid AS fid, search_fts.ref AS id FROM search_fts WHERE {' AND '.join(where)}"
           f" ORDER BY search_fts.day DESC, search_fts.rowid LIMIT ?")
    hits = conn.execute(sql, params + [limit]).fetchall()
    rows: Dict[str, Any] = {}
    ids = [h["id"] for h in hits]
    for chunk in _chunks(ids):
        sql = (f"SELECT id, day, kind, eff_private, position FROM blocks WHERE id IN ({_marks(len(chunk))})"
               f" AND deleted_at IS NULL")
        for r in conn.execute(sql, chunk):
            rows[r["id"]] = r
    out = [{"fid": h["fid"], "id": h["id"], "day": rows[h["id"]]["day"], "kind": rows[h["id"]]["kind"],
            "eff_private": rows[h["id"]]["eff_private"], "position": rows[h["id"]]["position"]}
           for h in hits if h["id"] in rows]
    keys = _document_keys(conn, [r["id"] for r in out])
    out.sort(key=lambda r: keys[r["id"]])
    out.sort(key=lambda r: r["day"], reverse=True)      # newest day first, then document order
    return out


def _block_categories(conn, ids: List[str]) -> Dict[str, List[int]]:
    """block id -> category ids, explicit first."""
    out: Dict[str, List[int]] = {}
    for chunk in _chunks(ids):
        sql = (f"SELECT block_id, category_id FROM block_categories WHERE block_id IN ({_marks(len(chunk))})"
               f" ORDER BY inherited, rowid")
        for r in conn.execute(sql, chunk):
            out.setdefault(r[0], []).append(r[1])
    return out


def search(ctx, q: Any, *, category_id: Any = None, date_from: Any = None, date_to: Any = None,
           open_only: bool = False, limit: Any = 50) -> Dict[str, Any]:
    """Grouped results: notes (not task blocks), tasks, categories, people. Never raises.

    Filters (category, date range, open tasks only) apply to notes and tasks; open_only
    leaves notes out.
    """
    started = time.perf_counter()
    text = "" if q is None else str(q)
    result: Dict[str, Any] = {"q": text, "took_ms": 0.0, "notes": [], "tasks": [], "categories": [], "people": []}
    try:
        match = fts_query(text)
        if match:
            n = max(1, min(MAX_LIMIT, _int_or_none(limit) or 50))
            filters = {"category_id": _int_or_none(category_id), "date_from": _iso_or_none(date_from),
                       "date_to": _iso_or_none(date_to), "open_only": bool(open_only), "limit": n}
            with ctx.db.read() as conn:
                notes = [] if open_only else _block_hits(conn, match, tasks=False, **filters)
                task_hits = _block_hits(conn, match, tasks=True, **filters)
                snips = _snippets(conn, match, [r["fid"] for r in notes] + [r["fid"] for r in task_hits],
                                  _terms(text))
                cats = _block_categories(conn, [r["id"] for r in notes])
                # rowid ranges let FTS5 skip block rows without reading them
                cat_rows = conn.execute(
                    "SELECT c.* FROM search_fts JOIN categories c ON c.id = CAST(search_fts.ref AS INTEGER)"
                    " WHERE search_fts MATCH ? AND search_fts.rowid < 0 AND search_fts.rowid > ?"
                    " AND search_fts.kind = 'category' ORDER BY c.name COLLATE NOCASE LIMIT 20",
                    (match, -PERSON_ROWID_BASE)).fetchall()
                people_rows = conn.execute(
                    "SELECT p.* FROM search_fts JOIN people p ON p.id = CAST(search_fts.ref AS INTEGER)"
                    " WHERE search_fts MATCH ? AND search_fts.rowid <= ? AND search_fts.kind = 'person'"
                    " ORDER BY p.active DESC, p.name COLLATE NOCASE LIMIT 20",
                    (match, -PERSON_ROWID_BASE)).fetchall()
            result["notes"] = [{"block_id": r["id"], "day": r["day"], "kind": r["kind"],
                                "snippet": snips.get(r["fid"], ""),
                                "categories": cats.get(r["id"], []),
                                "eff_private": bool(r["eff_private"])} for r in notes]
            if task_hits:
                ids = [r["id"] for r in task_hits]
                by_id = {t["id"]: t for t in ctx.store.tasks_where(f"t.block_id IN ({_marks(len(ids))})", ids)}
                found = [dict(by_id[r["id"]], snippet=snips.get(r["fid"], "")) for r in task_hits if r["id"] in by_id]
                result["tasks"] = sorted(found, key=lambda t: t["status"] != "open")
            from .categories import category_dict
            from .people import person_dict           # people.py imports this module; the side reads as it answers
            result["categories"] = [category_dict(r) for r in cat_rows]
            result["people"] = [person_dict(r) for r in people_rows]
    except Exception:   # search must never break the page; log and return what is safe
        log.exception("search failed for %r", text)
        result.update(notes=[], tasks=[], categories=[], people=[])
    result["took_ms"] = round((time.perf_counter() - started) * 1000.0, 2)
    return result
