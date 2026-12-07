"""Dates, times, and the app clock.

Every module asks this module for "now" and "today" so tests can pin the clock
with set_clock(). All times are local and naive (the PC's time zone).

Display formats (SPEC section 14): "Nov 3, 2026" in UI and prose, ISO
"2026-11-03" in file names and tokens, times like "3:42 PM".
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Callable, Optional, Union

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
MONTHS_FULL = ["january", "february", "march", "april", "may", "june", "july", "august",
               "september", "october", "november", "december"]
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

WEEKDAY_WORDS = {
    "mon": 0, "monday": 0,
    "tue": 1, "tues": 1, "tuesday": 1,
    "wed": 2, "weds": 2, "wednesday": 2,
    "thu": 3, "thur": 3, "thurs": 3, "thursday": 3,
    "fri": 4, "friday": 4,
    "sat": 5, "saturday": 5,
    "sun": 6, "sunday": 6,
}
MONTH_WORDS = {}
for _i, _full in enumerate(MONTHS_FULL):
    MONTH_WORDS[_full] = _i + 1
    MONTH_WORDS[_full[:3]] = _i + 1
MONTH_WORDS["sept"] = 9

DateLike = Union[date, datetime, str, None]

# Dates the app accepts as days, ranges, and typed dates. Date math near year 9999
# overflows (Coming up and recap ranges add days), so input outside this is refused.
MIN_YEAR = 1900
MAX_YEAR = 2999

_now_fn: Optional[Callable[[], datetime]] = None


# ---------------------------------------------------------------------------
# Clock
# ---------------------------------------------------------------------------

def set_clock(fn: Optional[Callable[[], datetime]]) -> None:
    """Pin the clock (tests). Pass None to return to the real clock."""
    global _now_fn
    _now_fn = fn


def now() -> datetime:
    value = _now_fn() if _now_fn is not None else datetime.now()
    return value.replace(tzinfo=None)


def today() -> date:
    return now().date()


def now_iso() -> str:
    """Timestamp for created_at / updated_at: local time with microseconds, sortable as text."""
    return now().isoformat(timespec="microseconds")


def today_iso() -> str:
    return today().isoformat()


# ---------------------------------------------------------------------------
# Conversion
# ---------------------------------------------------------------------------

def parse_iso(value) -> Optional[date]:
    """'2026-11-03' (or a longer ISO timestamp) -> date. Anything else -> None."""
    if not value:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    m = re.match(r"^\s*(\d{4})-(\d{1,2})-(\d{1,2})", str(value))
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def parse_iso_datetime(value) -> Optional[datetime]:
    if not value:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    try:
        return datetime.fromisoformat(str(value).strip()).replace(tzinfo=None)
    except ValueError:
        d = parse_iso(value)
        return datetime(d.year, d.month, d.day) if d else None


def to_date(value: DateLike) -> Optional[date]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return parse_iso(value)


def iso(value: DateLike) -> Optional[str]:
    d = to_date(value)
    return d.isoformat() if d else None


def in_range(d: Optional[date]) -> Optional[date]:
    """d when its year is within MIN_YEAR..MAX_YEAR, else None."""
    return d if d is not None and MIN_YEAR <= d.year <= MAX_YEAR else None


def add_days(value: DateLike, n: int) -> date:
    return to_date(value) + timedelta(days=n)


def days_between(a: DateLike, b: DateLike) -> int:
    """Whole days from a to b (positive when b is later)."""
    return (to_date(b) - to_date(a)).days


def week_start(value: DateLike) -> date:
    """Monday of the week containing value."""
    d = to_date(value)
    return d - timedelta(days=d.weekday())


# ---------------------------------------------------------------------------
# Display
# ---------------------------------------------------------------------------

def fmt_date(value: DateLike) -> str:
    """'Nov 3, 2026'. Empty string for None."""
    d = to_date(value)
    if d is None:
        return ""
    return f"{MONTHS[d.month - 1]} {d.day}, {d.year}"


def fmt_month_day(value: DateLike) -> str:
    """'Nov 20'."""
    d = to_date(value)
    if d is None:
        return ""
    return f"{MONTHS[d.month - 1]} {d.day}"


def fmt_date_short(value: DateLike) -> str:
    """'Mon, Nov 16' (due chips)."""
    d = to_date(value)
    if d is None:
        return ""
    return f"{WEEKDAYS[d.weekday()]}, {MONTHS[d.month - 1]} {d.day}"


def fmt_weekday_date(value: DateLike) -> str:
    """'Tue, Nov 3, 2026' (day header)."""
    d = to_date(value)
    if d is None:
        return ""
    return f"{WEEKDAYS[d.weekday()]}, {MONTHS[d.month - 1]} {d.day}, {d.year}"


def fmt_time(value) -> str:
    """'3:42 PM'."""
    dt = parse_iso_datetime(value) if not isinstance(value, datetime) else value
    if dt is None:
        return ""
    hour = dt.hour % 12 or 12
    return f"{hour}:{dt.minute:02d} {'AM' if dt.hour < 12 else 'PM'}"


def fmt_datetime(value) -> str:
    """'Nov 3, 2026, 3:42 PM'."""
    dt = parse_iso_datetime(value) if not isinstance(value, datetime) else value
    if dt is None:
        return ""
    return f"{fmt_date(dt)}, {fmt_time(dt)}"


def fy_start_month(value: object) -> int:
    """The month a fiscal year starts in (setting fiscal_year_start_month): a whole number from 1 to 12, else 1."""
    return value if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 12 else 1


def fy_year(value: DateLike, start_month: object) -> int:
    """The fiscal year a date falls in, named for the calendar year it ends in. Starting in January, that is the
    calendar year; starting in July, it runs July to June and is named for the June it ends in."""
    d = to_date(value)
    start = fy_start_month(start_month)
    return d.year + 1 if start > 1 and d.month >= start else d.year


def fy_quarter(value: DateLike, start_month: object) -> str:
    """'FY27 Q2' for Nov 3, 2026 with a fiscal year that starts in July, 'FY26 Q4' with one that starts in January:
    the quarters count from the start month."""
    d = to_date(value)
    start = fy_start_month(start_month)
    quarter = ((d.month - start) % 12) // 3 + 1
    return f"FY{fy_year(d, start) % 100:02d} Q{quarter}"


# ---------------------------------------------------------------------------
# Parsing typed dates
# ---------------------------------------------------------------------------

def _closest_year(month: int, day: int, base: date) -> Optional[date]:
    """Month/day without a year: the year that puts the date closest to base."""
    best = None
    for year in (base.year - 1, base.year, base.year + 1):
        try:
            cand = date(year, month, day)
        except ValueError:
            continue
        if best is None:
            best = cand
            continue
        gap, best_gap = abs((cand - base).days), abs((best - base).days)
        if gap < best_gap or (gap == best_gap and cand > best):
            best = cand
    return best


def _full_year(text: str) -> int:
    year = int(text)
    return 2000 + year if year < 100 else year


def _parse_common(s: str, base: date) -> Optional[date]:
    """Forms shared by due dates and date jumps. s is lowercased and trimmed."""
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})(?:/(\d{2}|\d{4}))?", s)
    if m:
        month, day = int(m.group(1)), int(m.group(2))
        if m.group(3):
            try:
                return date(_full_year(m.group(3)), month, day)
            except ValueError:
                return None
        return _closest_year(month, day, base)
    if s in ("today", "tod", "now"):
        return base
    if s in ("tomorrow", "tom", "tmrw", "tmr", "tmw"):
        return base + timedelta(days=1)
    if s in ("yesterday", "yday", "yest"):
        return base - timedelta(days=1)
    m = re.fullmatch(r"([+-])(\d{1,3})([dw]?)", s)
    if m:
        n = int(m.group(2)) * (7 if m.group(3) == "w" else 1)
        return base + timedelta(days=n if m.group(1) == "+" else -n)
    return None


def parse_due(expr, base: DateLike = None) -> Optional[date]:
    """A due-date expression typed after 'due:' -> date, or None if it does not parse.

    Accepted: 2026-11-16, 11/16, 11/16/26, 11/16/2026, today, tomorrow (tom, tmrw),
    yesterday, +3 (days), +3d, +2w, and weekday names (mon ... sun, monday ...).
    A weekday name means its next occurrence strictly after base (Friday typed on
    a Friday means next week's Friday). Month/day without a year takes the year
    that puts the date closest to base.
    """
    if expr is None:
        return None
    base_d = to_date(base) or today()
    s = str(expr).strip().lower().rstrip(".,;:!?)")
    if not s:
        return None
    d = _parse_common(s, base_d)
    if d is not None:
        return in_range(d)
    if s in WEEKDAY_WORDS:
        delta = (WEEKDAY_WORDS[s] - base_d.weekday()) % 7
        return in_range(base_d + timedelta(days=delta or 7))
    return None


def parse_human_date(text, base: DateLike = None) -> Optional[date]:
    """Date typed into the Ctrl+K palette or a date box -> date, or None.

    Accepts everything parse_due accepts, plus 'oct 28', 'october 28 2026',
    'oct 28, 2026', '28 oct', 'last fri', 'next mon'. A bare weekday name means
    its most recent occurrence on or before base (jumping back to a day).
    """
    if text is None:
        return None
    try:
        return in_range(_parse_human(text, to_date(base) or today()))
    except OverflowError:          # +999 days from a date near the end of the calendar
        return None


def _parse_human(text, base_d: date) -> Optional[date]:
    s = " ".join(str(text).strip().lower().replace(",", " ").split())
    if not s:
        return None
    d = _parse_common(s, base_d)
    if d is not None:
        return d
    if s in WEEKDAY_WORDS:
        return base_d - timedelta(days=(base_d.weekday() - WEEKDAY_WORDS[s]) % 7)
    m = re.fullmatch(r"(last|next|this) ([a-z]+)", s)
    if m and m.group(2) in WEEKDAY_WORDS:
        wd = WEEKDAY_WORDS[m.group(2)]
        if m.group(1) == "last":
            return base_d - timedelta(days=((base_d.weekday() - wd) % 7) or 7)
        if m.group(1) == "next":
            return base_d + timedelta(days=((wd - base_d.weekday()) % 7) or 7)
        return week_start(base_d) + timedelta(days=wd)
    m = re.fullmatch(r"([a-z]+)\.? (\d{1,2})(?:st|nd|rd|th)?(?: (\d{2}|\d{4}))?", s)
    if m and m.group(1) in MONTH_WORDS:
        return _month_day(MONTH_WORDS[m.group(1)], int(m.group(2)), m.group(3), base_d)
    m = re.fullmatch(r"(\d{1,2})(?:st|nd|rd|th)? ([a-z]+)\.?(?: (\d{2}|\d{4}))?", s)
    if m and m.group(2) in MONTH_WORDS:
        return _month_day(MONTH_WORDS[m.group(2)], int(m.group(1)), m.group(3), base_d)
    return None


def _month_day(month: int, day: int, year_text: Optional[str], base: date) -> Optional[date]:
    if year_text:
        try:
            return date(_full_year(year_text), month, day)
        except ValueError:
            return None
    return _closest_year(month, day, base)
