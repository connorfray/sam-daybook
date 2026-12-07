"""People list (SPEC section 10, CONTRACTS section 7).

People are what wait: tokens point at: the user's own colleagues, vendor contacts, teams,
and mailboxes (AP, Procurement). Names are unique case-insensitively
(text.name_key) and must fit inside a wait:[Name] token (parse.valid_name).

A person's side is Internal (the user's own organization), Vendor, Reseller, or none. Internal
is what new rows store and what every answer gives; the screens show it as the organization
named in Settings (organization_name), or as Internal while none is set (side_label). A row
stored under the other word for the internal side (INTERNAL_ALIAS) is never rewritten: it reads
as Internal, and only a real change of side writes the row again.

Seeding (first run and "Reload people from files") reads two sources and never writes either:

    core md    the first Markdown table under the "## 4." heading of the people
               file (setting people_seed_path, read as text), or the first table
               in the file when it has no such heading
    contacts   sheet Contacts of the contract matrix, read from a temp copy through
               xlsx_read.read_workbook_copy (the original is never opened)

Sources apply in that order. A new name becomes a person. A name that already
exists (case-insensitive) only gets its empty fields filled, and never a locked
one. A field changed by hand is locked (locked_fields), so a refresh never
overwrites a manual edit. A rename is remembered (setting people_former_names),
so a refresh fills the renamed person instead of adding the old name back.
Nobody is ever deleted; people are marked inactive.
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from . import categories, dates, parse, search, xlsx_read
from .events import Change
from .text import collapse_ws, name_key, scrub_dashes

log = logging.getLogger("daybook.people")

INTERNAL = "Internal"                    # the internal side, as new rows store it and every answer gives it
SIDES = (INTERNAL, "Vendor", "Reseller")
# Another word for the internal side: read, and accepted as typed or in a contract matrix's side column, as
# Internal; never written
INTERNAL_ALIAS = "Customer"
SOURCES = ("core_md", "matrix_contacts", "manual", "inline")
FIELDS = ("name", "role", "org", "side", "email", "vendor_category_id", "notes", "active")
FILL_FIELDS = ("role", "org", "side", "email", "vendor_category_id", "notes")   # what a seed may fill
CONTACTS_SHEET = "Contacts"
FORMER_NAMES = "people_former_names"     # internal setting: name_key of a renamed-away name -> person id
MENTION_LIMIT = 200
_CHUNK = 500

_SECTION_4 = re.compile(r"^ {0,3}##[ \t]*4\.")
_TOP_HEADING = re.compile(r"^ {0,3}#{1,2}[ \t]")
_SEPARATOR_CELL = re.compile(r"^:?-+:?$")
_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_BREAK = re.compile(r"<br\s*/?>", re.IGNORECASE)


class NameTaken(ValueError):
    """Another person already has that name (case-insensitive)."""


class _FormatError(Exception):
    """The matrix opened but has no Contacts sheet with a header row."""


# ---------------------------------------------------------------------------
# Rows and dicts
# ---------------------------------------------------------------------------

def _locked(row: Any) -> List[str]:
    try:
        value = json.loads(row["locked_fields"] or "[]")
    except (TypeError, ValueError):
        return []
    return [str(v) for v in value] if isinstance(value, list) else []


def stored_side(value: Any) -> Any:
    """A side as answers give it: a row stored under INTERNAL_ALIAS reads as INTERNAL; any other value as stored."""
    if isinstance(value, str) and value.casefold() == INTERNAL_ALIAS.casefold():
        return INTERNAL
    return value


def side_label(organization: Any) -> str:
    """What the screens call the internal side: the organization named in Settings, its spaces tidied, else
    Internal."""
    return collapse_ws("" if organization is None else str(organization)) or INTERNAL


def person_dict(row: Any) -> Dict[str, Any]:
    """Person shape of CONTRACTS section 5."""
    return {"id": row["id"], "name": row["name"], "role": row["role"], "org": row["org"],
            "side": stored_side(row["side"]), "email": row["email"], "vendor_category_id": row["vendor_category_id"],
            "active": bool(row["active"]), "notes": row["notes"], "source": row["source"],
            "locked_fields": _locked(row)}


def _as_id(value: Any) -> Optional[int]:
    """value as a SQLite integer id, or None (booleans and out-of-range numbers too)."""
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if -(2 ** 63) <= number < 2 ** 63 else None


def _row(conn, pid: Any) -> Any:
    value = _as_id(pid)
    if value is None:
        return None
    return conn.execute("SELECT * FROM people WHERE id=?", (value,)).fetchone()


def _row_by_name(conn, name: Any) -> Any:
    """The person whose name matches (case-insensitive, whitespace collapsed), or None."""
    key = name_key("" if name is None else str(name))
    if not key:
        return None
    for row in conn.execute("SELECT * FROM people").fetchall():
        if name_key(row["name"]) == key:
            return row
    return None


def list_people(ctx) -> List[Dict[str, Any]]:
    """Everyone: active people first, then by name."""
    rows = ctx.db.all("SELECT * FROM people")
    rows.sort(key=lambda r: (not r["active"], name_key(r["name"]), r["id"]))
    return [person_dict(r) for r in rows]


def get_person(ctx, pid: Any) -> Optional[Dict[str, Any]]:
    with ctx.db.read() as conn:
        row = _row(conn, pid)
    return person_dict(row) if row is not None else None


def find_by_name(ctx, name: Any) -> Optional[Dict[str, Any]]:
    """Case-insensitive lookup by name."""
    with ctx.db.read() as conn:
        row = _row_by_name(conn, name)
    return person_dict(row) if row is not None else None


# ---------------------------------------------------------------------------
# Field values
# ---------------------------------------------------------------------------

def _line(value: Any) -> Optional[str]:
    """One line of text, or None when empty."""
    text = collapse_ws("" if value is None else str(value))
    return text or None


def _notes(value: Any) -> Optional[str]:
    """Notes keep their line breaks; outer whitespace goes."""
    text = "" if value is None else str(value).replace("\r\n", "\n").replace("\r", "\n").strip()
    return text or None


def _name(value: Any) -> str:
    name = collapse_ws("" if value is None else str(value))
    if not parse.valid_name(name):
        raise ValueError("Names must be 1 to 120 characters without brackets or line breaks")
    return name


def _side(value: Any, organization: Any = None) -> Optional[str]:
    """Internal, Vendor, or Reseller (any casing), None when blank; ValueError otherwise. The organization named in
    Settings and INTERNAL_ALIAS also mean Internal, and the error names the internal side as the screens do."""
    text = _line(value)
    if text is None:
        return None
    key = text.casefold()
    for side in SIDES:
        if side.casefold() == key:
            return side
    if key in (INTERNAL_ALIAS.casefold(), side_label(organization).casefold()):
        return INTERNAL
    raise ValueError(f"Side must be {side_label(organization)}, Vendor, or Reseller.")


def _vendor_id(conn, value: Any) -> Optional[int]:
    if value is None or value == "":
        return None
    cid = _as_id(value)
    if cid is None:
        raise ValueError("The linked vendor must be a category id")
    if conn.execute("SELECT 1 FROM categories WHERE id=?", (cid,)).fetchone() is None:
        raise ValueError("That category was not found")
    return cid


def _flag(value: Any) -> int:
    if isinstance(value, str):
        return 1 if value.strip().lower() in ("1", "true", "yes", "on") else 0
    return 1 if value else 0


def _clean(conn, field: str, value: Any, organization: Any = None) -> Any:
    """A field value as stored. ValueError for bad input. organization: the setting organization_name (a side)."""
    if field == "name":
        return _name(value)
    if field == "side":
        return _side(value, organization)
    if field == "vendor_category_id":
        return _vendor_id(conn, value)
    if field == "active":
        return _flag(value)
    if field == "notes":
        return _notes(value)
    return _line(value)


# ---------------------------------------------------------------------------
# Writes
# ---------------------------------------------------------------------------

def _ensure_free(conn, name: str, pid: Optional[int] = None) -> None:
    other = _row_by_name(conn, name)
    if other is not None and other["id"] != pid:
        raise NameTaken(f"{scrub_dashes(other['name'])} is already in People.")


def _insert(conn, values: Dict[str, Any], source: str) -> int:
    now = dates.now_iso()
    cur = conn.execute(
        "INSERT INTO people(name, role, org, side, email, vendor_category_id, active, notes, source,"
        " locked_fields, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,'[]',?,?)",
        (values["name"], values.get("role"), values.get("org"), values.get("side"), values.get("email"),
         values.get("vendor_category_id"), int(values.get("active", 1)), values.get("notes"), source, now, now))
    pid = int(cur.lastrowid)
    search.index_person(conn, _row(conn, pid))
    return pid


def _write(conn, pid: int, values: Dict[str, Any], locked: Optional[List[str]] = None) -> None:
    """Update fields (keys come from FIELDS, never from input) and refresh the search row."""
    sets = [f"{field}=?" for field in values]
    params = list(values.values())
    if locked is not None:
        sets.append("locked_fields=?")
        params.append(json.dumps(locked))
    conn.execute(f"UPDATE people SET {', '.join(sets)}, updated_at=? WHERE id=?", (*params, dates.now_iso(), pid))
    search.index_person(conn, _row(conn, pid))


def create_person(ctx, data: Dict[str, Any], source: str = "manual") -> Dict[str, Any]:
    """Add a person. Tasks already waiting on that name link to them."""
    if not isinstance(data, dict):
        raise ValueError("Send the person as an object")
    if source not in SOURCES:
        raise ValueError("Unknown source for a person")
    organization = ctx.settings.get("organization_name")
    with ctx.db.tx() as conn:
        values = {f: _clean(conn, f, data.get(f), organization) for f in FIELDS if f != "active"}
        values["active"] = 1 if data.get("active") is None else _flag(data["active"])
        _ensure_free(conn, values["name"])
        pid = _insert(conn, values, source)
    ctx.store.relink_waiting()
    ctx.events.publish(Change(people=True))
    return get_person(ctx, pid)


def update_person(ctx, pid: Any, patch: Dict[str, Any]) -> Dict[str, Any]:
    """Patch keys: name, role, org, side, email, vendor_category_id, notes, active (others are ignored).

    Every field whose value changes is added to locked_fields, so a seed refresh never
    touches it again. A rename rewrites the person's wait tokens in every stored body
    and relinks tasks. A side stored under INTERNAL_ALIAS that is sent as Internal has not
    changed, so that row is left as it is.
    """
    if not isinstance(patch, dict):
        raise ValueError("Send the changes as an object")
    organization = ctx.settings.get("organization_name")
    with ctx.db.tx() as conn:
        row = _row(conn, pid)
        if row is None:
            raise LookupError("Person not found")
        changes: Dict[str, Any] = {}
        for field in FIELDS:
            if field in patch:
                value = _clean(conn, field, patch[field], organization)
                before = stored_side(row[field]) if field == "side" else row[field]
                if value != before:
                    changes[field] = value
        if "name" in changes:
            _ensure_free(conn, changes["name"], row["id"])
            _remember_rename(ctx, row["name"], changes["name"], row["id"])
        if changes:
            locked = _locked(row)
            locked += [f for f in changes if f not in locked]
            _write(conn, row["id"], changes, locked)
    if "name" in changes:
        ctx.store.rewrite_wait_tokens(row["name"], changes["name"])
        ctx.store.relink_waiting()
    if changes:
        ctx.events.publish(Change(people=True))
    return get_person(ctx, row["id"])


def _remember_rename(ctx, old: str, new: str, pid: int) -> None:
    """Keep the old name so a seed refresh fills this person instead of adding the old name back."""
    former = ctx.settings.get(FORMER_NAMES)
    former = dict(former) if isinstance(former, dict) else {}
    former.pop(name_key(new), None)
    if name_key(old) != name_key(new):
        former[name_key(old)] = pid
    ctx.settings.set(FORMER_NAMES, former)     # joins the open transaction


# ---------------------------------------------------------------------------
# Person page
# ---------------------------------------------------------------------------

def person_page(ctx, pid: Any) -> Dict[str, Any]:
    """Contact details, linked vendor, tasks waiting on the person, and notes that mention them."""
    person = get_person(ctx, pid)
    if person is None:
        raise LookupError("Person not found")
    vendor = None
    if person["vendor_category_id"] is not None:
        vendor = categories.get_category(ctx, person["vendor_category_id"])
    who = "(t.waiting_on = ? OR t.waiting_name = ? COLLATE NOCASE)"
    params = (person["id"], person["name"])
    open_tasks = ctx.store.tasks_where(f"t.status = 'open' AND {who}", params)
    closed_tasks = ctx.store.tasks_where(f"t.status IN ('done', 'dropped') AND {who}", params,
                                         order="t.closed_on DESC, b.day DESC, b.position")
    listed = {t["id"] for t in open_tasks} | {t["id"] for t in closed_tasks}
    return {"person": person, "vendor": vendor, "open_tasks": open_tasks, "closed_tasks": closed_tasks,
            "mentions": _mentions(ctx, person["name"], listed)}


def _phrase(name: str) -> Optional[str]:
    """FTS5 phrase for the whole name ('"Pat Lee"'); None when it has no letters or digits."""
    words = re.findall(r"\w+", name or "")
    return '"' + " ".join(words) + '"' if words else None


def _mentions(ctx, name: str, exclude: Set[str]) -> List[Dict[str, Any]]:
    """Live blocks with a wait token for name or the name as a whole phrase, newest day first.

    Tasks already listed on the page (exclude) are left out. At most MENTION_LIMIT.
    """
    key = name_key(name)
    words = re.findall(r"[A-Za-z0-9]+", name)
    like = "%" + max(words, key=len) + "%" if words else "%"
    phrase = _phrase(name)
    found: Set[str] = set()
    with ctx.db.read() as conn:
        for r in conn.execute("SELECT id, body FROM blocks WHERE deleted_at IS NULL AND body LIKE '%wait:%'"
                              " AND body LIKE ?", (like,)):
            if any(t.type == "wait" and name_key(t.value) == key for t in parse.parse_block(r["body"]).tokens):
                found.add(r["id"])
        if phrase:
            try:
                found.update(r[0] for r in conn.execute(
                    "SELECT ref FROM search_fts WHERE search_fts MATCH ? AND search_fts.rowid > 0"
                    " AND search_fts.kind = 'block'", (phrase,)))
            except sqlite3.Error:
                log.warning("mention search failed for %r", name, exc_info=True)
        ids = sorted(found - exclude)
        rows: List[Any] = []
        for i in range(0, len(ids), _CHUNK):
            chunk = ids[i:i + _CHUNK]
            rows += conn.execute(f"SELECT id, day, position, created_at FROM blocks WHERE deleted_at IS NULL"
                                 f" AND id IN ({','.join('?' * len(chunk))})", chunk).fetchall()
    rows.sort(key=lambda r: (r["position"], r["created_at"], r["id"]))
    rows.sort(key=lambda r: r["day"], reverse=True)
    top = [r["id"] for r in rows[:MENTION_LIMIT]]
    return [{"day": b["day"], "block": b} for b in ctx.store.blocks_by_ids(top)]


# ---------------------------------------------------------------------------
# Seed source 1: the people table in the people file
# ---------------------------------------------------------------------------

def _plain(cell: str) -> str:
    """Markdown cell as plain text: links become their text, bold and code marks go."""
    text = _LINK.sub(r"\1", cell or "")
    text = _BREAK.sub("; ", text).replace("**", "").replace("__", "").replace("`", "")
    return collapse_ws(text)


def _cells(line: str) -> List[str]:
    """Cells of a table row ('| a | b |' or 'a | b'); an escaped pipe stays inside its cell."""
    text = line.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|") and not text.endswith("\\|"):
        text = text[:-1]
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", text)]


def _is_separator(line: str) -> bool:
    return "|" in line and all(_SEPARATOR_CELL.match(c.replace(" ", "")) for c in _cells(line))


def _section_4(text: str) -> Optional[List[str]]:
    """Lines under the first '## 4.' heading, up to the next heading of level 1 or 2; None when the text has
    no such heading."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if _SECTION_4.match(line):
            out: List[str] = []
            for rest in lines[i + 1:]:
                if _TOP_HEADING.match(rest):
                    break
                out.append(rest)
            return out
    return None


