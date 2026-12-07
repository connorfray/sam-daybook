"""Turn the shared demo portfolio (portfolio.json) into the renewals tracker rows of one day.

portfolio.json holds per-title facts with no dates in them (days to the term end, notice days, annual amounts,
PO state, owner and so on; its "fields" entry explains each one). SAM Runway's demo generator writes it; every
demo of the SAM family carries an unchanged copy of it and of this module, so on the same day each demo shows
the same term end, notice date, amounts and status for a title.

    doc = load()                                  portfolio.json beside this file
    rows = resolve(doc, datetime.date.today())    one dict per title, with real dates
    tracker_headers(rows[0]["fy_label"])          the tracker's header row
    tracker_cells(row)                            that row's cells, in header order

Standard library only. The date rules here are the generator's own (tools/demo/_demo_io.py and
_demo_portfolio.py in SAM Runway); a test there compares the two on many days.
"""
from __future__ import annotations

import calendar
import datetime as dt
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
PORTFOLIO_FILE = os.path.join(HERE, "portfolio.json")
STATUS_WINDOWS = (30, 60, 90, 120, 180)


# ---------------------------------------------------------------- dates and fiscal years
def add_months(d: dt.date, months: int) -> dt.date:
    """Calendar month addition with the day clamped to the month's length."""
    total = d.month - 1 + months
    year, month = d.year + total // 12, total % 12 + 1
    return dt.date(year, month, min(d.day, calendar.monthrange(year, month)[1]))


def fy_of(d: dt.date, start_month: int) -> int:
    """Fiscal year number, named for the calendar year it ends in."""
    return d.year + 1 if (start_month > 1 and d.month >= start_month) else d.year


def fy_label(fy: int) -> str:
    return f"FY{fy % 100:02d}"


def fy_bounds(fy: int, start_month: int) -> tuple[dt.date, dt.date]:
    """First and last day of a fiscal year."""
    first = dt.date(fy - 1 if start_month > 1 else fy, start_month, 1)
    return first, add_months(first, 12) - dt.timedelta(days=1)


def fy_split(start: dt.date, end: dt.date, cost: float, start_month: int) -> dict[int, float]:
    """A term's cost spread over the fiscal years it covers, by days (both dates count)."""
    if not cost or end < start:
        return {}
    days = (end - start).days + 1
    out: dict[int, float] = {}
    d, counted, shared = start, 0, 0.0
    while d <= end:
        fy = fy_of(d, start_month)
        last = min(end, fy_bounds(fy, start_month)[1])
        counted += (last - d).days + 1
        upto = round(cost * counted / days, 2)
        out[fy] = round(upto - shared, 2)
        shared = upto
        d = last + dt.timedelta(days=1)
    return out


def quarter(d: dt.date, start_month: int) -> str:
    """FY27 Q3"""
    return f"{fy_label(fy_of(d, start_month))} Q{((d.month - start_month) % 12) // 3 + 1}"


def mdy(d: dt.date) -> str:
    """12/5/26"""
    return f"{d.month}/{d.day}/{d.year % 100:02d}"


def status_for(kind: str, end: dt.date | None, day: dt.date) -> str:
    """The tracker's Renewal Status rule, as of a day."""
    if kind == "po":
        return "PO Issued"
    if kind == "nr":
        return "Not Renewing"
    if kind == "req":
        return "REQ in Progress"
    if end is None:
        return "No end date"
    days = (end - day).days
    if days < 0:
        return "Overdue / Lapsed"
    return next((f"Within {n} days" for n in STATUS_WINDOWS if days <= n), "Beyond 180 days")


# ---------------------------------------------------------------- the portfolio on one day
def load(path: str | None = None) -> dict:
    with open(path or PORTFOLIO_FILE, encoding="utf-8") as fh:
        return json.load(fh)


def resolve_title(t: dict, today: dt.date, start_month: int) -> dict:
    """One title's facts with real dates and amounts for today. Keeps every key of t and adds: start, end,
    notice_by (dates or None), days_to_end (always a number), status, fy_qtr_due, fy_label, previous_dollars,
    po_cell and notes_cell."""
    fy = fy_of(today, start_month)
    fy_start, fy_end = fy_bounds(fy, start_month)
    if t["term"] == "fiscal_year":
        start, end = fy_start, fy_end
    else:
        end = today + dt.timedelta(days=t["days_to_end"])
        if t["fy_floor_days"] is not None and end < fy_start:
            end = min(fy_start + dt.timedelta(days=t["fy_floor_days"]), today - dt.timedelta(days=2))
        start = add_months(end, -12 * t["term_years"]) + dt.timedelta(days=1)
    notice_by = None
    if t["notice_days"] is not None:
        notice_by = add_months(end, t["notice_shift_months"]) - dt.timedelta(days=t["notice_days"])

    basis = t["previous"]["basis"]
    total = 0.0
    for a, b, cost in t["sn_terms"]:
        s, e = add_months(end, a) + dt.timedelta(days=1), add_months(end, b)
        total += fy_split(s, e, cost, start_month).get(fy - 1, 0.0)
    sn_previous = round(total, 2) or None
    if basis == "fixed":
        previous = t["previous"]["amount"]
    elif basis == "blank":
        previous = None
    elif basis == "edited" and sn_previous:
        previous = float(round(sn_previous * t["previous"]["factor"] / 100.0) * 100)
    else:
        previous = sn_previous

    out = dict(t)
    out.update({
        "start": start, "end": end, "notice_by": notice_by, "days_to_end": (end - today).days,
        "status": status_for(t["kind"], end, today), "fy_qtr_due": quarter(end, start_month),
        "fy_label": fy_label(fy), "previous_dollars": previous, "po_cell": t["po"] or t["req"],
        "notes_cell": " ".join(f"{mdy(today - dt.timedelta(days=n))}: {text}" for n, text in t["notes"]) or None,
    })
    return out


def resolve(doc: dict, today: dt.date) -> list[dict]:
    """Every title of the portfolio as it stands on today, in tracker order."""
    month = int(doc["fiscal_year_start_month"])
    return [resolve_title(t, today, month) for t in doc["titles"]]


# ---------------------------------------------------------------- the tracker sheet (SAM Runway's format)
TRACKER_SHEET = "Renewals"
NOTES_COLUMN = "Notes / Next Steps"


def tracker_headers(label: str) -> list[str]:
    """Row 1 of the Renewals sheet; label is the fiscal year of the build day, for example FY27."""
    return ["Renewal Status", "FY Qtr Due", "Service Owner", "Title", "Reseller", "PO", "PO Issued?", "Start Date",
            "End Date", "Notice Required for Non-renewal?", "Non-renewal Notice By", "Previous $", f"{label} $",
            "Procurement Assignee", "SAM Owner", "Procurement Case #", NOTES_COLUMN, "Updated in SN?"]


def tracker_cells(r: dict) -> list:
    """One resolved row as tracker cells, in tracker_headers order (dates are datetime.date)."""
    return [r["status"], r["fy_qtr_due"], r["owner"], r["title"], r["reseller_cell"], r["po_cell"], r["po_issued"],
            r["start"], r["end"], r["notice_required"], r["notice_by"], r["previous_dollars"], r["fy_dollars"],
            r["procurement_assignee"], r["sam_owner"], r["case"], r["notes_cell"], r["updated_in_sn"]]
