"""Build the demo profile: about three weeks of made-up notes for a made-up company.

    .venv\\Scripts\\python.exe scripts\\seed_demo.py            build <app>\\_demo (refuses when it is already there)
    .venv\\Scripts\\python.exe scripts\\seed_demo.py --reset    delete <app>\\_demo, then build it fresh
    .venv\\Scripts\\python.exe scripts\\seed_demo.py --remove   delete <app>\\_demo only

Then run: .venv\\Scripts\\python.exe -m daybook --profile demo

The company, its vendors and its people come from scripts\\demo\\company.json: Larkfield Group, a made-up mid-size
company, and Dana Whitlock, its software asset manager. Everything is invented. The seed writes a fake Vendors
folder, a small renewals tracker workbook, a contract matrix and a people file under _demo\\sources, then the
notes, tasks and a saved recap through the app's own modules. Every date is counted from the day the seed runs, so
the demo always looks current. Nothing outside <app>\\_demo is read or written: the real profile's database,
folders and settings are never opened.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from daybook import categories, config, dates, feed, parse, people, recap  # noqa: E402
from daybook.__main__ import InstanceLock  # noqa: E402
from daybook.context import build_context  # noqa: E402

COMPANY_FILE = Path(__file__).resolve().parent / "demo" / "company.json"
CLIENT = "demo-seed"
WEEKDAYS_BACK = 15          # notes on the last 15 weekdays, about three weeks

# The vendors that get a folder, with the reseller in parentheses where the folder names one
VENDOR_FOLDERS = ("Quillstream", "Brightwater Software", "Tessaly", "Ostrava AI", "Halcyon Grid", "Pennant Analytics",
                  "Voxmere", "Ironbark Security", "Kestrelware", "Lumenfold", "Sablepoint", "Northgate Ledger",
                  "Wrenfield Systems", "Osprey Mail", "Mossgate", "Feldspar Legal")
TOPICS = ("Renewals pipeline", "Budget and forecast", "Audit prep", "Team check-ins")


# ---------------------------------------------------------------------------
# The one folder this script may write or delete
# ---------------------------------------------------------------------------

def demo_dir() -> Path:
    target = config.DEMO_ROOT
    if target.name != "_demo" or target.resolve().parent != APP_DIR.resolve():
        raise SystemExit(f"Refusing: {target} is not {APP_DIR / '_demo'}")
    if target.is_symlink() or (target.exists() and os.path.isjunction(target)):
        raise SystemExit(f"Refusing: {target} is a link")
    return target


def ensure_not_running() -> None:
    lock_path = config.demo_profile().lock_path
    if not lock_path.exists():
        return
    lock = InstanceLock(lock_path)
    if not lock.acquire():
        raise SystemExit("SAM Daybook is running with the demo profile. Quit it first.")
    lock.release()


def remove() -> None:
    target = demo_dir()
    if not target.exists():
        print(f"Nothing to delete: {target} does not exist")
        return
    ensure_not_running()
    shutil.rmtree(target)
    print(f"Deleted {target}")


# ---------------------------------------------------------------------------
# Source files: Vendors folder, tracker, matrix, people file
# ---------------------------------------------------------------------------

def load_company() -> Dict[str, Any]:
    return json.loads(COMPANY_FILE.read_text(encoding="utf-8"))


def _dt(today: date, n: int) -> datetime:
    return datetime.combine(today + timedelta(days=n), time.min)


def tracker_rows(today: date) -> List[Dict[str, Any]]:
    """Rows of the demo renewals tracker. (title, status, owner, reseller, start, end, notice needed, notice by,
    previous, renewal, buyer, PO, PO issued, ticket, notes)."""
    d = lambda n: _dt(today, n)  # noqa: E731
    rows = [
        ("Brightwater ERP Cloud", "Within 30 days", "Tomas Reyes", None, -341, 24, "Yes", -4, 412000, 438000,
         "Priya Raman", None, None, "RITM0048211", "True-up count disputed; revised quote due"),
        ("Quillstream Docs Enterprise", "Within 60 days", "Marcus Oyelaran", "Corvane Licensing", -327, 38, "Yes", 8,
         186000, 197500, "Priya Raman", None, None, "RITM0048377", "Three term options in; 36 months is the anchor"),
        ("Halcyon Observability", "Within 60 days", "Marcus Oyelaran", None, -313, 52, "Yes", 22, 128000, 141000,
         "Priya Raman", None, None, "RITM0048402", "Usage over commit since spring; co-term with Log Vault"),
        ("Halcyon Log Vault", "Within 90 days", "Marcus Oyelaran", None, -285, 80, "Yes", "TBD", 36000, None,
         None, None, None, None, "Notice date not in the order form"),
        ("Tessaly CRM", "Within 30 days", "Amara Diallo", "Meridian Stack Partners", -348, 17, "No", None, 96000,
         88800, "Priya Raman", "PO-0073310", "Yes", "RITM0047980", "True-down to 370 seats agreed"),
        ("Ostrava Assistant Enterprise", "Within 90 days", "Joon-ho Park", None, -292, 73, "Yes", 43, 398000,
         520000, "Priya Raman", None, None, "RITM0048455", "Seat growth; spending cap and change order trigger"),
        ("Kestrel Backup", "Within 60 days", "Marcus Oyelaran", None, -320, 45, "Yes", 15, 54000, None,
         None, None, None, None, "Non-renewal under review; Kestrel Archive stays"),
        ("Pennant BI Server", "Within 90 days", "Amara Diallo", "Corvane Licensing", -280, 85, "No", None, 72000,
         79000, None, None, None, None, "40 more Viewer licenses asked for"),
        ("Northgate Expense", "Within 30 days", "Tomas Reyes", None, -355, 10, "No", None, 31000, 31900,
         "Priya Raman", "PO-0073298", "Yes", None, "Invoice on hold: wrong entity on the invoice"),
        ("Wrenfield ITSM", "Within 180 days", "Ingrid Solheim", None, -215, 150, "Yes", 90, 118000, 122000,
         None, None, None, None, None),
        ("Ironbark Endpoint", "Within 180 days", "Joon-ho Park", "Fennick Software Supply", -200, 165, "Yes", 105,
         143000, 149000, None, None, None, None, None),
        ("Voxmere Meetings", "Within 90 days", "Ingrid Solheim", None, -300, 65, "Yes", 35, 61000, 61000,
         None, None, None, None, "Flat renewal offered"),
        ("Osprey Email Protection", "Within 60 days", "Joon-ho Park", "Corvane Licensing", -310, 55, "Yes", 25,
         47000, 49500, "Priya Raman", None, None, None, "Domain count unchanged"),
        ("Lumenfold Design Suite", "PO Issued", "Amara Diallo", None, -360, 5, "No", None, 28000, 28800,
         "Priya Raman", "PO-0073251", "Yes", None, "Closed"),
        ("Sablepoint HRIS", "Beyond 180 days", "Tomas Reyes", None, -90, 275, "Yes", 215, 265000, None,
         None, None, None, None, None),
        ("Mossgate Code Hosting", "Beyond 180 days", "Marcus Oyelaran", None, -120, 245, "No", None, 84000, None,
         None, None, None, None, None),
    ]
    out = []
    for (title, status, owner, reseller, start, end, needed, notice, prev, renewal, buyer, po, issued, ticket,
         notes) in rows:
        fy = dates.fy_quarter(today + timedelta(days=end), 7)
        out.append({
            "Renewal Status": status, "Quarter Due": fy, "Business Owner": owner, "Title": title,
            "Reseller": reseller, "PO": po, "PO Issued?": issued, "Start Date": d(start), "End Date": d(end),
            "Notice Required for Non-renewal?": needed,
            "Non-renewal Notice By": d(notice) if isinstance(notice, int) else notice,
            "Previous $": prev, "Renewal $": renewal, "Buyer": buyer, "Contract Owner": "Dana Whitlock",
            "Intake Ticket": ticket, "Notes / Next Steps": notes, "Ticket Updated?": None})
    return out


def deadline_rows(today: date) -> List[List[Any]]:
    d = lambda n: _dt(today, n)  # noqa: E731
    return [
        ["Quillstream", "Q-30418", "quote expiry", d(6), "once", "SAM", "Open", "Quillstream 36 month quote.pdf"],
        ["Brightwater", "Brightwater|MSA|2022-07-01", "true-up report", d(12), "annual", "SAM", "Open", "Brightwater MSA.pdf"],
        ["Brightwater", "Brightwater|MSA|2022-07-01", "PO cut", d(17), "once", "SAM", "Unknown", "Brightwater MSA.pdf"],
        ["Ostrava", "Ostrava|Order Form|2025-09-15", "rate change notice", d(29), "once", "SAM", "Open", "Ostrava order form.pdf"],
        ["Halcyon", "Halcyon|Order|2025-01-20", "option exercise", d(40), "once", "SAM", "Open", "Halcyon order.pdf"],
        ["Northgate", "Northgate|Invoice|INV-2291", "payment due", d(9), "once", "SAM", "Open", "Northgate invoice.pdf"],
        ["Tessaly", "Tessaly|Order|2024-12-01", "payment due", d(-20), "once", "SAM", "Done", "Tessaly invoice.pdf"],
    ]


def contact_rows(today: date, company: Dict[str, Any]) -> List[List[Any]]:
    d = lambda n: _dt(today, n)  # noqa: E731
    out = []
    for i, person in enumerate(p for p in company["people"] if p["side"] == "vendor"):
        org = person["org"]
        short = org.split()[0]
        mail = f"{person['name'].lower().replace(' ', '.')}@{short.lower()}.example"
        side = "Reseller" if org in company["resellers"] else "Vendor"
        vendor = "Quillstream" if side == "Reseller" else org         # the reseller's desk works the Quillstream deal
        out.append([vendor, person["name"], person["role"], mail, side, d(-7 * (i + 1)), f"{short} renewal thread.eml"])
    return out


def people_markdown(company: Dict[str, Any]) -> str:
    lines = [f"# {company['company']['name']} software asset management: who is who", "",
             "| Person | Role and relevance |", "|---|---|"]
    notes = {
        "Priya Raman": "issues purchase orders; signs most order forms",
        "Marcus Oyelaran": "business owner for infrastructure and productivity titles",
        "Elena Brandt": "reviews data terms and redlines",
        "Tomas Reyes": "budget holder for finance systems; forecast questions",
        "Joon-ho Park": "security review for new and AI products",
        "Amara Diallo": "business owner for analytics and sales tools",
        "Ingrid Solheim": "business owner for service desk and collaboration tools",
    }
    for person in company["people"]:
        if person["side"] == "internal" and person["name"] in notes:
            lines.append(f"| {person['name']} | {person['role']}; {notes[person['name']]} |")
    lines += ["| AP | Accounts payable mailbox; invoice holds and releases |", ""]
    return "\n".join(lines)


def write_tracker(path: Path, rows: Sequence[Dict[str, Any]]) -> None:
    import openpyxl
    wb = openpyxl.Workbook()
    wb.active.title = "Summary"
    wb.active["A1"] = "Renewals summary (the app reads the Renewals sheet)"
    ws = wb.create_sheet(feed.TRACKER_SHEET)
    ws.append(feed.TRACKER_COLUMNS)
    for row in rows:
        ws.append([row.get(h) for h in feed.TRACKER_COLUMNS])
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    wb.close()


def write_matrix(path: Path, deadlines: Sequence[Sequence[Any]], contacts: Sequence[Sequence[Any]]) -> None:
    import openpyxl
    wb = openpyxl.Workbook()
    wb.active.title = "Agreements"
    ws = wb.create_sheet(feed.MATRIX_SHEET)
    ws.append(feed.MATRIX_COLUMNS)
    for row in deadlines:
        ws.append(list(row))
    ws = wb.create_sheet(people.CONTACTS_SHEET)
    ws.append(["vendor", "name", "role", "email", "side", "last_seen_date", "source_file"])
    for row in contacts:
        ws.append(list(row))
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    wb.close()


def build_sources(root: Path, today: date, company: Dict[str, Any]) -> None:
    known = {v["vendor"] for v in company["vendors"]}
    vendors = root / "Vendors"
    for name in VENDOR_FOLDERS:
        assert name in known, name
        (vendors / name).mkdir(parents=True, exist_ok=True)
    (vendors / "Quillstream" / "Quillstream order form 2024.pdf").write_bytes(b"%PDF-1.4 demo order form\n")
    (vendors / "Brightwater Software" / "Brightwater MSA.pdf").write_bytes(b"%PDF-1.4 demo msa\n")
    sources = root / "sources"
    write_tracker(sources / config.DEMO_TRACKER_FILE, tracker_rows(today))
    write_matrix(sources / config.DEMO_MATRIX_FILE, deadline_rows(today), contact_rows(today, company))
    (sources / config.DEMO_PEOPLE_FILE).write_text(people_markdown(company), encoding="utf-8")


# ---------------------------------------------------------------------------
# Notes
# ---------------------------------------------------------------------------

def weekdays_back(today: date, count: int) -> List[date]:
    """The last count weekdays, oldest first; today is always the last one, also on a weekend."""
    days, day = [today], today
    while len(days) < count:
        day -= timedelta(days=1)
        if day.weekday() < 5:
            days.append(day)
    return days[::-1]


def N(body: str, *children: Any, id: Optional[str] = None, private: bool = False, close: Optional[int] = None,
      update_of: Optional[str] = None) -> Dict[str, Any]:
    """One line of a note. close: the weekday index (0 is today, 3 is three weekdays ago) the task is checked off
    on. update_of: the id of the task this line is an update to."""
    return {"body": body, "children": list(children), "id": id, "private": private, "close": close,
            "update_of": update_of}


def notes(t: Dict[str, str], due) -> Dict[int, List[Dict[str, Any]]]:
    """The notes by weekday index: 14 is three weeks ago, 0 is today. t maps a vendor or topic to its tag;
    due(n) is the token for a due date n days from today."""
    w = lambda name: parse.format_wait_token(name)  # noqa: E731
    return {
        14: [
            N(f"## {t['Renewals pipeline']} quarter kickoff",
              N("16 titles on the tracker; 5 end inside 60 days"),
              N("[ ] Confirm business owners for every title ending this quarter", id="t-owners", close=11)),
            N(f"{t['Quillstream']} renewal notice came in through Corvane, quotes due in two weeks"),
        ],
        13: [
            N(f"{t['Brightwater Software']} intake ticket RITM0048211 opened for the ERP renewal",
              N(f"[ ] Ask Sofia for the true-up report {w('Sofia Marchetti')}", id="t-bw-trueup", close=9)),
            N(f"{t['Lumenfold']} PO-0073251 issued, renewal closed"),
        ],
        12: [
            N(f"## {t['Ostrava AI']} seat growth",
              N("1,320 seats live; Premium tier at 140"),
              N("Spend is at 82% of the 520k cap; the change order trigger is 90%"),
              N(f"[ ] Model the cost of 150 more Standard seats {due(-9)}", id="t-os-model", close=10)),
            N(f"{t['Budget and forecast']} first pass at next year's software line with Tomas"),
        ],
        11: [
            N(f"{t['Tessaly']} true-down: sales headcount is 370, contract says 420",
              N(f"[ ] Get the seat report from Hannah {w('Hannah Lindqvist')}", id="t-ts-report", close=8)),
            N(f"{t['Team check-ins']} 1:1 with Marcus",
              N("Wants one page per renewal over 100k"), private=True),
        ],
        10: [
            N(f"## {t['Quillstream']} call with Caleb",
              N("Three term options coming: 12, 24 and 36 months"),
              N("Sign is bundled in the 36 month option only"),
              N(f"[ ] Send current seat counts to Caleb {due(-7)}", id="t-qs-seats", close=9)),
            N(f"{t['Halcyon Grid']} usage export pulled: 46 hosts over commit since April"),
        ],
        9: [
            N(f"{t['Brightwater Software']} true-up report in: they count 3,950 users, HR says 3,720",
              N(f"[ ] Reconcile the user count with People Operations {due(-3)}", id="t-bw-count", close=5)),
            N(f"{t['Kestrelware']} backup usage is down 60% since the move to Tamarind object storage"),
        ],
        8: [
            N(f"{t['Tessaly']} seat report confirms 368 active users in 90 days",
              N("[x] Propose 370 seats for the renewal", id="t-ts-propose")),
            N(f"{t['Audit prep']} internal audit asks for proof of entitlement for the top 10 titles",
              N(f"[ ] Collect order forms for the top 10 titles {due(-2)}", id="t-audit-forms")),
        ],
        7: [
            N(f"## {t['Quillstream']} quotes",
              N("Three quotes in: 205k for 12 months, 201k a year for 24, 197.5k a year for 36"),
              N("36 months includes Sign and a 3% cap on year 2 and 3"),
              N(f"[ ] Ask Rafael whether Corvane can hold the 36 month price to month end {w('Rafael Dominguez')}",
                id="t-qs-hold")),
            N("Walk-away for Quillstream is 190k a year; do not share", private=True),
        ],
        6: [
            N(f"{t['Ostrava AI']} security review for the new connector",
              N(f"[ ] Security review of the Ostrava connector {due(3)} {w('Joon-ho Park')}", id="t-os-sec")),
            N(f"{t['Northgate Ledger']} invoice INV-2291 names the wrong legal entity",
              N(f"[ ] Ask Northgate for a corrected invoice {due(-2)}", id="t-ng-invoice", close=3)),
        ],
        5: [
            N(f"{t['Brightwater Software']} count reconciled: 3,742 users after removing leavers",
              N(f"[ ] Send the reconciled count to Sofia and ask for a revised quote {due(-1)} {w('Sofia Marchetti')}",
                id="t-bw-quote")),
            N(f"{t['Pennant Analytics']} Amara asks for 40 more Viewer licenses before quarter close",
              N(f"[ ] Price 40 Viewer licenses through Corvane {due(5)}", id="t-pn-viewers")),
        ],
        4: [
            N(f"## {t['Halcyon Grid']} renewal prep",
              N("Bram offered to co-term Log Vault with Observability"),
              N(f"[ ] Ask Bram for the co-term quote {due(2)} {w('Bram de Vries')}", id="t-hg-coterm"),
              N("[ ] Find the notice date for Log Vault in the order form", id="t-hg-notice")),
            N(f"{t['Kestrelware']} Marcus leans toward not renewing Kestrel Backup",
              N(f"[ ] Draft the non-renewal notice for Kestrel Backup {due(10)}", id="t-ks-notice")),
        ],
        3: [
            N(f"{t['Northgate Ledger']} corrected invoice received and sent to AP",
              N(f"[ ] Release the held invoice {w('AP')}", id="t-ng-release")),
            N(f"{t['Ostrava AI']} data terms: Elena wants the training clause struck",
              N(f"[ ] Redline the Ostrava data processing addendum {due(6)} {w('Elena Brandt')}", id="t-os-dpa")),
            N(f"{t['Tessaly']} PO-0073310 issued for 370 seats"),
        ],
        2: [
            N("Rafael says Corvane can hold the 36 month price for 10 days", update_of="t-qs-hold"),
            N(f"{t['Brightwater Software']} notice date passed four days ago; renewal is the plan, so no notice sent"),
            N(f"{t['Budget and forecast']} forecast review",
              N("Software line is 3.1% over plan, mostly Ostrava seats"),
              N(f"[ ] Send Tomas the renewal forecast by quarter {due(3)}", id="t-fc-send")),
        ],
        1: [
            N(f"## {t['Quillstream']} decision",
              N("Marcus agrees to 36 months if Sign replaces the old e-signature tool"),
              N(f"[ ] Confirm the e-signature retirement date with Marcus {due(1)} {w('Marcus Oyelaran')}",
                id="t-qs-esign"),
              N(f"[ ] Send the signed order form to Priya for the PO {due(7)} {w('Priya Raman')}", id="t-qs-po")),
            N(f"{t['Voxmere']} flat renewal offered; nothing to negotiate"),
            N(f"{t['Team check-ins']} 1:1 prep",
              N("Ask about cover for the two weeks of leave"),
              N("[ ] Raise the workload on the renewals queue", id="t-team-load"), private=True),
        ],
        0: [
            N(f"## {t['Brightwater Software']} call with Sofia",
              N("Revised quote: 438k, down from 451k, on 3,742 users"),
              N("She will not move on the 5% uplift without a 3 year term"),
              N(f"[ ] Ask Tomas whether a 3 year term fits the finance roadmap {due(2)} {w('Tomas Reyes')}",
                id="t-bw-term"),
              N(f"[ ] Get the PO request in before the term ends {due(14)} {w('Priya Raman')}", id="t-bw-po")),
            N(f"{t['Ostrava AI']} spend is at 88% of the cap; the change order trigger is two points away",
              N(f"[ ] Draft the change order request for 150 Standard seats {due(4)}", id="t-os-co")),
            N("Bram sent the co-term quote: 171k a year for both", update_of="t-hg-coterm"),
            N(f"{t['Renewals pipeline']} three notice dates fall in the next 30 days"),
        ],
    }


def seed_notes(ctx, today: date) -> None:
    days = weekdays_back(today, WEEKDAYS_BACK)                # oldest first; days[-1] is today
    index = {len(days) - 1 - i: day for i, day in enumerate(days)}
    tags = {c["name"]: c["token"] for c in categories.list_categories(ctx)}
    due = lambda n: "due:" + dates.iso(today + timedelta(days=n))  # noqa: E731
    plan = notes(tags, due)
    closes: List[tuple] = []
    counter = [0]

    def ops_for(nodes, parent=None) -> List[Dict[str, Any]]:
        out = []
        for pos, node in enumerate(nodes, start=1):
            counter[0] += 1
            bid = node["id"] or f"demo-{counter[0]:03d}"
            out.append({"op": "upsert", "base": None, "block": {
                "id": bid, "parent_id": parent, "position": float(pos), "body": node["body"],
                "private": node["private"], "collapsed": False, "task_ref": node["update_of"], "conflict_of": None}})
            if node["close"] is not None:
                closes.append((node["close"], bid))
            out += ops_for(node["children"], bid)
        return out

    for k in sorted(plan, reverse=True):
        day = index[k]
        dates.set_clock(lambda day=day: datetime.combine(day, time(15, 42)))
        ctx.store.apply_ops(dates.iso(day), ops_for(plan[k]), CLIENT)
        for close_k, bid in [c for c in closes if c[0] == k]:
            ctx.store.set_task_status(bid, "done", CLIENT)
    dates.set_clock(None)


# ---------------------------------------------------------------------------
# Build
# ---------------------------------------------------------------------------

def build() -> None:
    target = demo_dir()
    profile = config.demo_profile()
    if profile.db_path.exists():
        raise SystemExit(f"The demo is already there: {target}. Use --reset to build it again.")
    company = load_company()
    today = dates.today()
    build_sources(target, today, company)
    ctx = build_context(profile)
    try:
        ctx.settings.update({"user_name": company["people"][0]["name"],
                             "organization_name": company["company"]["short"],
                             "fiscal_year_start_month": int(company["company"]["fiscal_year_start_month"])})
        categories.first_run(ctx)
        for cat in categories.list_categories(ctx):               # "Brightwater" finds Brightwater Software
            first = cat["name"].split()[0]
            if cat["kind"] == "vendor" and first != cat["name"]:
                categories.update_category(ctx, cat["id"], {"aliases": [first]})
        for name in TOPICS:
            categories.create_category(ctx, name, "topic")
        people.seed(ctx)
        if people.find_by_name(ctx, "AP") is None:
            people.create_person(ctx, {"name": "AP", "role": "Accounts payable mailbox", "side": "Internal"})
        ctx.feed.refresh()
        for name in ("Quillstream", "Brightwater Software", "Ostrava AI"):
            categories.update_category(ctx, ctx.store.category_id_for(name), {"pinned": True})
        seed_notes(ctx, today)
        start = dates.iso(today - timedelta(days=today.weekday() + 7))        # Monday of last week
        end = dates.iso(today - timedelta(days=today.weekday() + 3))          # Friday of last week
        ctx.mirror.startup()                                   # the folder Claude reads, with its marker
        saved = recap.save(ctx, start, end)
        counts = ctx.store.counts()
    finally:
        dates.set_clock(None)
        ctx.close()
    print(f"Built {target}")
    print(f"  Notes on {WEEKDAYS_BACK} weekdays up to {dates.iso(today)}; open tasks: {counts.get('open')}")
    print(f"  Recap saved: {saved}")
    print("Run: .venv\\Scripts\\python.exe -m daybook --profile demo")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Build or reset the SAM Daybook demo profile folder.")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--reset", action="store_true", help="delete _demo, then build it fresh")
    group.add_argument("--remove", action="store_true", help="delete _demo and stop")
    args = parser.parse_args(argv)
    if args.reset or args.remove:
        remove()
    if not args.remove:
        build()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
