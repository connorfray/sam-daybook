"""Mock API for the SAM Daybook front-end harness (scripts/fe_harness.py).

Every GET endpoint in docs/CONTRACTS.md section 12 answers with realistic data in the exact
JSON shapes of section 5. POST and PATCH handlers change a per-session copy of the data and
echo plausible results: ops return the upserted blocks with new updated_at values, task
actions rewrite the body like the server does, settings persist for the session, and so on.
Text, tokens, and dates go through the real daybook.parse and daybook.dates.

The clock is pinned to Tue Nov 3, 2026, 3:42 PM (MOCK_NOW), the same as tests/conftest.py.

Extending (other engineers): add scripts/fe_mocks_<name>.py with

    HANDLERS = {"GET /api/library": my_handler, "POST /api/x/{id}/y": other}
    def seed(db): ...        # optional: change the fixture data before each session

Files load in name order after this one; a later file's handler replaces an earlier one with
the same key. A literal path segment beats a {placeholder} when both match.

A handler gets one MockRequest and returns
    obj                              JSON, status 200
    (status, obj)                    JSON with a status
    Reply(status, json=..., text=..., headers=...)
MockRequest: method, path, params (from {placeholders}), query (dict of str), body (parsed
JSON or None), headers (lower-case keys), client_id, db (this session's data, a dict).
The harness records every request (method, path, query, body, headers, status, response),
so tests assert on request bodies through the `requests` list from open_app().
Useful helpers for handlers: block_json, task_json, get_day, radar, coming_up, record,
person_page, append_block, analyze, find_category, find_person, now_stamp.
"""
from __future__ import annotations

import copy
import html
import re
import sys
import uuid
import zlib
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from daybook import dates, help_text, parse, sources  # noqa: E402
from daybook.categories import VENDOR_WITH_FOLDER  # noqa: E402  (PATCH kind on a vendor with a folder)
from daybook.config import acceptance_profile  # noqa: E402
from daybook.jobs import LOCKED_DETAIL, RETRY_DETAIL  # noqa: E402  (a vendor file still locked after its tries)
from daybook.places import APP_FOLDER  # noqa: E402
from daybook.app import FISCAL_MONTH_ERROR, MAX_NAME, ORGANIZATION_IS_A_SIDE  # noqa: E402  (clean_setting's checks)
from daybook.app import SETTING_CHOICES  # noqa: E402  (the looks)
from daybook.people import INTERNAL, SIDES  # noqa: E402  (the internal side as the API answers it)
from daybook.text import collapse_ws, name_key  # noqa: E402

# An organization's values for the settings a new install leaves neutral: the mocks hold them, so every check is
# that organization's view unless it passes a new install's (NEW_INSTALL_SETTINGS)
ORG_SETTINGS = {"servicenow_base_url": "https://larkfield.service-now.example", "fiscal_year_start_month": 7,
                   "organization_name": "Larkfield"}
NEW_INSTALL_SETTINGS = {"servicenow_base_url": "", "fiscal_year_start_month": 1, "organization_name": ""}

MOCK_NOW = datetime(2026, 11, 3, 15, 42, 0)
TODAY = MOCK_NOW.date()
TODAY_ISO = TODAY.isoformat()
VERSION = "0.1.0"
FEED_AS_OF = "2026-11-03T08:01:12.000000"
MIRROR_WRITTEN_AT = "2026-11-03T15:40:12.000000"      # the newest file in the folder Claude reads
OTHER_WINDOW = "other-window"


# ---------------------------------------------------------------------------
# Request and reply types
# ---------------------------------------------------------------------------

@dataclass
class Reply:
    status: int = 200
    json: Any = None
    text: Optional[str] = None
    headers: Dict[str, str] = field(default_factory=dict)


@dataclass
class MockRequest:
    method: str
    path: str
    params: Dict[str, str]
    query: Dict[str, str]
    body: Any
    headers: Dict[str, str]
    db: Dict[str, Any]

    @property
    def client_id(self) -> str:
        return self.headers.get("x-daybook-client") or "unknown"


