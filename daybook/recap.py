"""Weekly recap (SPEC section 11, CONTRACTS section 10).

    build(ctx, start, end, include_private=False) -> dict   sections, plain text, Markdown
    save(ctx, start, end, include_private=False) -> str      Recaps/Recap_<end>.md through ctx.mirror
    default_range(today) -> (start, end)                     Monday of this week to today

Sections, in order, each with a count:

    closed    Closed: tasks closed in [start, end], grouped by category
    overdue   Overdue: tasks open as of end with due < end
    due7      Due in the next 7 days: tasks open as of end with end <= due <= end + 7
    waiting   Waiting on others: tasks open as of end with a waiting name, grouped by person
    coming    Coming up in the next 14 days: feed dates with end < date <= end + 14
    notes     Notes logged: non-empty blocks of the days in [start, end], counted by category (top 10)

A line puts the fact first, with absolute dates:
"Kestrelware: send Finance population counts, due Nov 6, 2026; waiting on Pat Lee, 6 days."
A task's label is its first category (explicit tags first), or "No category".

"Open as of end" follows the Radar: when end is today it means status open (the
Radar's Now), otherwise the open-as-of-day rule. Private blocks and tasks are left
out unless include_private. Every line goes through text.scrub_dashes, and lines
carry no inline Markdown markers, so the plain text pastes cleanly into Outlook.
"""
from __future__ import annotations

import logging
import re
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

from . import dates, parse
from .text import name_key, scrub_dashes

log = logging.getLogger("daybook.recap")

NO_CATEGORY = "No category"
TOP_CATEGORIES = 10
DUE_SOON_DAYS = 7
COMING_DAYS = 14
SECTIONS: Dict[str, str] = {           # key -> title, in order
    "closed": "Closed",
    "overdue": "Overdue",
    "due7": "Due in the next 7 days",
    "waiting": "Waiting on others",
    "coming": "Coming up in the next 14 days",
    "notes": "Notes logged",
}

_ISO_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_ITALIC_RE = re.compile(r"(?<![A-Za-z0-9_])_([^_\n]+)_(?![A-Za-z0-9_])")
# separators left behind when a leading or trailing tag is dropped (hyphen, en dash, em dash)
_EDGE = " :;,-" + chr(0x2013) + chr(0x2014)

Task = Dict[str, Any]
Group = Dict[str, Any]


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def default_range(today: dates.DateLike = None) -> Tuple[str, str]:
    """(Monday of this week, today) as ISO dates: the Recap page's default range."""
    day = dates.to_date(today) or dates.today()
    return dates.week_start(day).isoformat(), day.isoformat()


def _check_day(value: Any, what: str) -> str:
    """'YYYY-MM-DD' (a date object is accepted too), or ValueError."""
    s = value.strip() if isinstance(value, str) else (dates.iso(value) if isinstance(value, date) else "")
    if not _ISO_RE.fullmatch(s or "") or dates.in_range(dates.parse_iso(s)) is None:
        raise ValueError(f"{what} must look like 2026-11-02")
    return s