def _first_table(lines: Sequence[str]) -> List[List[str]]:
    """Body rows of the first Markdown table in lines (header and separator left out)."""
    for i in range(len(lines) - 1):
        if "|" in lines[i] and _is_separator(lines[i + 1]):
            rows: List[List[str]] = []
            for line in lines[i + 2:]:
                if not line.strip() or "|" not in line:
                    break
                rows.append(_cells(line))
            return rows
    return []


def parse_people_table(markdown_text: str) -> List[Dict[str, Any]]:
    """People from the first table under '## 4.' when the text has that heading (a knowledge transfer file),
    else from the first table in the text (side Internal, source core_md): the user's own colleagues.

    Column 1 holds one or more names separated by ',' or ';'. One name: role = column 2
    up to its first ';', notes = column 2. Several names: one person each, role blank,
    notes = the row text ('Pat Lee, Dana Cruz: Procurement buyers and request owners').
    """
    text = markdown_text or ""
    section = _section_4(text)
    out: List[Dict[str, Any]] = []
    for cells in _first_table(text.splitlines() if section is None else section):
        names_cell = _plain(cells[0])
        names = [n for n in (scrub_dashes(p).strip("*_ ") for p in re.split(r"[,;]", names_cell)) if n]
        if not names:
            continue
        rest = [scrub_dashes(_plain(c)) for c in cells[1:]]
        detail = "; ".join(c for c in rest if c)
        if len(names) == 1:
            role = _line(rest[0].split(";")[0]) if rest else None
            notes = detail or None
        else:
            role = None
            notes = scrub_dashes(names_cell) + (": " + detail if detail else "")
        for name in names:
            out.append({"name": name, "role": role, "org": None, "side": INTERNAL, "email": None,
                        "vendor_category_id": None, "notes": notes, "source": "core_md"})
    return out