class MockError(Exception):
    """Raise inside a handler to answer {"error": message} with a status."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def iso(d: date) -> str:
    return d.isoformat()


def d_(n: int) -> str:
    """Today plus n days, ISO."""
    return iso(TODAY + timedelta(days=n))


def now_stamp(db) -> str:
    """Unique, increasing updated_at values near MOCK_NOW."""
    db["seq"] = db.get("seq", 0) + 1
    return (MOCK_NOW + timedelta(milliseconds=db["seq"])).isoformat(timespec="microseconds")


# ---------------------------------------------------------------------------
# Fixture data
# ---------------------------------------------------------------------------

PROFILE = acceptance_profile()
INSTALL_ID = "mock-install"       # Database.install_id() on a real server: 32 hex characters, one per database
VENDORS_ROOT = str(PROFILE.root / "Vendors")
# bootstrap "setup": the folder the first-run card offers (places.documents_folder() / "SAM Daybook" on a real PC)
SUGGESTED_MIRROR = str(PROFILE.root / "Documents" / APP_FOLDER)
# app.START_AT_LOGIN_REMOVABLE: PATCH start_at_login true while the app runs from a removable drive
START_AT_LOGIN_REMOVABLE = "Not available while SAM Daybook runs from a removable drive."
# app.OTHER_COPY, answered with 421 (app.SecurityMiddleware) to a request whose X-Daybook-Install names another
# database than db["install_id"]: a window of another copy of the app, whose own server stopped
OTHER_COPY = ("This window belongs to another copy of SAM Daybook. Close it, then start SAM Daybook from its desktop "
              "icon.")
OTHER_COPY_STATUS = 421


def _cat(cid, name, kind, *, aliases=(), folder=None, pinned=False, hidden=False, folder_missing=False,
         source=None, sync=None, notes=None):
    return {
        "id": cid,
        "name": name,
        "kind": kind,
        "aliases": list(aliases),
        "folder_path": f"{VENDORS_ROOT}\\{folder}" if folder else None,
        "folder_name": folder,
        "notes_filename": notes,
        "sync_enabled": bool(kind == "vendor" if sync is None else sync),
        "color": zlib.crc32(name_key(name).encode()) % 10,
        "pinned": pinned,
        "hidden": hidden,
        "folder_missing": folder_missing,
        "source": source or ("folder" if folder else "seed" if kind == "topic" else "user"),
        "token": parse.format_category_token(name),
    }


def _categories():
    return [
        _cat(1, "Quillstream", "vendor", aliases=["Osprey"], folder="Quillstream", pinned=True, notes="Quillstream_Notes.md"),
        _cat(2, "Kestrelware", "vendor", folder="Kestrelware", pinned=True, notes="Kestrelware_Notes.md"),
        _cat(3, "Driftline", "vendor", folder="Driftline", pinned=True),
        _cat(4, "Aldertree", "vendor", aliases=["Clover"], folder="Aldertree", pinned=True, notes="Aldertree_Notes.md"),
        _cat(5, "Emberwick - Hosting", "vendor", folder="Emberwick - Hosting"),
        _cat(6, "Lumenfold", "vendor", aliases=["Fennick Software Supply"], folder="Lumenfold (Fennick Software Supply)", notes="Lumenfold_Notes.md"),
        _cat(7, "Mossgate", "vendor", aliases=["Talmere"], folder="Mossgate (Talmere)", notes="Mossgate_Notes.md"),
        _cat(8, "Cinderpath", "vendor", folder="Cinderpath", folder_missing=True, notes="Cinderpath_Notes.md"),
        _cat(9, "Cobaltine", "vendor", folder="Cobaltine"),
        _cat(10, "Sablepoint", "vendor", folder="Sablepoint", hidden=True, sync=False),
        _cat(11, "Cloud suite rollout", "topic", pinned=True),
        _cat(12, "AI tools intake", "topic"),
        _cat(13, "Helpdesk", "topic"),
        _cat(14, "Receipts and purchasing card", "topic"),
        _cat(15, "Tooling and trackers", "topic"),
        _cat(16, "Team check-ins", "topic"),
    ]


def _person(pid, name, role=None, org=None, side=INTERNAL, email=None, vendor=None, active=True, notes=None,
            source="core_md", locked=()):
    return {"id": pid, "name": name, "role": role, "org": org, "side": side, "email": email,
            "vendor_category_id": vendor, "active": active, "notes": notes, "source": source,
            "locked_fields": list(locked)}


def _people():
    return [
        _person(1, "Priya Raman", "Senior Sourcing Manager", "Procurement", email="priya.raman@larkfield.example",
                notes="Signatory on most SAM instruments"),
        _person(2, "Amara Diallo", "Director, IT Operations", "ITS", email="amara.diallo@larkfield.example", notes="Dana's manager"),
        _person(3, "Marcus Oyelaran", "Email platform owner", "ITS", email="marcus.oyelaran@larkfield.example",
                notes="Quillstream deciding stakeholder; Cinderpath sizing"),
        _person(4, "Ingrid Solheim", "Procurement buyer", "Procurement", email="ingrid.solheim@larkfield.example"),
        _person(5, "Tomas Reyes", "Procurement buyer", "Procurement", email="tomas.reyes@larkfield.example"),
        _person(6, "Elena Brandt", "Privacy review", "Privacy Office", email="elena.brandt@larkfield.example"),
        _person(7, "Rosa Mendel", "Legal, AI and Data Services", "Legal", email="rosa.mendel@larkfield.example"),
        _person(8, "Joon-ho Park", "Security architect", "Information Security", email="joonho.park@larkfield.example",
                source="manual", locked=["role"]),
        _person(9, "Stefan Gallo", "Archive business owner", "ITS", email="stefan.gallo@larkfield.example"),
        _person(10, "Caleb Nwosu", "Account Manager", "Quillstream", side="Vendor", email="caleb.nwosu@quillstream.example",
                vendor=1, source="matrix_contacts", notes="Seen Aug 19, 2026 in Re Fw Larkfield Quillstream Renewal.eml"),
        _person(11, "Hannah Lindqvist", "Senior Customer Success Manager", "Quillstream", side="Vendor",
                email="hannah.lindqvist@quillstream.example", vendor=1, source="matrix_contacts"),
        _person(12, "Bram de Vries", "Account Executive", "Kestrelware", side="Vendor", email="bram.devries@kestrelware.example",
                vendor=2, source="matrix_contacts"),
        _person(13, "AP", "Accounts Payable team mailbox", "Larkfield", email="accounts.payable@larkfield.example", source="manual"),
        _person(14, "Aldertree AR", "Accounts receivable", "Aldertree", side="Vendor", email="ar@aldertree.example",
                vendor=4, source="manual"),
        _person(15, "Procurement", "Procurement team mailbox", "Larkfield", email="procurement@larkfield.example", source="manual"),
        _person(16, "Corvane orders and billing", "Reseller order desk mailbox", "Mossgate", side="Reseller",
                email="orders@corvane.example", vendor=7, source="matrix_contacts"),
        _person(17, "Pat Morgan", "Former SAM analyst", "ITS", email=None, active=False, source="manual",
                notes="Left Larkfield in September 2026"),
    ]


def B(body: str, id: Optional[str] = None, children=(), **opts) -> Dict[str, Any]:
    """Outline node: body, optional id, children, and options (private, task_ref, conflict_of,
    collapsed, closed_on, waiting_since, updated_by)."""
    return {"id": id, "body": body, "children": list(children), **opts}


OUTLINE: Dict[str, List[Dict[str, Any]]] = {
    "2026-10-05": [
        B("@Quillstream renewal notice from Corvane, quotes due in 3 weeks"),
        B("@[Tooling and trackers] renewals tracker review with Amara"),
    ],
    "2026-10-06": [B("@Kestrelware intake ticket RITM0011872 opened")],
    "2026-10-08": [
        B("@Aldertree Knowledge Base Order Form countersigned"),
        B("@[Cloud suite rollout] wave 1: 60 seats live"),
    ],
    "2026-10-13": [B("@Driftline usage export pulled for Q1")],
    "2026-10-14": [
        B("@[Receipts and purchasing card] September receipts filed"),
        B("@Cobaltine renewal intake: no changes this year"),
    ],
    "2026-10-15": [B("@[AI tools intake] intake triage for agent requests")],
    "2026-10-19": [B("@Mossgate PO-0098765 issued, renewal closed")],
    "2026-10-20": [B("@Lumenfold seat request from the Library: 15 more")],
    "2026-10-21": [
        B("@Quillstream call with Caleb: three term options coming"),
        B("Tracker sync stopped for a day after an outside write; keep the app read-only on it"),
    ],
    "2026-10-22": [B("@Kestrelware Archive population basis question sent to Bram")],
    "2026-10-26": [
        B("## @Driftline renewal kickoff", "d1026-driftline", [
            B("Usage review: 40 hosts over commit since August"),
            B("[ ] Send @Driftline AI rider to InfoSec due:2026-10-29", "t-driftline-rider"),
        ]),
        B("[-] Consolidate @Driftline orgs before renewal", "t-driftline-orgs", closed_on="2026-10-29"),
        B("@[Tooling and trackers] tracker cleanup", "d1026-tooling", [
            B("[ ] Clean up the status column in the renewals tracker", "t-tracker-cleanup"),
        ]),
    ],
    "2026-10-27": [
        B("@Cinderpath non-renewal decision", "d1027-cinderpath", [
            B("[ ] Draft non-renewal notice due:2026-11-02", "t-cinderpath-notice"),
            B("Marcus Oyelaran says OneDrive covers the need"),
        ]),
        B("@[Receipts and purchasing card] October", "d1027-receipts", [
            B("[ ] File October card receipts", "t-card-receipts"),
        ]),
        B("[x] Book the @Kestrelware renewal call", "t-kestrelware-call", closed_on="2026-10-28"),
    ],
    "2026-10-28": [
        B("## @Quillstream renewal", "d1028-quillstream", [
            B("Three quotes in; 36-month anchor at $54,600 a year"),
            B("[ ] Send revised order form to the rep due:2026-10-30 wait:[Caleb Nwosu]", "t-quillstream-form"),
            B("[x] Confirm scope with the business owner", "t-quillstream-scope", closed_on="2026-10-30"),
        ]),
        B("@Kestrelware population basis: Finance and HR counts differ by 1,200", "d1028-kestrelware"),
        B("[ ] Review @Aldertree DPA redlines due:2026-11-09", "t-aldertree-baa"),
    ],
    "2026-10-29": [
        B("@[Cloud suite rollout] wave 2 done: 180 seats", "d1029-claude", [
            B("[ ] Plan wave 3 seats due:2026-12-01", "t-claude-wave3"),
        ]),
        B("@[AI tools intake] intake for agent pilots", "d1029-aips"),
        B("[ ] Countersign @Quillstream DPA wait:[Priya Raman]", "t-quillstream-dpa"),
    ],
    "2026-10-30": [
        B("## @Kestrelware renewal prep", "d1030-kestrelware", [
            B("[ ] Prep renewal brief due:2026-11-20", "t-kestrelware-brief"),
            B("Bram offered a 3% cap if signed by Nov 20"),
        ]),
        B("@Lumenfold PO change order needed for 15 more seats", "d1030-lumenfold"),
        B("Caleb sent the revised quote, still 36 months", "u1030-quillstream", task_ref="t-quillstream-form"),
    ],
    "2026-11-02": [
        B("@Aldertree invoice on compliance hold", "d1102-aldertree", [
            B("[ ] Release the held invoice wait:[AP]", "t-release-invoice"),
        ]),
        B("@Helpdesk CNTR0001234 renewal record updated", "d1102-snow"),
        B("Standup: renewal queue at 14 titles @[Team check-ins]", "d1102-team"),
    ],
    "2026-11-03": [
        B("## @Driftline call with Procurement", "d1103-driftline", [
            B("AI data addendum: InfoSec wants one more pass", "d1103-addendum", [
                B("[ ] Send Joon-ho v3 comments due:2026-11-06", "t-joonho-v3"),
            ]),
            B("[ ] Approve co-term quote to Jun 30 wait:[Priya Raman]", "t-driftline-coterm"),
        ]),
        B("@Kestrelware population basis still open", "d1103-kestrelware", [
            B("[ ] Pull Finance counts due:2026-11-06 wait:[Bram de Vries]", "t-fin-counts"),
            B("Basis is FTE headcount per Finance", "d1103-basis"),
            B("Basis is FTE headcount per Finance, confirm with Stefan", "d1103-basis-copy", conflict_of="d1103-basis"),
            B("[ ] Confirm PO cut date due:2026-11-03", "t-kestrelware-po-cut"),
        ]),
        B("@Aldertree billing: compliance hold released", "d1103-aldertree", [
            B("Seats true-up for @[Cloud suite rollout] lands on the Dec invoice", "d1103-seats"),
        ]),
        B("Caleb confirmed annual invoicing in writing", "u1103-quillstream", task_ref="t-quillstream-form"),
        B("### SAM sync notes", "d1103-sync", [
            B("RITM0012345 and PO-0098765 for @[Emberwick - Hosting]; see https://larkfield.service-now.example/now/nav/ui/search?q=RITM0012345", "d1103-ids"),
            B("**Renewal queue** at 14 titles; `Renewals_Tracker` refreshed _this morning_", "d1103-format"),
        ], collapsed=False),
        B("[x] Submit PO change order for @Lumenfold", "t-lumenfold-co", closed_on="2026-11-03"),
        B("1:1 prep with Amara @[Team check-ins]", "d1103-private", [
            B("Raise workload on the renewals queue", "d1103-private-note"),
            B("[ ] Ask about the FY28 training budget", "t-training-budget"),
        ], private=True),
    ],
}

DELETED = [
    ("x-deleted-box", "2026-11-02", "Old note about Tide licensing", "2026-11-02T16:10:04.000000"),
    ("x-deleted-call", "2026-10-30", "[ ] Call Cobaltine about the attendee cap", "2026-10-31T09:02:41.000000"),
]


def _build_blocks():
    blocks: Dict[str, Dict[str, Any]] = {}
    for day, roots in OUTLINE.items():
        counter = {"n": 0, "minute": 0}

        def walk(nodes, parent):
            for pos, node in enumerate(nodes, start=1):
                counter["n"] += 1
                counter["minute"] += 7
                bid = node["id"] or f"b-{day[5:7]}{day[8:10]}-{counter['n']:02d}"
                stamp = (datetime.fromisoformat(day) + timedelta(hours=9, minutes=counter["minute"])).isoformat(
                    timespec="microseconds")
                blocks[bid] = {
                    "id": bid,
                    "day": day,
                    "parent_id": parent,
                    "position": float(pos),
                    "body": node["body"],
                    "private": bool(node.get("private", False)),
                    "task_ref": node.get("task_ref"),
                    "collapsed": bool(node.get("collapsed", False)),
                    "conflict_of": node.get("conflict_of"),
                    "created_at": stamp,
                    "updated_at": stamp,
                    "updated_by": node.get("updated_by", OTHER_WINDOW),
                    "deleted_at": None,
                    "_task": {k: node[k] for k in ("closed_on", "waiting_since") if k in node},
                }
                walk(node["children"], bid)

        walk(roots, None)
    for bid, day, body, deleted_at in DELETED:
        blocks[bid] = {"id": bid, "day": day, "parent_id": None, "position": 99.0, "body": body, "private": False,
                       "task_ref": None, "collapsed": False, "conflict_of": None,
                       "created_at": f"{day}T10:00:00.000000", "updated_at": deleted_at, "updated_by": OTHER_WINDOW,
                       "deleted_at": deleted_at, "_task": {}}
    return blocks


def _date_item(row_key, source, kind, date_iso, title, cats, *, label=None, flags=(), status=None, fields=None,
               link="auto", date_text=None):
    """date_iso None: a notice date that is not a date (contract 2); date_text is then the cell as written ("TBD"),
    or "" when the cell is empty."""
    if label is None:
        label = {"end": "Term ends", "notice": "Non-renewal notice by"}.get(kind, kind[:1].upper() + kind[1:])
    return {
        "key": f"{row_key}|{kind}",
        "row_key": row_key,
        "source": source,
        "kind": kind,
        "label": label,
        "date": date_iso,
        "date_text": None if date_iso else (date_text or ""),
        "title": title,
        "category_ids": list(cats),
        "link": link if cats else None,
        "flags": list(flags),
        "status": status,
        "past_due": False,
        "fields": fields or {},
        "as_of": FEED_AS_OF,
    }


def _tracker_fields(title, status, end, notice=None, po=None, po_issued=None, prev=None, fy27=None, owner=None,
                    assignee=None, notes=None, reseller=None, notice_required="Yes"):
    return {
        "Renewal Status": status, "Quarter Due": dates.fy_quarter(end, ORG_SETTINGS["fiscal_year_start_month"]),
        "Business Owner": owner, "Title": title,
        "Reseller": reseller, "PO": po, "PO Issued?": po_issued, "Start Date": iso(dates.add_days(end, -365)),
        "End Date": end, "Notice Required for Non-renewal?": notice_required, "Non-renewal Notice By": notice,
        "Previous $": prev, "Renewal $": fy27, "Buyer": assignee, "Contract Owner": "Dana Whitlock",
        "Intake Ticket": None, "Notes / Next Steps": notes, "Ticket Updated?": None,
    }


def _feed_items():
    items = []

    def tracker(key, title, cats, status, end, notice=None, po_issued=None, notice_text=None, **kw):
        # notice_text: Notice Required is Yes but Non-renewal Notice By is not a date ("TBD") or is empty ("").
        # The feed then makes a notice item with no date and flags the End Date item (contract 2).
        fields = _tracker_fields(title, status, end, notice=notice or notice_text or None, po_issued=po_issued, **kw)
        flags = [] if po_issued == "Yes" else ["PO not issued"]
        undated = not notice and notice_text is not None
        if undated:
            flags.append("Notice date not set")
        items.append(_date_item(key, "tracker", "end", end, title, cats, flags=flags, status=status, fields=fields))
        if notice:
            items.append(_date_item(key, "tracker", "notice", notice, title, cats, status=status, fields=fields))
        elif undated:
            items.append(_date_item(key, "tracker", "notice", None, title, cats, status=status, fields=fields,
                                    date_text=notice_text))

    tracker("tracker:quillstream#1", "Quillstream", [1], "Within 60 days", d_(40), notice=d_(10), prev=52000, fy27=54600,
            owner="Marcus Oyelaran", assignee="Priya Raman", reseller="Corvane", notes="Three quotes in; 36-month anchor")
    tracker("tracker:kestrelware archive#1", "Kestrelware Archive", [2], "Within 30 days", d_(20), notice=d_(-5), prev=88000,
            fy27=91000, owner="Stefan Gallo", assignee="Ingrid Solheim", notes="Population basis still open")
    tracker("tracker:tidewell#1", "Tidewell", [], "Within 30 days", d_(30), notice_required="No", prev=1200, fy27=1250)
    tracker("tracker:driftline#1", "Driftline", [3], "Within 90 days", d_(73), notice=d_(43), prev=126000, fy27=139000,
            owner="Jonas Shaw", assignee="Tomas Reyes", notes="AI rider with InfoSec")
    tracker("tracker:lumenfold#1", "Lumenfold", [6], "Within 30 days", d_(27), po_issued="Yes", po="PO-0101442", prev=9800,
            fy27=12400, notice_required="No")
    tracker("tracker:emberwick - hosting#1", "Emberwick - Hosting", [5], "Within 60 days", d_(58), notice=d_(28),
            prev=64000, fy27=66000)
    tracker("tracker:aldertree#1", "Aldertree", [4], "Beyond 180 days", "2027-06-30", notice="2027-05-31",
            prev=None, fy27=310000, notes="Knowledge Base, 400 Seats")
    # Notice dates that are not dates: "TBD" as in the test tracker's Talmere row, and an empty cell as in the 7
    # real tracker rows with Notice Required Yes and no notice date.
    tracker("tracker:talmere data fabric#1", "Talmere Data Fabric", [7], "Within 90 days", d_(58), notice_text="TBD",
            prev=30000, owner="Jonas Shaw", notes="Text dates on purpose")
    tracker("tracker:cinderpath#1", "Cinderpath", [8], "Within 180 days", d_(150), notice_text="", prev=21000,
            fy27=22500, owner="Marcus Oyelaran")
    matrix = [
        ("matrix:Q-21219|quote expiry|" + d_(5), "Quillstream", [1], "quote expiry", d_(5), "Open"),
        ("matrix:Kestrelware|MSA|2021-07-01|PO cut|" + d_(12), "Kestrelware", [2], "PO cut", d_(12), "Unknown"),
        ("matrix:Kestrelware|MSA|2021-07-01|true-up report|" + d_(70), "Kestrelware", [2], "true-up report", d_(70), "Open"),
        ("matrix:Driftline|Order|2025-01-15|rate change notice|" + d_(22), "Driftline", [3], "rate change notice", d_(22), "Open"),
    ]
    for row_key, vendor, cats, kind, when, status in matrix:
        items.append(_date_item(row_key, "matrix", kind, when, vendor, cats, status=status, fields={
            "vendor": vendor, "agreement_id": row_key.split(":", 1)[1].rsplit("|", 2)[0], "deadline_type": kind,
            "date": when, "recurrence": "once", "owner": "SAM", "status": status, "source_file": f"{vendor} order form.pdf"}))
    items.sort(key=date_order)
    return items


def date_order(it):
    """Soonest first; items without a date after every dated one (contract 2)."""
    return (it["date"] is None, it["date"] or "")


def _sync():
    def vendor(cid, name, status, detail=None, last=None, error=None, folder=None):
        folder = folder or name
        path = f"{VENDORS_ROOT}\\{folder}\\{re.sub(r'[^A-Za-z0-9]+', '_', name).strip('_')}_Notes.md"
        return {"category_id": cid, "name": name, "status": status, "path": path, "detail": detail,
                "last_written_at": last, "last_error": error}

    vendors = [
        vendor(1, "Quillstream", "ok", last="2026-11-03T15:31:10.000000"),
        # Pause details as daybook/vendor_sync.py writes them (they restate the reason the banner gives).
        vendor(2, "Kestrelware", "paused_edited", detail="Edited outside the app", last="2026-11-02T17:02:44.000000"),
        vendor(3, "Driftline", "pending", detail="Writes in 10 seconds"),
        vendor(4, "Aldertree", "paused_conflict",
               detail="OneDrive conflict copy beside the file: Aldertree_Notes-LAPTOP-7Q2.md. Remove it, then resume.",
               last="2026-11-02T10:12:09.000000"),
        vendor(5, "Emberwick - Hosting", "none", detail="Nothing to write yet"),
        vendor(6, "Lumenfold", "paused_exists", detail="Lumenfold_Notes.md was already there, not written by the app",
               folder="Lumenfold (Fennick Software Supply)"),
        vendor(7, "Mossgate", "error", error=f"{LOCKED_DETAIL} {RETRY_DETAIL}", folder="Mossgate (Talmere)",   # jobs._gave_up
               last="2026-10-19T14:40:00.000000"),
        vendor(8, "Cinderpath", "folder_missing", detail="Folder missing"),
        vendor(9, "Cobaltine", "planned", detail="Would create Cobaltine_Notes.md (1,204 bytes)"),
        vendor(10, "Sablepoint", "off"),
    ]
    times = ["15:31:10", "15:20:02", "14:58:47", "14:12:30", "13:40:05", "12:02:19", "11:20:51", "10:44:03",
             "09:31:27", "09:05:12"]
    names = [(1, "Quillstream", "write", "written"), (3, "Driftline", "write", "identical"),
             (2, "Kestrelware", "pause", "edited"), (1, "Quillstream", "write", "written"), (7, "Mossgate", "error", "locked"),
             (6, "Lumenfold", "pause", "exists"), (4, "Aldertree", "pause", "conflict"), (9, "Cobaltine", "plan", "planned"),
             (1, "Quillstream", "create", "created"), (8, "Cinderpath", "skip", "missing")]
    events = []
    for (cid, name, action, result), t in zip(names, times):
        v = next(x for x in vendors if x["category_id"] == cid)
        events.append({"at": f"{TODAY_ISO}T{t}.000000", "category_id": cid, "name": name, "path": v["path"],
                       "action": action, "result": result, "bytes": 2048 + cid * 311 if result in ("written", "created") else 0,
                       "detail": v["detail"] or v["last_error"]})
    for i in range(10):
        day = iso(TODAY - timedelta(days=1 + i // 4))
        cid, name = [(1, "Quillstream"), (2, "Kestrelware"), (3, "Driftline"), (4, "Aldertree")][i % 4]
        v = next(x for x in vendors if x["category_id"] == cid)
        events.append({"at": f"{day}T{16 - i % 4:02d}:{(i * 7) % 60:02d}:00.000000", "category_id": cid, "name": name,
                       "path": v["path"], "action": "write", "result": "written" if i % 3 else "identical",
                       "bytes": 1800 + i * 40, "detail": None})
    return {"mode": "live", "vendors": vendors, "events": events}


def _planned():
    rows = [
        (1, "Quillstream", "update", 2412, "Content changed"),
        (2, "Kestrelware", "pause", 3120, "Edited outside the app"),
        (3, "Driftline", "update", 1980, "Content changed"),
        (4, "Aldertree", "pause", 2210, "Conflict copy beside the file"),
        (5, "Emberwick - Hosting", "create", 1204, "First notes for this vendor"),
        (6, "Lumenfold", "pause", 990, "File exists and was not written by the app"),
        (9, "Cobaltine", "create", 1204, "First notes for this vendor"),
        (10, "Sablepoint", "skip", 0, "Sync is off for this vendor"),
    ]
    out = []
    for cid, name, action, size, reason in rows:
        folder = {6: "Lumenfold (Fennick Software Supply)"}.get(cid, name)
        out.append({"category_id": cid, "name": name,
                    "path": f"{VENDORS_ROOT}\\{folder}\\{re.sub(r'[^A-Za-z0-9]+', '_', name).strip('_')}_Notes.md",
                    "bytes": size, "reason": reason, "action": action})
    return out


def build_db() -> Dict[str, Any]:
    """Fresh fixture data for one harness session: a set-up profile (a name and every source path), so Today
    shows no first-run card, with an organization's values (ORG_SETTINGS). A check that wants
    a recipient's first launch passes settings with user_name and the five paths "" (open_app's settings=...), and
    NEW_INSTALL_SETTINGS for a new install's ServiceNow address, fiscal year and organization."""
    settings = PROFILE.default_settings()
    settings.update({"seed_v1_done": True, "people_seeded": True, "user_name": "Dana Whitlock", **ORG_SETTINGS})
    return {
        "now": MOCK_NOW.isoformat(timespec="microseconds"),
        "today": TODAY_ISO,
        "seq": 0,
        "settings": settings,
        "profile": {"name": PROFILE.name, "data_dir": str(PROFILE.data_dir), "logs_dir": str(PROFILE.logs_dir),
                    "app_dir": str(ROOT), "db_path": str(PROFILE.db_path)},
        "install_id": INSTALL_ID,
        "restart_required": [],
        "categories": _categories(),
        "people": _people(),
        "blocks": _build_blocks(),
        "feed_items": _feed_items(),
        "feed_links": {},     # (row_key, category_id) -> "link" | "unlink"
        "sync": _sync(),
        "planned": _planned(),
        # backups.Backups.status(): today's backup made on this PC and copied to the folder Claude reads
        "backup": {"last_date": TODAY_ISO, "folder": str(PROFILE.data_dir / "backups"), "error": None,
                   "mirror_last_date": TODAY_ISO, "mirror_error": None, "stale": False},
        # sources_of(): a set path is "found" unless named here, for example {"mirror": "not_found"}
        "source_states": {},
        "mirror_written_at": MIRROR_WRITTEN_AT,
        # app.app_on_removable_drive(): True for a copy started on a USB drive (Today's banner, no Start at login)
        "app_on_removable_drive": False,
        "quit": False,
    }


