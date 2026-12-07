"""Renewal dates feed, read-only (SPEC section 9, CONTRACTS section 8).

Two sources. Each is copied to the profile temp folder and read from the copy
through xlsx_read.read_workbook_copy; the original is never opened, never held
open, and never written:

    tracker  renewals tracker workbook, sheet "Renewals" (primary)
    matrix   contract matrix, sheet "Deadlines" (secondary)

The tracker may be in SAM Daybook's own format or in SAM Runway's, as is: the
Runway header names and file name pattern are listed once, below
(TRACKER_ALIASES, TRACKER_ALIAS_PATTERNS, TRACKER_GLOBS).

refresh() caches the rows in feed_rows (rows a refresh no longer sees get
active=0) and ties them to categories in feed_links: "auto" rows come from
name and alias matches; manual "link" and "unlink" rows win over auto and
survive refreshes. Date items are built from the cache on every call, so the
done-status list and the source toggles in Settings apply at once. A source
with no file set is not set up: it is read like a source that is turned off
(nothing read, no warning, its cached rows not shown). The only writes are to
the database; no file is written anywhere. Each refresh ends with a
Change(feed=True) that names the categories linked before or after it
(feed_categories), so the jobs rewrite Coming_Up.md and those library files
(their Key dates) in the folder Claude reads; a link set by hand names its
category the same way.
"""
from __future__ import annotations

import fnmatch
import json
import logging
import math
import re
import threading
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from . import dates, parse, xlsx_read
from .events import Change
from .text import collapse_ws, name_key, scrub_dashes

log = logging.getLogger("daybook.feed")

TRACKER_SHEET = "Renewals"
MATRIX_SHEET = "Deadlines"
TRACKER_GLOB = "Renewals_Tracker*.xlsx"                         # SAM Daybook's own file name
RUNWAY_TRACKER_GLOB = "CURRENT*Renewals*Tracker*.xlsx"    # SAM Runway's working sheet
TRACKER_GLOBS = (TRACKER_GLOB, RUNWAY_TRACKER_GLOB)             # either one is a tracker file in a folder

TRACKER_COLUMNS = [
    "Renewal Status", "Quarter Due", "Business Owner", "Title", "Reseller", "PO", "PO Issued?",
    "Start Date", "End Date", "Notice Required for Non-renewal?", "Non-renewal Notice By",
    "Previous $", "Renewal $", "Buyer", "Contract Owner", "Intake Ticket",
    "Notes / Next Steps", "Ticket Updated?",
]
TRACKER_REQUIRED = ("Title", "End Date")
# SAM Runway's tracker is read as is. Every other header it uses is one of TRACKER_COLUMNS already;
# these are the ones it names differently. A column keeps the SAM Daybook name in `fields` whichever
# header the sheet has, and when a sheet has both, the SAM Daybook header is the one read.
TRACKER_ALIASES: Dict[str, Tuple[str, ...]] = {
    "Quarter Due": ("FY Qtr Due",),
    "Business Owner": ("Service Owner",),
    "Buyer": ("Procurement Assignee",),
    "Contract Owner": ("SAM Owner",),
    "Intake Ticket": ("Procurement Case #",),
    "Ticket Updated?": ("Updated in SN?",),
}
# Headers that change from year to year, matched on the header text with its spaces collapsed:
# Runway names the renewal amount after the fiscal year ("FY27 $", "FY2027 $").
TRACKER_ALIAS_PATTERNS: Dict[str, Tuple["re.Pattern[str]", ...]] = {
    "Renewal $": (re.compile(r"FY ?(?:\d{2}|\d{4}) ?\$", re.IGNORECASE),),
}
TRACKER_KEY_COLUMNS = ("Renewal Status", "PO Issued?", "Notice Required for Non-renewal?",
                       "Non-renewal Notice By")   # behavior depends on these
TRACKER_DATES = ("Start Date", "End Date", "Non-renewal Notice By")

MATRIX_COLUMNS = ["vendor", "agreement_id", "deadline_type", "date", "recurrence", "owner", "status", "source_file"]
MATRIX_REQUIRED = ("vendor", "deadline_type", "date", "status")
MATRIX_STATUSES = ("open", "unknown")
MATRIX_SKIP_TYPES = ("termend", "nonrenewalnotice")   # these dates come from the tracker (compared with _loose)

END_LABEL = "Term ends"
NOTICE_LABEL = "Non-renewal notice by"
PO_FLAG = "PO not issued"
NOTICE_NOT_SET_FLAG = "Notice date not set"     # on the End Date item when the notice item has no date
NOT_SET_TEXT = "not set"                        # a Make task body for a notice without a date or text
TASK_LABEL = "Task due"
LINK_ACTIONS = ("link", "unlink", "clear")
ENABLE_KEYS = {"tracker": "feed_tracker_enabled", "matrix": "feed_matrix_enabled"}
PATH_KEYS = {"tracker": "tracker_path", "matrix": "matrix_path"}
EXCEL_EPOCH = date(1899, 12, 30)