def _seed_file_people(ctx, warnings: List[str]) -> Optional[List[Dict[str, Any]]]:
    """People from the people file in Settings (read only), or None when no people table was read from
    it (no file set, missing, unreadable, or no table); a problem with a file that is set becomes a
    warning. No file set means not set up: no warning."""
    path = str(ctx.settings.get("people_seed_path") or "").strip()
    if not path:
        return None
    p = Path(path)
    try:
        data = p.read_bytes()
    except FileNotFoundError:
        warnings.append(f"People file not found: {p.name}. Check it in Settings, Paths.")
        return None
    except OSError as exc:
        log.warning("people: could not read %s: %s", p, exc)
        locked = isinstance(exc, PermissionError)
        why = "the file is locked or still syncing" if locked else "the file could not be read"
        warnings.append(f"Could not read the people file {p.name}: {why}.")
        return None
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252", errors="replace")
    found = parse_people_table(text)
    if not found:
        warnings.append(f"No people table found in {p.name}. The app reads a Markdown table with a Name column.")
        return None
    return found


# ---------------------------------------------------------------------------
# Seed source 2: the Contacts sheet of the contract matrix
# ---------------------------------------------------------------------------

def _loose(value: Any) -> str:
    """Header key: 'last_seen_date' and 'Last seen date' -> 'lastseendate'."""
    return re.sub(r"[^0-9a-z]+", "", str(value or "").casefold())