def setup_of(db) -> Dict[str, Any]:
    """bootstrap "setup" (app.py): a name is asked for while none is set, and the folder for Claude is suggested
    only then and only while none is set."""
    settings = db["settings"]
    needs_name = not str(settings.get("user_name") or "").strip()
    folder_set = bool(str(settings.get("mirror_root") or "").strip())
    return {"needs_name": needs_name, "suggested_mirror": SUGGESTED_MIRROR if needs_name and not folder_set else ""}


def sources_of(db) -> Dict[str, Dict[str, Any]]:
    """sources.source_states for the mock: a blank path is not set up, a set one is found unless
    db["source_states"] names another state. The mirror entry also has its last write."""
    out: Dict[str, Dict[str, Any]] = {}
    for name in sources.NAMES:
        path = str(db["settings"].get(sources.KEYS[name]) or "").strip()
        out[name] = {"state": db["source_states"].get(name, sources.FOUND) if path else sources.NOT_SET_UP,
                     "path": path}
    out["mirror"]["last_written_at"] = db["mirror_written_at"]
    return out


# ---------------------------------------------------------------------------
# Derived data (mirrors store.py semantics closely enough for the UI)
# ---------------------------------------------------------------------------

def find_category(db, cid) -> Optional[Dict[str, Any]]:
    try:
        cid = int(cid)
    except (TypeError, ValueError):
        return None
    return next((c for c in db["categories"] if c["id"] == cid), None)


def find_person(db, pid) -> Optional[Dict[str, Any]]:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    return next((p for p in db["people"] if p["id"] == pid), None)


def _cat_lookup(db) -> Callable[[str], Optional[str]]:
    table = {}
    for c in db["categories"]:
        table.setdefault(name_key(c["name"]), c["name"])
    for c in db["categories"]:
        for a in c["aliases"]:
            table.setdefault(name_key(a), c["name"])
    return lambda value: table.get(name_key(value))


def _person_lookup(db) -> Callable[[str], Optional[str]]:
    table = {name_key(p["name"]): p["name"] for p in db["people"]}
    return lambda value: table.get(name_key(value))


def _cat_id_by_name(db, name) -> Optional[int]:
    key = name_key(name)
    for c in db["categories"]:
        if name_key(c["name"]) == key:
            return c["id"]
    return None


def normalize(db, body: str) -> str:
    return parse.normalize_body(body, canonical_category=_cat_lookup(db), canonical_person=_person_lookup(db),
                                base=TODAY)


def live_blocks(db) -> Dict[str, Dict[str, Any]]:
    return {bid: b for bid, b in db["blocks"].items() if not b.get("deleted_at")}


def analyze(db) -> Dict[str, Dict[str, Any]]:
    """Per live block: categories [(id, inherited)] and eff_private."""
    live = live_blocks(db)
    lookup = _cat_lookup(db)
    explicit: Dict[str, List[int]] = {}
    for bid, b in live.items():
        ids: List[int] = []
        for value in parse.parse_block(b["body"]).category_values():
            name, _suffix = parse.resolve_category_value(value, lookup)
            cid = _cat_id_by_name(db, name) if name else None
            if cid and cid not in ids:
                ids.append(cid)
        explicit[bid] = ids
    memo: Dict[str, Dict[str, Any]] = {}

    def visit(bid, trail):
        if bid in memo:
            return memo[bid]
        b = live[bid]
        inherited: List[int] = []
        private = bool(b["private"])
        for src in (b.get("parent_id"), b.get("task_ref")):
            if src in live and src not in trail:
                info = visit(src, trail | {bid})
                for cid, _inh in info["categories"]:
                    if cid not in explicit[bid] and cid not in inherited:
                        inherited.append(cid)
                private = private or info["eff_private"]
        result = {"categories": [(c, False) for c in explicit[bid]] + [(c, True) for c in inherited],
                  "eff_private": private}
        memo[bid] = result
        return result

    for bid in live:
        visit(bid, frozenset())
    return memo


