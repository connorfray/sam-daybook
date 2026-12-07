"""A recipient's first launch against the REAL FastAPI app, on a throwaway profile, in headless Edge.

Run from the project root:
    .venv\\Scripts\\python.exe -B scripts\\fe_fresh_smoke.py              port 8798, temp folder, removed afterwards
    .venv\\Scripts\\python.exe -B scripts\\fe_fresh_smoke.py --keep       keep the temp folder to look at
    .venv\\Scripts\\python.exe -B scripts\\fe_fresh_smoke.py --port 8796 --headed

What it does: builds a new install's profile in a temp folder, config.custom_profile("fresh", <temp>,
port=<port>, every source path "", sync_mode="dry_run"), with no name; points places.documents_folder at
<temp>\\Documents and LOCALAPPDATA at <temp>\\LocalAppData for this process and the browser it starts, so nothing
is made in the real Documents or AppData; runs the launcher's startup steps in their order
(jobs.Jobs._startup_plan); serves daybook.app on 127.0.0.1:<port> as fe_real_smoke.serve() does, with the jobs
worker running as under the launcher; and drives headless Edge: Today shows the first-run card with the name field
focused and the suggested folder for Claude (<temp>\\Documents\\SAM Daybook) ticked, the name is typed and Enter
starts, the card goes, the keyboard is in the note and a typed line saves, the folder Claude reads is made with
its marker, and a new window opens without the card. Then it prints one line:

    fresh: warnings=0 first_run=shown,gone backup=<path> sources=not_set_up:4,found:1 sync_line=none

warnings: what a recipient with no source set up would be warned about: the startup steps' warnings, vendor
folders the rescan skipped, a step that failed, the renewal dates warnings Today gets, and every WARNING or
ERROR the daybook loggers wrote. first_run: the card was shown, and gone once Start went through. backup: the
daily backup the startup made on this PC. sources: the path states after the card, by state (sources.py).
sync_line: none when no window's nav showed a sync line (there is no Vendors folder, so no Dry run either).
Exit 0 when all five read as above and the browser saw no console error, page error, failed request, request
outside the app, or API answer of 400 or more; the problems are printed above the line. Ports 8765, 8766 and 8770
are refused (the apps in use). It never writes to daybook\\ or tests\\ (run with -B: no bytecode caches there).
"""
from __future__ import annotations