def _text(value: Any) -> Optional[str]:
    """Cell value as one line of text, dashes scrubbed, or None."""
    return _line(scrub_dashes(xlsx_read.cell_text(value) or ""))


def _header(rows: Sequence[Sequence[Any]]) -> Tuple[int, Dict[str, int]]:
    """(row index, {header key: column}) of the first row naming both vendor and name."""
    for i, row in enumerate(rows[:30]):
        cols: Dict[str, int] = {}
        for j, cell in enumerate(row):
            key = _loose(cell)
            if key and key not in cols:
                cols[key] = j
        if "vendor" in cols and "name" in cols:
            return i, cols
    raise _FormatError("no header row with vendor and name on sheet Contacts")


def _contact_rows(wb) -> List[Dict[str, Any]]:
    """Raw cell values of sheet Contacts (runs while the workbook copy is open)."""
    title = next((t for t in wb.sheetnames if t.strip().casefold() == CONTACTS_SHEET.casefold()), None)
    if title is None:
        raise _FormatError("sheet Contacts not found")
    rows = xlsx_read.sheet_rows(wb[title])
    head, cols = _header(rows)

    def cell(raw: Sequence[Any], key: str) -> Any:
        j = cols.get(key)
        return raw[j] if j is not None and j < len(raw) else None

    keys = ("vendor", "name", "role", "email", "side", "lastseendate", "sourcefile")
    return [{k: cell(raw, k) for k in keys} for raw in rows[head + 1:]]