def _task_state(db, b) -> Optional[Dict[str, Any]]:
    p = parse.parse_block(b["body"])
    if p.kind != "task":
        return None
    meta = b.setdefault("_task", {})
    due_val = p.due_value()
    due = due_val if due_val and re.fullmatch(r"\d{4}-\d{2}-\d{2}", due_val) and dates.parse_iso(due_val) else None
    wait = p.wait_value()
    person = next((x for x in db["people"] if wait and name_key(x["name"]) == name_key(wait)), None)
    opened_on = meta.get("opened_on") or b["day"]
    closed_on = None
    if p.status != "open":
        closed_on = meta.get("closed_on") or min(b["day"], TODAY_ISO)
    waiting_since = (meta.get("waiting_since") or opened_on) if wait else None
    return {"status": p.status, "due": due, "waiting_on": person["id"] if person else None, "waiting_name": wait,
            "waiting_since": waiting_since, "opened_on": opened_on, "closed_on": closed_on}


def block_json(db, bid, info=None) -> Dict[str, Any]:
    b = db["blocks"][bid]
    info = info if info is not None else analyze(db)
    meta = info.get(bid, {"categories": [], "eff_private": bool(b["private"])})
    p = parse.parse_block(b["body"])
    ref = None
    target = db["blocks"].get(b.get("task_ref") or "")
    if target:
        tp = parse.parse_block(target["body"])
        ref = {"id": target["id"], "day": target["day"], "text": parse.display_text(target["body"]),
               "status": tp.status or "open"}
    return {
        "id": b["id"], "day": b["day"], "parent_id": b["parent_id"], "position": b["position"],
        "kind": p.kind, "level": p.level, "body": b["body"], "private": bool(b["private"]),
        "eff_private": bool(meta["eff_private"]), "task_ref": b.get("task_ref"), "collapsed": bool(b.get("collapsed")),
        "conflict_of": b.get("conflict_of"), "created_at": b["created_at"], "updated_at": b["updated_at"],
        "deleted_at": b.get("deleted_at"),
        "categories": [{"id": cid, "inherited": inh} for cid, inh in meta["categories"]],
        "task": _task_state(db, b),
        "ref_task": ref,
    }


MAX_DEPTH = 100     # store.MAX_DEPTH: outline levels walked up from a task


def _walk_up(db, bid) -> List[Dict[str, Any]]:
    """The blocks above a block in its note, nearest first, as store._task_paths walks them: parent_id upward
    within the block's day. A missing ancestor, a deleted one, or one on another day ends the walk, and nothing
    at or above it counts (the note shows the block at the top level from there). A block already on the walk
    (a parent cycle) ends it too. At most MAX_DEPTH levels."""
    b = db["blocks"][bid]
    out: List[Dict[str, Any]] = []
    seen = {bid}
    pid = b.get("parent_id")
    while pid and pid not in seen and len(out) < MAX_DEPTH:
        seen.add(pid)
        a = db["blocks"].get(pid)
        if a is None or a.get("deleted_at") or a["day"] != b["day"]:
            break
        out.append(a)
        pid = a.get("parent_id")
    return out


def parent_task(db, bid) -> Optional[Dict[str, str]]:
    """Task.parent_task for one block: {"id", "text"} of the nearest block above it on the walk that is a live
    task (any status), else None. A deleted task ends the walk, so it is never a parent."""
    for a in _walk_up(db, bid):
        if parse.parse_block(a["body"]).kind == "task":
            return {"id": a["id"], "text": parse.display_text(a["body"])}
    return None


def ancestors(db, bid) -> List[Dict[str, Any]]:
    """Task.ancestors for one block: {"id", "text", "status", "closed_on"} of every task on the walk (its task
    state now), top first. The last one is parent_task, so the list is empty exactly when parent_task is None."""
    out = []
    for a in _walk_up(db, bid):
        ts = _task_state(db, a)
        if ts is not None:
            out.append({"id": a["id"], "text": parse.display_text(a["body"]), "status": ts["status"],
                        "closed_on": ts["closed_on"]})
    return out[::-1]


def outline_positions(db, bid) -> List[float]:
    """Task.outline for one block: the position of every block on the walk, the highest reached first, then the
    block's own. Compared element by element (a prefix first), two tasks under the same top block sort in note
    order."""
    return [float(a["position"]) for a in reversed(_walk_up(db, bid))] + [float(db["blocks"][bid]["position"])]


def task_json(db, bid, info=None, ref_date: Optional[str] = None) -> Dict[str, Any]:
    blk = block_json(db, bid, info)
    ts = blk["task"]
    cats = [c["id"] for c in blk["categories"] if not c["inherited"]]
    cats += [c["id"] for c in blk["categories"] if c["inherited"] and c["id"] not in cats]
    ref = ref_date or TODAY_ISO
    updates = sum(1 for x in live_blocks(db).values() if x.get("task_ref") == bid)
    return {
        "id": bid, "day": blk["day"], "body": blk["body"], "text": parse.display_text(blk["body"]),
        "status": ts["status"], "due": ts["due"], "waiting_on": ts["waiting_on"], "waiting_name": ts["waiting_name"],
        "waiting_since": ts["waiting_since"], "opened_on": ts["opened_on"], "closed_on": ts["closed_on"],
        "categories": cats, "eff_private": blk["eff_private"],
        "age_days": max(0, dates.days_between(ts["opened_on"], ref)), "updates": updates,
        "parent_task": parent_task(db, bid), "ancestors": ancestors(db, bid), "outline": outline_positions(db, bid),
    }


def _ordered_ids(db, day) -> List[str]:
    live = {bid: b for bid, b in live_blocks(db).items() if b["day"] == day}
    kids: Dict[Optional[str], List[str]] = {}
    for bid, b in live.items():
        parent = b["parent_id"] if b["parent_id"] in live else None
        kids.setdefault(parent, []).append(bid)
    for k in kids:
        kids[k].sort(key=lambda x: (live[x]["position"], live[x]["created_at"]))
    out: List[str] = []

    def walk(parent):
        for bid in kids.get(parent, []):
            out.append(bid)
            walk(bid)

    walk(None)
    return out


def all_tasks(db, info=None) -> List[Dict[str, Any]]:
    info = info if info is not None else analyze(db)
    out = []
    for bid, b in live_blocks(db).items():
        if parse.parse_block(b["body"]).kind == "task":
            out.append(task_json(db, bid, info))
    return out


def _task_order(db):
    def key(t):
        b = db["blocks"][t["id"]]
        return (t["due"] is None, t["due"] or "", t["opened_on"], t["day"], b["position"])
    return key


def counts_for(tasks, day) -> Dict[str, int]:
    next7 = d_plus(day, 7)
    return {
        "open": len(tasks),
        "overdue": sum(1 for t in tasks if t["due"] and t["due"] < day),
        "waiting": sum(1 for t in tasks if t["waiting_name"]),
        "today": sum(1 for t in tasks if t["due"] == day),
        "next7": sum(1 for t in tasks if t["due"] and day < t["due"] <= next7),
    }


def d_plus(day: str, n: int) -> str:
    return iso(dates.add_days(day, n))


def closed_on(db, day: str, info=None) -> List[Dict[str, Any]]:
    """Tasks closed on day (live blocks, private included), newest closed first, ages counted to day."""
    info = info if info is not None else analyze(db)
    out = []
    for t in all_tasks(db, info):
        if t["closed_on"] == day:
            t["age_days"] = max(0, dates.days_between(t["opened_on"], day))
            out.append(t)
    out.sort(key=lambda t: db["blocks"][t["id"]]["updated_at"], reverse=True)
    return out


def radar(db, as_of: Optional[str] = None) -> Dict[str, Any]:
    day = as_of or TODAY_ISO
    is_now = day == TODAY_ISO
    info = analyze(db)
    tasks = []
    for t in all_tasks(db, info):
        if is_now:
            keep = t["status"] == "open"
        else:
            keep = t["opened_on"] <= day and (t["closed_on"] is None or t["closed_on"] > day)
        if keep:
            if not is_now:
                t["age_days"] = max(0, dates.days_between(t["opened_on"], day))
            tasks.append(t)
    tasks.sort(key=_task_order(db))
    # "closed" (round 2 shared contract): tasks closed on the reference day, so the As of view needs no extra GETs
    return {"today": TODAY_ISO, "as_of": day, "is_now": is_now, "tasks": tasks, "counts": counts_for(tasks, day),
            "closed": closed_on(db, day, info)}


def now_counts(db) -> Dict[str, int]:
    return radar(db)["counts"]


def get_day(db, day) -> Dict[str, Any]:
    info = analyze(db)
    return {"date": day, "blocks": [block_json(db, bid, info) for bid in _ordered_ids(db, day)],
            "counts": now_counts(db), "is_today": day == TODAY_ISO}


def _entries(db, root_ids, info) -> List[Dict[str, Any]]:
    live = live_blocks(db)

    def entry(bid):
        children = sorted((x for x in live.values() if x["parent_id"] == bid), key=lambda x: x["position"])
        return {"block": block_json(db, bid, info), "children": [entry(c["id"]) for c in children]}

    return [entry(bid) for bid in root_ids]


def _carries(info, bid, cid) -> bool:
    return any(c == cid for c, _inh in info.get(bid, {}).get("categories", []))


def feed_items(db) -> List[Dict[str, Any]]:
    """The feed items of the renewal sources in use, as feed.Feed._rows: turned on in Settings and set up (a path).
    A cleared tracker or matrix path hides its rows at once, so a profile with neither shows no renewal dates."""
    s = db["settings"]
    use = {src for src in ("tracker", "matrix")
           if s.get(f"feed_{src}_enabled") and str(s.get(f"{src}_path") or "").strip()}
    return [it for it in db["feed_items"] if it["source"] in use]


def coming_up(db, days=60, past=14) -> Dict[str, Any]:
    items = []
    start, end, past_start = TODAY_ISO, d_plus(TODAY_ISO, days), d_plus(TODAY_ISO, -past)
    for it in feed_items(db):
        if not it["date"]:
            continue          # an item without a date never goes into Coming up (contract 2)
        if start <= it["date"] <= end or (it["kind"] == "notice" and past_start <= it["date"] < start):
            past_due = it["date"] < start
            items.append({"key": it["key"], "type": "feed", "date": it["date"], "label": it["label"],
                          "title": it["title"], "category_ids": list(it["category_ids"]), "flags": list(it["flags"]),
                          "past_due": past_due, "source": it["source"], "task_id": None, "feed_key": it["key"]})
    for t in radar(db)["tasks"]:
        if t["due"] and start <= t["due"] <= end:
            items.append({"key": f"task:{t['id']}", "type": "task", "date": t["due"], "label": "Task due",
                          "title": t["text"], "category_ids": t["categories"], "flags": [], "past_due": False,
                          "source": "task", "task_id": t["id"], "feed_key": None})
    items.sort(key=lambda x: (x["date"], x["type"] != "feed", x["title"]))
    return {"items": items, "as_of": FEED_AS_OF, "warnings": []}


