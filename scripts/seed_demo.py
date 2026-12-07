"""Build the demo profile: about three weeks of made-up notes for a made-up company.

    .venv\\Scripts\\python.exe scripts\\seed_demo.py            build <app>\\_demo (refuses when it is already there)
    .venv\\Scripts\\python.exe scripts\\seed_demo.py --reset    delete <app>\\_demo, then build it fresh
    .venv\\Scripts\\python.exe scripts\\seed_demo.py --remove   delete <app>\\_demo only

Then run: .venv\\Scripts\\python.exe -m daybook --profile demo

The company, its vendors and its people come from scripts\\demo\\company.json: Larkfield Group, a made-up mid-size
company, and Dana Whitlock, its software asset manager. Everything is invented.

Every title, date, amount and status comes from scripts\\demo\\portfolio.json, the per-title facts of the SAM family
demo portfolio. SAM Runway's demo generator writes that file and this folder carries an unchanged copy of it and of
portfolio_resolve.py, which turns the facts into the tracker rows of one day. So the tracker written here is the same
one SAM Runway's demo reads, in SAM Runway's own format, and the notes, tasks and recap quote figures and dates
worked out from the same facts. On the same day both demos tell the same story.

The seed writes a Vendors folder (one folder per vendor on the tracker), the tracker workbook, a contract matrix
(deadlines and vendor contacts, mirroring SAM Runway's) and a people file under _demo\\sources, then the notes, tasks
and a saved recap through the app's own modules. Every date is counted from the day the seed runs, so the demo always
looks current. Nothing outside <app>\\_demo is read or written: the real profile's database, folders and settings are
never opened.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from daybook import categories, config, dates, feed, parse, people, recap  # noqa: E402
from daybook.__main__ import InstanceLock  # noqa: E402
from daybook.context import build_context  # noqa: E402

DEMO_DATA = Path(__file__).resolve().parent / "demo"
COMPANY_FILE = DEMO_DATA / "company.json"
PORTFOLIO_FILE = DEMO_DATA / "portfolio.json"
RESOLVER_FILE = DEMO_DATA / "portfolio_resolve.py"
CLIENT = "demo-seed"
WEEKDAYS_BACK = 15          # notes on the last 15 weekdays, about three weeks
TOPICS = ("Renewals pipeline", "Budget and forecast", "Audit prep", "Team check-ins")
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _load_resolver():
    spec = importlib.util.spec_from_file_location("portfolio_resolve", RESOLVER_FILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


resolver = _load_resolver()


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
# The company and the portfolio
# ---------------------------------------------------------------------------

def load_company() -> Dict[str, Any]:
    return json.loads(COMPANY_FILE.read_text(encoding="utf-8"))


def load_portfolio() -> Dict[str, Any]:
    return resolver.load(str(PORTFOLIO_FILE))


def portfolio_rows(today: date) -> List[Dict[str, Any]]:
    """Every title of the portfolio as it stands on today, in tracker order (portfolio_resolve.resolve)."""
    return resolver.resolve(load_portfolio(), today)


def facts(today: date) -> Dict[str, Dict[str, Any]]:
    """{title: resolved row} for today."""
    return {r["title"]: r for r in portfolio_rows(today)}


def vendor_folders(company: Dict[str, Any]) -> List[str]:
    """One folder per vendor with a title on the tracker, in company.json order."""
    on_tracker = {t["vendor"] for t in load_portfolio()["titles"]}
    return [v["vendor"] for v in company["vendors"] if v["vendor"] in on_tracker]


def vendor_aliases(company: Dict[str, Any]) -> Dict[str, List[str]]:
    """{vendor: aliases}: the first word of the vendor's name and of each of its products, where that word is not
    the name itself, so "Brightwater" finds Brightwater Software and "Kestrel Backup" finds Kestrelware."""
    out: Dict[str, List[str]] = {}
    for v in company["vendors"]:
        words: List[str] = []
        for name in [v["vendor"]] + list(v["products"]):
            first = name.split()[0]
            if first.casefold() != v["vendor"].casefold() and first not in words:
                words.append(first)
        if words:
            out[v["vendor"]] = words
    return out


# ---------------------------------------------------------------------------
# Source files: Vendors folder, tracker, matrix, people file
# ---------------------------------------------------------------------------

def _dt(d: Optional[date]) -> Optional[datetime]:
    return datetime.combine(d, time.min) if isinstance(d, date) else d


def tracker_headers(today: date) -> List[str]:
    """SAM Runway's header row; the year's dollars are named for the fiscal year of today, for example FY27 $."""
    month = int(load_portfolio()["fiscal_year_start_month"])
    return resolver.tracker_headers(resolver.fy_label(resolver.fy_of(today, month)))


def tracker_rows(today: date) -> List[Dict[str, Any]]:
    """The tracker rows of today, {header: cell}, in SAM Runway's format (portfolio_resolve.tracker_cells)."""
    out = []
    for r in portfolio_rows(today):
        cells = [_dt(c) for c in resolver.tracker_cells(r)]
        out.append(dict(zip(resolver.tracker_headers(r["fy_label"]), cells)))
    return out