def _looks_like_name(text: str) -> bool:
    return "@" not in text and re.search(r"[A-Za-z]", text) is not None and len(text.split()) <= 5


def _contact_names(cell: str) -> List[str]:
    """One name, or several when the cell clearly lists people separated by ';'.

    'Pat Lee; Dana Cruz' is two people; 'Corvane orders and billing' is one mailbox.
    """
    parts = [p for p in (_line(x) for x in cell.split(";")) if p]
    if len(parts) > 1 and all(_looks_like_name(p) for p in parts):
        return parts
    whole = cell.strip(" ;")
    return [whole] if whole else []


def _seen(date_value: Any, source_file: Any) -> Optional[str]:
    """'Seen Aug 19, 2026 in Renewal quote.eml' (blank parts left out)."""
    iso, raw = xlsx_read.cell_date(date_value)
    when = dates.fmt_date(iso) if iso else _text(raw)
    where = _text(source_file)
    if not when and not where:
        return None
    return "Seen" + (f" {when}" if when else "") + (f" in {where}" if where else "")


def _contact_people(raw: Dict[str, Any], cat_id: Optional[int], organization: Any = None) -> List[Dict[str, Any]]:
    """Person records from one Contacts row (one per name when the row lists several). organization: the setting
    organization_name, which the side column may use for the internal side."""
    names_cell = _line(xlsx_read.cell_text(raw["name"])) or ""
    names = _contact_names(names_cell)
    if not names or _loose(names_cell) == "name":         # blank or repeated header row
        return []
    try:
        side = _side(xlsx_read.cell_text(raw["side"]), organization)
    except ValueError:
        side = None
    vendor, role, email = _text(raw["vendor"]), _text(raw["role"]), _text(raw["email"])
    seen = _seen(raw["lastseendate"], raw["sourcefile"])
    base = {"org": vendor if side != INTERNAL else None, "side": side, "vendor_category_id": cat_id,
            "source": "matrix_contacts"}
    if len(names) == 1:
        return [dict(base, name=scrub_dashes(names[0]), role=role, email=email, notes=seen)]
    emails = [e for e in (_line(x) for x in re.split(r"[;,]", email or "")) if e]
    detail = ", ".join(x for x in (role, email) if x)
    notes = scrub_dashes(names_cell) + (": " + detail if detail else "") + (". " + seen if seen else "")
    return [dict(base, name=scrub_dashes(n), role=None, notes=notes,
                 email=emails[i] if len(emails) == len(names) else None) for i, n in enumerate(names)]