def items_for_category(db, cid) -> List[Dict[str, Any]]:
    out = []
    for it in feed_items(db):
        mode = db["feed_links"].get((it["row_key"], cid))
        linked = (cid in it["category_ids"] and mode != "unlink") or mode == "link"
        if linked:
            item = copy.deepcopy(it)
            item["link"] = "manual" if mode == "link" else "auto"
            item["past_due"] = bool(item["date"]) and item["date"] < TODAY_ISO
            out.append(item)
    out.sort(key=date_order)
    return out


def sync_vendor(db, cid) -> Optional[Dict[str, Any]]:
    return next((v for v in db["sync"]["vendors"] if v["category_id"] == int(cid)), None)


def record(db, cid) -> Dict[str, Any]:
    cat = find_category(db, cid)
    if cat is None:
        raise MockError(404, "Category not found")
    info = analyze(db)
    live = live_blocks(db)
    roots = [bid for bid, b in live.items()
             if _carries(info, bid, cat["id"]) and not (b["parent_id"] in live and _carries(info, b["parent_id"], cat["id"]))]
    by_day: Dict[str, List[str]] = {}
    for bid in roots:
        by_day.setdefault(live[bid]["day"], []).append(bid)
    timeline = []
    for day in sorted(by_day, reverse=True):
        order = _ordered_ids(db, day)
        ids = sorted(by_day[day], key=order.index)
        timeline.append({"day": day, "entries": _entries(db, ids, info)})
    tasks = [t for t in all_tasks(db, info) if cat["id"] in t["categories"]]
    open_tasks = sorted([t for t in tasks if t["status"] == "open"], key=_task_order(db))
    closed = sorted([t for t in tasks if t["status"] != "open"], key=lambda t: t["closed_on"] or "", reverse=True)
    return {
        "category": cat,
        "sync": sync_vendor(db, cat["id"]) if cat["kind"] == "vendor" else None,
        "key_dates": items_for_category(db, cat["id"]),
        "feed_as_of": FEED_AS_OF,
        "open_tasks": open_tasks,
        "timeline": timeline,
        "closed_tasks": closed,
        "people": [p for p in db["people"] if p["vendor_category_id"] == cat["id"]],
    }


def library(db, kind, include_hidden=False) -> Dict[str, Any]:
    info = analyze(db)
    live = live_blocks(db)
    tasks = [t for t in all_tasks(db, info) if t["status"] == "open"]
    rows = []
    for c in sorted(db["categories"], key=lambda c: name_key(c["name"])):
        if c["kind"] != kind or (c["hidden"] and not include_hidden):
            continue
        days = [b["day"] for bid, b in live.items() if _carries(info, bid, c["id"])]
        upcoming = [it for it in items_for_category(db, c["id"]) if it["date"] and it["date"] >= TODAY_ISO]
        v = sync_vendor(db, c["id"])
        rows.append({
            "id": c["id"], "name": c["name"], "kind": c["kind"], "aliases": c["aliases"], "color": c["color"],
            "pinned": c["pinned"], "hidden": c["hidden"], "folder_missing": c["folder_missing"],
            "open_tasks": sum(1 for t in tasks if c["id"] in t["categories"]),
            "last_note_day": max(days) if days else None,
            "next_date": upcoming[0] if upcoming else None,
            "sync_status": v["status"] if v else None,
        })
    return {"items": rows}


def history_month(db, month) -> Dict[str, Any]:
    if not re.fullmatch(r"\d{4}-\d{2}", month or ""):
        raise MockError(400, "Month must look like 2026-11")
    info = analyze(db)
    tasks = all_tasks(db, info)
    days = sorted({b["day"] for b in live_blocks(db).values() if b["day"].startswith(month)})
    out = []
    for day in days:
        ids = _ordered_ids(db, day)
        non_empty = [bid for bid in ids if parse.display_text(db["blocks"][bid]["body"])]
        out.append({
            "date": day,
            "notes": len(non_empty),
            "opened": sum(1 for t in tasks if t["opened_on"] == day),
            "closed": sum(1 for t in tasks if t["closed_on"] == day),
            "first_line": parse.display_text(db["blocks"][non_empty[0]]["body"]) if non_empty else "",
        })
    return {"month": month, "days": out}


def _snippet(text: str, terms: List[str]) -> str:
    spans = []
    low = text.lower()
    for term in terms:
        start = 0
        while term and (i := low.find(term, start)) >= 0:
            spans.append((i, i + len(term)))
            start = i + len(term)
    spans.sort()
    out, pos = [], 0
    for a, b in spans:
        if a < pos:
            continue
        out.append(html.escape(text[pos:a]))
        out.append("<mark>" + html.escape(text[a:b]) + "</mark>")
        pos = b
    out.append(html.escape(text[pos:]))
    return "".join(out)


def search(db, q, category=None, date_from=None, date_to=None, open_only=False) -> Dict[str, Any]:
    terms = [t.strip('"').lower() for t in re.findall(r'"[^"]*"|\S+', q or "")]
    terms = [t for t in terms if re.search(r"[A-Za-z0-9]", t)]
    result = {"q": q or "", "took_ms": 3.4, "notes": [], "tasks": [], "categories": [], "people": []}
    if not terms:
        return result
    info = analyze(db)
    for bid, b in sorted(live_blocks(db).items(), key=lambda kv: (kv[1]["day"], kv[1]["position"]), reverse=True):
        text = parse.search_text(b["body"])
        if not all(t in text.lower() for t in terms):
            continue
        if category and not _carries(info, bid, int(category)):
            continue
        if (date_from and b["day"] < date_from) or (date_to and b["day"] > date_to):
            continue
        p = parse.parse_block(b["body"])
        snippet = _snippet(parse.display_text(b["body"]), terms)
        if p.kind == "task":
            t = task_json(db, bid, info)
            if open_only and t["status"] != "open":
                continue
            t["snippet"] = snippet
            result["tasks"].append(t)
        elif not open_only:
            result["notes"].append({"block_id": bid, "day": b["day"], "kind": p.kind, "snippet": snippet,
                                    "categories": [c for c, _ in info[bid]["categories"]],
                                    "eff_private": info[bid]["eff_private"]})
    for c in db["categories"]:
        hay = " ".join([c["name"], *c["aliases"]]).lower()
        if all(t in hay for t in terms):
            result["categories"].append(c)
    for p in db["people"]:
        hay = " ".join(x for x in (p["name"], p["role"], p["org"], p["email"]) if x).lower()
        if all(t in hay for t in terms):
            result["people"].append(p)
    return result


def person_page(db, pid) -> Dict[str, Any]:
    person = find_person(db, pid)
    if person is None:
        raise MockError(404, "Person not found")
    info = analyze(db)
    mine = [t for t in all_tasks(db, info)
            if t["waiting_on"] == person["id"] or (t["waiting_name"] and name_key(t["waiting_name"]) == name_key(person["name"]))]
    mentions = []
    for bid, b in live_blocks(db).items():
        p = parse.parse_block(b["body"])
        wait = p.wait_value()
        if (wait and name_key(wait) == name_key(person["name"])) or person["name"].lower() in b["body"].lower():
            mentions.append({"day": b["day"], "block": block_json(db, bid, info)})
    mentions.sort(key=lambda m: (m["day"], m["block"]["position"]), reverse=True)
    return {
        "person": person,
        "vendor": find_category(db, person["vendor_category_id"]) if person["vendor_category_id"] else None,
        "open_tasks": sorted([t for t in mine if t["status"] == "open"], key=_task_order(db)),
        "closed_tasks": sorted([t for t in mine if t["status"] != "open"], key=lambda t: t["closed_on"] or "", reverse=True),
        "mentions": mentions[:200],
    }


def task_detail(db, bid) -> Dict[str, Any]:
    b = db["blocks"].get(bid)
    if b is None or parse.parse_block(b["body"]).kind != "task":
        raise MockError(404, "Task not found")
    info = analyze(db)
    updates: Dict[str, List[str]] = {}
    for x in live_blocks(db).values():
        if x.get("task_ref") == bid:
            updates.setdefault(x["day"], []).append(x["id"])
    groups = [{"day": day, "entries": _entries(db, sorted(ids, key=lambda i: db["blocks"][i]["position"]), info)}
              for day, ids in sorted(updates.items(), reverse=True)]
    return {"task": task_json(db, bid, info), "block": block_json(db, bid, info), "updates": groups}


