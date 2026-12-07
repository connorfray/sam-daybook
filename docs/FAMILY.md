# The SAM family: one demo story

SAM Daybook (this repository) and SAM Runway are sibling tools. Their demos describe one fictional company, Larkfield Group, and one software portfolio. Built on the same day, both show every title with the same term end, notice date, amounts and status. This file says how that is kept true and records the last cross-check.

Paths below start with each repository's local folder name: `renewal-runway` is SAM Runway (github.com/connorfray/sam-runway), `sam-daybook` is SAM Daybook (github.com/connorfray/sam-daybook) and `sam-demo-company` holds the shared company (github.com/connorfray/sam-demo-company). This repository's tests look for the other two beside it under those folder names and skip when they are absent.

## What is shared

| File | Master | Copies, byte for byte |
|---|---|---|
| `company.json`: the company, its people, vendors, products and resellers | `sam-demo-company/company.json` | `renewal-runway/tools/demo/company.json`, `sam-daybook/scripts/demo/company.json` |
| `portfolio.json`: per-title facts with no dates in them | `renewal-runway/tools/demo/portfolio.json`, written by `tools/demo/make_demo.py` | `sam-daybook/scripts/demo/portfolio.json` |
| `portfolio_resolve.py`: turns the facts into one day's tracker rows | `renewal-runway/tools/demo/portfolio_resolve.py` | `sam-daybook/scripts/demo/portfolio_resolve.py` |

All three keep LF line ends in every checkout (`.gitattributes` in each repository), so the byte comparisons hold whatever `core.autocrlf` is.

SAM Runway's generator is the single source of truth. Its tracker, ServiceNow export, contract matrix, briefs and notes are built from the same plan as `portfolio.json`. SAM Daybook builds its demo tracker from the copy, in SAM Runway's own format, and its notes, tasks and recap quote figures and dates worked out from it.

## Changing the portfolio

The facts are changed in SAM Runway, never here.

1. In `renewal-runway`, change the plan in `tools/demo/_demo_portfolio.py` (or a product in `company.json`; edit the master in `sam-demo-company` and copy it there), run `tools\demo\make_demo.py` and that repository's tests.
2. Copy `company.json`, `portfolio.json` and `portfolio_resolve.py` from `renewal-runway/tools/demo/` to `scripts/demo/` here. Do not edit the copies.
3. Run this repository's tests: `tests/test_demo.py` compares the copies with SAM Runway's and runs SAM Runway's generator for a fixed day into a temp folder.
4. If a changed title is one the demo notes talk about, check its notes in `scripts/seed_demo.py` (`notes()`); a test rejects any dollar figure that is not on the tracker or in its short list of documented quote figures (`STORY_FIGURES` in `tests/test_demo.py`).
5. Rebuild the demo: `.venv\Scripts\python.exe scripts\seed_demo.py --reset`.

## What the tests check

| Repository | Test | What it holds |
|---|---|---|
| SAM Runway | `tests/test_portfolio.py` | The committed `portfolio.json` is the generator's output and the same for fourteen build days; every title is a product of its vendor in `company.json`; `portfolio_resolve.py` gives the generator's own tracker cells on those days and matches the tracker on disk; a run into another folder does not write the file; the shared files are LF |
| SAM Runway | `tests/test_smoke.py` | `GET /api/ping` and its demo or real profile; a tracker with SAM Daybook's header names loads every column |
| SAM Daybook | `tests/test_demo.py` | The copies equal SAM Runway's and the master `company.json` (skipped when a folder is absent); the seeded tracker is the portfolio of the day; SAM Runway's generator run for the same day writes the same tracker cells and every deadline the seed writes; every tracker row links to its vendor (Kestrel Backup through the alias Kestrel); the notes quote only tracker or documented figures |
| SAM Daybook | `tests/test_feed_runway.py` | SAM Daybook reads SAM Runway's tracker as is |

## Known differences, on purpose

- **Routine tracker notes.** SAM Runway gives about half the titles a routine note picked at random. Only the story notes are in `portfolio.json`, so SAM Daybook's tracker leaves the other Notes cells empty.
- **PO Issued rows.** SAM Daybook hides tracker rows whose status is in its done list (`PO Issued` by default) from its dates and vendor pages. The rows are still read and cached with the same values.
- **The contract matrix.** SAM Daybook's demo matrix holds only the open deadlines SAM Runway's matrix has besides term ends and notice dates, with the same agreement ids, dates and files. Agreements, prices and clauses are SAM Runway's only.
- **Names in SAM Runway's text fields** are masked by its privacy pass; SAM Daybook shows them.

## Last cross-check: 2026-12-07

Both demos were rebuilt on 2026-12-07 (SAM Runway: `make_demo.py`, then `refresh`; SAM Daybook: `seed_demo.py --reset`) and started as demos: SAM Runway on port 8765 and SAM Daybook with `--profile demo` on port 8791, each answering `"profile": "demo"` on `/api/ping`. SAM Runway's side is `GET /api/title?q=<title>` (`position`); SAM Daybook's is `GET /api/feed/rows?q=<title>` (the row, its date items and its vendor link) and `GET /api/coming-up`.

| Title | Term end | Notice by | FY27 $ | Previous $ | Status | SAM Daybook vendor and Coming up | Agree |
|---|---|---|---|---|---|---|---|
| Tessaly CRM | 2027-03-27 | none | 251,000 | 223,088.22 | Within 120 days | Tessaly; beyond 60 days | Yes |
| Brightwater ERP Cloud | 2027-01-26 | 2026-12-27 | 436,720 | 402,880.82 | Within 60 days | Brightwater Software; notice and term end | Yes |
| Halcyon Observability | 2026-12-31 | none | blank | 160,552.82 | Within 30 days | Halcyon Grid; term end | Yes |
| Kestrel Backup | 2027-04-21 | 2026-12-22 | 91,000 | 88,400 | Within 180 days | Kestrelware; notice | Yes |
| Sablepoint HRIS | 2027-03-21 | 2026-12-21 | 26,400 | 258,437.91 | Within 120 days | Sablepoint; notice | Yes |
| Wrenfield ITSM | 2026-11-16 | none | blank | 115,548.63 | Overdue / Lapsed | Wrenfield Systems; ended | Yes |
| Ostrava Assistant Enterprise | 2027-06-30 | none | 403,200 | 86,400 | PO Issued (PO-1048279) | Ostrava AI; hidden as done, read from the demo's cached row | Yes |

Sablepoint HRIS's 26,400 is the planted typing slip both demos show (SAM Runway flags it; SAM Daybook's notes question it). Beyond the table, all 74 tracker titles were compared (SAM Runway's `/api/titles` against SAM Daybook's cached tracker rows) on term end, notice date, the year's dollars and status: no difference.