def read_contacts(ctx) -> List[Dict[str, Any]]:
    """Vendor contacts from the matrix Contacts sheet, read from a temp copy.

    Records have name, role, org (the vendor; blank for contacts on the internal side), side, email,
    vendor_category_id (category named like the vendor, by name or alias), notes
    ('Seen <date> in <source file>'), and source. Raises xlsx_read.WorkbookUnavailable
    when the file cannot be copied, and another exception when the copy is not a
    workbook or lacks a Contacts sheet with a header row.
    """
    path = str(ctx.settings.get("matrix_path") or "").strip()
    organization = ctx.settings.get("organization_name")
    raw_rows = xlsx_read.read_workbook_copy(path, ctx.profile.tmp_dir, _contact_rows)
    vendors: Dict[str, Optional[int]] = {}
    out: List[Dict[str, Any]] = []
    for raw in raw_rows:
        vendor = _text(raw["vendor"]) or ""
        if vendor not in vendors:
            vendors[vendor] = ctx.store.category_id_for(vendor) if vendor else None
        out.extend(_contact_people(raw, vendors[vendor], organization))
    return out


def _reason(exc: BaseException) -> str:
    if isinstance(exc, _FormatError):
        return str(exc)
    if isinstance(exc, xlsx_read.WorkbookUnavailable):
        if isinstance(exc.__cause__, PermissionError):
            return "the file is locked or still syncing"
        return "the file could not be copied"
    return "the file could not be opened as a workbook"