def recap(db, start, end, include_private=False) -> Dict[str, Any]:
    info = analyze(db)
    tasks = [t for t in all_tasks(db, info) if include_private or not t["eff_private"]]

    def cat_name(t):
        c = find_category(db, t["categories"][0]) if t["categories"] else None
        return c["name"] if c else "No category"

    def line(t, *extra):
        bits = [f"{cat_name(t)}: {t['text']}"]
        return ", ".join(bits + [e for e in extra if e]) + "."

    sections = []

    def section(key, title, groups):
        count = sum(len(g["lines"]) for g in groups)
        sections.append({"key": key, "title": title, "count": count, "groups": groups})

    closed: Dict[str, List[str]] = {}
    for t in tasks:
        if t["closed_on"] and start <= t["closed_on"] <= end:
            closed.setdefault(cat_name(t), []).append(
                f"{t['text']}, {'dropped' if t['status'] == 'dropped' else 'closed'} {dates.fmt_date(t['closed_on'])}.")
    section("closed", "Closed", [{"name": k, "lines": v} for k, v in sorted(closed.items())])
    open_end = [t for t in tasks if t["opened_on"] <= end and (t["closed_on"] is None or t["closed_on"] > end)]
    section("overdue", "Overdue", [{"name": "", "lines": [
        line(t, f"due {dates.fmt_date(t['due'])}", f"{_days(dates.days_between(t['due'], end))} overdue")
        for t in open_end if t["due"] and t["due"] < end]}])
    section("due7", "Due in the next 7 days", [{"name": "", "lines": [
        line(t, f"due {dates.fmt_date(t['due'])}") for t in open_end if t["due"] and end <= t["due"] <= d_plus(end, 7)]}])
    waiting: Dict[str, List[str]] = {}
    for t in open_end:
        if t["waiting_name"]:
            days = dates.days_between(t["waiting_since"] or t["opened_on"], end)
            waiting.setdefault(t["waiting_name"], []).append(line(t, _days(days)))
    section("waiting", "Waiting on others", [{"name": k, "lines": v} for k, v in sorted(waiting.items())])
    coming = [it for it in feed_items(db) if it["date"] and end < it["date"] <= d_plus(end, 14)]
    section("coming", "Coming up in the next 14 days", [{"name": "", "lines": [
        f"{it['title']}: {it['label']} {dates.fmt_date(it['date'])}." for it in coming]}])
    notes: Dict[str, int] = {}
    for bid, b in live_blocks(db).items():
        if start <= b["day"] <= end and parse.display_text(b["body"]) and (include_private or not info[bid]["eff_private"]):
            cats = info[bid]["categories"]
            c = find_category(db, cats[0][0]) if cats else None
            notes[c["name"] if c else "No category"] = notes.get(c["name"] if c else "No category", 0) + 1
    top = sorted(notes.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
    sections.append({"key": "notes", "title": "Notes logged", "count": sum(notes.values()),
                     "groups": [{"name": "", "lines": [f"{k}: {v} {'note' if v == 1 else 'notes'}." for k, v in top]}]})
    for s in sections:
        s["groups"] = [g for g in s["groups"] if g["lines"]]
    title = f"Recap, {dates.fmt_date(start)} to {dates.fmt_date(end)}"
    text_lines, md_lines = [title, ""], [f"# {title}", ""]
    for s in sections:
        text_lines.append(f"{s['title']} ({s['count']})")
        md_lines.append(f"## {s['title']} ({s['count']})")
        for g in s["groups"]:
            if g["name"]:
                text_lines.append(g["name"])
                md_lines.append(f"### {g['name']}")
            text_lines += [f"- {x}" for x in g["lines"]]
            md_lines += [f"- {x}" for x in g["lines"]]
        text_lines.append("")
        md_lines.append("")
    return {"start": start, "end": end, "include_private": bool(include_private), "title": title,
            "sections": sections, "text": "\n".join(text_lines).strip() + "\n",
            "markdown": "\n".join(md_lines).strip() + "\n"}


def _days(n: int) -> str:
    return f"{n} day" if n == 1 else f"{n} days"


def sync_status(db) -> Dict[str, Any]:
    vendors = db["sync"]["vendors"]
    counts: Dict[str, int] = {}
    for v in vendors:
        counts[v["status"]] = counts.get(v["status"], 0) + 1
    statuses = set(counts)
    if db["sync"]["mode"] == "off":
        glob = "off"
    elif statuses & {"error", "folder_missing"}:
        glob = "error"
    elif any(s.startswith("paused") for s in statuses):
        glob = "paused"
    elif db["sync"]["mode"] == "dry_run":
        glob = "dry_run"
    elif "pending" in statuses:
        glob = "pending"
    else:
        glob = "ok"
    return {"mode": db["sync"]["mode"], "global": glob, "vendors": vendors, "events": db["sync"]["events"][:20],
            "counts": counts}


# ---------------------------------------------------------------------------
# Writes
# ---------------------------------------------------------------------------

def _siblings(db, day, parent_id) -> List[Dict[str, Any]]:
    return sorted((b for b in live_blocks(db).values() if b["day"] == day and b["parent_id"] == parent_id),
                  key=lambda b: b["position"])


def _track_task(db, b, old_body: Optional[str]):
    """Keep opened_on, closed_on, and waiting_since like the store does."""
    new = parse.parse_block(b["body"])
    old = parse.parse_block(old_body) if old_body is not None else None
    meta = b.setdefault("_task", {})
    if new.kind != "task":
        b["_task"] = {}
        return old is not None and old.kind == "task"
    meta.setdefault("opened_on", b["day"])
    old_status = old.status if old is not None and old.kind == "task" else None
    if new.status != "open" and (old_status in (None, "open")):
        meta["closed_on"] = min(b["day"], TODAY_ISO) if old_status is None else TODAY_ISO
    if new.status == "open":
        meta.pop("closed_on", None)
    old_wait = old.wait_value() if old is not None else None
    if new.wait_value() != old_wait:
        if new.wait_value():
            meta["waiting_since"] = TODAY_ISO
        else:
            meta.pop("waiting_since", None)
    return True


def _eff_private(db, bid) -> bool:
    """eff_private of a block now: live blocks from analyze(), deleted ones as they were when deleted."""
    b = db["blocks"].get(bid)
    if b is None:
        return False
    if b.get("deleted_at"):
        return bool(b["private"] or b.get("_eff"))
    return bool(analyze(db).get(bid, {}).get("eff_private"))


def _end_position(db, day, parent_id) -> float:
    sibs = _siblings(db, day, parent_id)
    return sibs[-1]["position"] + 1.0 if sibs else 1.0


def _next_sibling_position(db, b) -> Optional[float]:
    later = [s["position"] for s in live_blocks(db).values()
             if s["day"] == b["day"] and s["parent_id"] == b["parent_id"] and s["position"] > b["position"] and s["id"] != b["id"]]
    return min(later) if later else None


def _fix_parent(db, day, bid, keep_private: set) -> None:
    """store._fix_parent: the parent must be a live block of the same day and make no cycle, else top level.
    A block dropped from a private parent (one another window deleted) stays private."""
    b = db["blocks"].get(bid)
    if b is None or b.get("deleted_at") or b.get("parent_id") is None:
        return
    parent = db["blocks"].get(b["parent_id"])
    ok = parent is not None and not parent.get("deleted_at") and parent["day"] == day
    cur, seen = b["parent_id"], set()
    while ok and cur is not None and cur not in seen:
        if cur == bid:
            ok = False
            break
        seen.add(cur)
        up = db["blocks"].get(cur)
        cur = up.get("parent_id") if up else None
    if not ok:
        b["parent_id"] = None
        if parent is not None and parent["day"] == day and _eff_private(db, parent["id"]):
            keep_private.add(bid)


def apply_ops(db, day, ops, client_id) -> Dict[str, Any]:
    """store.apply_ops (CONTRACTS 6), rule for rule, so mock tests never pass on behavior the server lacks.

    A save is stale when another client wrote the block last and the op's base is not its updated_at (a null
    base included). No save whose base is not the stored updated_at lowers privacy, stale or from the same
    client (the same ops sent again); a stale save with another body keeps the stored block and puts the text
    in a conflicting copy (private whenever the stored block is), or reports the copy that already holds that
    text; a stale delete is refused (kept). Privacy never drops as a side effect: children of a deleted private
    block, blocks moved out of one, and blocks whose parent another window deleted get their own private flag
    when they lose it.
    """
    if not dates.parse_iso(day) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        raise MockError(400, "Bad date")
    if not isinstance(ops, (list, tuple)):
        raise MockError(400, "Send the ops as a list")
    client_id = str(client_id or "unknown")
    returned: List[str] = []
    deleted: List[str] = []
    conflicts: List[Dict[str, str]] = []
    kept: List[str] = []
    keep_private: set = set()
    moved_from: Dict[str, str] = {}
    deleted_private: set = set()
    check_parent: List[str] = []
    tasks_changed = False

    def ret(bid):
        if bid not in returned:
            returned.append(bid)

    for op in ops:
        if not isinstance(op, dict):
            raise MockError(400, "Each op must be an object")
        kind = op.get("op")
        if kind == "upsert":
            data = op.get("block")
            if not isinstance(data, dict) or not data.get("id"):
                raise MockError(400, "An upsert needs a block with an id")
            bid = str(data["id"])
            stored = db["blocks"].get(bid)
            if stored and stored["day"] != day:
                raise MockError(400, "That block belongs to another day")

            def pick(key, default=None, data=data, stored=stored):
                if key in data:
                    return data[key]
                return stored.get(key) if stored is not None else default

            raw = pick("body", "")
            raw = "" if raw is None else str(raw)
            body = normalize(db, raw)
            parent_id = str(pick("parent_id")) if pick("parent_id") else None
            position = data.get("position")
            if position is None:
                position = stored["position"] if stored is not None else _end_position(db, day, parent_id)
            position = float(position)
            private = bool(pick("private", False))
            task_ref = str(pick("task_ref")) if pick("task_ref") else None
            if task_ref == bid:
                task_ref = None
            fields = {"parent_id": parent_id, "position": position, "body": body, "private": private,
                      "collapsed": bool(pick("collapsed", False)), "task_ref": task_ref,
                      "conflict_of": str(pick("conflict_of")) if pick("conflict_of") else None}
            old_base = stored is not None and op.get("base") != stored["updated_at"]
            stale = old_base and stored.get("updated_by") != client_id
            if old_base and stored["private"]:
                # a stale window never saw the flag, and the same ops sent again (keepalive, journal) come
                # after the server kept it: neither can lower it
                fields["private"] = True
            if stored is None:
                stamp = now_stamp(db)
                stored = {"id": bid, "day": day, "created_at": stamp, "updated_at": stamp, "updated_by": client_id,
                          "deleted_at": None, "_task": {}, **fields}
                db["blocks"][bid] = stored
                tasks_changed = _track_task(db, stored, None) or tasks_changed
            elif not stored.get("deleted_at"):
                if stale and body != stored["body"] and raw != stored["body"]:
                    want_private = bool(fields["private"] or stored["private"])
                    same = next((b for b in db["blocks"].values() if b.get("conflict_of") == bid and b["day"] == day
                                 and b["body"] == body and not b.get("deleted_at")
                                 and (b["private"] or not want_private)), None)
                    if same is not None:              # the same text sent again: that copy already keeps it
                        if _eff_private(db, bid):
                            keep_private.add(same["id"])
                        conflicts.append({"id": bid, "copy_id": same["id"]})
                        ret(bid)
                        ret(same["id"])
                        continue
                    nxt = _next_sibling_position(db, stored)
                    copy_id = str(uuid.uuid4())
                    stamp = now_stamp(db)
                    db["blocks"][copy_id] = {
                        "id": copy_id, "day": day, "parent_id": stored["parent_id"],
                        "position": (stored["position"] + nxt) / 2 if nxt is not None else stored["position"] + 1.0,
                        "body": body, "private": bool(fields["private"] or stored["private"]),
                        "task_ref": task_ref or stored.get("task_ref"), "collapsed": False, "conflict_of": bid,
                        "created_at": stamp, "updated_at": stamp, "updated_by": client_id, "deleted_at": None, "_task": {}}
                    if _eff_private(db, bid):
                        keep_private.add(copy_id)
                    tasks_changed = _track_task(db, db["blocks"][copy_id], None) or tasks_changed
                    conflicts.append({"id": bid, "copy_id": copy_id})
                    ret(bid)
                    ret(copy_id)
                    continue
                current = {"parent_id": stored.get("parent_id"), "position": float(stored["position"]), "body": stored["body"],
                           "private": bool(stored["private"]), "collapsed": bool(stored.get("collapsed")),
                           "task_ref": stored.get("task_ref"), "conflict_of": stored.get("conflict_of")}
                if current == fields:
                    ret(bid)                          # nothing changed: no write
                    continue
                if stale and _eff_private(db, bid):
                    keep_private.add(bid)             # a stale move out from under a private parent
                if stored.get("parent_id") and stored["parent_id"] != parent_id:
                    moved_from.setdefault(bid, stored["parent_id"])
                old_body = stored["body"]
                stored.update(fields)
                stored["updated_at"] = now_stamp(db)
                stored["updated_by"] = client_id
                tasks_changed = _track_task(db, stored, old_body) or tasks_changed
            else:
                if stored["private"] or stored.get("_eff"):
                    keep_private.add(bid)             # comes back as private as it was deleted
                old_body = stored["body"]
                stored.update(fields)
                stored["deleted_at"] = None
                stored["updated_at"] = now_stamp(db)
                stored["updated_by"] = client_id
                tasks_changed = _track_task(db, stored, old_body) or tasks_changed
            ret(bid)
            check_parent.append(bid)
        elif kind == "delete":
            bid = str(op.get("id") or "")
            if not bid:
                raise MockError(400, "A delete needs an id")
            stored = db["blocks"].get(bid)
            if stored is None:
                continue                              # unknown id: ignored
            if stored["day"] != day:
                raise MockError(400, "That block belongs to another day")
            if stored.get("deleted_at"):
                deleted.append(bid)
                continue
            if op.get("base") != stored["updated_at"] and stored.get("updated_by") != client_id:
                kept.append(bid)                      # stale delete from another window: keep the text
                ret(bid)
                continue
            eff = _eff_private(db, bid)
            children = _siblings(db, day, bid)
            stamp = now_stamp(db)
            stored.update(deleted_at=stamp, updated_at=stamp, updated_by=client_id, _eff=eff)
            if eff:
                deleted_private.add(bid)              # its children stay private once it is gone
                keep_private.update(c["id"] for c in children)
            if children:
                start = float(stored["position"])
                nxt = _next_sibling_position(db, stored)
                end = float(nxt) if nxt is not None else start + len(children) + 1
                step = (end - start) / (len(children) + 1)
                for i, child in enumerate(children, start=1):
                    child.update(parent_id=stored["parent_id"], position=start + step * i, updated_at=now_stamp(db),
                                 updated_by=client_id)
                    ret(child["id"])
            if parse.parse_block(stored["body"]).kind == "task":
                tasks_changed = True
            deleted.append(bid)
        else:
            raise MockError(400, f"Unknown op: {kind}")
    for bid in dict.fromkeys(check_parent):
        _fix_parent(db, day, bid, keep_private)
    for bid, old_parent in moved_from.items():
        if old_parent in deleted_private:
            keep_private.add(bid)                     # moved out of a private block deleted in this batch
    if keep_private:
        info = analyze(db)
        for bid in keep_private:
            b = db["blocks"].get(bid)
            if b is not None and not b.get("deleted_at") and not info.get(bid, {}).get("eff_private"):
                b["private"] = True
    info = analyze(db)
    live = live_blocks(db)
    return {"blocks": [block_json(db, bid, info) for bid in returned if bid in live],
            "deleted": [bid for bid in dict.fromkeys(deleted) if db["blocks"][bid].get("deleted_at")],
            "conflicts": conflicts, "kept": list(dict.fromkeys(kept)), "counts": now_counts(db),
            "tasks_changed": tasks_changed}


def append_block(db, day, body, *, private=False, task_ref=None, parent_id=None, client_id="system") -> Dict[str, Any]:
    sibs = _siblings(db, day, parent_id)
    bid = str(uuid.uuid4())
    stamp = now_stamp(db)
    db["blocks"][bid] = {"id": bid, "day": day, "parent_id": parent_id,
                         "position": (sibs[-1]["position"] + 1) if sibs else 1.0, "body": normalize(db, body or ""),
                         "private": bool(private), "task_ref": task_ref, "collapsed": False, "conflict_of": None,
                         "created_at": stamp, "updated_at": stamp, "updated_by": client_id, "deleted_at": None,
                         "_task": {}}
    _track_task(db, db["blocks"][bid], None)
    return block_json(db, bid)


def _task_block(db, bid) -> Dict[str, Any]:
    b = db["blocks"].get(bid)
    if b is None or b.get("deleted_at") or parse.parse_block(b["body"]).kind != "task":
        raise MockError(404, "Task not found")
    return b


def _rewrite(db, b, new_body) -> Dict[str, Any]:
    old = b["body"]
    b["body"] = normalize(db, new_body)
    b["updated_at"] = now_stamp(db)
    b["updated_by"] = "system"
    _track_task(db, b, old)
    return block_json(db, b["id"])


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------

def _body(req) -> Dict[str, Any]:
    return req.body if isinstance(req.body, dict) else {}


def _flag(value) -> bool:
    return str(value).lower() in ("1", "true", "yes", "on")


def h_ping(req):
    return {"app": "sam-daybook", "profile": req.db["profile"]["name"], "version": VERSION, "pid": 4242,
            "install_id": req.db["install_id"]}


def h_bootstrap(req):
    db = req.db
    status = sync_status(db)
    return {
        "app": "sam-daybook", "version": VERSION, "profile": db["profile"]["name"], "install_id": db["install_id"],
        "today": TODAY_ISO, "now": db["now"],
        "fy_quarter": dates.fy_quarter(TODAY, db["settings"].get("fiscal_year_start_month")), "settings": db["settings"],
        "categories": sorted(db["categories"], key=lambda c: name_key(c["name"])),
        "people": sorted(db["people"], key=lambda p: (not p["active"], name_key(p["name"]))),
        "sync": {"mode": status["mode"], "global": status["global"]},
        "feed": {"as_of": FEED_AS_OF, "warnings": []},
        "sources": sources_of(db),
        "backup": db["backup"],
        "setup": setup_of(db),
        "app_on_removable_drive": db["app_on_removable_drive"],
    }


def _check_day(day):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day or "") or not dates.parse_iso(day):
        raise MockError(400, "Dates look like 2026-11-03")