def _order_form(start: date) -> str:
    """SAM Runway's name for an executed order form: dated 12 days before its term starts."""
    d = start - timedelta(days=12)
    return f"Order Form - executed {d.day:02d}{MONTHS[d.month - 1]}{d.year}.pdf"


def _code(vendor: str, title: str) -> str:
    """SAM Runway's agreement code: QUIL-DOCS for Quillstream Docs Enterprise."""
    return f"{vendor.split()[0][:4].upper()}-{title.split()[1][:4].upper()}"


def deadline_rows(today: date) -> List[List[Any]]:
    """The open deadlines of SAM Runway's demo contract matrix other than term ends and non-renewal notices (the
    feed takes those from the tracker), with the same agreement ids, dates and files."""
    f = facts(today)
    one = timedelta(days=1)
    day = lambda n: datetime.combine(today + timedelta(days=n), time.min)  # noqa: E731
    month = int(load_portfolio()["fiscal_year_start_month"])

    def current(title: str, years: int = 1) -> tuple:
        start = resolver.add_months(f[title]["end"], -12 * years) + one
        return f"{_code(f[title]['vendor'], title)}-OF-{start.year}", _order_form(start)

    def quote(title: str) -> str:
        return f"{_code(f[title]['vendor'], title)}-Q-{(f[title]['end'] + one).year}"

    def end(title: str, n: int) -> datetime:
        return datetime.combine(f[title]["end"] - timedelta(days=n), time.min)

    quill, quill_src = current("Quillstream Docs Enterprise", 3)
    tessaly, tessaly_src = current("Tessaly CRM")
    guard, guard_src = current("Ironbark Identity Guard")
    wren, wren_src = current("Wrenfield ITSM")
    tama, tama_src = current("Tamarind Compute")
    fy_start = resolver.fy_bounds(resolver.fy_of(today, month), month)[0]
    ostrava, ostrava_src = f"{_code('Ostrava AI', 'Ostrava Assistant Enterprise')}-OF-{fy_start.year}", _order_form(fy_start)
    return [
        ["Quillstream", quill, "PO cut", end("Quillstream Docs Enterprise", 30), "once", "Procurement", "Open", quill_src],
        ["Brightwater Software", quote("Brightwater ERP Cloud"), "quote expiry", day(12), "once", "SAM", "Open", "Quote Q-48213.pdf"],
        ["Tessaly", tessaly, "true-up report", end("Tessaly CRM", 60), "annual", "Service owner", "Open", tessaly_src],
        ["Halcyon Grid", quote("Halcyon Observability"), "quote expiry", day(9), "once", "SAM", "Open", "Quote Q-51877.pdf"],
        ["Ostrava AI", ostrava, "true-up report", day(20), "quarterly", "SAM", "Open", ostrava_src],
        ["Ironbark Security", quote("Ironbark Endpoint"), "quote expiry", day(25), "once", "SAM", "Open", "Quote Q-50412.pdf"],
        ["Ironbark Security", quote("Ironbark Identity Guard"), "quote expiry", day(20), "once", "SAM", "Open", "Quote Q-50413.pdf"],
        ["Ironbark Security", guard, "PO cut", end("Ironbark Identity Guard", 10), "once", "Procurement", "Open", guard_src],
        ["Wrenfield Systems", wren, "PO cut", end("Wrenfield ITSM", 9), "once", "Procurement", "Open", wren_src],
        ["Tamarind Cloud", quote("Tamarind Compute"), "quote expiry", day(11), "once", "SAM", "Open", "Quote Q-49955.pdf"],
        ["Tamarind Cloud", tama, "payment due", day(-2), "quarterly", "Procurement", "Open", tama_src],
    ]


# The vendor a person works on: SAM Runway's matrix lists the reseller's account manager under Tessaly.
CONTACT_VENDOR = {"Corvane Licensing": "Tessaly"}