Row = Dict[str, Any]
Item = Dict[str, Any]


class SourceFormatError(Exception):
    """The workbook opened but lacks the expected sheet or header row."""


# ---------------------------------------------------------------------------
# Cell values
# ---------------------------------------------------------------------------

def _loose(value: Any) -> str:
    """Matching key for headers and deadline types: 'PO Issued?' -> 'poissued'."""
    return re.sub(r"[^0-9a-z]+", "", str(value or "").casefold())


def _text(value: Any) -> Optional[str]:
    """One-line text with dashes scrubbed (SPEC 14), or None when empty."""
    raw = xlsx_read.cell_text(value)
    if not raw:
        return None
    return scrub_dashes(collapse_ws(raw)) or None


def _value(value: Any) -> Any:
    """JSON-safe field value: numbers stay numbers, everything else becomes text."""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return int(value) if value.is_integer() else value
    return _text(value)


def _date_value(value: Any) -> Optional[str]:
    """ISO date for Excel dates, date serials, and parseable text; anything else keeps its text."""
    if isinstance(value, (int, float)) and not isinstance(value, bool) and 20000 <= value <= 80000:
        return (EXCEL_EPOCH + timedelta(days=int(value))).isoformat()   # date with an unrecognized format
    iso, raw = xlsx_read.cell_date(value)
    return iso or _text(raw)


def _iso(value: Any) -> Optional[str]:
    """value when it is an ISO date string, else None."""
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) and dates.parse_iso(value):
        return value
    return None


def _is_yes(value: Any) -> bool:
    """'Yes', 'Y', 'yes, 60 days' -> True."""
    return re.match(r"y(es)?\b", name_key(str(value or ""))) is not None