def h_day(req):
    _check_day(req.params["date"])
    return get_day(req.db, req.params["date"])


def h_ops(req):
    _check_day(req.params["date"])
    body = _body(req)
    return apply_ops(req.db, req.params["date"], body.get("ops") or [], body.get("client_id") or req.client_id)


def h_append(req):
    _check_day(req.params["date"])
    body = _body(req)
    return append_block(req.db, req.params["date"], body.get("body", ""), private=bool(body.get("private")),
                        task_ref=body.get("task_ref"), client_id=req.client_id)


def h_radar(req):
    as_of = req.query.get("as_of") or None
    if as_of:
        _check_day(as_of)
    return radar(req.db, as_of)


def h_coming(req):
    return coming_up(req.db, int(req.query.get("days") or 60), int(req.query.get("past") or 14))


def h_task(req):
    return task_detail(req.db, req.params["id"])


def h_task_status(req):
    b = _task_block(req.db, req.params["id"])
    status = _body(req).get("status")
    if status not in ("open", "done", "dropped"):
        raise MockError(400, "Status must be open, done, or dropped")
    return _rewrite(req.db, b, parse.set_task_status(b["body"], status))


def h_task_due(req):
    b = _task_block(req.db, req.params["id"])
    return _rewrite(req.db, b, parse.set_due(b["body"], _body(req).get("due")))


def h_task_waiting(req):
    b = _task_block(req.db, req.params["id"])
    return _rewrite(req.db, b, parse.set_wait(b["body"], _body(req).get("name")))


def h_task_update(req):
    b = _task_block(req.db, req.params["id"])
    return append_block(req.db, TODAY_ISO, "", private=bool(b["private"]), task_ref=b["id"], client_id=req.client_id)


def h_task_quick(req):
    text = (_body(req).get("text") or "").strip()
    if not text:
        raise MockError(400, "Type a task first")
    return append_block(req.db, TODAY_ISO, parse.make_task_body(text), client_id=req.client_id)


def h_categories(req):
    return {"items": sorted(req.db["categories"], key=lambda c: name_key(c["name"]))}


def _name_taken(db, name, except_id=None) -> bool:
    key = name_key(name)
    for c in db["categories"]:
        if c["id"] == except_id:
            continue
        if key == name_key(c["name"]) or key in (name_key(a) for a in c["aliases"]):
            return True
    return False


def h_category_create(req):
    body = _body(req)
    name = (body.get("name") or "").strip()
    if not parse.valid_name(name):
        raise MockError(400, "Names need 1 to 120 characters and no brackets")
    if _name_taken(req.db, name):
        raise MockError(409, f"{name} is already a category or alias")
    cid = max(c["id"] for c in req.db["categories"]) + 1
    cat = _cat(cid, name, body.get("kind") or "topic", source="user")
    req.db["categories"].append(cat)
    return cat


def h_category_patch(req):
    cat = find_category(req.db, req.params["id"])
    if cat is None:
        raise MockError(404, "Category not found")
    body = _body(req)
    kind = body.get("kind", cat["kind"])
    if kind not in ("vendor", "topic"):
        raise MockError(400, "Kind must be vendor or topic")
    if kind == "topic" and cat["kind"] == "vendor" and cat["folder_path"]:
        raise MockError(400, VENDOR_WITH_FOLDER)                # like categories.update_category
    if "name" in body:
        name = (body["name"] or "").strip()
        if not parse.valid_name(name):
            raise MockError(400, "Names need 1 to 120 characters and no brackets")
        if _name_taken(req.db, name, cat["id"]):
            raise MockError(409, f"{name} is already a category or alias")
        for b in req.db["blocks"].values():
            b["body"] = parse.rewrite_category_tokens(b["body"], [cat["name"], *cat["aliases"]], name)
        cat["name"] = name
        cat["token"] = parse.format_category_token(name)
    if "aliases" in body:
        aliases = [a.strip() for a in body["aliases"] or [] if a and a.strip()]
        for a in aliases:
            if _name_taken(req.db, a, cat["id"]) or name_key(a) == name_key(cat["name"]):
                raise MockError(409, f"{a} is already a category or alias")
        cat["aliases"] = aliases
    if kind != cat["kind"]:
        cat["kind"] = kind                                     # a new kind starts with that kind's sync flag
        cat["sync_enabled"] = kind == "vendor"
    for key in ("color", "pinned", "hidden", "sync_enabled"):
        if key in body:
            cat[key] = int(body[key]) % 10 if key == "color" else bool(body[key])
    return cat


def h_category_remap(req):
    cat = find_category(req.db, req.params["id"])
    if cat is None:
        raise MockError(404, "Category not found")
    folder = (_body(req).get("folder_path") or "").strip()
    if not folder:
        raise MockError(400, "Pick a folder directly inside the Vendors folder")
    cat.update({"folder_path": folder, "folder_name": Path(folder).name, "folder_missing": False, "kind": "vendor"})
    return cat


def h_rescan(req):
    return {"added": [], "missing": ["Cinderpath"], "converted": [],
            "skipped": [{"folder": "_Archive", "reason": "Starts with _"}], "restored": []}


def h_record(req):
    return record(req.db, req.params["id"])


def h_category_note(req):
    cat = find_category(req.db, req.params["id"])
    if cat is None:
        raise MockError(404, "Category not found")
    text = (_body(req).get("text") or "").strip()
    if not text:
        raise MockError(400, "Type a note first")
    lookup = _cat_lookup(req.db)
    tagged = any(parse.resolve_category_value(v, lookup)[0] == cat["name"]
                 for v in parse.parse_block(text).category_values())
    body = text if tagged else f"{cat['token']} {text}"
    return append_block(req.db, TODAY_ISO, body, client_id=req.client_id)


def h_feed_links(req):
    cid = int(req.params["id"])
    body = _body(req)
    row_key, action = body.get("row_key"), body.get("action")
    if action not in ("link", "unlink", "clear"):
        raise MockError(400, "Action must be link, unlink, or clear")
    if action == "clear":
        req.db["feed_links"].pop((row_key, cid), None)
    else:
        req.db["feed_links"][(row_key, cid)] = action
    return {"key_dates": items_for_category(req.db, cid)}


def h_library(req):
    kind = req.query.get("kind") or "vendor"
    if kind not in ("vendor", "topic"):
        raise MockError(400, "kind must be vendor or topic")
    return library(req.db, kind, _flag(req.query.get("include_hidden", "0")))


def h_history(req):
    return history_month(req.db, req.query.get("month") or TODAY_ISO[:7])


def h_search(req):
    q = req.query
    return search(req.db, q.get("q", ""), q.get("category") or None, q.get("from") or None, q.get("to") or None,
                  _flag(q.get("open_only", "0")))


def h_dates_parse(req):
    d = dates.parse_human_date(req.query.get("q", ""), TODAY)
    return {"date": d.isoformat() if d else None, "label": dates.fmt_weekday_date(d) if d else None}


def h_people(req):
    return {"items": sorted(req.db["people"], key=lambda p: (not p["active"], name_key(p["name"])))}


def h_person_create(req):
    body = _body(req)
    name = (body.get("name") or "").strip()
    if not parse.valid_name(name):
        raise MockError(400, "Names need 1 to 120 characters and no brackets")
    if any(name_key(p["name"]) == name_key(name) for p in req.db["people"]):
        raise MockError(409, f"{name} is already in People")
    pid = max(p["id"] for p in req.db["people"]) + 1
    person = _person(pid, name, body.get("role"), body.get("org"), body.get("side"), body.get("email"),
                     body.get("vendor_category_id"), body.get("active", True), body.get("notes"), source="manual")
    req.db["people"].append(person)
    return person


def h_person_patch(req):
    person = find_person(req.db, req.params["id"])
    if person is None:
        raise MockError(404, "Person not found")
    body = _body(req)
    if "name" in body:
        name = (body["name"] or "").strip()
        if not parse.valid_name(name):
            raise MockError(400, "Names need 1 to 120 characters and no brackets")
        if any(name_key(p["name"]) == name_key(name) and p["id"] != person["id"] for p in req.db["people"]):
            raise MockError(409, f"{name} is already in People")
        for b in req.db["blocks"].values():
            b["body"] = parse.rewrite_wait_tokens(b["body"], person["name"], name)
    for key in ("name", "role", "org", "side", "email", "vendor_category_id", "active", "notes"):
        if key in body:
            person[key] = body[key]
            if key not in person["locked_fields"]:
                person["locked_fields"].append(key)
    return person


def h_person_page(req):
    return person_page(req.db, req.params["id"])


