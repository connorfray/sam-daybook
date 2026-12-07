"""Synthetic sources for tests and the acceptance profile.

Everything here writes only under the folder it is given. Nothing reads or
writes the real Vendors root, tracker, matrix, or people seed.

    build_profile_sources(root, today)  creates, under root:
        Vendors/Quillstream, Vendors/Kestrelware, Vendors/Mossgate (Talmere)   (fake vendor folders)
        sources/Renewals_Tracker_TEST.xlsx  (tracker, sheet Renewals)
        sources/Contract_Matrix_TEST.xlsx                     (sheets Deadlines, Contacts)
        sources/People_File_TEST.md                     (section 4 people table)
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Dict, Iterable, List, Optional

TRACKER_FILE = "Renewals_Tracker_TEST.xlsx"
MATRIX_FILE = "Contract_Matrix_TEST.xlsx"
CORE_FILE = "People_File_TEST.md"
VENDOR_FOLDERS = ("Quillstream", "Kestrelware", "Mossgate (Talmere)")

TRACKER_HEADERS = [
    "Renewal Status", "Quarter Due", "Business Owner", "Title", "Reseller", "PO", "PO Issued?",
    "Start Date", "End Date", "Notice Required for Non-renewal?", "Non-renewal Notice By",
    "Previous $", "Renewal $", "Buyer", "Contract Owner", "Intake Ticket",
    "Notes / Next Steps", "Ticket Updated?",
]
DEADLINE_HEADERS = ["vendor", "agreement_id", "deadline_type", "date", "recurrence", "owner", "status", "source_file"]
CONTACT_HEADERS = ["vendor", "name", "role", "email", "side", "last_seen_date", "source_file"]


def _dt(today: date, n: int) -> datetime:
    return datetime.combine(today + timedelta(days=n), datetime.min.time())


def default_tracker_rows(today: date) -> List[Dict]:
    d = lambda n: _dt(today, n)  # noqa: E731
    return [
        {"Renewal Status": "Within 60 days", "Quarter Due": "FY27 Q2", "Business Owner": "Marcus Oyelaran",
         "Title": "Quillstream", "Reseller": "Corvane", "PO": None, "PO Issued?": None,
         "Start Date": d(-325), "End Date": d(40), "Notice Required for Non-renewal?": "Yes",
         "Non-renewal Notice By": d(10), "Previous $": 52000, "Renewal $": 54600,
         "Buyer": "Priyanka Raman", "Contract Owner": "Dana Whitlock",
         "Intake Ticket": "RITM0012345", "Notes / Next Steps": "Three quotes in; 36-month anchor",
         "Ticket Updated?": None},
        {"Renewal Status": "Within 30 days", "Quarter Due": "FY27 Q2", "Business Owner": "Stefan Gallo",
         "Title": "Kestrelware Archive", "Reseller": None, "PO": None, "PO Issued?": None,
         "Start Date": d(-345), "End Date": d(20), "Notice Required for Non-renewal?": "Yes",
         "Non-renewal Notice By": d(-5), "Previous $": 88000, "Renewal $": 91000,
         "Buyer": "Ingrid Solheim", "Contract Owner": "Dana Whitlock",
         "Intake Ticket": None, "Notes / Next Steps": "Population basis still open", "Ticket Updated?": None},
        {"Renewal Status": "Within 30 days", "Quarter Due": "FY27 Q2", "Business Owner": None,
         "Title": "Tidewell", "Reseller": None, "PO": None, "PO Issued?": None,
         "Start Date": d(-335), "End Date": d(30), "Notice Required for Non-renewal?": "No",
         "Non-renewal Notice By": None, "Previous $": 1200, "Renewal $": 1250,
         "Buyer": None, "Contract Owner": None, "Intake Ticket": None,
         "Notes / Next Steps": None, "Ticket Updated?": None},
        {"Renewal Status": "PO Issued", "Quarter Due": "FY27 Q2", "Business Owner": "Jonas Shaw",
         "Title": "Mossgate Code Hosting", "Reseller": "Meridian", "PO": "PO-0098765", "PO Issued?": "Yes",
         "Start Date": d(-315), "End Date": d(50), "Notice Required for Non-renewal?": "No",
         "Non-renewal Notice By": None, "Previous $": 40000, "Renewal $": 41000,
         "Buyer": "Tomas Reyes", "Contract Owner": "Dana Whitlock", "Intake Ticket": None,
         "Notes / Next Steps": None, "Ticket Updated?": None},
        {"Renewal Status": "Beyond 180 days", "Quarter Due": "FY28 Q1", "Business Owner": None,
         "Title": "Sablepoint", "Reseller": None, "PO": None, "PO Issued?": None,
         "Start Date": d(-65), "End Date": d(300), "Notice Required for Non-renewal?": None,
         "Non-renewal Notice By": None, "Previous $": None, "Renewal $": None,
         "Buyer": None, "Contract Owner": None, "Intake Ticket": None,
         "Notes / Next Steps": None, "Ticket Updated?": None},
        {"Renewal Status": "Within 90 days", "Quarter Due": "FY27 Q3", "Business Owner": "Jonas Shaw",
         "Title": "Talmere Data Fabric", "Reseller": None, "PO": None, "PO Issued?": None,
         "Start Date": "1/1/2026", "End Date": (today + timedelta(days=58)).strftime("%m/%d/%Y"),
         "Notice Required for Non-renewal?": "Yes", "Non-renewal Notice By": "TBD",
         "Previous $": 30000, "Renewal $": None, "Buyer": None, "Contract Owner": "Dana Whitlock",
         "Intake Ticket": None, "Notes / Next Steps": "Text dates on purpose", "Ticket Updated?": None},
    ]


def default_deadline_rows(today: date) -> List[List]:
    d = lambda n: _dt(today, n)  # noqa: E731
    return [
        ["Quillstream", "Q-21219", "quote expiry", d(5), "once", "SAM", "Open", "Larkfield 36 mos.pdf"],
        ["Quillstream", "Quillstream|Order Form|2023-10-30", "term end", d(40), "once", "SAM", "Open", "Order Form.pdf"],
        ["Quillstream", "Quillstream|Order Form|2023-10-30", "non-renewal notice", d(10), "once", "SAM", "Open", "Order Form.pdf"],
        ["Kestrelware", "Kestrelware|MSA|2021-07-01", "PO cut", d(12), "once", "SAM", "Unknown", "Kestrelware MSA.pdf"],
        ["Mossgate", "Mossgate|Quote|Q-9", "payment due", d(3), "once", "SAM", "Done", "Mossgate invoice.pdf"],
        ["Kestrelware", "Kestrelware|MSA|2021-07-01", "true-up report", d(70), "annual", "SAM", "Open", "Kestrelware MSA.pdf"],
    ]


def default_contact_rows(today: date) -> List[List]:
    d = lambda n: _dt(today, n)  # noqa: E731
    return [
        ["Quillstream", "Caleb Nwosu", "Account Manager, issued the three renewal quotes", "caleb.nwosu@quillstream.example",
         "Vendor", d(-76), "Re Fw Larkfield Quillstream Renewal.eml"],
        ["Quillstream", "Hannah Lindqvist", "Senior Customer Success Manager", "hannah.lindqvist@quillstream.example",
         "Vendor", d(-83), "Re Fw Larkfield Quillstream Renewal.eml"],
        ["Kestrelware", "Bram de Vries", "Account Executive", "bram.devries@kestrelware.example",
         "Vendor", d(-20), "Kestrelware renewal thread.eml"],
        ["Quillstream", "Marcus Oyelaran", "Quillstream deciding stakeholder", "marcus.oyelaran@larkfield.example",
         "Customer", d(-30), "Re Fw Larkfield Quillstream Renewal.eml"],
        ["Mossgate", "Corvane orders and billing", "Reseller order desk mailbox", "orders@corvane.example",
         "Reseller", d(-10), "Mossgate quote.eml"],
    ]


CORE_MD = """# SAM handover notes