def _flag(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _days(n: int) -> str:
    return f"{n} day" if n == 1 else f"{n} days"


def _notes_count(n: int) -> str:
    return f"{n} note" if n == 1 else f"{n} notes"


def _plain(text: str) -> str:
    """Inline Markdown markers removed (**bold**, `code`, _italic_): lines are plain text."""
    text = text.replace("**", "").replace("`", "")
    return _ITALIC_RE.sub(r"\1", text)


def _line(text: str) -> str:
    """A finished line: dashes scrubbed, trimmed, ending in a period."""
    text = scrub_dashes(text).strip()
    return text if text.endswith((".", "?", "!")) else text + "."


def _with_facts(head: str, facts: List[str]) -> str:
    """'head, fact; fact.' Facts hold commas of their own (dates), so they are joined with semicolons."""
    if not facts:
        return _line(head.rstrip(" .,;:"))
    return _line(head.rstrip(" .,;:?!") + ", " + "; ".join(facts))


def _phrase(label: str) -> str:
    """Feed label inside a line: 'Term ends' -> 'term ends'; a leading acronym stays ('PO cut')."""
    first = label.split(" ", 1)[0]
    if len(first) > 1 and first.isupper():
        return label
    return label[:1].lower() + label[1:]


def _has_word(text: str) -> bool:
    return any(ch.isalnum() for ch in text)


# ---------------------------------------------------------------------------
# Task lines
# ---------------------------------------------------------------------------

def _category_maps(ctx) -> Tuple[Dict[int, str], Dict[str, int]]:
    """({category id: name}, {name_key of every name and alias: category id})."""
    with ctx.db.read() as conn:
        names = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM categories")}
        tags = {r["name_key"]: r["category_id"]
                for r in conn.execute("SELECT name_key, category_id FROM category_names")}
    return names, tags


def _label(task: Task, names: Dict[int, str]) -> Tuple[str, Optional[int]]:
    """The task's first category (explicit tags first) as (name, id), or ('No category', None)."""
    for cid in task.get("categories") or []:
        if cid in names:
            return names[cid], cid
    return NO_CATEGORY, None


def _tag_category(value: str, tags: Dict[str, int]) -> Optional[int]:
    """Category id a tag names (case-insensitive; a possessive 'Quillstream's' counts as Quillstream)."""
    hit = tags.get(name_key(value))
    if hit is None and value.lower().endswith("'s"):
        hit = tags.get(name_key(value[:-2]))
    return hit


def _task_text(body: str, label: str, label_id: Optional[int], tags: Dict[str, int]) -> str:
    """Task text for a line headed (or grouped) by its label, so the label is not said twice.

    A tag naming the label is dropped where it opens or closes the text
    ('[ ] @Quillstream: send the W-9' -> 'send the W-9'), and so is a leading 'Quillstream:'
    as in Make task bodies. Tags inside a sentence stay. Dashes are scrubbed and inline
    Markdown markers removed.
    """
    full = parse.display_text(body)
    text = full
    if label_id is not None:
        trimmed = False
        for tok in reversed(parse.parse_block(body).tokens):
            if tok.type != "category" or _tag_category(tok.value, tags) != label_id:
                continue
            opens = not _has_word(parse.display_text(body[:tok.start]))
            closes = not _has_word(parse.display_text(" " + body[tok.end:]))
            if opens or closes:
                body = body[:tok.start] + body[tok.end:]
                trimmed = True
        text = parse.display_text(body)
        if trimmed:
            text = text.strip(_EDGE)
        n = len(label)
        if text[:n].casefold() == label.casefold() and text[n:n + 1] == ":":
            text = text[n + 1:].strip(_EDGE)
        text = text or full
    return _plain(scrub_dashes(text))


def _waiting(task: Task, end: str) -> Optional[Tuple[str, int]]:
    """(person, days waiting as of end), or None when the task was not waiting on anyone by end.

    Only the current wait is stored, so a wait that started after end does not count.
    """
    name = (task.get("waiting_name") or "").strip()
    since = task.get("waiting_since") or task.get("opened_on")
    if not name or not since or since > end:
        return None
    return scrub_dashes(name), dates.days_between(since, end)


def _open_line(task: Task, label: str, text: str, end: str) -> str:
    """'Kestrelware: send Finance population counts, due Nov 6, 2026; waiting on Pat Lee, 6 days.'"""
    facts = []
    due = task.get("due")
    if due:
        late = dates.days_between(due, end)
        facts.append(f"due {dates.fmt_date(due)}" + (f", {_days(late)} overdue" if late > 0 else ""))
    wait = _waiting(task, end)
    if wait:
        facts.append(f"waiting on {wait[0]}, {_days(wait[1])}")
    return _with_facts(f"{scrub_dashes(label)}: {text}", facts)


def _closed_line(task: Task, text: str) -> str:
    """'confirm scope with the business owner, closed Nov 2, 2026.' (the group names the category)"""
    verb = "dropped" if task["status"] == "dropped" else "closed"
    return _with_facts(text, [f"{verb} {dates.fmt_date(task['closed_on'])}"])


def _open_tasks(ctx, end: str) -> List[Task]:
    """Tasks open as of end, in Radar order. For today that is status open, as on the Radar."""
    if end == dates.today_iso():
        return ctx.store.tasks_where("t.status = 'open'", (), end)
    return ctx.store.open_tasks_as_of(end)


# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------

def _single(lines: List[str]) -> List[Group]:
    """An ungrouped section: one group without a name, or none when there are no lines."""
    return [{"name": "", "lines": lines}] if lines else []


def _section(key: str, groups: List[Group], count: Optional[int] = None) -> Dict[str, Any]:
    if count is None:
        count = sum(len(g["lines"]) for g in groups)
    return {"key": key, "title": SECTIONS[key], "count": count, "groups": groups}


def _closed_groups(tasks: List[Task], names: Dict[int, str], tags: Dict[str, int]) -> List[Group]:
    """Closed tasks by category name ('No category' last), each group in closing order."""
    groups: Dict[str, List[str]] = {}
    for t in tasks:
        label, cid = _label(t, names)
        groups.setdefault(label, []).append(_closed_line(t, _task_text(t["body"], label, cid, tags)))
    order = sorted(groups, key=lambda n: (n == NO_CATEGORY, name_key(n), n))
    return [{"name": scrub_dashes(n), "lines": groups[n]} for n in order]


def _task_lines(tasks: List[Task], names: Dict[int, str], tags: Dict[str, int], end: str) -> List[str]:
    out = []
    for t in tasks:
        label, cid = _label(t, names)
        out.append(_open_line(t, label, _task_text(t["body"], label, cid, tags), end))
    return out


def _waiting_groups(tasks: List[Task], names: Dict[int, str], tags: Dict[str, int], end: str) -> List[Group]:
    """Tasks waiting on someone as of end, by person name; the longest wait first in each group."""
    groups: Dict[str, Tuple[str, list]] = {}
    for i, t in enumerate(tasks):
        wait = _waiting(t, end)
        if wait is None:
            continue
        label, cid = _label(t, names)
        line = _open_line(t, label, _task_text(t["body"], label, cid, tags), end)
        groups.setdefault(name_key(wait[0]), (wait[0], []))[1].append((-wait[1], i, line))
    return [{"name": groups[k][0], "lines": [line for _, _, line in sorted(groups[k][1])]}
            for k in sorted(groups)]


def _coming_lines(ctx, end: str) -> List[str]:
    """Feed dates with end < date <= end + 14, soonest first: 'Quillstream: quote expiry Nov 8, 2026.'

    Flags follow in the line's case ('; PO not issued; notice date not set'). An item without a
    date (a notice date that is not set) is never coming up.
    """
    feed = getattr(ctx, "feed", None)
    if feed is None:
        return []
    last = dates.add_days(end, COMING_DAYS).isoformat()
    out = []
    for item in feed.items():
        day = item.get("date")
        if day is not None and end < day <= last:
            line = f"{item['title']}: {_phrase(item['label'])} {dates.fmt_date(day)}"
            out.append(_line(line + "".join(f"; {_phrase(flag)}" for flag in item.get("flags") or [])))
    return out


def _notes(ctx, start: str, end: str, include_private: bool, names: Dict[int, str]) -> Tuple[int, List[str]]:
    """(notes logged in [start, end], lines for the top 10 categories, then untagged notes).

    A note is a live, non-empty block of a day in the range; it counts once for every
    category it carries (its own tags and inherited ones).
    """
    with ctx.db.read() as conn:
        rows = conn.execute("SELECT id, body, eff_private FROM blocks"
                            " WHERE deleted_at IS NULL AND day >= ? AND day <= ?", (start, end)).fetchall()
        links = conn.execute("SELECT bc.block_id, bc.category_id FROM block_categories bc"
                             " JOIN blocks b ON b.id = bc.block_id"
                             " WHERE b.deleted_at IS NULL AND b.day >= ? AND b.day <= ?", (start, end)).fetchall()
    notes = {r["id"] for r in rows
             if (include_private or not r["eff_private"]) and parse.strip_prefix(r["body"]).strip()}
    counts: Dict[int, int] = {}
    tagged = set()
    for r in links:
        if r["block_id"] in notes and r["category_id"] in names:
            counts[r["category_id"]] = counts.get(r["category_id"], 0) + 1
            tagged.add(r["block_id"])
    top = sorted(counts, key=lambda c: (-counts[c], name_key(names[c]), c))[:TOP_CATEGORIES]
    lines = [_line(f"{scrub_dashes(names[c])}: {_notes_count(counts[c])}") for c in top]
    untagged = len(notes - tagged)
    if untagged:
        lines.append(_line(f"{NO_CATEGORY}: {_notes_count(untagged)}"))
    return len(notes), lines


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def _render(title: str, sections: List[Dict[str, Any]]) -> Tuple[str, str]:
    """(plain text for Outlook and Teams, Markdown)."""
    text, md = [title, ""], [f"# {title}", ""]
    for s in sections:
        head = f"{s['title']} ({s['count']})"
        text.append(head)
        md.append(f"## {head}")
        for g in s["groups"]:
            if g["name"]:
                text.append(g["name"])
                md += ["", f"### {g['name']}"]
            text += [f"- {line}" for line in g["lines"]]
            md += [f"- {line}" for line in g["lines"]]
        text.append("")
        md.append("")
    return (scrub_dashes("\n".join(text).rstrip() + "\n"),
            scrub_dashes("\n".join(md).rstrip() + "\n"))


def build(ctx, start: Optional[str] = None, end: Optional[str] = None,
          include_private: Any = False) -> Dict[str, Any]:
    """The recap for [start, end]. A missing end is today; a missing start is the Monday of end's week."""
    end = _check_day(end, "End date") if end else dates.today_iso()
    start = _check_day(start, "Start date") if start else default_range(end)[0]
    if start > end:
        raise ValueError("Start date must be on or before the end date")
    private = _flag(include_private)
    names, tags = _category_maps(ctx)

    def keep(task: Task) -> bool:
        """Private tasks only when asked; blank tasks have nothing to say."""
        return (private or not task["eff_private"]) and bool(task["text"])

    closed = [t for t in ctx.store.tasks_where(
        "t.status IN ('done', 'dropped') AND t.closed_on >= ? AND t.closed_on <= ?", (start, end), end,
        order="t.closed_on, b.day, b.position") if keep(t)]
    open_tasks = [t for t in _open_tasks(ctx, end) if keep(t)]
    soon = dates.add_days(end, DUE_SOON_DAYS).isoformat()
    overdue = [t for t in open_tasks if t["due"] and t["due"] < end]
    due_soon = [t for t in open_tasks if t["due"] and end <= t["due"] <= soon]
    notes_count, notes_lines = _notes(ctx, start, end, private, names)

    sections = [
        _section("closed", _closed_groups(closed, names, tags)),
        _section("overdue", _single(_task_lines(overdue, names, tags, end))),
        _section("due7", _single(_task_lines(due_soon, names, tags, end))),
        _section("waiting", _waiting_groups(open_tasks, names, tags, end)),
        _section("coming", _single(_coming_lines(ctx, end))),
        _section("notes", _single(notes_lines), notes_count),
    ]
    title = f"Recap, {dates.fmt_date(start)} to {dates.fmt_date(end)}"
    text, markdown = _render(title, sections)
    return {"start": start, "end": end, "include_private": private, "title": title,
            "sections": sections, "text": text, "markdown": markdown}


def save(ctx, start: Optional[str] = None, end: Optional[str] = None, include_private: Any = False) -> str:
    """Write the recap's Markdown to Recaps/Recap_<end>.md through the mirror; returns the path."""
    recap = build(ctx, start, end, include_private)
    path = ctx.mirror.save_recap(recap["end"], recap["markdown"])
    log.info("recap saved to %s", path)
    return str(path)