def h_refresh_seed(req):
    """people.seed: sources_read counts the people file and the contract matrix that are set (both are found here)."""
    read = sum(1 for key in ("people_seed_path", "matrix_path") if str(req.db["settings"].get(key) or "").strip())
    return {"added": 0, "updated": 2 if read else 0, "skipped": 15 if read else 0, "warnings": [], "sources_read": read}


def h_feed_status(req):
    return {"as_of": FEED_AS_OF, "last_attempt": FEED_AS_OF, "warnings": [],
            "tracker_file": req.db["settings"]["tracker_path"], "tracker_enabled": req.db["settings"]["feed_tracker_enabled"],
            "matrix_enabled": req.db["settings"]["feed_matrix_enabled"], "candidates": []}


def h_feed_refresh(req):
    return {"ok": True, "as_of": now_stamp(req.db), "warnings": [], "tracker": {"rows": 7, "items": 13},
            "matrix": {"rows": 4, "items": 4}}


def h_feed_rows(req):
    q = (req.query.get("q") or "").lower()
    rows: Dict[str, Dict[str, Any]] = {}
    for it in feed_items(req.db):
        row = rows.setdefault(it["row_key"], {"row_key": it["row_key"], "source": it["source"], "title": it["title"],
                                              "status": it["status"], "items": [], "links": []})
        row["items"].append(it)
    for row in rows.values():
        cats = set(row["items"][0]["category_ids"])
        for (rk, cid), mode in req.db["feed_links"].items():
            if rk == row["row_key"]:
                cats.add(cid)
        row["links"] = [{"category_id": cid, "mode": req.db["feed_links"].get((row["row_key"], cid), "auto")}
                        for cid in sorted(cats)]
    out = [r for r in rows.values() if q in r["title"].lower()]
    return {"rows": sorted(out, key=lambda r: name_key(r["title"]))}


def h_make_task(req):
    key = _body(req).get("key")
    item = next((it for it in feed_items(req.db) if it["key"] == key), None)
    if item is None:
        raise MockError(404, "Date not found")
    cat = find_category(req.db, item["category_ids"][0]) if item["category_ids"] else None
    tag = f" {cat['token']}" if cat else ""
    if item["date"]:
        body = f"[ ] {item['title']}: {item['label'].lower()}{tag} due:{item['date']}"
    else:
        # contract 2 (CONTRACTS 8 make_task_body): the cell text instead of a date and no due token, so the task
        # has no due date: "[ ] Talmere Data Fabric: non-renewal notice by TBD @Mossgate"
        text = (item.get("date_text") or "").strip() or "not set"
        body = f"[ ] {item['title']}: {item['label'].lower()} {text}{tag}"
    return append_block(req.db, TODAY_ISO, body, client_id=req.client_id)


def h_recap(req):
    q = req.query
    start = q.get("start") or iso(dates.week_start(TODAY))
    end = q.get("end") or TODAY_ISO
    _check_day(start)
    _check_day(end)
    return recap(req.db, start, end, _flag(q.get("include_private", "0")))


def h_recap_save(req):
    body = _body(req)
    end = body.get("end") or TODAY_ISO
    return {"path": f"{req.db['settings']['mirror_root']}\\Recaps\\Recap_{end}.md"}


def h_sync_status(req):
    return sync_status(req.db)


def h_sync_planned(req):
    return {"mode": req.db["sync"]["mode"], "items": req.db["planned"], "generated_at": now_stamp(req.db)}


def h_sync_mode(req):
    mode = _body(req).get("mode")
    if mode not in ("live", "dry_run", "off"):
        raise MockError(400, "Mode must be live, dry_run, or off")
    req.db["sync"]["mode"] = mode
    req.db["settings"]["sync_mode"] = mode
    return sync_status(req.db)


def _sync_action(status_after):
    def handler(req):
        v = sync_vendor(req.db, req.params["category_id"])
        if v is None:
            raise MockError(404, "Vendor not found")
        v["status"] = status_after
        v["detail"] = None if status_after == "ok" else v["detail"]
        if status_after == "ok":
            v["last_written_at"] = now_stamp(req.db)
        if status_after == "off":
            cat = find_category(req.db, v["category_id"])
            if cat:
                cat["sync_enabled"] = False
        return v
    return handler


def h_open(req):
    body = _body(req)
    target = body.get("target")
    if target not in ("folder", "notes_file", "mirror", "logs", "backups", "data"):   # app.OPEN_TARGETS
        raise MockError(400, "Unknown target")
    if target in ("folder", "notes_file"):
        cat = find_category(req.db, body.get("category_id"))
        if cat is None or not cat["folder_path"] or cat["folder_missing"]:
            raise MockError(404, "Folder not found")
        if target == "notes_file" and not cat["notes_filename"]:
            raise MockError(404, "No notes file yet")
        path = cat["folder_path"] + ("\\" + cat["notes_filename"] if target == "notes_file" else "")
    else:
        path = {"mirror": req.db["settings"]["mirror_root"], "logs": req.db["profile"]["logs_dir"],
                "backups": req.db["backup"]["folder"], "data": req.db["profile"]["data_dir"]}[target]
    return {"ok": True, "path": path}


# Setting look: the six looks, and the server's words for any other value (app.clean_setting)
LOOKS = SETTING_CHOICES["look"]
LOOK_ERROR = f"Look must be {', '.join(LOOKS[:-1])}, or {LOOKS[-1]}"


def _settings_payload(db):
    return {"settings": db["settings"], "profile": db["profile"], "restart_required": db["restart_required"],
            "sources": sources_of(db), "backup": db["backup"], "app_on_removable_drive": db["app_on_removable_drive"]}


def h_settings(req):
    return _settings_payload(req.db)


def h_settings_patch(req):
    body = _body(req)
    db = req.db
    unknown = [k for k in body if k not in db["settings"]]
    if unknown:
        raise MockError(400, f"Unknown setting: {unknown[0]}")
    if "theme" in body and body["theme"] not in ("system", "light", "dark"):
        raise MockError(400, "Theme must be system, light, or dark")
    if "look" in body and body["look"] not in LOOKS:                                      # app.SETTING_CHOICES
        raise MockError(400, LOOK_ERROR)
    if "sync_mode" in body and body["sync_mode"] not in ("live", "dry_run", "off"):
        raise MockError(400, "Sync mode must be live, dry_run, or off")
    if "radar_mode" in body and body["radar_mode"] not in ("date", "category", "task"):   # app.SETTING_CHOICES
        raise MockError(400, "Radar mode must be date, category, or task")
    if body.get("start_at_login") is True and not db["settings"]["start_at_login"] and db["app_on_removable_drive"]:
        raise MockError(400, START_AT_LOGIN_REMOVABLE)
    if "fiscal_year_start_month" in body:                 # app.clean_setting: a whole number from 1 to 12
        month = body["fiscal_year_start_month"]
        if isinstance(month, bool) or not isinstance(month, int) or not 1 <= month <= 12:
            raise MockError(400, FISCAL_MONTH_ERROR)
    if "organization_name" in body:                       # app.clean_setting: spaces tidied, never another side
        org = collapse_ws(str(body["organization_name"] or ""))
        if len(org) > MAX_NAME:
            raise MockError(400, f"Organization can be at most {MAX_NAME} characters")
        if org.casefold() in {s.casefold() for s in SIDES if s != INTERNAL}:
            raise MockError(400, ORGANIZATION_IS_A_SIDE)
        body = {**body, "organization_name": org}
    if "vendors_root" in body and body["vendors_root"] != db["settings"]["vendors_root"]:
        body = {**body, "sync_mode": "dry_run"}
    if "port" in body and body["port"] != db["settings"]["port"] and "port" not in db["restart_required"]:
        db["restart_required"].append("port")
    db["settings"].update(body)
    if "sync_mode" in body:
        db["sync"]["mode"] = body["sync_mode"]
    return _settings_payload(db)


def h_deleted(req):
    items = []
    for b in req.db["blocks"].values():
        if b.get("deleted_at") and b["deleted_at"] >= iso(TODAY - timedelta(days=30)):
            p = parse.parse_block(b["body"])
            items.append({"id": b["id"], "day": b["day"], "text": parse.display_text(b["body"]), "kind": p.kind,
                          "deleted_at": b["deleted_at"]})
    return {"items": sorted(items, key=lambda x: x["deleted_at"], reverse=True)}


def h_restore(req):
    b = req.db["blocks"].get(req.params["id"])
    if b is None or not b.get("deleted_at"):
        raise MockError(404, "Nothing to restore")
    b["deleted_at"] = None
    if b["parent_id"] and b["parent_id"] not in live_blocks(req.db):
        b["parent_id"] = None
    sibs = _siblings(req.db, b["day"], b["parent_id"])
    b["position"] = (max(s["position"] for s in sibs if s["id"] != b["id"]) + 1) if len(sibs) > 1 else 1.0
    b["updated_at"] = now_stamp(req.db)
    return block_json(req.db, b["id"])


def h_quit(req):
    req.db["quit"] = True
    return {"ok": True}


def h_help(req):
    """GET /api/help answers with the real rows (daybook/help_text.py), as the server does."""
    return help_text.help_payload()


HANDLERS: Dict[str, Callable[[MockRequest], Any]] = {
    "GET /api/ping": h_ping,
    "GET /api/bootstrap": h_bootstrap,
    "GET /api/days/{date}": h_day,
    "POST /api/days/{date}/ops": h_ops,
    "POST /api/days/{date}/append": h_append,
    "GET /api/radar": h_radar,
    "GET /api/coming-up": h_coming,
    "GET /api/tasks/{id}": h_task,
    "POST /api/tasks/{id}/status": h_task_status,
    "POST /api/tasks/{id}/due": h_task_due,
    "POST /api/tasks/{id}/waiting": h_task_waiting,
    "POST /api/tasks/{id}/update": h_task_update,
    "POST /api/tasks/quick": h_task_quick,
    "GET /api/categories": h_categories,
    "POST /api/categories": h_category_create,
    "PATCH /api/categories/{id}": h_category_patch,
    "POST /api/categories/{id}/remap": h_category_remap,
    "POST /api/categories/rescan": h_rescan,
    "GET /api/categories/{id}/record": h_record,
    "POST /api/categories/{id}/note": h_category_note,
    "POST /api/categories/{id}/feed-links": h_feed_links,
    "GET /api/library": h_library,
    "GET /api/history": h_history,
    "GET /api/search": h_search,
    "GET /api/dates/parse": h_dates_parse,
    "GET /api/people": h_people,
    "POST /api/people": h_person_create,
    "PATCH /api/people/{id}": h_person_patch,
    "GET /api/people/{id}/page": h_person_page,
    "POST /api/people/refresh-seed": h_refresh_seed,
    "GET /api/feed/status": h_feed_status,
    "POST /api/feed/refresh": h_feed_refresh,
    "GET /api/feed/rows": h_feed_rows,
    "POST /api/feed/make-task": h_make_task,
    "GET /api/recap": h_recap,
    "POST /api/recap/save": h_recap_save,
    "GET /api/sync/status": h_sync_status,
    "GET /api/sync/planned": h_sync_planned,
    "POST /api/sync/mode": h_sync_mode,
    "POST /api/sync/{category_id}/overwrite": _sync_action("ok"),
    "POST /api/sync/{category_id}/resume": _sync_action("ok"),
    "POST /api/sync/{category_id}/stop": _sync_action("off"),
    "POST /api/open": h_open,
    "GET /api/settings": h_settings,
    "PATCH /api/settings": h_settings_patch,
    "GET /api/deleted": h_deleted,
    "POST /api/deleted/{id}/restore": h_restore,
    "GET /api/help": h_help,
    "POST /api/quit": h_quit,
}


def seed(db: Dict[str, Any]) -> None:
    """Base fixtures are built by build_db(); nothing more to add here."""
    return None