import argparse
import logging
import os
import shutil
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
for _p in (str(ROOT / "scripts"), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from fe_real_smoke import REFUSED_PORTS, Run, port_free, serve  # noqa: E402

DEFAULT_PORT = 8798
NAME = "Pat Doe"
FIRST_LINE = "First note on a new install"
EXPECTED_SOURCES = "not_set_up:4,found:1"


class Warnings(logging.Handler):
    """Every WARNING or ERROR the daybook loggers write while the smoke runs."""

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.lines: List[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(f"{record.levelname} {record.name}: {record.getMessage()}")


def build(root: Path, port: int):
    """A new install's context in root: no source paths, no name, Dry run, jobs as under the launcher."""
    from daybook import config
    from daybook.context import build_context
    profile = config.custom_profile("fresh", root, port=port, sync_mode="dry_run",
                                    **dict.fromkeys(config.PATH_KEYS, ""))
    ctx = build_context(profile, with_jobs=True)
    ctx.port = port
    return ctx


def step_warnings(name: str, outcome: Any) -> List[str]:
    """What one startup step's answer warns about: feed and people warnings, vendor folders the rescan skipped
    (categories.first_run nests the rescan), and a step that says it failed (the daily backup)."""
    if not isinstance(outcome, dict):
        return []
    found = [f"startup {name}: {w}" for w in outcome.get("warnings") or []]
    rescan = outcome.get("rescan") if isinstance(outcome.get("rescan"), dict) else outcome
    if isinstance(rescan.get("skipped"), list):
        found += [f"startup {name} skipped {s}" for s in rescan["skipped"]]
    if outcome.get("result") == "failed":
        found.append(f"startup {name} failed: {outcome.get('detail') or ''}")
    return found


def startup(ctx) -> Tuple[List[str], Optional[str]]:
    """The launcher's startup steps in their order (Jobs._startup_plan), run here so their answers can be read.
    Returns (warnings, the path of the daily backup the backup step made)."""
    found: List[str] = []
    backup = None
    for name, step in ctx.jobs._startup_plan():
        try:
            outcome = step()
        except Exception as exc:
            found.append(f"startup {name} raised {type(exc).__name__}: {exc}")
            continue
        found += step_warnings(name, outcome)
        if name == "backup" and isinstance(outcome, dict):
            backup = outcome.get("local")
    return found, backup


def poll(check: Callable[[], Any], what: str, timeout: float = 10.0) -> Any:
    deadline = time.monotonic() + timeout
    while True:
        got = check()
        if got:
            return got
        if time.monotonic() > deadline:
            raise AssertionError(f"no {what} within {timeout:g} s")
        time.sleep(0.2)


def state_counts(states: Dict[str, Dict[str, Any]]) -> str:
    """How many sources are in each state, like "not_set_up:4,found:1", in the order sources.py lists them."""
    from daybook import sources
    order = (sources.NOT_SET_UP, sources.FOUND, sources.WILL_BE_CREATED, sources.NOT_FOUND, sources.NOT_REACHABLE)
    counts = Counter(entry["state"] for entry in states.values())
    known = [f"{state}:{counts.pop(state)}" for state in order if state in counts]
    return ",".join(known + [f"{state}:{n}" for state, n in sorted(counts.items())])


def sync_lines(page) -> int:
    """How many sync lines the nav shows (none without a Vendors folder)."""
    return page.locator("#nav .nav-sync:visible").count()


def first_launch(run: Run, context, today: str, suggestion: str, problems: List[str]) -> Tuple[str, List[str], str]:
    """Drive a recipient's first launch in the browser. Returns (first_run, the feed warnings Today got, sync_line:
    "none" when neither window's nav showed a sync line)."""
    page = run.page
    shown = gone = False
    feed_warnings: List[str] = []
    seen = 0
    try:
        page.goto(run.origin + "/#/today", wait_until="domcontentloaded")
        page.wait_for_function("document.documentElement.dataset.booted === '1'", timeout=15000)
        boot = run.api("/api/bootstrap")
        feed_warnings = list(boot["feed"]["warnings"])
        assert boot["setup"] == {"needs_name": True, "suggested_mirror": suggestion}, boot["setup"]
        assert {s["state"] for s in boot["sources"].values()} == {"not_set_up"}, boot["sources"]
        page.wait_for_selector(".firstrun", timeout=5000)
        shown = True
        seen += sync_lines(page)
        assert suggestion in page.inner_text(".firstrun") and page.is_checked("#firstrun-folder")
        # keyboard first: the name field has focus, and Enter is Start
        page.wait_for_function("document.activeElement && document.activeElement.id === 'firstrun-name'",
                               timeout=5000)
        page.keyboard.type(NAME)
        page.keyboard.press("Enter")
        page.wait_for_selector(".firstrun", state="detached", timeout=5000)
        page.wait_for_function("document.activeElement && !!document.activeElement.closest('.day-editor')",
                               timeout=5000)
        page.keyboard.type(FIRST_LINE)
        page.keyboard.press("Escape")
        poll(lambda: any(FIRST_LINE in b["body"] for b in run.api(f"/api/days/{today}")["blocks"]),
             "saved first line")
        other = context.new_page()                  # a new window: the name is saved, so no card
        other_run = Run(other, run.origin)
        other.goto(run.origin + "/#/today", wait_until="domcontentloaded")
        other.wait_for_function("document.documentElement.dataset.booted === '1'", timeout=15000)
        other.wait_for_function("(t) => { const e = document.querySelector('.day-editor');"
                                " return !!e && e.innerText.includes(t); }", arg=FIRST_LINE, timeout=5000)
        gone = other.locator(".firstrun").count() == 0
        seen += sync_lines(page) + sync_lines(other)      # still none once the name and the folder are saved
        other.close()
        run.errors += other_run.errors
        run.http += other_run.http
    except Exception as exc:
        problems.append(f"first launch: {exc!r}")
    first_run = ("shown,gone" if gone else "shown,still there") if shown else "not shown"
    return first_run, feed_warnings, ("none" if seen == 0 else "shown") if shown else "not checked"


def chosen_folder(run: Run) -> Optional[Dict[str, Any]]:
    """GET /api/settings once the folder Claude reads is found (the mirror's first write made it), else None."""
    answer = run.api("/api/settings")
    return answer if answer["sources"]["mirror"]["state"] == "found" else None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="A recipient's first launch against the real app on a temp profile")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--keep", action="store_true", help="keep the temp folder")
    parser.add_argument("--headed", action="store_true")
    args = parser.parse_args(argv)
    if args.port in REFUSED_PORTS:
        print(f"Port {args.port} belongs to an app in use; pick another with --port (8782 to 8796).")
        return 2
    if not port_free(args.port):
        print(f"Port {args.port} is in use; pick another with --port (8782 to 8796).")
        return 2

    root = Path(tempfile.mkdtemp(prefix="daybook-fresh-"))
    docs = root / "Documents"                  # this run's Documents: the folder Claude reads goes in here
    docs.mkdir()
    (root / "LocalAppData").mkdir()
    old_lad = os.environ.get("LOCALAPPDATA")
    os.environ["LOCALAPPDATA"] = str(root / "LocalAppData")      # this process and the browser it starts
    from daybook import dates, mirror, places
    old_documents = places.documents_folder
    places.documents_folder = lambda: docs
    suggestion = str(docs / places.APP_FOLDER)
    collected = Warnings()
    logging.getLogger("daybook").addHandler(collected)
    problems: List[str] = []
    first_run, backup, counts, sync_line = "not shown", None, "", "not checked"
    warnings: List[str] = []
    ctx = server = None
    try:
        ctx = build(root, args.port)
        warnings, backup = startup(ctx)
        if not (backup and Path(backup).is_file()):
            problems.append(f"no daily backup on this PC: {backup}")
        ctx.jobs.start()
        server, _thread = serve(ctx, args.port)
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="msedge", headless=not args.headed)
            context = browser.new_context(viewport={"width": 1440, "height": 900}, locale="en-US")
            origin = f"http://127.0.0.1:{args.port}"
            outside: List[str] = []
            context.on("request", lambda r: None if r.url.startswith((origin, "data:", "about:")) else outside.append(r.url))
            page = context.new_page()
            run = Run(page, origin)
            first_run, feed_warnings, sync_line = first_launch(run, context, dates.today_iso(), suggestion, problems)
            warnings += [f"Today: {w}" for w in feed_warnings]
            try:
                # the folder Claude reads is made by the mirror's first write, on the jobs worker
                saved = poll(lambda: chosen_folder(run), "folder Claude reads")
                chosen = (saved["settings"]["user_name"], saved["settings"]["mirror_root"])
                if chosen != (NAME, suggestion):
                    problems.append(f"saved name and folder: {chosen}")
                if not (Path(suggestion) / mirror.MARKER).is_file():
                    problems.append(f"no {mirror.MARKER} in {suggestion}")
                counts = state_counts(saved["sources"])
            except Exception as exc:
                problems.append(f"sources: {exc!r}")
            browser.close()
        problems += [f"ERROR {line}" for line in run.errors + [f"outside request: {url}" for url in outside]]
        problems += [f"HTTP  {line}" for line in run.http]
    except Exception as exc:
        problems.append(f"smoke: {exc!r}")
    finally:
        if server is not None:
            server.should_exit = True
            time.sleep(0.5)
        if ctx is not None:
            ctx.close()                         # stops the jobs worker after its pending writes
        logging.getLogger("daybook").removeHandler(collected)
        places.documents_folder = old_documents
        if old_lad is None:
            os.environ.pop("LOCALAPPDATA", None)
        else:
            os.environ["LOCALAPPDATA"] = old_lad
        if args.keep:
            print(f"Kept {root}")
        else:
            shutil.rmtree(root, ignore_errors=True)
    warnings += collected.lines
    for line in warnings:
        print(f"WARN  {line}")
    for line in problems:
        print(line)
    print(f"fresh: warnings={len(warnings)} first_run={first_run} backup={backup} sources={counts} "
          f"sync_line={sync_line}")
    good = (not warnings and not problems and first_run == "shown,gone" and counts == EXPECTED_SOURCES
            and sync_line == "none")
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