def _matrix_people(ctx, warnings: List[str]) -> Optional[List[Dict[str, Any]]]:
    """read_contacts, or None when the Contacts sheet was not read; any problem with a file that is set
    becomes a warning. No file set means not set up: no warning."""
    path = str(ctx.settings.get("matrix_path") or "").strip()
    if not path:
        return None
    if not Path(path).is_file():
        warnings.append(f"Contract matrix file not found: {Path(path).name}.")
        return None
    try:
        return read_contacts(ctx)
    except Exception as exc:  # any failure: warn, and the other source still counts
        log.warning("people: could not read contacts from %s: %s", path, exc)
        warnings.append(f"Could not read the Contacts sheet of the contract matrix: {_reason(exc)}.")
        return None


# ---------------------------------------------------------------------------
# Seed
# ---------------------------------------------------------------------------

def seed(ctx) -> Dict[str, Any]:
    """Add people from the core md table, then the matrix Contacts sheet (first run and Reload people from files).

    Counts are per source record: added (new person), updated (empty fields filled), skipped
    (nothing new, or a name that cannot be used). A missing or unreadable source adds a
    warning and the other one still runs; a source that is not set up (no file set) adds
    none. sources_read is how many of the two sources were read: 0 while neither is set
    up, so the first seed waits for one (jobs._startup_people). Tasks relink afterwards.
    """
    warnings: List[str] = []
    found = [_seed_file_people(ctx, warnings), _matrix_people(ctx, warnings)]
    sources_read = sum(1 for part in found if part is not None)
    records = [rec for part in found if part for rec in part]
    former = ctx.settings.get(FORMER_NAMES)
    former = former if isinstance(former, dict) else {}
    added = updated = skipped = 0
    with ctx.db.tx() as conn:
        cat_ids = {r[0] for r in conn.execute("SELECT id FROM categories")}
        by_id = {r["id"]: r for r in conn.execute("SELECT * FROM people").fetchall()}
        known = {name_key(r["name"]): r for r in by_id.values()}
        for rec in records:
            name = collapse_ws(rec.get("name") or "")
            if not parse.valid_name(name):
                skipped += 1
                continue
            values = {f: rec.get(f) for f in FILL_FIELDS}
            if values["vendor_category_id"] not in cat_ids:
                values["vendor_category_id"] = None
            # a current name first, else the person who was renamed away from this name
            row = known.get(name_key(name)) or by_id.get(former.get(name_key(name)))
            if row is None:
                source = rec.get("source") if rec.get("source") in SOURCES else "manual"
                pid = _insert(conn, dict(values, name=name, active=1), source)
                added += 1
            else:
                locked = set(_locked(row))
                fills = {f: v for f, v in values.items()
                         if v not in (None, "") and row[f] in (None, "") and f not in locked}
                if not fills:
                    skipped += 1
                    continue
                pid = row["id"]
                _write(conn, pid, fills)
                updated += 1
            fresh = _row(conn, pid)
            by_id[pid] = fresh
            known[name_key(fresh["name"])] = fresh
    ctx.store.relink_waiting()
    if added or updated:
        ctx.events.publish(Change(people=True))
    warnings = [scrub_dashes(w) for w in warnings]
    log.info("people from files: %d sources read, %d added, %d updated, %d skipped, %d warnings",
             sources_read, added, updated, skipped, len(warnings))
    return {"added": added, "updated": updated, "skipped": skipped, "warnings": warnings,
            "sources_read": sources_read}