def contact_rows(today: date, company: Dict[str, Any]) -> List[List[Any]]:
    d = lambda n: datetime.combine(today + timedelta(days=n), time.min)  # noqa: E731
    out = []
    for i, person in enumerate(p for p in company["people"] if p["side"] == "vendor"):
        org = person["org"]
        short = org.split()[0]
        mail = f"{person['name'].lower().replace(' ', '.')}@{short.lower()}.example"
        side = "Reseller" if org in company["resellers"] else "Vendor"
        vendor = CONTACT_VENDOR.get(org, org)
        out.append([vendor, person["name"], person["role"], mail, side, d(-7 * (i + 1)), f"{short} renewal thread.eml"])
    return out


def people_markdown(company: Dict[str, Any]) -> str:
    lines = [f"# {company['company']['name']} software asset management: who is who", "",
             "| Person | Role and relevance |", "|---|---|"]
    notes = {   # the service owners follow SAM Runway's demo: each owns the titles of a few vendor categories
        "Priya Raman": "procurement assignee on most renewals; raises requisitions and issues purchase orders",
        "Marcus Oyelaran": "service owner for engineering, infrastructure, operations and facilities titles",
        "Elena Brandt": "service owner for legal titles; reviews data terms, addenda and redlines",
        "Tomas Reyes": "service owner for finance, sales, marketing and creative titles; owns the budget",
        "Joon-ho Park": "service owner for security titles; security review for new and AI products",
        "Amara Diallo": "service owner for data, analytics, AI and research titles",
        "Ingrid Solheim": "service owner for productivity, collaboration, service desk and people titles",
    }
    for person in company["people"]:
        if person["side"] == "internal" and person["name"] in notes:
            lines.append(f"| {person['name']} | {person['role']}; {notes[person['name']]} |")
    lines += ["| AP | Accounts payable mailbox; invoice holds and releases |", ""]
    return "\n".join(lines)


def write_tracker(path: Path, headers: Sequence[str], rows: Sequence[Dict[str, Any]]) -> None:
    import openpyxl
    wb = openpyxl.Workbook()
    wb.active.title = "Summary"
    wb.active["A1"] = "Renewals summary (the app reads the Renewals sheet)"
    ws = wb.create_sheet(feed.TRACKER_SHEET)
    ws.append(list(headers))
    for row in rows:
        ws.append([row.get(h) for h in headers])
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


# a few of the files SAM Runway's demo keeps in the same vendor folders
VENDOR_FILES = (("Brightwater Software", "Quote Q-48213.pdf"), ("Halcyon Grid", "Quote Q-51877.pdf"),
                ("Halcyon Grid", "Overage invoice INV-30955.pdf"), ("Ironbark Security", "Quote Q-50412.pdf"),
                ("Kestrelware", "Order form notice clause extract.pdf"), ("Kestrelware", "Facilities quote Q-50731.pdf"),
                ("Ostrava AI", "Seat additions invoice INV-31877.pdf"), ("Tamarind Cloud", "Quote Q-49955.pdf"))


def build_sources(root: Path, today: date, company: Dict[str, Any]) -> None:
    known = {v["vendor"] for v in company["vendors"]}
    vendors = root / "Vendors"
    for name in vendor_folders(company):
        assert name in known, name
        (vendors / name).mkdir(parents=True, exist_ok=True)
    for name, file in VENDOR_FILES:
        (vendors / name / file).write_bytes(b"%PDF-1.4 demo " + file.encode("ascii") + b"\n")
    sources = root / "sources"
    write_tracker(sources / config.DEMO_TRACKER_FILE, tracker_headers(today), tracker_rows(today))
    write_matrix(sources / config.DEMO_MATRIX_FILE, deadline_rows(today), contact_rows(today, company))
    (sources / config.DEMO_PEOPLE_FILE).write_text(people_markdown(company), encoding="utf-8")


def set_up_categories(ctx, company: Dict[str, Any]) -> None:
    """Vendors from the folders, with their aliases (vendor_aliases), and the demo's topics."""
    categories.first_run(ctx)
    aliases = vendor_aliases(company)
    for cat in categories.list_categories(ctx):
        if cat["kind"] == "vendor" and cat["name"] in aliases:
            categories.update_category(ctx, cat["id"], {"aliases": aliases[cat["name"]]})
    for name in TOPICS:
        categories.create_category(ctx, name, "topic")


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


