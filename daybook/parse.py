"""Capture syntax for SAM Daybook blocks (SPEC section 6).

A block body is the raw text the user typed, structural prefix and tokens included:

    ## @Driftline call with Procurement          heading, level 2, tagged Driftline
    [ ] Send Robin v3 comments due:2026-11-06  open task with a due date
    [x] Pull Finance counts wait:[Pat Lee]         done task, waiting on a person
    [-] Old idea                                dropped task

Structural prefix (only at the very start of the body):
    task     "[ ] ", "[x] " (or "[X] "), "[-] "   -> kind "task", status open / done / dropped
    heading  "# ", "## ", "### "                   -> kind "heading", level 1..3
    otherwise                                       -> kind "bullet"

Tokens (anywhere after the prefix; mirrored exactly in web/js/tokens.js):
    category  @Name  or  @[Multi Word Name]
    wait      wait:Name  or  wait:[Multi Word Name]   (stored in the bracketed form)
    due       due:<expr>   (stored as due:YYYY-MM-DD when <expr> parses, see dates.parse_due)

    Unbracketed names: letters, digits, and & _ ' . - inside, starting and ending
    with a letter or digit ("@B&K", "@T-Works", "@Tide.io"). A category token
    must not follow a letter, digit, "_", "@", or "." (so e-mail addresses are not
    tags). Keywords "wait:" and "due:" are case-insensitive. Tokens inside URLs
    and `code` spans are ignored. A possessive "@Quillstream's" resolves as Quillstream.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Callable, Iterable, List, Optional, Tuple

from . import dates
from .text import collapse_ws, name_key, scrub_dashes

NAME_WORD = r"[A-Za-z0-9](?:[A-Za-z0-9&_'.\-]*[A-Za-z0-9])?"
NAME_BRACKET = r"\[([^\[\]\n]{1,120})\]"

CATEGORY_RE = re.compile(r"(?<![A-Za-z0-9_@.])@(?:" + NAME_BRACKET + r"|(" + NAME_WORD + r"))")
WAIT_RE = re.compile(r"(?<![A-Za-z0-9_])[Ww][Aa][Ii][Tt]:(?:" + NAME_BRACKET + r"|(" + NAME_WORD + r"))")
DUE_RE = re.compile(r"(?<![A-Za-z0-9_])[Dd][Uu][Ee]:([^\s\[\]]*[^\s\[\].,;:!?)])")
TASK_RE = re.compile(r"^\[([ xX\-])\][ \t]")
HEADING_RE = re.compile(r"^(#{1,3})[ \t]+")
URL_RE = re.compile(r"https?://[^\s<>\"'`]+")
CODE_RE = re.compile(r"`[^`\n]+`")
_NAME_WORD_FULL = re.compile(NAME_WORD)

TASK_MARKS = {" ": "open", "x": "done", "X": "done", "-": "dropped"}
STATUS_MARKS = {"open": "[ ] ", "done": "[x] ", "dropped": "[-] "}


@dataclass
class Token:
    type: str          # "category" | "wait" | "due"
    start: int         # span in the body, end exclusive
    end: int
    value: str         # name without brackets, or the raw due expression
    bracketed: bool = False


@dataclass
class ParsedBlock:
    kind: str                      # "bullet" | "heading" | "task"
    level: int                     # heading level 1..3, else 0
    status: Optional[str]          # "open" | "done" | "dropped" for tasks, else None
    prefix_len: int                # length of the structural prefix
    tokens: List[Token] = field(default_factory=list)

    def category_values(self) -> List[str]:
        return [t.value for t in self.tokens if t.type == "category"]

    def wait_value(self) -> Optional[str]:
        for t in self.tokens:
            if t.type == "wait":
                return t.value
        return None

    def due_value(self) -> Optional[str]:
        for t in self.tokens:
            if t.type == "due":
                return t.value
        return None


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

def _protected_spans(body: str) -> List[Tuple[int, int]]:
    spans = [(m.start(), m.end()) for m in URL_RE.finditer(body)]
    spans += [(m.start(), m.end()) for m in CODE_RE.finditer(body)]
    return spans


def find_tokens(body: str, start: int = 0) -> List[Token]:
    """All tokens at or after start, in order, ignoring URLs and `code`, no overlaps."""
    body = body or ""
    spans = _protected_spans(body)

    def free(a: int, b: int) -> bool:
        return not any(s < b and a < e for s, e in spans)

    found: List[Token] = []
    for m in CATEGORY_RE.finditer(body, start):
        if free(m.start(), m.end()):
            value = (m.group(1) if m.group(1) is not None else m.group(2)).strip()
            if value:
                found.append(Token("category", m.start(), m.end(), value, m.group(1) is not None))
    for m in WAIT_RE.finditer(body, start):
        if free(m.start(), m.end()):
            value = (m.group(1) if m.group(1) is not None else m.group(2)).strip()
            if value:
                found.append(Token("wait", m.start(), m.end(), value, m.group(1) is not None))
    for m in DUE_RE.finditer(body, start):
        if free(m.start(), m.end()):
            found.append(Token("due", m.start(), m.end(), m.group(1), False))
    found.sort(key=lambda t: (t.start, -t.end))
    result: List[Token] = []
    last_end = -1
    for t in found:
        if t.start >= last_end:
            result.append(t)
            last_end = t.end
    return result


def parse_block(body: Optional[str]) -> ParsedBlock:
    body = body or ""
    kind, level, status, plen = "bullet", 0, None, 0
    m = TASK_RE.match(body)
    if m:
        kind, status, plen = "task", TASK_MARKS[m.group(1)], m.end()
    else:
        m = HEADING_RE.match(body)
        if m:
            kind, level, plen = "heading", len(m.group(1)), m.end()
    return ParsedBlock(kind, level, status, plen, find_tokens(body, plen))


def strip_prefix(body: Optional[str]) -> str:
    """Body without its task or heading prefix."""
    body = body or ""
    return body[parse_block(body).prefix_len:]


# ---------------------------------------------------------------------------
# Token formatting and resolution
# ---------------------------------------------------------------------------

def is_word_name(name: str) -> bool:
    return bool(_NAME_WORD_FULL.fullmatch(name or ""))


def format_category_token(name: str) -> str:
    """'Quillstream' -> '@Quillstream'; 'Cloud suite rollout' -> '@[Cloud suite rollout]'."""
    return "@" + name if is_word_name(name) else "@[" + name + "]"


def format_wait_token(name: str) -> str:
    """Always bracketed: 'wait:[Pat Lee]', 'wait:[AP]'."""
    return "wait:[" + name + "]"


def valid_name(name: str) -> bool:
    """Category and person names must fit inside a bracketed token."""
    name = (name or "").strip()
    return 0 < len(name) <= 120 and not re.search(r"[\[\]\n\r]", name)


def resolve_category_value(value: str, lookup: Callable[[str], Optional[str]]) -> Tuple[Optional[str], str]:
    """Resolve a category token value to (canonical name, leftover suffix).

    lookup(name) returns the canonical name for a name or alias (case-insensitive)
    or None. A possessive "Quillstream's" that does not resolve falls back to
    "Quillstream" and returns the suffix "'s" so callers keep it as plain text.
    """
    canonical = lookup(value)
    if canonical:
        return canonical, ""
    if value.lower().endswith("'s") and len(value) > 2:
        canonical = lookup(value[:-2])
        if canonical:
            return canonical, value[-2:]
    return None, ""


# ---------------------------------------------------------------------------
# Normalization (server side, on every save)
# ---------------------------------------------------------------------------

def normalize_body(
    body: Optional[str],
    *,
    canonical_category: Optional[Callable[[str], Optional[str]]] = None,
    canonical_person: Optional[Callable[[str], Optional[str]]] = None,
    base: dates.DateLike = None,
) -> str:
    """Normalize a body for storage.

    - "[X] " becomes "[x] ".
    - Category tokens resolve to the canonical name (aliases and other casings
      become the canonical spelling: @driftline -> @DriftLine when the category is
      named DriftLine). Unresolved tags stay exactly as typed.
    - Wait tokens become wait:[Canonical Name]; unknown names keep their text in
      the bracketed form.
    - Due tokens become due:YYYY-MM-DD when the expression parses (relative to
      base, default today); otherwise they stay as typed.
    """
    body = body or ""
    m = TASK_RE.match(body)
    if m and m.group(1) == "X":
        body = "[x]" + body[3:]
    parsed = parse_block(body)
    out = body
    for t in reversed(parsed.tokens):
        current = out[t.start:t.end]
        rep = None
        if t.type == "category":
            if canonical_category is not None:
                name, suffix = resolve_category_value(t.value, canonical_category)
                if name:
                    rep = format_category_token(name) + suffix
        elif t.type == "wait":
            name = canonical_person(t.value) if canonical_person is not None else None
            rep = format_wait_token(name or t.value)
        elif t.type == "due":
            d = dates.parse_due(t.value, base)
            rep = "due:" + (d.isoformat() if d else t.value)
        if rep is not None and rep != current:
            out = out[:t.start] + rep + out[t.end:]
    return out


# ---------------------------------------------------------------------------
# Body edits used by the Radar panel and the API
# ---------------------------------------------------------------------------

def set_task_status(body: Optional[str], status: str) -> str:
    """Rewrite (or add) the task prefix: open '[ ] ', done '[x] ', dropped '[-] '."""
    if status not in STATUS_MARKS:
        raise ValueError(f"unknown task status {status!r}")
    body = body or ""
    m = TASK_RE.match(body)
    rest = body[m.end():] if m else body
    return STATUS_MARKS[status] + rest


def make_task_body(text: str) -> str:
    """Ensure a task prefix: 'call AP' -> '[ ] call AP'; '[x] done' stays as it is."""
    text = (text or "").strip()
    if TASK_RE.match(text):
        return text
    if re.fullmatch(r"\[[ xX\-]\]", text):
        return text + " "
    return "[ ] " + text


def set_due(body: Optional[str], due_iso: Optional[str]) -> str:
    """Replace the first due token, append one, or remove it when due_iso is None."""
    body = body or ""
    tok = next((t for t in parse_block(body).tokens if t.type == "due"), None)
    if due_iso:
        new = "due:" + due_iso
        if tok:
            return body[:tok.start] + new + body[tok.end:]
        return (body.rstrip() + " " + new) if body.strip() else new
    if tok:
        return _remove_span(body, tok.start, tok.end)
    return body


def set_wait(body: Optional[str], name: Optional[str]) -> str:
    """Replace the first wait token, append one, or remove it when name is None."""
    body = body or ""
    tok = next((t for t in parse_block(body).tokens if t.type == "wait"), None)
    if name:
        new = format_wait_token(name)
        if tok:
            return body[:tok.start] + new + body[tok.end:]
        return (body.rstrip() + " " + new) if body.strip() else new
    if tok:
        return _remove_span(body, tok.start, tok.end)
    return body


def _remove_span(body: str, start: int, end: int) -> str:
    before, after = body[:start], body[end:]
    if before.endswith(" ") and (after.startswith(" ") or not after):
        before = before[:-1]
    elif not before.strip() and after.startswith(" "):
        after = after[1:]
    return before + after


def rewrite_category_tokens(body: Optional[str], old_names: Iterable[str], new_name: str) -> str:
    """Rewrite every category token whose name matches old_names (case-insensitive) to new_name."""
    body = body or ""
    keys = {name_key(n) for n in old_names if n}
    out = body
    for t in reversed(parse_block(body).tokens):
        if t.type != "category":
            continue
        value, suffix = t.value, ""
        if name_key(value) not in keys and value.lower().endswith("'s") and name_key(value[:-2]) in keys:
            value, suffix = value[:-2], value[-2:]
        if name_key(value) in keys:
            out = out[:t.start] + format_category_token(new_name) + suffix + out[t.end:]
    return out


def rewrite_wait_tokens(body: Optional[str], old_name: str, new_name: str) -> str:
    """Rewrite every wait token naming old_name (case-insensitive) to new_name."""
    body = body or ""
    key = name_key(old_name)
    out = body
    for t in reversed(parse_block(body).tokens):
        if t.type == "wait" and name_key(t.value) == key:
            out = out[:t.start] + format_wait_token(new_name) + out[t.end:]
    return out


# ---------------------------------------------------------------------------
# Plain renderings
# ---------------------------------------------------------------------------

def _render(body: Optional[str], *, tags: str, due: str, wait: str) -> str:
    """Shared renderer. tags: 'name' | 'token'. due / wait: 'drop' | 'name'."""
    body = body or ""
    parsed = parse_block(body)
    pieces: List[str] = []
    pos = parsed.prefix_len
    for t in parsed.tokens:
        pieces.append(body[pos:t.start])
        if t.type == "category":
            pieces.append(t.value if tags == "name" else format_category_token(t.value))
        elif t.type == "wait":
            if wait == "name":
                pieces.append(t.value)
        elif t.type == "due":
            d = dates.parse_iso(t.value) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", t.value) else None
            if due == "name":
                pieces.append(f"{t.value} {dates.fmt_date(d)}" if d else t.value)
            elif d is None:
                pieces.append(body[t.start:t.end])   # unparsed due text stays visible
        pos = t.end
    pieces.append(body[pos:])
    return collapse_ws("".join(pieces))


def display_text(body: Optional[str]) -> str:
    """One-line plain text: no prefix, tags as names, due and wait tokens removed.

    Used for 're: task text' pills, Radar fallbacks, and recap lines.
    """
    return _render(body, tags="name", due="drop", wait="drop")


def search_text(body: Optional[str]) -> str:
    """Text indexed by FTS5: tags and people as plain names, due as ISO plus 'Nov 16, 2026'."""
    return _render(body, tags="name", due="name", wait="name")


@dataclass
class FileParts:
    text: str                  # no prefix, tags as @Name / @[Multi word], due and wait removed, dashes scrubbed
    due: Optional[str]         # ISO date of the first parsed due token
    wait: Optional[str]        # name in the first wait token


def file_parts(body: Optional[str]) -> FileParts:
    """Pieces for generated Markdown (vendor notes, mirror, recaps).

    Callers add '(due Nov 6, 2026; waiting on Pat Lee)' themselves.
    """
    parsed = parse_block(body)
    due_val = parsed.due_value()
    due_iso = due_val if (due_val and re.fullmatch(r"\d{4}-\d{2}-\d{2}", due_val) and dates.parse_iso(due_val)) else None
    text = _render(body, tags="token", due="drop", wait="drop")
    return FileParts(scrub_dashes(text), due_iso, parsed.wait_value())


def file_suffix(due_iso: Optional[str] = None, wait: Optional[str] = None, *extra: str) -> str:
    """' (due Nov 6, 2026; waiting on Pat Lee; opened Oct 28, 2026)' or ''."""
    parts = []
    if due_iso:
        parts.append("due " + dates.fmt_date(due_iso))
    if wait:
        parts.append("waiting on " + wait)
    parts.extend(e for e in extra if e)
    return f" ({'; '.join(parts)})" if parts else ""