## 3. Doctrine and negotiation principles

Negotiate from what was paid last term.

## 4. Internal people (work directory; vendor contacts sit in the title blocks)

| Person | Role and relevance |
|---|---|
| Priyanka Raman | Senior Sourcing Manager, Procurement; signatory on most SAM instruments |
| Amara Diallo | Director, IT Operations; Dana's manager |
| Marcus Oyelaran | Email platform; Quillstream deciding stakeholder; Cinderpath sizing |
| Ingrid Solheim, Tomas Reyes | Procurement buyers and request owners |
| Elena Brandt; Rosa Mendel | Privacy review; Legal AI and Data Services |

## 5. Portfolio state by title

Nothing here is a person.
"""


def make_tracker(path: Path, rows: Iterable[Dict], headers: Optional[List[str]] = None, header_row: int = 1) -> Path:
    import openpyxl
    headers = headers or TRACKER_HEADERS
    wb = openpyxl.Workbook()
    wb.active.title = "Dashboard"
    wb.active["A1"] = "Dashboard (ignored)"
    ws = wb.create_sheet("Renewals")
    for _ in range(header_row - 1):
        ws.append(["Working Renewals"])
    ws.append(headers)
    for row in rows:
        ws.append([row.get(h) for h in headers])
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    wb.close()
    return path


def make_matrix(path: Path, deadlines: Iterable[List], contacts: Iterable[List]) -> Path:
    import openpyxl
    wb = openpyxl.Workbook()
    wb.active.title = "Agreements"
    ws = wb.create_sheet("Deadlines")
    ws.append(DEADLINE_HEADERS)
    for row in deadlines:
        ws.append(list(row))
    ws = wb.create_sheet("Contacts")
    ws.append(CONTACT_HEADERS)
    for row in contacts:
        ws.append(list(row))
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    wb.close()
    return path


def make_vendors_root(root: Path, names: Iterable[str] = VENDOR_FOLDERS) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for name in names:
        (root / name).mkdir(parents=True, exist_ok=True)
    # pre-existing files the app must never touch
    (root / "Quillstream" / "Quillstream_Brief_2026-10-01.md").write_text(
        "# Quillstream brief\n\nWritten by another tool.\n", encoding="utf-8")
    (root / "Quillstream" / "Order Form 2023.pdf").write_bytes(b"%PDF-1.4 fake order form\n")
    (root / "Kestrelware" / "Kestrelware MSA.pdf").write_bytes(b"%PDF-1.4 fake msa\n")
    return root


def build_profile_sources(root: Path, today: date) -> Path:
    """Create fake Vendors root and test copies of the three sources under root."""
    root = Path(root)
    make_vendors_root(root / "Vendors")
    sources = root / "sources"
    make_tracker(sources / TRACKER_FILE, default_tracker_rows(today))
    make_matrix(sources / MATRIX_FILE, default_deadline_rows(today), default_contact_rows(today))
    (sources / CORE_FILE).write_text(CORE_MD, encoding="utf-8")
    return root
