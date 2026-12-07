"""Text helpers for everything the app writes (SPEC section 14).

- scrub_dashes(): em dashes (U+2014, and U+2015) and spaced en dashes (U+2013
  with whitespace on both sides) become commas with tidy spacing. Used on every
  generated file, recap, and UI string built from user text. The database keeps
  the user's original text.
- slug(): a file-name slug (non-alphanumerics to "_").
- split_folder_name(): vendor folder name normalization (trailing parenthetical
  becomes an alias; dash-joined names stay whole).
- fix_surrogates(), fix_surrogates_deep(): half an emoji (a lone UTF-16 surrogate,
  which a JSON escape can carry) becomes U+FFFD, because SQLite and every file the
  app writes need text that encodes as UTF-8.
"""
from __future__ import annotations

import re
from typing import Any, Optional, Tuple

EM_DASH = chr(0x2014)
HORIZONTAL_BAR = chr(0x2015)
EN_DASH = chr(0x2013)
_SURROGATE = re.compile("[" + chr(0xD800) + "-" + chr(0xDFFF) + "]")

_LINE_START_DASH = re.compile(
    r"(?m)^([ \t]*(?:[-*+][ \t]+|\d+[.)][ \t]+|#{1,6}[ \t]+|>[ \t]*)?)[ \t]*["
    + EM_DASH + HORIZONTAL_BAR + EN_DASH + r"][ \t]*"
)
_EM = re.compile(r"[ \t]*[" + EM_DASH + HORIZONTAL_BAR + r"][ \t]*")
_SPACED_EN = re.compile(r"[ \t]+" + EN_DASH + r"[ \t]+")
_FORBIDDEN = re.compile(EM_DASH + r"|\s" + EN_DASH + r"\s")
_SENTINEL = "\x00"


def has_forbidden_dash(text: str) -> bool:
    """True when text holds an em dash or a spaced en dash (what the lint test rejects)."""
    return bool(text) and _FORBIDDEN.search(text) is not None


def scrub_dashes(text: Optional[str]) -> str:
    """Replace em dashes and spaced en dashes with commas and tidy the spacing.

    'Quote came in <em dash> 3% uplift' -> 'Quote came in, 3% uplift'
    'word<em dash>word' -> 'word, word'
    '- <em dash> note' -> '- note'          (a dash right after a list marker is dropped)
    'ends with <em dash>' -> 'ends with'     (a dash at line end is dropped)
    'a, <em dash> b' -> 'a, b'              (no doubled commas)
    Unspaced en dashes in ranges ('2023<en dash>2026') are left alone.
    """
    if not text:
        return text or ""
    if EM_DASH not in text and HORIZONTAL_BAR not in text and EN_DASH not in text:
        return text
    s = _LINE_START_DASH.sub(r"\1", text)
    s = _EM.sub(_SENTINEL, s)
    s = _SPACED_EN.sub(_SENTINEL, s)
    if _SENTINEL not in s:
        return s
    # a dash at the end of a line disappears
    s = re.sub(_SENTINEL + r"+(?=[ \t]*(?:\r?\n|$))", "", s)
    # merge with neighbouring commas so we never write ", ,"
    s = re.sub(r"[ \t]*,[ \t]*" + _SENTINEL, _SENTINEL, s)
    s = re.sub(_SENTINEL + r"[ \t]*,[ \t]*", _SENTINEL, s)
    # before closing punctuation, or after an opening bracket, the dash just goes
    s = re.sub(_SENTINEL + r"+(?=[ \t]*[.;:!?)\]])", "", s)
    s = re.sub(r"(?<=[(\[])[ \t]*" + _SENTINEL + r"+[ \t]*", "", s)
    s = re.sub(_SENTINEL + r"+[ \t]*", ", ", s)
    return s


def slug(name: str, fallback: str = "Untitled") -> str:
    """'Emberwick - Hosting' -> 'Emberwick_Hosting'."""
    value = re.sub(r"[^A-Za-z0-9]+", "_", name or "").strip("_")
    value = value[:60].strip("_")
    return value or fallback


_PAREN = re.compile(r"^(.*?)\s*\(([^()]*)\)\s*$")


def split_folder_name(folder_name: str) -> Tuple[str, Optional[str]]:
    """'Lumenfold (Fennick Software Supply)' -> ('Lumenfold', 'Fennick Software Supply'). No parenthetical -> (name, None)."""
    name = (folder_name or "").strip()
    m = _PAREN.match(name)
    if m and m.group(1).strip():
        inner = m.group(2).strip()
        return m.group(1).strip(), (inner or None)
    return name, None


def name_key(name: str) -> str:
    """Case-insensitive key for names and aliases: casefolded, inner whitespace collapsed."""
    return " ".join((name or "").split()).casefold()


def collapse_ws(text: str) -> str:
    return " ".join((text or "").split())


def fix_surrogates(text: str) -> str:
    """text with every lone UTF-16 surrogate (half an emoji) replaced by U+FFFD.

    A high surrogate followed by a low one (an emoji that arrived as two halves) becomes
    the character it encodes. Text without surrogates comes back unchanged (same object).
    """
    if not text or _SURROGATE.search(text) is None:
        return text
    return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


def fix_surrogates_deep(value: Any) -> Any:
    """A copy of a parsed JSON value with fix_surrogates applied to every string, dict keys
    included. Lists and tuples come back as lists; other values as they are. No recursion,
    so any nesting depth json.loads accepts is fine; the input is never changed."""
    def fresh(item: Any) -> Tuple[Any, Any]:
        """(new value, source container to copy into it, or None)."""
        if isinstance(item, str):
            return fix_surrogates(item), None
        if isinstance(item, dict):
            return {}, item
        if isinstance(item, (list, tuple)):
            return [], item
        return item, None

    out, source = fresh(value)
    stack = [(out, source)] if source is not None else []
    while stack:
        target, source = stack.pop()
        pairs = source.items() if isinstance(source, dict) else enumerate(source)
        for key, item in pairs:
            new, inner = fresh(item)
            if isinstance(target, dict):
                target[fix_surrogates(key) if isinstance(key, str) else key] = new
            else:
                target.append(new)
            if inner is not None:
                stack.append((new, inner))
    return out
