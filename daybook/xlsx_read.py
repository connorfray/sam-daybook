"""Read-only workbook access (SPEC section 9, "Read-only, without exception").

The original workbook is never opened by openpyxl. It is copied with
shutil.copy2 into a fresh folder under the profile's temp dir, the copy is
opened with read_only=True and data_only=True, wb.close() is always called, and
the copy is deleted in a finally block. Callers pass a reader(wb) function and
get its return value.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import stat
import tempfile
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, TypeVar

from . import dates

log = logging.getLogger("daybook.xlsx_read")

T = TypeVar("T")


class WorkbookUnavailable(Exception):
    """The workbook could not be copied (missing, locked, syncing, offline)."""


def read_workbook_copy(path, tmp_dir, reader: Callable[[Any], T]) -> T:
    src = Path(path)
    if not src.is_file():
        raise WorkbookUnavailable(f"File not found: {src}")
    tmp_root = Path(tmp_dir)
    tmp_root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="xlsx_", dir=str(tmp_root)))
    try:
        dst = work / ("copy" + (src.suffix or ".xlsx"))
        try:
            shutil.copy2(str(src), str(dst))
        except OSError as exc:
            raise WorkbookUnavailable(f"Could not copy {src.name}: {exc}") from exc
        # copy2 carries a read-only attribute over, and Windows cannot delete a read-only
        # file: clear it on the copy (never on the original)
        os.chmod(dst, stat.S_IREAD | stat.S_IWRITE)
        import openpyxl  # imported lazily: keeps app start fast
        # The copy is opened here and handed over as a file object: when openpyxl cannot
        # load it, its traceback keeps openpyxl's own zip handle alive, and an open handle
        # stops the delete below. This handle closes on the way out either way.
        with open(dst, "rb") as fh:
            wb = openpyxl.load_workbook(fh, read_only=True, data_only=True)
            try:
                return reader(wb)
            finally:
                wb.close()
    finally:
        shutil.rmtree(work, ignore_errors=True)
        if work.exists():
            log.warning("could not delete the workbook copy in %s", work)


def norm_header(value: Any) -> str:
    """Header text for matching: lowercased, whitespace collapsed."""
    return " ".join(str(value or "").split()).casefold()


def sheet_rows(ws) -> List[Tuple[Any, ...]]:
    return [tuple(r) for r in ws.iter_rows(values_only=True)]


def find_header_row(rows: Sequence[Sequence[Any]], required: Sequence[str], max_scan: int = 30) -> Optional[int]:
    """Index of the first row (within max_scan) that holds every required header name."""
    need = [norm_header(r) for r in required]
    for i, row in enumerate(rows[:max_scan]):
        cells = {norm_header(c) for c in row if c is not None}
        if all(n in cells for n in need):
            return i
    return None


def header_index(row: Sequence[Any]) -> Dict[str, int]:
    """Normalized header name -> column index (first occurrence wins)."""
    out: Dict[str, int] = {}
    for i, cell in enumerate(row):
        key = norm_header(cell)
        if key and key not in out:
            out[key] = i
    return out


def cell_text(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat() if value.time() == datetime.min.time() else value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value).strip()
    return text or None


# A time after the date ("2026-11-20 00:00:00", "2026-11-20T14:30", "11/20/2026 2:30 PM")
_TIME_TAIL_RE = re.compile(
    r"(?<=\d)(?:T|\s+)(\d{1,2}):(\d{2})(?::(\d{2})(?:\.\d{1,6})?)?(?:\s*([AaPp])\.?[Mm]\.?)?$")
_MDY_RE = re.compile(r"(\d{1,2})([/.-])(\d{1,2})\2(\d{2}|\d{4})")            # 11/16/2026, 11-16-26
_YMD_RE = re.compile(r"(\d{4})([/.-])(\d{1,2})\2(\d{1,2})")                  # 2026-11-16, 2026/11/16
_MON_D_Y_RE = re.compile(r"([A-Za-z]+)\.?\s+(\d{1,2}),?\s+(\d{4})")           # Nov 16, 2026
_D_MON_Y_RE = re.compile(r"(\d{1,2})(?:\s+|-)([A-Za-z]+)\.?(?:,?\s+|-)(\d{2}|\d{4})")   # 16-Nov-2026


def _date_part(text: str) -> str:
    """text without a valid time after the date or a weekday name before it."""
    m = _TIME_TAIL_RE.search(text)
    if m:
        hour, minute, second = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
        if minute < 60 and second < 60 and (1 <= hour <= 12 if m.group(4) else hour < 24):
            text = text[:m.start()]
    m = re.fullmatch(r"([A-Za-z]+)\.?,?\s+(.+)", text)
    if m and m.group(1).lower() in dates.WEEKDAY_WORDS:
        text = m.group(2)
    return text.strip()


def _year(text: str) -> int:
    year = int(text)
    return 2000 + year if year < 100 else year


def cell_date(value: Any) -> Tuple[Optional[str], Optional[str]]:
    """(iso_date, text). Excel dates and parseable text give an ISO date; anything else keeps its text.

    Text forms: 2026-11-16, 2026/11/16, 11/16/2026, 11/16/26, 11-16-2026, Nov 16, 2026,
    November 16 2026, 16-Nov-2026, 16 Nov 2026, any of them with a time after the date
    (2026-11-16 00:00:00, 11/16/2026 2:30 PM) or a weekday before it (Mon, Nov 16, 2026).
    """
    if value is None:
        return None, None
    if isinstance(value, datetime):
        return value.date().isoformat(), None
    if isinstance(value, date):
        return value.isoformat(), None
    text = cell_text(value)
    if not text:
        return None, None
    d = _date_part(text)
    try:
        m = _MDY_RE.fullmatch(d)
        if m:
            return date(_year(m.group(4)), int(m.group(1)), int(m.group(3))).isoformat(), None
        m = _YMD_RE.fullmatch(d)
        if m:
            return date(int(m.group(1)), int(m.group(3)), int(m.group(4))).isoformat(), None
        m = _MON_D_Y_RE.fullmatch(d)
        if m and m.group(1).lower() in dates.MONTH_WORDS:
            return date(int(m.group(3)), dates.MONTH_WORDS[m.group(1).lower()], int(m.group(2))).isoformat(), None
        m = _D_MON_Y_RE.fullmatch(d)
        if m and m.group(2).lower() in dates.MONTH_WORDS:
            return date(_year(m.group(3)), dates.MONTH_WORDS[m.group(2).lower()], int(m.group(1))).isoformat(), None
    except ValueError:              # 2/30/2026, 31-Nov-2026
        pass
    return None, text