def money(value: float) -> str:
    """$412,000"""
    return "${:,.0f}".format(value)


def pipeline(f: Dict[str, Dict[str, Any]], today: date) -> Dict[str, Any]:
    """Counts and dates for today's pipeline note, from the tracker rows of today."""
    open_rows = [r for r in f.values() if r["kind"] == "open"]
    notices = sorted((r["notice_by"], r["title"]) for r in open_rows
                     if r["notice_by"] and 0 <= (r["notice_by"] - today).days <= 30)
    return {"titles": len(f),
            "open60": sum(1 for r in open_rows if 0 <= r["days_to_end"] <= 60),
            "open30": sum(1 for r in open_rows if 0 <= r["days_to_end"] <= 30),
            "lapsed": sorted(r["title"] for r in open_rows if r["days_to_end"] < 0),
            "notices": notices,
            "no_owner": [r["title"] for r in f.values() if not r["owner"]]}


def notes(t: Dict[str, str], due: Callable[[int], str], f: Dict[str, Dict[str, Any]], today: date
          ) -> Dict[int, List[Dict[str, Any]]]:
    """The notes by weekday index: 14 is three weeks ago, 0 is today. t maps a vendor or topic to its tag;
    due(n) is the token for a due date n days from today; f is the portfolio of today by title (facts), the
    source of every figure, date and status quoted."""
    w = lambda name: parse.format_wait_token(name)  # noqa: E731

    def day(d: date) -> str:
        """Dec 27, or Jan 26, 2027 in another year than today's."""
        text = f"{MONTHS[d.month - 1]} {d.day}"
        return text if d.year == today.year else f"{text}, {d.year}"

    def until(d: date, before: int = 1) -> int:
        """Days from today to before days ahead of d, at least 1: a due date ahead of a deadline."""
        return max(1, (d - today).days - before)

    docs, erp, crm = f["Quillstream Docs Enterprise"], f["Brightwater ERP Cloud"], f["Tessaly CRM"]
    obs, vault = f["Halcyon Observability"], f["Halcyon Log Vault"]
    seats, backup, facilities = f["Ostrava Assistant Enterprise"], f["Kestrel Backup"], f["Kestrel Backup (Facilities)"]
    endpoint, itsm, hris = f["Ironbark Endpoint"], f["Wrenfield ITSM"], f["Sablepoint HRIS"]
    compute, meetings, procure = f["Tamarind Compute"], f["Voxmere Meetings"], f["Northgate Procure"]
    marketing = f["Lumenfold Design Suite (Marketing)"]
    p = pipeline(f, today)
    notice_list = "; ".join(f"{title} {day(d)}" for d, title in p["notices"]) or "none"
    no_owner = " and ".join(p["no_owner"]) or "no title"
    return {
        14: [
            N(f"## {t['Renewals pipeline']} quarter kickoff",
              N(f"{p['titles']} titles on the tracker"),
              N(f"No service owner on the tracker for {no_owner}"),
              N("[ ] Confirm business owners for every title ending this quarter", id="t-owners", close=11),
              N("[ ] Find the service owners missing on the tracker", id="t-no-owner")),
            N(f"{t['Brightwater Software']} quote Q-48213 for ERP Cloud has two options: one year at "
              f"{money(erp['fy_dollars'])}, or three years from $424,360 with a 3 percent step",
              N(f"[ ] Ask Sofia whether the 6 percent cap carries past a three year term {w('Sofia Marchetti')}",
                id="t-bw-cap")),
        ],
        13: [
            N(f"{t['Quillstream']} seat usage review for Docs Enterprise started with Ingrid and the service desk",
              N(f"[ ] Pull the sign-in report from the admin console {due(-12)}", id="t-qs-report", close=10)),
            N(f"{t['Kestrelware']} read the Kestrel Backup order form again: non-renewal needs 120 days notice",
              N(f"[ ] Enter the notice date on the tracker {due(-1)}", id="t-ks-date", close=0)),
        ],
        12: [
            N(f"## {t['Ostrava AI']} seats",
              N("1,320 seats live: 1,180 Standard and 140 Premium"),
              N(f"The upfront invoice covered 1,100 Standard and 120 Premium for {money(seats['annual'])}; "
                f"seats added since are billed pro rata to {day(seats['end'])}"),
              N("A change order is needed at $468,000, 90 percent of the $520,000 cap"),
              N(f"[ ] Reclaim seats held by disabled accounts before the next true-up {due(-9)}", id="t-os-reclaim",
                close=10)),
            N(f"{t['Budget and forecast']} first pass at next year's software line with Tomas"),
        ],
        11: [
            N(f"{t['Tessaly']} sales asks for 40 more CRM seats at the renewal",
              N(f"[ ] Get the active user report from Hannah {w('Hannah Lindqvist')}", id="t-ts-report", close=8)),
            N(f"{t['Team check-ins']} 1:1 with Marcus",
              N("Wants one page per renewal over 100k"), private=True),
        ],
        10: [
            N(f"## {t['Quillstream']} call with Caleb",
              N(f"Docs Enterprise is in year three of three at {money(docs['annual'])} a year; "
                f"the term ends {day(docs['end'])}"),
              N("The order form lists 1,450 seats and caps the renewal at 4 percent a year for the same count"),
              N(f"[ ] Send Ingrid the sign-in report for the seat review {due(-7)}", id="t-qs-send", close=9)),
            N(f"{t['Halcyon Grid']} log volume ran over the plan in two months; overage is billed at 1.5 times the "
              f"plan rate"),
        ],
        9: [
            N(f"{t['Brightwater Software']} the ERP order form lists the analytics module, the invoice does not",
              N(f"[ ] Compare the module lists on the order form and the invoice {due(-3)}", id="t-bw-modules",
                close=5)),
            N(f"{t['Lumenfold']} Marketing's own Design Suite contract: requisition {marketing['po_cell']} raised, "
              f"term ends {day(marketing['end'])}"),
        ],
        8: [
            N(f"{t['Tessaly']} Hannah's user report is in",
              N("[x] Send the report to Tomas for the seat decision", id="t-ts-tomas")),
            N(f"{t['Audit prep']} internal audit asks for proof of entitlement for the top 10 titles",
              N(f"[ ] Collect order forms for the top 10 titles {due(-2)}", id="t-audit-forms")),
        ],
        7: [
            N(f"## {t['Tessaly']} renewal estimate",
              N(f"{money(crm['fy_dollars'])} entered on the tracker for CRM, up from {money(crm['annual'])}: a "
                f"candidate figure with the 40 seats until Tomas confirms"),
              N("Order form 3.3 prices added seats at list unless the reseller agrees the contracted rate"),
              N(f"[ ] Ask Rafael to price the 40 seats at the contracted rate {w('Rafael Dominguez')}", id="t-ts-rate")),
            N("Walk-away for Docs Enterprise: no more than the 4 percent cap, on a lower seat count; do not share",
              private=True),
        ],
        6: [
            N(f"## {t['Quillstream']} seat review",
              N("212 seats show no sign-in for 90 days"),
              N("Hold the quote request until the count is agreed"),
              N(f"[ ] Agree the Docs Enterprise seat count with Ingrid {due(3)} {w('Ingrid Solheim')}", id="t-qs-count")),
            N(f"{t['Halcyon Grid']} overage invoice INV-30955 in for the two months over plan"),
        ],
        5: [
            N(f"{t['Brightwater Software']} Tomas wants both ERP options compared over three years",
              N(f"[ ] Compare one year at the cap with the three year option {due(-1)}", id="t-bw-compare", close=1)),
            N(f"{t['Kestrelware']} Facilities quote Q-50731 for its own Kestrel Backup: $13,100, against "
              f"{money(facilities['annual'])} now; that term ends {day(facilities['end'])}",
              N(f"[ ] Ask Marcus whether Facilities can co-term with the central contract {due(5)} "
                f"{w('Marcus Oyelaran')}", id="t-ks-coterm")),
        ],
        4: [
            N(f"{t['Ostrava AI']} security review for the new connector",
              N(f"[ ] Security review of the Ostrava connector {due(3)} {w('Joon-ho Park')}", id="t-os-sec")),
            N(f"{t['Kestrelware']} Marcus leans toward not renewing the central Kestrel Backup at "
              f"{money(backup['annual'])} a year",
              N(f"[ ] Draft the non-renewal notice for Kestrel Backup {due(until(backup['notice_by'], 5))}",
                id="t-ks-notice")),
        ],
        3: [
            N(f"{t['Wrenfield Systems']} ITSM term ended {day(itsm['end'])}; the vendor extended access for 45 days",
              N("The security addendum is with counsel"),
              N(f"[ ] Get the signed security addendum back from Elena {due(4)} {w('Elena Brandt')}", id="t-wr-addendum")),
            N(f"{t['Northgate Ledger']} requisition {procure['po_cell']} raised for Procure; its term ends "
              f"{day(procure['end'])}"),
            N(f"{t['Ostrava AI']} the MSA says customer content is not used to train models",
              N("[x] Tell Joon-ho the data terms are covered", id="t-os-terms")),
        ],
        2: [
            N(f"## {t['Halcyon Grid']} renewal prep",
              N(f"Quote Q-51877 in: $189,175 for a higher volume tier, against {money(obs['annual'])} now; the term "
                f"ends {day(obs['end'])}"),
              N(f"Log Vault is not renewing; it ends {day(vault['end'])}"),
              N(f"[ ] Ask Bram for the sizing review before agreeing a tier {due(2)} {w('Bram de Vries')}",
                id="t-hg-sizing")),
            N(f"{t['Ironbark Security']} Endpoint quote Q-50412: {money(endpoint['fy_dollars'])}, a 5 percent rise "
              f"and the most the cap allows; notice by {day(endpoint['notice_by'])}",
              N(f"[ ] Send Priya the Endpoint renewal decision {due(until(endpoint['notice_by']))} {w('Priya Raman')}",
                id="t-ib-decision")),
            N(f"{t['Budget and forecast']} forecast review",
              N("Software line is 3.1% over plan, mostly Ostrava seats"),
              N(f"[ ] Send Tomas the renewal forecast by quarter {due(3)}", id="t-fc-send")),
        ],
        1: [
            N(f"## {t['Brightwater Software']} decision",
              N("Three years cost $1,311,650 against about $1,390,000 for three one-year renewals at the cap"),
              N("Take three years only with the 6 percent cap carried into the next term, in writing"),
              N(f"[ ] Ask Tomas whether a three year term fits the finance roadmap {due(2)} {w('Tomas Reyes')}",
                id="t-bw-term")),
            N(f"Sofia will put the cap in writing before the notice date, {day(erp['notice_by'])}", update_of="t-bw-cap"),
            N(f"{t['Tamarind Cloud']} Compute quote Q-49955 raises the commitment to "
              f"{money(compute['fy_dollars'])} from {money(compute['annual'])}; the term ends {day(compute['end'])}",
              N(f"[ ] Get Marcus's go-ahead on the new commitment {due(3)} {w('Marcus Oyelaran')}", id="t-tc-go")),
            N(f"{t['Voxmere']} Meetings renews at {money(meetings['fy_dollars'])}, up from "
              f"{money(meetings['annual'])}"),
            N(f"{t['Team check-ins']} 1:1 prep",
              N("Ask about cover for the two weeks of leave"),
              N("[ ] Raise the workload on the renewals queue", id="t-team-load"), private=True),
        ],
        0: [
            N(f"## {t['Renewals pipeline']} this week",
              N(f"{p['open60']} open renewals end in the next 60 days, {p['open30']} of them in the next 30"),
              N(f"Notice dates in the next 30 days: {notice_list}"),
              N(f"Term ended with no renewal yet: {', '.join(p['lapsed']) or 'none'}"),
              N(f"[ ] Send Priya a decision for each notice date {due(5)}", id="t-notices")),
            N(f"{t['Sablepoint']} HRIS shows {money(hris['fy_dollars'])} for this year on the tracker; the vendor's "
              f"phone estimate is $277,200, so it looks like a typing slip",
              N(f"[ ] Get the written quote before the notice date, {day(hris['notice_by'])} "
                f"{due(until(hris['notice_by']))}", id="t-sp-quote")),
            N(f"{t['Kestrelware']} notice date for Kestrel Backup is on the tracker: {day(backup['notice_by'])}"),
            N(f"{t['Ostrava AI']} change order request drafted for the purchase order",
              N(f"[ ] Send the change order request to Priya {due(4)} {w('Priya Raman')}", id="t-os-co")),
        ],
    }


def seed_notes(ctx, today: date) -> None:
    days = weekdays_back(today, WEEKDAYS_BACK)                # oldest first; days[-1] is today
    index = {len(days) - 1 - i: day for i, day in enumerate(days)}
    tags = {c["name"]: c["token"] for c in categories.list_categories(ctx)}
    due = lambda n: "due:" + dates.iso(today + timedelta(days=n))  # noqa: E731
    plan = notes(tags, due, facts(today), today)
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
        set_up_categories(ctx, company)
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
    print(f"  Tracker: {len(tracker_rows(today))} titles from scripts\\demo\\portfolio.json, as of {dates.iso(today)}")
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