def _flag(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().casefold() in ("1", "true", "yes", "on")
    return bool(value)


def _cell(row: Sequence[Any], idx: Optional[int]) -> Any:
    return row[idx] if idx is not None and idx < len(row) else None


# ---------------------------------------------------------------------------
# Workbook readers (run while the copy is open)
# ---------------------------------------------------------------------------

def _sheet(wb, name: str):
    for title in wb.sheetnames:
        if title.strip().casefold() == name.casefold():
            return wb[title]
    raise SourceFormatError(f"sheet {name} not found")


def tracker_alias(header: Any) -> Optional[str]:
    """The tracker column a SAM Runway header stands for ('SAM Owner' -> 'Contract Owner',
    'FY27 $' -> 'Renewal $'), or None when the header is not an alias."""
    key = _loose(header)
    if not key:
        return None
    for column, names in TRACKER_ALIASES.items():
        if any(key == _loose(name) for name in names):
            return column
    text = collapse_ws(str(header))
    for column, patterns in TRACKER_ALIAS_PATTERNS.items():
        if any(rx.fullmatch(text) for rx in patterns):
            return column
    return None


def _find_header(rows: Sequence[Sequence[Any]], columns: Sequence[str], required: Sequence[str],
                 sheet: str, alias: Optional[Callable[[Any], Optional[str]]] = None) -> Tuple[int, Dict[str, int]]:
    """Header row by names within the first 30 rows: (row index, {column: cell index}). alias(cell)
    names the column another header stands for; a column's own header wins over an alias of it."""
    need = [_loose(c) for c in required]
    for i, row in enumerate(rows[:30]):
        found: Dict[str, int] = {}
        aliased: Dict[str, int] = {}
        for j, cell in enumerate(row):
            key = _loose(cell)
            if key and key not in found:
                found[key] = j
            column = alias(cell) if alias and key else None
            if column and _loose(column) not in aliased:
                aliased[_loose(column)] = j
        for key, j in aliased.items():
            found.setdefault(key, j)
        if all(k in found for k in need):
            return i, {c: found[_loose(c)] for c in columns if _loose(c) in found}
    raise SourceFormatError(f"no header row with {', '.join(required)} on sheet {sheet}")


def _fields(raw: Sequence[Any], cols: Dict[str, int], date_cols: Sequence[str]) -> Dict[str, Any]:
    return {col: (_date_value if col in date_cols else _value)(_cell(raw, idx)) for col, idx in cols.items()}


def parse_tracker(wb) -> Tuple[List[Row], List[str]]:
    """Rows of sheet Renewals, plus the key columns the sheet lacks."""
    rows = xlsx_read.sheet_rows(_sheet(wb, TRACKER_SHEET))
    head, cols = _find_header(rows, TRACKER_COLUMNS, TRACKER_REQUIRED, TRACKER_SHEET, tracker_alias)
    out: List[Row] = []
    counts: Dict[str, int] = {}
    for raw in rows[head + 1:]:
        title = _text(_cell(raw, cols["Title"]))
        if not title or _loose(title) == "title":      # blank, section, or repeated header rows
            continue
        fields = _fields(raw, cols, TRACKER_DATES)
        key = name_key(title)
        counts[key] = counts.get(key, 0) + 1
        out.append({"row_key": f"tracker:{key}#{counts[key]}", "source": "tracker", "title": title,
                    "status": _text(fields.get("Renewal Status")), "fields": fields})
    return out, [c for c in TRACKER_KEY_COLUMNS if c not in cols]


def parse_matrix(wb) -> Tuple[List[Row], List[str]]:
    """Open or Unknown rows of sheet Deadlines, except term end and non-renewal notice."""
    rows = xlsx_read.sheet_rows(_sheet(wb, MATRIX_SHEET))
    head, cols = _find_header(rows, MATRIX_COLUMNS, MATRIX_REQUIRED, MATRIX_SHEET)
    out: List[Row] = []
    seen = set()                     # (vendor, key): an exact repeat of a row is listed once
    used: Dict[str, int] = {}
    for raw in rows[head + 1:]:
        fields = _fields(raw, cols, ("date",))
        vendor, dtype, status = (_text(fields.get(k)) for k in ("vendor", "deadline_type", "status"))
        if not vendor or not dtype or (status or "").casefold() not in MATRIX_STATUSES:
            continue
        if _loose(dtype) in MATRIX_SKIP_TYPES:
            continue
        base = f"matrix:{_text(fields.get('agreement_id')) or ''}|{dtype}|{fields.get('date') or ''}"
        if (name_key(vendor), base) in seen:
            continue
        seen.add((name_key(vendor), base))
        # other vendors' rows with the same key (no agreement_id, same type and date) are
        # numbered in sheet order, like tracker keys; a key used once stays as it is
        used[base] = used.get(base, 0) + 1
        row_key = base if used[base] == 1 else f"{base}#{used[base]}"
        out.append({"row_key": row_key, "source": "matrix", "title": vendor, "status": status, "fields": fields})
    return out, []


# ---------------------------------------------------------------------------
# Tracker folder checks (file names only; nothing is opened)
# ---------------------------------------------------------------------------

def _is_tracker_name(name: str) -> bool:
    """A tracker file by its name: SAM Daybook's own pattern or SAM Runway's (TRACKER_GLOBS)."""
    return any(fnmatch.fnmatchcase(name.casefold(), glob.casefold()) for glob in TRACKER_GLOBS)


def _is_conflict_copy(name: str, path: Path) -> bool:
    """OneDrive conflict copy of path: '<stem>-<anything><ext>' or '<stem> (n)<ext>'."""
    stem, ext = re.escape(path.stem.casefold()), re.escape(path.suffix.casefold())
    return re.fullmatch(stem + r"(?:-.+| \(\d+\))" + ext, name.casefold()) is not None


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def tracker_neighbors(path: Path) -> Tuple[List[Path], List[Path]]:
    """Other tracker files beside the configured one: (candidates newest first, conflict copies)."""
    try:
        entries = [p for p in path.parent.iterdir() if p.is_file()]
    except OSError:
        return [], []
    own = path.name.casefold()
    candidates: List[Path] = []
    conflicts: List[Path] = []
    for p in entries:
        if p.name.casefold() == own:
            continue
        if _is_conflict_copy(p.name, path):
            conflicts.append(p)
        elif _is_tracker_name(p.name):
            candidates.append(p)
    candidates.sort(key=lambda p: (_mtime(p), p.name), reverse=True)
    conflicts.sort(key=lambda p: p.name.casefold())
    return candidates, conflicts


def _reason(exc: BaseException) -> str:
    """Short, plain reason for a failed read, and what to do when there is something to do."""
    if isinstance(exc, SourceFormatError):
        return str(exc)
    cause = exc.__cause__ if isinstance(exc, xlsx_read.WorkbookUnavailable) else exc
    if isinstance(cause, PermissionError):
        return "the file is open or still syncing. Click Refresh now in a minute"
    if isinstance(cause, FileNotFoundError) or str(exc).startswith("File not found"):
        return "file not found"
    if isinstance(exc, xlsx_read.WorkbookUnavailable):
        return "the file could not be copied"
    return "the file is not an Excel workbook (.xlsx)"


def _one_of(names: Sequence[str]) -> str:
    """'A', 'A or B', 'A, B, or C': the columns a tracker lacks, read as "has no ... column"."""
    names = list(names)
    return " or ".join(names) if len(names) <= 2 else f"{', '.join(names[:-1])}, or {names[-1]}"


# ---------------------------------------------------------------------------
# Matching (SPEC 9: names and aliases on word boundaries)
# ---------------------------------------------------------------------------

def _match_patterns(conn) -> List[Tuple[str, int, "re.Pattern[str]"]]:
    """(key, category id, pattern) for every category name and every alias of 3+ characters."""
    out = []
    rows = conn.execute(
        "SELECT n.name_key, n.category_id, n.is_alias FROM category_names n "
        "JOIN categories c ON c.id = n.category_id").fetchall()
    for r in rows:
        key = name_key(scrub_dashes(r["name_key"]))     # titles are dash-scrubbed too, so both sides match
        if not key or (r["is_alias"] and len(key) < 3):
            continue
        rx = re.compile(r"(?<![A-Za-z0-9])" + re.escape(key) + r"(?![A-Za-z0-9])")
        out.append((key, int(r["category_id"]), rx))
    return out


def match_categories(title: str, patterns) -> List[int]:
    """Category ids whose name or alias appears in title as a whole word (case-insensitive)."""
    hay = name_key(scrub_dashes(title))
    found: List[int] = []
    for key, cat_id, rx in patterns:
        if cat_id not in found and key in hay and rx.search(hay):
            found.append(cat_id)
    return found


# ---------------------------------------------------------------------------
# Date items
# ---------------------------------------------------------------------------

Spec = Tuple[str, str, Optional[str], Optional[str], List[str]]


def _date_specs(row: Row) -> List[Spec]:
    """(kind, label, date, date_text, flags) for each date a cached row shows (SPEC 9, which dates show).

    Tracker notice item: when the Non-renewal Notice By cell holds a date, or when Notice
    Required is Yes. Yes without a date ("TBD", or an empty cell) still makes the item, with
    date None and date_text the cell text as written ("" when empty), and the End Date item
    gets the flag "Notice date not set". Every dated item has date_text None.
    """
    fields = row["fields"]
    if row["source"] == "matrix":
        kind = _text(fields.get("deadline_type"))
        day = _iso(fields.get("date"))
        return [(kind, kind[:1].upper() + kind[1:], day, None, [])] if kind and day else []
    specs: List[Spec] = []
    notice = _iso(fields.get("Non-renewal Notice By"))
    unset = notice is None and _is_yes(fields.get("Notice Required for Non-renewal?"))
    end = _iso(fields.get("End Date"))
    if end:
        flags = [PO_FLAG] if "PO Issued?" in fields and not _is_yes(fields.get("PO Issued?")) else []
        specs.append(("end", END_LABEL, end, None, flags + ([NOTICE_NOT_SET_FLAG] if unset else [])))
    if notice:
        specs.append(("notice", NOTICE_LABEL, notice, None, []))
    elif unset:
        raw = fields.get("Non-renewal Notice By")
        specs.append(("notice", NOTICE_LABEL, None, "" if raw is None else str(raw), []))
    return specs


def _row_items(row: Row, cat_ids: List[int], link: Optional[str], ref_iso: str,
               source_as_of: Dict[str, Any]) -> List[Item]:
    """The date items of one cached row (_date_specs), each a new dict: past_due relative to ref_iso, link as the
    caller saw it (for one category, or over all of them)."""
    return [{
        "key": f"{row['row_key']}|{kind}", "row_key": row["row_key"], "source": row["source"],
        "kind": kind, "label": label, "date": day, "date_text": day_text, "title": row["title"],
        "category_ids": list(cat_ids), "link": link, "flags": list(flags), "status": row["status"],
        "past_due": day is not None and day < ref_iso, "fields": dict(row["fields"]),
        "as_of": source_as_of.get(row["source"]),
    } for kind, label, day, day_text, flags in _date_specs(row)]


def _item_order(item: Item):
    """Soonest first; items without a date after every dated item."""
    day = item["date"]
    return (day is None, day or "", 0 if item["source"] == "tracker" else 1, item["title"].casefold(), item["key"])


def _unset_text(value: Any) -> str:
    """The words for a notice date that is not set in a Make task body: the cell text ("TBD"), or
    "not set" when the cell is empty or its text would read as a tag, a person, or a due date
    (the task must not get a due date from it)."""
    text = collapse_ws(str(value or ""))
    return text if text and not parse.find_tokens(text) else NOT_SET_TEXT


def _phrase(label: str) -> str:
    """Label inside a sentence: 'Term ends' -> 'term ends'; a leading acronym stays ('PO cut')."""
    first = label.split(" ", 1)[0]
    if len(first) > 1 and first.isupper():
        return label
    return label[:1].lower() + label[1:]


def _coming_from_item(item: Item) -> Dict[str, Any]:
    return {"key": item["key"], "type": "feed", "date": item["date"], "label": item["label"],
            "title": item["title"], "category_ids": list(item["category_ids"]), "flags": list(item["flags"]),
            "past_due": item["past_due"], "source": item["source"], "task_id": None, "feed_key": item["key"]}


# ---------------------------------------------------------------------------
# Feed
# ---------------------------------------------------------------------------

class Feed:
    """Read-only renewal dates feed. The constructor does no I/O."""

    def __init__(self, ctx) -> None:
        self.ctx = ctx
        self._refresh_lock = threading.Lock()

    # -- settings and state ---------------------------------------------------
    def _state(self) -> Dict[str, Any]:
        state = self.ctx.settings.get("feed_state")
        return state if isinstance(state, dict) else {}

    def _enabled(self, source: str) -> bool:
        return _flag(self.ctx.settings.get(ENABLE_KEYS[source]))

    def _path(self, source: str) -> str:
        return str(self.ctx.settings.get(PATH_KEYS[source]) or "").strip()

    def _in_use(self, source: str) -> bool:
        """Turned on in Settings and set up (a file is set). Otherwise nothing is read or warned about."""
        return self._enabled(source) and bool(self._path(source))

    def _done_statuses(self) -> set:
        """Done statuses keyed like the cached Renewal Status (_text: dashes scrubbed), so a
        value pasted from the tracker with an em dash still matches."""
        value = self.ctx.settings.get("feed_done_statuses") or []
        if isinstance(value, str):
            value = re.split(r"[,;\n]", value)
        keys = {name_key(scrub_dashes(collapse_ws(str(v)))) for v in value}
        return {k for k in keys if k}

    # -- refresh --------------------------------------------------------------
    def refresh(self) -> Dict[str, Any]:
        """Re-read the enabled sources that are set up. A failed source keeps its cached rows and its old
        as-of; a source with no file set is skipped without a warning, like one that is turned off. Then a
        Change(feed=True) goes out, so jobs rewrite Coming_Up.md in the folder Claude reads (mirror:coming), with the
        categories linked before or after it, whose library files show their key dates (each skipped when
        unchanged)."""
        with self._refresh_lock:
            before = self._linked()
            result = self._refresh()
            linked = before | self._linked()
        self.ctx.events.publish(Change(feed=True, feed_categories=linked))
        return result

    def _linked(self) -> set:
        """The ids of the categories with a feed_links row (auto, link or unlink)."""
        return {int(r["category_id"]) for r in self.ctx.db.all("SELECT DISTINCT category_id FROM feed_links")}

    def _refresh(self) -> Dict[str, Any]:
        attempt = dates.now_iso()
        sources = {k: dict(v) for k, v in (self._state().get("sources") or {}).items() if isinstance(v, dict)}
        warnings: List[str] = []
        fresh: Dict[str, List[Row]] = {}
        report: Dict[str, Dict[str, Any]] = {}
        candidates: List[str] = []
        enabled_sources: List[str] = []

        for source in ("tracker", "matrix"):
            path = self._path(source)
            prev_as_of = (sources.get(source) or {}).get("as_of")
            info = {"enabled": self._enabled(source), "ok": True, "file": path, "rows": 0,
                    "as_of": prev_as_of, "error": None}
            report[source] = info
            if not info["enabled"] or not path:      # turned off, or not set up: nothing to read or warn about
                continue
            enabled_sources.append(source)
            if source == "tracker":
                rows, problem, notes, candidates = self._load_tracker(path)
            else:
                rows, problem, notes = self._load_matrix(path)
            warnings.extend(notes)
            if rows is None:
                info["ok"], info["error"] = False, scrub_dashes(problem)
                when = f" Showing data as of {dates.fmt_datetime(prev_as_of)}." if prev_as_of else ""
                warnings.append(problem + when)
                continue
            fresh[source] = rows
            info["as_of"] = attempt
            sources[source] = {"as_of": attempt, "file": path}

        warnings = [scrub_dashes(w) for w in warnings]
        stamps = [sources[s]["as_of"] for s in enabled_sources if (sources.get(s) or {}).get("as_of")]
        as_of = min(stamps) if stamps else None     # the oldest data the feed is showing
        with self.ctx.db.tx() as c:
            for source, rows in fresh.items():
                self._replace_rows(c, source, rows, attempt)
            self._rematch(c)
            for source, info in report.items():
                info["rows"] = c.execute("SELECT COUNT(*) FROM feed_rows WHERE source=? AND active=1",
                                         (source,)).fetchone()[0]
            self.ctx.settings.set("feed_state", {
                "as_of": as_of, "last_attempt": attempt, "warnings": warnings,
                "tracker_file": self._path("tracker"), "candidates": candidates, "sources": sources})
        ok = all(info["ok"] for info in report.values())
        log.info("feed refresh: ok=%s tracker=%s rows matrix=%s rows, %d warnings",
                 ok, report["tracker"]["rows"], report["matrix"]["rows"], len(warnings))
        return {"ok": ok, "as_of": as_of, "warnings": warnings,
                "tracker": report["tracker"], "matrix": report["matrix"]}

    def _load_tracker(self, path: str) -> Tuple[Optional[List[Row]], Optional[str], List[str], List[str]]:
        """(rows or None, problem, notes, candidate paths). Never switches to another file.

        Candidates (Settings offers the first as "Newest tracker file in its folder"): every
        tracker file in the folder, newest first, when the configured file is missing; only
        the files newer than it while it exists, so last year's file is never offered. With
        more than one tracker file the configured one is still read (SPEC 9), and the warning
        names the newest file and says the configured one is still in use. path is set (refresh
        skips a tracker that is not set up).
        """
        p = Path(path)
        others, conflicts = tracker_neighbors(p)
        exists = p.is_file()
        own_mtime = _mtime(p) if exists else None
        candidates = [str(o) for o in others if own_mtime is None or _mtime(o) > own_mtime]
        notes: List[str] = []
        if conflicts:
            names = ", ".join(c.name for c in conflicts)
            notes.append(f"Conflict copy of the tracker in its folder ({names})"
                         + (f"; using {p.name}." if exists else "."))
        if not exists:
            problem = (f"Tracker file not found: {p.name}. Pick the file in Settings, Paths, or turn the tracker "
                       "off in Settings, Renewal dates.")
            if others:
                problem += (f" A newer file is in the same folder: {others[0].name}. Click Use this file in "
                            "Settings, Renewal dates.")
            return None, problem, notes, candidates
        if len(others) + (1 if _is_tracker_name(p.name) else 0) > 1:
            if candidates:          # newer files, newest first
                notes.append(f"More than one tracker file in its folder. Still using {p.name}; "
                             f"the newest is {Path(candidates[0]).name}.")
            else:
                notes.append(f"More than one tracker file in its folder. Still using {p.name}, the newest.")
        rows, problem, missing = self._read_book(p, parse_tracker, "tracker")
        if missing:
            notes.append(f"The tracker has no {_one_of(missing)} column, so those dates are skipped.")
        return rows, problem, notes, candidates

    def _load_matrix(self, path: str) -> Tuple[Optional[List[Row]], Optional[str], List[str]]:
        """(rows or None, problem, notes) for a set path (refresh skips a matrix that is not set up)."""
        p = Path(path)
        if not p.is_file():
            return None, (f"Contract matrix not found: {p.name}. Pick the file in Settings, Paths, or turn the "
                          "matrix off in Settings, Renewal dates."), []
        rows, problem, _ = self._read_book(p, parse_matrix, "contract matrix")
        return rows, problem, []

    def _read_book(self, path: Path, parser: Callable, what: str) -> Tuple[Optional[List[Row]], Optional[str], List[str]]:
        """Copy-then-read one workbook: (rows, None, missing columns) or (None, problem, [])."""
        try:
            rows, missing = xlsx_read.read_workbook_copy(path, self.ctx.profile.tmp_dir, parser)
            return rows, None, missing
        except Exception as exc:  # any failure keeps the cached rows
            log.warning("feed: could not read the %s at %s: %s", what, path, exc)
            return None, f"Could not read the {what}: {_reason(exc)}.", []

    @staticmethod
    def _replace_rows(c, source: str, rows: List[Row], seen_at: str) -> None:
        c.execute("UPDATE feed_rows SET active=0 WHERE source=?", (source,))
        for r in rows:
            c.execute(
                "INSERT INTO feed_rows(row_key, source, title, fields, status, active, seen_at) "
                "VALUES(?, ?, ?, ?, ?, 1, ?) ON CONFLICT(row_key) DO UPDATE SET source=excluded.source, "
                "title=excluded.title, fields=excluded.fields, status=excluded.status, active=1, "
                "seen_at=excluded.seen_at",
                (r["row_key"], source, r["title"], json.dumps(r["fields"], default=str), r["status"], seen_at))

    # -- links ----------------------------------------------------------------
    def rematch(self) -> None:
        """Recompute auto links (call after category changes). Manual links are kept."""
        with self.ctx.db.tx() as c:
            self._rematch(c)

    def _rematch(self, c) -> None:
        patterns = _match_patterns(c)
        c.execute("DELETE FROM feed_links WHERE mode='auto'")
        for r in c.execute("SELECT row_key, title FROM feed_rows WHERE active=1").fetchall():
            for cat_id in match_categories(r["title"], patterns):
                c.execute("INSERT OR IGNORE INTO feed_links(row_key, category_id, mode) VALUES(?, ?, 'auto')",
                          (r["row_key"], cat_id))

    def set_link(self, row_key: str, cat_id: int, action: str) -> None:
        """link or unlink a row for a category by hand (wins over auto); clear returns it to auto. A Change names the
        category (feed_categories), so its library file follows its key dates."""
        if action not in LINK_ACTIONS:
            raise ValueError("Link action must be link, unlink, or clear.")
        cat_id = int(cat_id)
        with self.ctx.db.tx() as c:
            if c.execute("SELECT 1 FROM feed_rows WHERE row_key=?", (row_key,)).fetchone() is None:
                raise LookupError(f"Feed row not found: {row_key}")
            if c.execute("SELECT 1 FROM categories WHERE id=?", (cat_id,)).fetchone() is None:
                raise LookupError(f"Category not found: {cat_id}")
            if action == "clear":
                c.execute("DELETE FROM feed_links WHERE row_key=? AND category_id=?", (row_key, cat_id))
                self._rematch(c)
            else:
                c.execute("INSERT INTO feed_links(row_key, category_id, mode) VALUES(?, ?, ?) "
                          "ON CONFLICT(row_key, category_id) DO UPDATE SET mode=excluded.mode",
                          (row_key, cat_id, action))
        self.ctx.events.publish(Change(feed_categories={cat_id}))

    def _links(self) -> Dict[str, List[Tuple[int, str]]]:
        """row_key -> [(category id, mode)]: manual links first, then vendors, then by name."""
        rows = self.ctx.db.all(
            "SELECT l.row_key, l.category_id, l.mode, c.kind, c.name FROM feed_links l "
            "JOIN categories c ON c.id = l.category_id")
        rows = sorted(rows, key=lambda r: (r["mode"] != "link", r["kind"] != "vendor", name_key(r["name"]),
                                           r["category_id"]))
        out: Dict[str, List[Tuple[int, str]]] = {}
        for r in rows:
            out.setdefault(r["row_key"], []).append((int(r["category_id"]), r["mode"]))
        return out

    # -- reading --------------------------------------------------------------
    def _rows(self) -> List[Row]:
        """Active cached rows of the enabled sources that are set up (a path cleared in Settings hides its
        rows at once, like the toggle); tracker rows with a done status are hidden."""
        enabled = [s for s in ("tracker", "matrix") if self._in_use(s)]
        if not enabled:
            return []
        done = self._done_statuses()
        marks = ", ".join("?" * len(enabled))
        out: List[Row] = []
        for r in self.ctx.db.all(
                f"SELECT row_key, source, title, fields, status FROM feed_rows "
                f"WHERE active=1 AND source IN ({marks}) ORDER BY rowid", enabled):
            if r["source"] == "tracker" and name_key(r["status"] or "") in done:
                continue
            out.append({"row_key": r["row_key"], "source": r["source"], "title": r["title"],
                        "status": r["status"], "fields": json.loads(r["fields"])})
        return out

    def _source_as_of(self) -> Dict[str, Any]:
        return {k: (v or {}).get("as_of") for k, v in (self._state().get("sources") or {}).items()}

    def _items(self, ref: date, category_id: Optional[int] = None) -> List[Item]:
        """DateItems soonest first; past_due relative to ref. With category_id, only rows linked to it."""
        source_as_of = self._source_as_of()
        links = self._links()
        ref_iso = ref.isoformat()
        out: List[Item] = []
        for row in self._rows():
            row_links = links.get(row["row_key"], [])
            cat_ids = [cid for cid, mode in row_links if mode != "unlink"]
            if category_id is not None:
                mode = dict(row_links).get(category_id)
                if mode not in ("auto", "link"):
                    continue
                link = "manual" if mode == "link" else "auto"
            else:
                link = "manual" if any(m == "link" for _, m in row_links) else ("auto" if cat_ids else None)
            out.extend(_row_items(row, cat_ids, link, ref_iso, source_as_of))
        out.sort(key=_item_order)
        return out

    def items(self) -> List[Item]:
        """Every date item for active rows of the enabled sources, done statuses hidden, soonest first
        (items without a date last)."""
        return self._items(dates.today())

    def upcoming(self, *, days: int = 60, past_days: int = 14, base=None) -> List[Item]:
        """Items dated base..base+days, plus tracker notice items from the past_days before base (past_due).
        Items without a date are never upcoming."""
        base_d = dates.to_date(base) or dates.today()
        start = dates.add_days(base_d, -int(past_days)).isoformat()
        end = dates.add_days(base_d, int(days)).isoformat()
        b = base_d.isoformat()
        return [i for i in self._items(base_d) if i["date"] is not None and (
                b <= i["date"] <= end
                or (i["kind"] == "notice" and i["source"] == "tracker" and start <= i["date"] < b))]

    def coming_up(self, *, days: int = 60, past_days: int = 14) -> Dict[str, Any]:
        """The Coming up strip: upcoming() plus open tasks due in the next `days` days, soonest first."""
        today = dates.today()
        out = [_coming_from_item(i) for i in self.upcoming(days=days, past_days=past_days, base=today)]
        out.extend(self._coming_tasks(today, int(days)))
        out.sort(key=lambda i: (i["date"], 0 if i["type"] == "feed" else 1, i["title"].casefold(), i["key"]))
        state = self._state()
        return {"items": out, "as_of": state.get("as_of"), "warnings": list(state.get("warnings") or [])}

    def _coming_tasks(self, today: date, days: int) -> List[Dict[str, Any]]:
        """Open tasks on live blocks with a due date in [today, today + days]."""
        params = (today.isoformat(), dates.add_days(today, days).isoformat())
        live = ("t.status = 'open' AND b.deleted_at IS NULL AND t.due IS NOT NULL "
                "AND t.due >= ? AND t.due <= ?")
        with self.ctx.db.read() as conn:
            tasks = conn.execute(
                "SELECT t.block_id, t.due, b.body FROM tasks t JOIN blocks b ON b.id = t.block_id "
                f"WHERE {live} ORDER BY t.due, b.day, b.position", params).fetchall()
            cat_rows = conn.execute(
                "SELECT bc.block_id, bc.category_id FROM block_categories bc "
                "JOIN tasks t ON t.block_id = bc.block_id JOIN blocks b ON b.id = bc.block_id "
                f"WHERE {live} ORDER BY bc.inherited, bc.category_id", params).fetchall()
        cats: Dict[str, List[int]] = {}
        for r in cat_rows:
            cats.setdefault(r["block_id"], []).append(int(r["category_id"]))
        return [{"key": "task:" + r["block_id"], "type": "task", "date": r["due"], "label": TASK_LABEL,
                 "title": parse.display_text(r["body"]), "category_ids": cats.get(r["block_id"], []),
                 "flags": [], "past_due": False, "source": "task", "task_id": r["block_id"], "feed_key": None}
                for r in tasks]

    def items_for_category(self, cat_id: int) -> List[Item]:
        """Items of rows linked to the category (auto or manual), all dates, soonest first, then the
        items without a date."""
        return self._items(dates.today(), category_id=int(cat_id))

    def items_by_category(self) -> Dict[int, List[Item]]:
        """{category id: what items_for_category(id) gives} for every category a row is linked to, from one read of
        the cached rows and links: for a write of many library files (Mirror.regenerate), which then costs the rows
        once, not once per category. A category with no linked row is left out (its items are []). Each category gets
        its own dicts, with its own link value; past_due is relative to dates.today(), read once."""
        source_as_of = self._source_as_of()
        links = self._links()
        ref_iso = dates.today().isoformat()
        out: Dict[int, List[Item]] = {}
        for row in self._rows():
            row_links = links.get(row["row_key"], [])
            cat_ids = [cid for cid, mode in row_links if mode != "unlink"]
            for cat_id, mode in dict(row_links).items():
                if mode in ("auto", "link"):
                    link = "manual" if mode == "link" else "auto"
                    out.setdefault(cat_id, []).extend(_row_items(row, cat_ids, link, ref_iso, source_as_of))
        for items in out.values():
            items.sort(key=_item_order)
        return out

    def next_date_map(self, base=None) -> Dict[int, Item]:
        """{category id: soonest item dated on or after base} (an item without a date is never next)."""
        base_d = dates.to_date(base) or dates.today()
        b = base_d.isoformat()
        out: Dict[int, Item] = {}
        for item in self._items(base_d):
            if item["date"] is not None and item["date"] >= b:
                for cat_id in item["category_ids"]:
                    out.setdefault(cat_id, item)
        return out

    def rows(self, q: str = "") -> List[Dict[str, Any]]:
        """Rows for the link and unlink picker; q filters on the title (case-insensitive)."""
        needle = name_key(q or "")
        links = self._links()
        items: Dict[str, List[Item]] = {}
        for item in self.items():
            items.setdefault(item["row_key"], []).append(item)
        out = []
        for row in self._rows():
            if needle and needle not in name_key(row["title"]):
                continue
            out.append({"row_key": row["row_key"], "source": row["source"], "title": row["title"],
                        "status": row["status"], "items": items.get(row["row_key"], []),
                        "links": [{"category_id": cid, "mode": mode} for cid, mode in links.get(row["row_key"], [])]})
        out.sort(key=lambda r: (r["title"].casefold(), r["source"], r["row_key"]))
        return out

    def item_by_key(self, key: str) -> Optional[Item]:
        return next((i for i in self.items() if i["key"] == key), None)

    def make_task_body(self, key: str) -> str:
        """'[ ] {title}: {label} {tag} due:{date}' for Make task; the tag is left out when no category matches.

        An item without a date makes a task with no due date: '[ ] {title}: {label} {date text} {tag}',
        the date text being the cell as written ("TBD") or "not set" (_unset_text).
        """
        item = self.item_by_key(key)
        if item is None:
            raise LookupError(f"Feed date not found: {key}")
        parts = ["[ ]", f"{item['title']}:", _phrase(item["label"])]
        if item["date"] is None:
            parts.append(_unset_text(item.get("date_text")))
        if item["category_ids"]:
            name = self.ctx.db.scalar("SELECT name FROM categories WHERE id=?", (item["category_ids"][0],))
            if name:
                parts.append(parse.format_category_token(name))
        if item["date"] is not None:
            parts.append("due:" + item["date"])
        return " ".join(parts)

    def status(self) -> Dict[str, Any]:
        """Last refresh result for Settings and the Coming up strip. No file access."""
        state = self._state()
        return {"as_of": state.get("as_of"), "last_attempt": state.get("last_attempt"),
                "warnings": list(state.get("warnings") or []),
                "tracker_file": state.get("tracker_file") or self._path("tracker"),
                "tracker_enabled": self._enabled("tracker"), "matrix_enabled": self._enabled("matrix"),
                "candidates": list(state.get("candidates") or [])}
