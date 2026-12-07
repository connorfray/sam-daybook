"""Smoke test of the frontend against the REAL FastAPI app (not the mocks), on a throwaway profile.

Run from the project root once the backend modules are in place:
    .venv\\Scripts\\python.exe -B scripts\\fe_real_smoke.py              port 8797, temp profile, removed afterwards
    .venv\\Scripts\\python.exe -B scripts\\fe_real_smoke.py --keep       keep the temp profile folder to look at
    .venv\\Scripts\\python.exe -B scripts\\fe_real_smoke.py --port 8796 --headed

What it does: builds a temp profile with tests/builders.py (fake Vendors root with Quillstream, Kestrelware, Mossgate
(Talmere), a test tracker, matrix, and people seed; nothing outside the temp folder is touched), runs the
startup steps inline (categories, people seed, feed refresh), seeds a few notes through store.apply_ops,
serves daybook.app on 127.0.0.1:<port>, and drives headless Edge through the main flows: day view,
editor typing and saving, quick add, radar check box, palette, every route, record composer, search,
theme switch, the window title of the profile and the tracker's notice date "TBD" (Coming up and the Mossgate
record), privacy the server keeps while a block is edited, a private parent deleted, the tasks closed
on a past day, a bullet made a task with its subtasks (and undone, also after another window's change),
the Radar's By task outline (the server's ancestors and outline, radar_mode "task" saved and read back,
a parent marked done there kept above its subtasks, then reopened, and a subtask marked done in the
middle of the family kept at its level), the crash journal (windows killed with chrome://crash,
replayed by the next window), and the server stopped and started again under an open note (the text
typed meanwhile is saved within 3 s of the restart). It fails on console errors, page errors, failed
requests, and API answers of 400 or more (except the ones a step expects). Ports 8765, 8766 and 8770
are refused (the apps in use) before it checks whether the port is free. It never writes to daybook/
or tests/ (run with -B so Python writes no bytecode caches there either).
"""
from __future__ import annotations

import argparse
import shutil
import socket
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

REFUSED_PORTS = (8765, 8766, 8770)     # the apps people use: never served on, never contacted (fe_fresh_smoke too)
ROUTES = ["#/today", "#/history", "#/library/vendors", "#/library/topics", "#/people", "#/recap",
          "#/search?q=renewal", "#/settings"]
# The open note's banner while the server does not answer
OFFLINE_BANNER = "SAM Daybook is not running. Your typing is safe in this window"


def port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


def block(bid, body, parent=None, pos=1.0, private=False, task_ref=None):
    return {"op": "upsert", "base": None, "block": {
        "id": bid, "parent_id": parent, "position": pos, "body": body, "private": private,
        "collapsed": False, "task_ref": task_ref, "conflict_of": None}}


def build(root: Path, port: int):
    from daybook import categories, config, dates, people
    from daybook.context import build_context
    from tests import builders

    builders.build_profile_sources(root, today=dates.today())
    # a set-up profile, as before the defaults went blank: a name and the six seed topics
    profile = config.custom_profile("smoke", root, port=port, user_name="Dana Whitlock",
                                    seed_topics=config.ACCEPTANCE_SEED_TOPICS)
    ctx = build_context(profile)            # no jobs: work a request starts runs inline
    ctx.port = port
    categories.first_run(ctx)
    people.seed(ctx)
    ctx.feed.refresh()
    today = dates.today_iso()
    past = dates.iso(dates.add_days(dates.today(), -6))
    ctx.store.apply_ops(past, [
        block("s-past-head", "## @Quillstream renewal"),
        block("s-past-task", "[ ] Send revised order form to the rep due:fri wait:[Caleb Nwosu]", "s-past-head", 1),
        block("s-past-note", "Three quotes in; 36-month anchor at $54,600 a year", "s-past-head", 2),
        block("s-past-mossgate", "[ ] Confirm @Mossgate PO-0098765 receipt due:" + past, None, 2),
        block("s-past-done", "[x] Smoke task written and closed that day", None, 3),   # closed_on = that day
    ], "smoke-seed")
    ctx.store.apply_ops(today, [
        block("s-today-head", "## @Kestrelware population basis"),
        block("s-today-task", "[ ] Pull Finance counts due:+3 wait:[Bram de Vries]", "s-today-head", 1),
        block("s-today-note", "Basis is FTE headcount per Finance, see RITM0012345", "s-today-head", 2),
        block("s-today-priv", "1:1 prep with the team", None, 2, private=True),
        block("s-today-priv-kid", "Raise workload on the renewals queue", "s-today-priv", 1),
        block("s-today-mid", "Discuss with Priya tomorrow at 10", None, 3),
        block("s-today-big", "Pasted thread " + chr(0x2019) * 25000, None, 4),
        block("s-today-c2", "Vendor pricing notes for the quarterly review", None, 5),
        block("s-today-j1", "Crash check one", None, 6),
        block("s-today-j2", "Crash check two", None, 7),
        block("s-today-j3", "Crash check three", None, 8),
        block("s-today-p", "Private agenda for the vendor call", None, 9, private=True),
        block("s-today-p-kid", "Budget ceiling for the counter", "s-today-p", 1),
        block("s-today-plan", "Plan the @Quillstream counter", None, 10),
        block("s-today-plan-a", "Ask Caleb for the 3-year quote due:fri", "s-today-plan", 1),
        block("s-today-plan-b", "Check the cap", "s-today-plan", 2),
        block("s-today-plan-b1", "Compare with last year", "s-today-plan-b", 1),
        block("s-today-cf", "Line up the reseller quotes", None, 11),
        block("s-today-cf-a", "Ask Meridian for a quote", "s-today-cf", 1),
        block("s-today-cf-b", "Call the reseller about the quote", "s-today-cf", 2),
    ], "smoke-seed")
    ctx.store.add_task_update("s-past-task", "smoke-seed")
    return ctx


def serve(ctx, port: int):
    import uvicorn
    from daybook.app import create_app
    server = uvicorn.Server(uvicorn.Config(create_app(ctx), host="127.0.0.1", port=port, log_level="warning",
                                           lifespan="off"))
    thread = threading.Thread(target=server.run, name="smoke-server", daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("the server did not start")
        time.sleep(0.05)
    return server, thread


class Run:
    def __init__(self, page, origin):
        self.page = page
        self.origin = origin
        self.errors = []
        self.http = []
        self.expected = set()     # "METHOD path" answers of 400+ that a step expects
        page.on("console", self.on_console)
        page.on("pageerror", lambda err: self.errors.append(f"page error: {err}"))
        page.on("requestfailed", self.on_failed)
        page.on("response", self.on_response)

    def on_console(self, msg):
        if msg.type == "error" and not msg.text.startswith("Failed to load resource"):
            self.errors.append(f"console error: {msg.text}")

    def on_failed(self, request):
        failure = str(request.failure or "")
        if "ERR_ABORTED" in failure and request.resource_type in ("fetch", "xhr"):
            return
        self.errors.append(f"request failed: {request.method} {request.url} {failure}")

    def on_response(self, response):
        url = response.url
        if not url.startswith(self.origin):
            self.errors.append(f"outside request: {url}")
            return
        if response.status >= 400:
            path = url[len(self.origin):].split("?")[0]
            key = f"{response.request.method} {path}"
            line = f"{response.status} {key}"
            try:
                line += f": {response.text()[:200]}"
            except Exception:
                pass
            if key not in self.expected:
                self.http.append(line)

    def go(self, route):
        self.page.evaluate("h => { location.hash = h; }", route)
        landing = "#/day/" if route == "#/today" else route.split("?")[0]   # #/today redirects to the day
        self.page.wait_for_function("h => location.hash.startsWith(h)", arg=landing)
        self.page.wait_for_load_state("networkidle")
        self.page.wait_for_timeout(250)

    def api(self, path):
        return self.page.evaluate("async (p) => (await fetch(p, {headers: {Accept: 'application/json'}})).json()", path)


def step(name, fn, failures):
    started = time.monotonic()
    try:
        fn()
        print(f"PASS  {name:28} {time.monotonic() - started:5.1f} s")
    except Exception as exc:
        failures.append(name)
        print(f"FAIL  {name:28} {exc!r}")
        traceback.print_exc()


def flows(run: Run, failures):
    page = run.page

    def boot():
        page.goto(run.origin + "/#/today", wait_until="domcontentloaded")
        page.wait_for_function("document.documentElement.dataset.booted === '1'", timeout=15000)
        page.wait_for_selector(".day-title")
        page.wait_for_selector(".radar-row")
        page.wait_for_function("document.querySelector('.day-editor').innerText.includes('Pull Finance counts')")
        b = run.api("/api/bootstrap")
        assert isinstance(b["sync"]["global"], str), b["sync"]
        assert {"as_of", "warnings"} <= set(b["feed"]), b["feed"]
        # Hm2: keyboard first, the day's last block row has focus at launch (not edit mode)
        page.wait_for_function("() => { const a = document.activeElement; return !!a && a.classList.contains('ed-text')"
                               " && !!a.closest('.day-editor'); }", timeout=5000)

    from daybook import dates as _dates

    def api_day():
        return run.api(f"/api/days/{_dates.today_iso()}")

    def block_of(bid):
        return next((b for b in api_day()["blocks"] if b["id"] == bid), None)

    def poll(fn, what, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = fn()
            if value:
                return value
            page.wait_for_timeout(150)
        raise AssertionError(f"timed out waiting for {what}")

    def write_as_other(bid, **changes):
        """Save a block as another window would, from its current server copy (a fresh base)."""
        b = block_of(bid)
        blk = {k: b[k] for k in ("id", "parent_id", "position", "body", "private", "collapsed", "task_ref", "conflict_of")}
        blk.update(changes)
        status, answer = page.evaluate("""async ([day, op]) => { const r = await fetch(`/api/days/${day}/ops`, {
            method: 'POST', headers: {'Content-Type': 'application/json', 'X-Daybook': '1', 'X-Daybook-Client': 'smoke-other'},
            body: JSON.stringify({client_id: 'smoke-other', ops: [op]})}); return [r.status, await r.json()]; }""",
                                       [_dates.today_iso(), {"op": "upsert", "base": b["updated_at"], "block": blk}])
        assert status == 200 and not answer["conflicts"], (status, answer)
        return answer

    def edit_block(p, bid):
        p.click(f".day-editor .ed-block[data-id='{bid}'] > .ed-row .ed-text", position={"x": 4, "y": 8})
        p.wait_for_function("(id) => document.activeElement && document.activeElement.classList.contains('ed-input')"
                            " && document.activeElement.closest('.ed-block').dataset.id === id", arg=bid)
        p.keyboard.press("End")

    def editor_typing():
        before = len([r for r in run.saves])
        # Click the start of the line: the middle may be the RITM chip, a link that opens ServiceNow.
        page.click(".day-editor .ed-block[data-id='s-today-note'] .ed-text", position={"x": 4, "y": 8})
        page.wait_for_function("document.activeElement && document.activeElement.classList.contains('ed-input')")
        page.keyboard.press("End")
        page.keyboard.press("Enter")
        page.keyboard.type("[ ] Smoke check the @Quillstream order form due:tomorrow")
        page.keyboard.press("Escape")
        deadline = time.monotonic() + 8
        while len(run.saves) <= before and time.monotonic() < deadline:
            page.wait_for_timeout(100)
        assert len(run.saves) > before, "no ops save"
        page.wait_for_function("Array.from(document.querySelectorAll('.radar-text')).some(a => a.textContent.includes('Smoke check the Quillstream order form'))", timeout=8000)

    def quick_add():
        # The text ends outside a token: Enter in an open token list picks the suggestion instead of adding.
        page.fill(".radar-add-input", "Smoke quick task @Kestrelware due:fri for the renewal")
        page.press(".radar-add-input", "End")
        page.press(".radar-add-input", "Enter")
        page.wait_for_function("document.querySelector('.day-editor').innerText.includes('Smoke quick task')", timeout=8000)

    def radar_check():
        row = page.locator(".radar-row", has_text="Pull Finance counts").first
        row.locator(".radar-check").click()
        page.wait_for_function("!Array.from(document.querySelectorAll('.radar-text')).some(a => a.textContent.includes('Pull Finance counts'))", timeout=8000)
        page.wait_for_function("document.querySelector('.ed-block[data-id=\"s-today-task\"]').classList.contains('status-done')", timeout=8000)

    def palette():
        page.keyboard.press("Control+k")
        page.keyboard.type("vali")
        page.wait_for_selector(".palette-item.active >> text=Quillstream")
        page.keyboard.press("Enter")
        page.wait_for_function("location.hash.startsWith('#/category/')")
        page.wait_for_selector(".rec-title >> text=Quillstream")
        page.wait_for_load_state("networkidle")

    def composer():
        page.fill(".rec-composer-input", "Smoke composer note about the quote")
        page.press(".rec-composer-input", "Enter")
        page.wait_for_selector(".toast >> text=Added to today's note.")
        page.wait_for_function("document.querySelector('.rec-timeline').innerText.includes('Smoke composer note')", timeout=8000)

    def routes():
        for route in ROUTES:
            run.go(route)
        tasks = run.api("/api/radar")["tasks"]
        run.go(f"#/task/{tasks[0]['id']}")
        page.wait_for_selector(".task-title")
        person = run.api("/api/people")["items"][0]
        run.go(f"#/person/{person['id']}")
        page.wait_for_selector(".per-card")
        from daybook import dates
        past = dates.iso(dates.add_days(dates.today(), -6))      # the seeded past day
        run.go(f"#/day/{past}")
        page.wait_for_selector(".day-banner")
        page.wait_for_function("document.querySelector('.day-editor').innerText.includes('Send revised order form')")
        page.wait_for_selector(".radar-asof .tab")                 # Now / As of on a past day

    def search():
        run.go("#/search")
        page.fill(".srch-input", "Finance")
        page.wait_for_selector(".srch-results .section", timeout=8000)
        page.fill(".srch-input", 'PO-0098765 due:fri "a"b * OR NEAR(')
        page.wait_for_timeout(600)
        page.wait_for_load_state("networkidle")

    def theme():
        run.go("#/settings")
        page.click(".set-seg[aria-label='Theme'] button >> text=Dark")
        page.wait_for_function("document.documentElement.dataset.theme === 'dark'")
        page.wait_for_load_state("networkidle")
        page.click(".set-seg[aria-label='Theme'] button >> text=Light")
        page.wait_for_function("document.documentElement.dataset.theme === 'light'")

    def title_and_undated_notice():
        # Contract 1: the window title names the profile ("SAM Daybook" alone is the real one) and the app keeps it.
        assert page.title() == "SAM Daybook (smoke)", page.title()
        assert run.api("/api/bootstrap")["profile"] == "smoke"
        # Contract 2: the test tracker's Talmere Data Fabric row has "TBD" for its notice date. Coming up shows its
        # End Date with both flags and never the notice item; the Mossgate record (alias Talmere) shows its text.
        run.go("#/today")
        page.wait_for_selector(".coming-row")
        if page.locator(".coming-more").is_visible() and page.inner_text(".coming-more").startswith("Show "):
            page.click(".coming-more")
        talmere = page.locator(".coming-row", has_text="Talmere Data Fabric")
        assert talmere.count() == 1, talmere.count()
        flags = talmere.locator(".coming-flag").all_inner_texts()
        assert flags == ["PO not issued", "Notice date not set"], flags
        assert "Non-renewal" not in talmere.inner_text(), talmere.inner_text()
        mossgate = next(c for c in run.api("/api/categories")["items"] if c["name"] == "Mossgate")
        run.go(f"#/category/{mossgate['id']}")
        card = page.locator(".rec-feed", has_text="Talmere Data Fabric")
        card.wait_for()
        labels = card.locator(".rec-date-label").all_inner_texts()
        assert labels == ["Term ends", "Non-renewal notice by: TBD"], labels
        badges = card.locator(".rec-date").first.locator(".badge").all_inner_texts()
        assert badges == ["PO not issued", "Notice date not set"], badges
        # Make task on it: an open task without a due date
        with page.expect_response(lambda r: "/api/feed/make-task" in r.url) as info:
            card.locator(".rec-date.is-undated button", has_text="Make task").click()
        assert info.value.status == 200, info.value.status
        made = info.value.json()
        assert made["task"] and made["task"]["status"] == "open" and made["task"]["due"] is None, made
        page.wait_for_selector(".toast >> text=Task added to today's note.")

    def make_task():
        run.go("#/today")
        page.wait_for_selector(".coming-row .coming-make")
        row = page.locator(".coming-row", has=page.locator(".coming-make")).first
        row.hover()
        with page.expect_response(lambda r: "/api/feed/make-task" in r.url) as info:
            row.locator(".coming-make").click()
        assert info.value.status == 200, info.value.status
        page.wait_for_selector(".toast >> text=Task added to today's note.")

    def radar_actions():
        run.go("#/today")
        # A date the task does not have yet, since picking its own date sends nothing: on a Thursday its seeded
        # due:fri is already tomorrow.
        due = next(t["due"] for t in run.api("/api/radar")["tasks"] if t["id"] == "s-past-task")
        quick = "Today" if due == _dates.iso(_dates.add_days(_dates.today(), 1)) else "Tomorrow"
        row = page.locator(".radar-row", has_text="Send revised order form").first
        row.hover()
        with page.expect_response(lambda r: r.url.endswith("/due")) as info:
            row.locator(".radar-actions button[aria-label='Edit due date']").click()
            page.wait_for_selector(".datepicker")
            page.click(f".datepicker .dp-quick button >> text={quick}")
        assert info.value.status == 200, info.value.status
        row = page.locator(".radar-row", has_text="Send revised order form").first
        row.hover()
        with page.expect_response(lambda r: r.url.endswith("/waiting")) as info:
            row.locator(".radar-actions button[aria-label='Edit waiting on']").click()
            page.wait_for_selector(".people-pop .people-search")
            page.keyboard.type("Dana Smoke")
            page.wait_for_selector(".people-option.create")
            page.keyboard.press("Enter")
        assert info.value.status == 200, info.value.status
        page.wait_for_selector(".radar-person >> text=Dana Smoke")
        row = page.locator(".radar-row", has_text="Send revised order form").first
        row.hover()
        with page.expect_response(lambda r: r.url.endswith("/update")) as info:
            row.locator(".radar-actions button[aria-label='Add update']").click()
        assert info.value.status == 200, info.value.status
        page.wait_for_function("document.activeElement && !!document.activeElement.closest('.day-editor')", timeout=8000)

    def sync_and_recap():
        run.go("#/settings")
        with page.expect_response(lambda r: "/api/sync/mode" in r.url) as info:
            page.click(".set-seg[aria-label='Sync mode'] button >> text=Dry run")
        assert info.value.status == 200, info.value.status
        page.wait_for_selector("#set-sync button:has-text('Turn on live sync')")
        with page.expect_response(lambda r: "/api/sync/mode" in r.url) as info:
            page.click("#set-sync button:has-text('Turn on live sync')")
        assert info.value.status == 200, info.value.status
        page.wait_for_selector(".set-live-on")
        run.go("#/recap")
        page.wait_for_selector(".recap-section")
        with page.expect_response(lambda r: "/api/recap/save" in r.url) as info:
            page.click("button:has-text('Save to Recaps')")
        assert info.value.status == 200, info.value.status
        page.wait_for_selector(".recap-path")

    def people_and_history():
        run.go("#/people")
        page.click("button:has-text('Add person')")
        page.fill(".modal #add-name", "Riley Smoke")
        page.fill(".modal #add-role", "Account Manager")
        with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/people")) as info:
            page.press(".modal #add-name", "Enter")
        assert info.value.status == 200, info.value.status
        page.wait_for_selector(".ppl-name >> text=Riley Smoke")
        run.go("#/history")
        page.wait_for_selector(".hist-row-link")
        page.locator(".hist-row-link").last.click()
        page.wait_for_function("location.hash.startsWith('#/day/')")
        page.wait_for_selector(".day-editor .ed-block")
        run.go("#/library/vendors")
        page.wait_for_selector(".lib-row")
        pin = page.locator(".lib-row .lib-actions button[aria-label^='Pin']").first
        page.locator(".lib-row").first.hover()
        with page.expect_response(lambda r: r.request.method == "PATCH" and "/api/categories/" in r.url) as info:
            pin.click()
        assert info.value.status == 200, info.value.status


    def autocomplete_midline():
        # E1: a bracket token typed in the middle of a line replaces only itself; E3: a loose match is not taken.
        run.go("#/today")
        page.click(".day-editor .ed-block[data-id='s-today-mid'] .ed-text", position={"x": 4, "y": 8})
        page.wait_for_function("document.activeElement && document.activeElement.classList.contains('ed-input')")
        page.evaluate("() => document.querySelector('.ed-input').setSelectionRange(8, 8)")
        page.keyboard.type("@[Hyl", delay=5)
        page.wait_for_selector(".ac-pop .ac-item.active")
        page.keyboard.press("Enter")
        page.keyboard.press("End")
        page.keyboard.type(" about @Thornbury", delay=5)
        page.wait_for_selector(".ac-pop .ac-item")
        page.keyboard.press("Escape")
        page.keyboard.press("Escape")
        from daybook import dates
        want = "Discuss @Kestrelware with Priya tomorrow at 10 about @Thornbury"
        deadline = time.monotonic() + 8
        body = None
        while time.monotonic() < deadline:
            day = run.api(f"/api/days/{dates.today_iso()}")
            body = next((b["body"] for b in day["blocks"] if b["id"] == "s-today-mid"), None)
            if body == want:
                break
            page.wait_for_timeout(200)
        assert body == want, body

    def keepalive_big_block():
        # E8: a keystroke in a block of 25,000 curly quotes (75,000 bytes) survives an immediate reload.
        from daybook import dates
        for i in range(3):
            run.go("#/today")
            page.click(".day-editor .ed-block[data-id='s-today-big'] .ed-text", position={"x": 4, "y": 8})
            page.wait_for_function("document.activeElement && document.activeElement.classList.contains('ed-input')")
            page.keyboard.press("Control+End")
            page.keyboard.type(str(i))

            def leave(d):
                d.accept()       # if the browser asks (the big save may still be on its way), the user leaves
            page.on("dialog", leave)
            page.reload(wait_until="domcontentloaded")
            page.remove_listener("dialog", leave)
            page.wait_for_function("document.documentElement.dataset.booted === '1'", timeout=15000)
            deadline = time.monotonic() + 8
            body = ""
            while time.monotonic() < deadline:
                day = run.api(f"/api/days/{dates.today_iso()}")
                body = next((b["body"] for b in day["blocks"] if b["id"] == "s-today-big"), "")
                if body.endswith(str(i)):
                    break
                page.wait_for_timeout(200)
            assert body.endswith(str(i)), (i, body[-10:])

    def unload_asks_when_unsaved():
        # E4: while the server cannot be reached, closing or reloading the window with unsaved text asks first.
        # (Playwright's page.close(run_before_unload=True) gets no dialog from Edge here; a reload does.)
        run.go("#/today")
        page.route("**/api/days/*/ops", lambda route: route.abort())
        page.click(".day-editor .ed-block[data-id='s-today-mid'] .ed-text", position={"x": 4, "y": 8})
        page.wait_for_function("document.activeElement && document.activeElement.classList.contains('ed-input')")
        page.keyboard.press("End")
        page.keyboard.type(" typed while the app was away")
        page.keyboard.press("Escape")
        page.wait_for_selector(f".banner.error >> text={OFFLINE_BANNER}")
        dialogs = []

        def on_dialog(d):
            dialogs.append(d.type)
            d.dismiss()
        page.on("dialog", on_dialog)
        try:
            page.reload(timeout=3000)
        except Exception:
            pass            # the dialog was dismissed: the page stays, so the reload never finishes
        page.remove_listener("dialog", on_dialog)
        assert "beforeunload" in dialogs, dialogs
        assert "typed while the app was away" in page.inner_text(".day-editor"), "the text left the window"
        page.unroute("**/api/days/*/ops")
        assert page.evaluate("() => import('/static/js/state.js').then((s) => s.state.currentEditor.flush())") is True
        run.errors[:] = [e for e in run.errors if "/ops" not in e]   # the aborted saves are the point of this step

    def server_back():
        # FE-F7: the server stops while a note is open. The text typed meanwhile stays in the window (the save banner,
        # "Not running" in the nav), and once the server is back a quiet ping finds it: the text is saved and the
        # banner goes within 3 s. The server comes back right after the third failed save, when the old backoff
        # waited 10 s more.
        run.go("#/today")
        failed = []

        def on_failed(request):
            if request.method == "POST" and "/ops" in request.url:
                failed.append(request.url)
        page.on("requestfailed", on_failed)
        before = len(run.errors)
        stopped = False
        try:
            edit_block(page, "s-today-note")
            run.stop_server()
            stopped = True
            page.keyboard.type(" typed while the server was stopped")
            page.keyboard.press("Escape")                    # saves at once: the save fails
            page.wait_for_selector(f"#banners .banner.error >> text={OFFLINE_BANNER}")
            page.wait_for_selector("#nav .nav-conn >> text=Not running", timeout=5000)
            poll(lambda: len(failed) >= 3, "three failed saves", timeout=20)
            run.start_server()
            stopped = False
            started = time.monotonic()
            page.wait_for_selector("#banners .banner.error", state="detached", timeout=10000)
            took = time.monotonic() - started
            assert took <= 3, f"the banner cleared {took:.1f} s after the server came back"
            assert block_of("s-today-note")["body"].endswith(" typed while the server was stopped"), block_of("s-today-note")
            page.wait_for_selector("#nav .nav-conn", state="hidden", timeout=5000)
        finally:
            if stopped:
                run.start_server()                           # the steps after this one need the server
            page.remove_listener("requestfailed", on_failed)
            # requests sent while the server was stopped fail: that is the point of this step
            run.errors[before:] = [e for e in run.errors[before:]
                                   if not (e.startswith("request failed:") and f"{run.origin}/api/" in e)]

    def privacy_while_editing():
        # C2: another window makes a block private while this one edits it. This window's outdated move cannot lower
        # privacy, and the editor takes the server's flag for the focused block, so its next save sends private.
        run.go("#/today")
        edit_block(page, "s-today-c2")
        write_as_other("s-today-c2", private=True)
        with page.expect_response(lambda r: r.request.method == "POST" and "/ops" in r.url
                                  and "s-today-c2" in (r.request.post_data or "")) as info:
            page.keyboard.press("Alt+ArrowUp")              # a move, saved after 800 ms of idle
        sent = next(o for o in info.value.request.post_data_json["ops"] if (o.get("block") or {}).get("id") == "s-today-c2")
        answer = next(b for b in info.value.json()["blocks"] if b["id"] == "s-today-c2")
        assert sent["block"]["private"] is False and answer["private"] is True, (sent, answer)
        page.wait_for_selector(".ed-block.is-private[data-id='s-today-c2'] .ed-input")    # locked, still editing
        page.keyboard.type(" (kept private)")
        stored = poll(lambda: (lambda b: b if b["body"].endswith("(kept private)") else None)(block_of("s-today-c2")),
                      "the next save")
        assert stored["private"] is True, stored
        page.keyboard.press("Escape")

    def private_parent_delete():
        # C1: deleting an empty private block moves its child up with its own private flag in the save that moves it.
        run.go("#/today")
        edit_block(page, "s-today-p")
        with page.expect_request(lambda r: r.method == "POST" and "/ops" in r.url and '"delete"' in (r.post_data or "")) as info:
            page.keyboard.press("Control+a")
            page.keyboard.press("Backspace")
            page.keyboard.press("Backspace")
        kid = next(o for o in info.value.post_data_json["ops"] if o["op"] == "upsert" and o["block"]["id"] == "s-today-p-kid")
        assert kid["block"]["private"] is True and kid["block"]["parent_id"] is None, kid
        stored = poll(lambda: block_of("s-today-p") is None and block_of("s-today-p-kid"), "the delete")
        assert stored["private"] is True and stored["parent_id"] is None, stored
        page.keyboard.press("Escape")

    def closed_that_day():
        # F1: the radar as of a past day lists what was closed that day from the radar answer ("closed").
        past = _dates.iso(_dates.add_days(_dates.today(), -6))
        day_before = _dates.iso(_dates.add_days(_dates.today(), -7))
        run.go(f"#/day/{past}")
        page.wait_for_selector(".radar-asof .tab")
        page.click(".radar-asof .tab >> text=Now")
        page.wait_for_function("!document.querySelector('.radar-group.is-closed')")
        seen = []

        def record(r):
            seen.append(r.url)
        page.on("request", record)
        page.click(".radar-asof .tab >> nth=1")
        page.wait_for_selector(".radar-group.is-closed .radar-text >> text=Smoke task written and closed that day")
        page.wait_for_timeout(300)
        page.remove_listener("request", record)
        answer = run.api(f"/api/radar?as_of={past}")
        if "closed" in answer:
            assert [t["id"] for t in answer["closed"]] == ["s-past-done"], answer["closed"]
            extra = [u for u in seen if f"as_of={day_before}" in u or "/api/tasks/" in u or f"/api/days/{past}" in u]
            assert not extra, extra
        else:
            print("      (this server's radar answer has no closed list yet: the earlier way was used)")
        page.click(".radar-asof .tab >> text=Now")

    def make_task_with_subtasks():
        # A plain bullet's marker (Ctrl+Enter's mouse path) makes it a task and the bullets under it subtasks, in one
        # save; the server gives each subtask its nearest parent task, the Radar shows it, and Undo puts the text back.
        run.go("#/today")
        ids = ["s-today-plan", "s-today-plan-a", "s-today-plan-b", "s-today-plan-b1"]
        before = {bid: block_of(bid) for bid in ids}
        marker = page.locator(".day-editor .ed-block[data-id='s-today-plan'] > .ed-row > .ed-marker .ed-make")
        assert marker.get_attribute("title") == "Make task with 3 subtasks (Ctrl+Enter)", marker.get_attribute("title")
        with page.expect_response(lambda r: r.request.method == "POST" and "/ops" in r.url) as info:
            marker.click()
        sent = [o["block"]["id"] for o in info.value.request.post_data_json["ops"] if o["op"] == "upsert"]
        assert [b for b in sent if b in ids] == ids and info.value.status == 200, (sent, info.value.status)
        page.wait_for_selector(".toast >> text=Made a task with 3 subtasks.")
        for bid in ids:
            got = block_of(bid)
            assert got["body"] == "[ ] " + before[bid]["body"] and got["kind"] == "task", got
            assert (got["parent_id"], got["position"]) == (before[bid]["parent_id"], before[bid]["position"]), got
        tasks = {t["id"]: t for t in run.api("/api/radar")["tasks"]}
        assert tasks["s-today-plan"]["parent_task"] is None, tasks["s-today-plan"]
        assert tasks["s-today-plan-a"]["parent_task"] == {"id": "s-today-plan", "text": "Plan the Quillstream counter"}
        assert tasks["s-today-plan-b1"]["parent_task"] == {"id": "s-today-plan-b", "text": "Check the cap"}
        assert run.api("/api/tasks/s-today-plan-b")["task"]["parent_task"]["id"] == "s-today-plan"
        page.wait_for_selector(".radar-row[data-id='s-today-plan-a'] .radar-parent >> text=in: Plan the Quillstream counter",
                               timeout=8000)
        with page.expect_response(lambda r: r.request.method == "POST" and "/ops" in r.url) as info:
            page.click(".toast .toast-action >> text=Undo")
        assert info.value.status == 200, info.value.status
        poll(lambda: all(block_of(bid)["body"] == before[bid]["body"] for bid in ids), "the undo")
        page.wait_for_function("!document.querySelector(\".radar-row[data-id='s-today-plan-a']\")", timeout=8000)

    def undo_after_conflict():
        # Another window closed a subtask after this window loaded the day: the conversion's save of it becomes a
        # conflicting copy (both texts kept), and Undo puts the copy back and leaves the other window's done task.
        run.go("#/today")
        ids = ["s-today-cf", "s-today-cf-a", "s-today-cf-b"]
        before = {bid: block_of(bid)["body"] for bid in ids}
        write_as_other("s-today-cf-b", body="[x] Call the reseller about the quote")
        with page.expect_response(lambda r: r.request.method == "POST" and "/ops" in r.url) as info:
            page.click(".day-editor .ed-block[data-id='s-today-cf'] > .ed-row > .ed-marker .ed-make")
        answer = info.value.json()
        assert [c["id"] for c in answer["conflicts"]] == ["s-today-cf-b"], answer["conflicts"]
        copy_id = answer["conflicts"][0]["copy_id"]
        page.wait_for_selector(".toast >> text=Made a task with 2 subtasks.")
        assert block_of(copy_id)["body"] == "[ ] " + before["s-today-cf-b"], block_of(copy_id)
        with page.expect_response(lambda r: r.request.method == "POST" and "/ops" in r.url) as info:
            page.click(".toast .toast-action >> text=Undo")
        undone = [o["block"]["id"] for o in info.value.request.post_data_json["ops"] if o["op"] == "upsert"]
        assert "s-today-cf-b" not in undone and copy_id in undone and info.value.status == 200, (undone, info.value.status)
        poll(lambda: block_of("s-today-cf")["body"] == before["s-today-cf"]
             and block_of("s-today-cf-a")["body"] == before["s-today-cf-a"], "the undo")
        assert block_of("s-today-cf-b")["body"] == "[x] Call the reseller about the quote", block_of("s-today-cf-b")
        assert block_of(copy_id)["body"] == before["s-today-cf-b"], block_of(copy_id)
        open_ids = {t["id"] for t in run.api("/api/radar")["tasks"]}
        assert not open_ids & set(ids + [copy_id]), open_ids & set(ids + [copy_id])
        page.click("#banners .banner.warn .banner-close")      # the conflict banner

    def radar_by_task():
        # The Radar's By task tab: the server gives every task its ancestors and outline, the tab saves radar_mode
        # "task", and the open tasks show as one outline under their top-level tasks. A parent marked done there stays
        # above its open subtasks as a context row, and so does a subtask marked done in the middle of the family. The
        # family's bullets, its task state, and the setting are put back afterwards, so later steps see the same data.
        run.go("#/today")
        ids = ["s-today-plan", "s-today-plan-a", "s-today-plan-b", "s-today-plan-b1"]
        blocks = {x["id"]: x for x in api_day()["blocks"]}
        before = {bid: blocks[bid] for bid in ids}
        assert {x["kind"] for x in before.values()} == {"bullet"}, before      # bullets again after the undo above
        mode = run.api("/api/settings")["settings"]["radar_mode"]
        assert mode in ("date", "category"), mode
        family = [("s-today-plan", 0), ("s-today-plan-a", 1), ("s-today-plan-b", 1), ("s-today-plan-b1", 2)]
        marker = ".day-editor .ed-block[data-id='s-today-plan'] > .ed-row > .ed-marker .ed-make"   # plain bullets only

        def outline_rows():
            """The outline in the order shown: (task id, or "ctx:<id>" for a context row; depth of task nesting)."""
            return [tuple(x) for x in page.evaluate("""() => Array.from(document.querySelectorAll(
                '.radar-outline .radar-row, .radar-outline .radar-context')).map((el) => { let depth = -1;
                for (let li = el.closest('li'); li; li = li.parentElement.closest('li')) depth += 1;
                return [el.dataset.id || 'ctx:' + el.dataset.contextId, depth]; })""")]

        with page.expect_response(lambda r: r.request.method == "POST" and "/ops" in r.url) as info:
            page.click(marker)
        assert info.value.status == 200, info.value.status
        page.wait_for_selector(".toast >> text=Made a task with 3 subtasks.")
        # ancestors: every task above, top first, with its state now; outline: the position of every block from the
        # top down to the task's own. The radar and the task detail carry the same.
        p_top, p_a, p_b, p_b1 = (before[bid]["position"] for bid in ids)
        plan = {"id": "s-today-plan", "text": "Plan the Quillstream counter", "status": "open", "closed_on": None}
        cap = {"id": "s-today-plan-b", "text": "Check the cap", "status": "open", "closed_on": None}
        want = {"s-today-plan": ([], [p_top]), "s-today-plan-a": ([plan], [p_top, p_a]),
                "s-today-plan-b": ([plan], [p_top, p_b]), "s-today-plan-b1": ([plan, cap], [p_top, p_b, p_b1])}
        radar = run.api("/api/radar")
        tasks = {t["id"]: t for t in radar["tasks"]}
        got = {bid: (tasks[bid]["ancestors"], tasks[bid]["outline"]) for bid in ids}
        assert got == want, got
        detail = run.api("/api/tasks/s-today-plan-b1")["task"]
        assert (detail["ancestors"], detail["outline"]) == want["s-today-plan-b1"], detail
        # the third tab: the server stores radar_mode "task" and reads it back
        assert page.locator(".radar-tabs .tab").all_inner_texts() == ["By date", "By category", "By task"]
        with page.expect_response(lambda r: r.request.method == "PATCH" and r.url.endswith("/api/settings")) as info:
            page.click(".radar-tabs .tab[data-mode='task']")
        assert info.value.status == 200 and info.value.json()["settings"]["radar_mode"] == "task", info.value.status
        assert run.api("/api/settings")["settings"]["radar_mode"] == "task"
        page.wait_for_selector(".radar-outline .radar-row[data-id='s-today-plan']")
        assert page.locator(".radar-tabs .tab.active").inner_text() == "By task"
        # each task under its parent, siblings in note order; families in the order of their first task in the
        # server's list; every listed task once; no "in:" (the parent is right above)
        rows = outline_rows()
        i = rows.index(family[0])
        assert rows[i:i + 4] == family and all(depth == 0 for _, depth in rows[i + 4:i + 5]), rows
        firsts = list(dict.fromkeys(t["ancestors"][0]["id"] if t["ancestors"] else t["id"] for t in radar["tasks"]))
        assert [x for x, depth in rows if depth == 0] == firsts, (rows, firsts)
        assert sorted(x for x, _ in rows) == sorted(tasks), rows
        assert page.locator(".radar-outline .radar-parent").count() == 0
        # Space on the top task marks it done in the note; after the reload it is a context row above its subtasks,
        # and focus is on the row that took its place
        page.focus(".radar-row[data-id='s-today-plan'] .radar-text")
        with page.expect_response(lambda r: r.request.method == "POST" and "/ops" in r.url) as info:
            page.keyboard.press("Space")
        assert info.value.status == 200, info.value.status
        today = _dates.today_iso()
        ctx = page.locator(".radar-context[data-context-id='s-today-plan']")
        ctx.wait_for(timeout=8000)
        link = ctx.locator(".radar-context-text")
        assert (link.inner_text(), link.get_attribute("href")) == ("Plan the Quillstream counter", "#/task/s-today-plan")
        assert ctx.locator(".radar-closed").inner_text() == f"Done {_dates.fmt_month_day(today)}"
        assert page.locator("#radar [data-id='s-today-plan']").count() == 0
        rows = outline_rows()
        i = rows.index(("ctx:s-today-plan", 0))
        assert rows[i:i + 4] == [("ctx:s-today-plan", 0)] + family[1:], rows
        page.wait_for_function("() => { const r = document.activeElement && document.activeElement.closest('.radar-row');"
                               " return !!r && r.dataset.id === 's-today-plan-a'; }", timeout=5000)
        done = dict(plan, status="done", closed_on=today)                     # the parent's state now
        assert run.api("/api/tasks/s-today-plan-b1")["task"]["ancestors"] == [done, cap]
        # its text opens its task page, where Reopen brings the row back with the family under it
        link.click()
        page.wait_for_function("location.hash === '#/task/s-today-plan'")
        page.wait_for_selector(".task-status.is-done")
        with page.expect_response(lambda r: r.url.endswith("/api/tasks/s-today-plan/status")) as info:
            page.click(".task-actions button:has-text('Reopen')")
        assert info.value.status == 200 and info.value.request.post_data_json == {"status": "open"}, info.value.status
        page.wait_for_selector(".radar-outline .radar-row[data-id='s-today-plan']")
        rows = outline_rows()
        assert rows[rows.index(family[0]):][:4] == family, rows
        # a subtask marked done in the middle of the family (an open sibling before it, its own subtask open) stays as a
        # context row at its level and in its place in the note, its subtask under it; focus goes to that subtask, the
        # row that was below it
        run.go("#/today")
        page.focus(".radar-row[data-id='s-today-plan-b'] .radar-text")
        with page.expect_response(lambda r: r.request.method == "POST" and "/ops" in r.url) as info:
            page.keyboard.press("Space")
        assert info.value.status == 200, info.value.status
        mid = page.locator(".radar-context[data-context-id='s-today-plan-b']")
        mid.wait_for(timeout=8000)
        assert mid.locator(".radar-closed").inner_text() == f"Done {_dates.fmt_month_day(today)}"
        rows = outline_rows()
        i = rows.index(family[0])
        assert rows[i:i + 4] == [family[0], family[1], ("ctx:s-today-plan-b", 1), family[3]], rows
        page.wait_for_function("() => { const r = document.activeElement && document.activeElement.closest('.radar-row');"
                               " return !!r && r.dataset.id === 's-today-plan-b1'; }", timeout=5000)
        # put back the tab that was chosen, then the bullets: another window writes them, and this window takes a
        # server change when it refetches the day (day-remote-changed) and the radar (tasks-changed)
        with page.expect_response(lambda r: r.request.method == "PATCH" and r.url.endswith("/api/settings")) as info:
            page.click(f".radar-tabs .tab[data-mode='{mode}']")
        assert info.value.status == 200, info.value.status
        assert run.api("/api/settings")["settings"]["radar_mode"] == mode
        page.wait_for_function("!document.querySelector('.radar-outline')")
        for bid in ids:
            write_as_other(bid, body=before[bid]["body"])
        page.evaluate("(d) => import('/static/js/state.js').then((s) => { s.emit('day-remote-changed', {date: d});"
                      " s.emit('tasks-changed'); })", today)
        page.wait_for_selector(marker, state="attached")
        page.wait_for_function("!document.querySelector(\".radar-row[data-id='s-today-plan-a']\")", timeout=8000)
        after = {x["id"]: x for x in api_day()["blocks"]}
        assert [(after[bid]["body"], after[bid]["kind"]) for bid in ids] == [(before[bid]["body"], "bullet") for bid in ids]
        assert not {t["id"] for t in run.api("/api/radar")["tasks"]} & set(ids)

    def crash_journal():
        # E4: a window killed right after typing (no save yet, no pagehide) loses nothing. Another window replays its
        # journal once the dead window's heartbeat is 30 s old (the page clock is moved on), as the editor that wrote
        # it: the text lands; a block another window changed meanwhile gets a conflicting copy and keeps the newer
        # text; ops the server already has (the answer was lost) change nothing and make no copy.
        context = run.browser.new_context(viewport={"width": 1440, "height": 900}, locale="en-US")
        context.clock.install()

        def window():
            p = context.new_page()
            p.goto(run.origin + "/#/today", wait_until="domcontentloaded")
            p.wait_for_function("document.documentElement.dataset.booted === '1'", timeout=15000)
            p.wait_for_selector(".day-editor .ed-block[data-id='s-today-j1']")
            return p

        def kill(p):
            try:
                p.goto("chrome://crash", timeout=5000)
            except Exception:
                pass                                         # the renderer is gone: no pagehide, no keepalive
            p.close()

        def tick(p, ms):
            for _ in range(ms // 1000):
                p.clock.fast_forward(1000)
                p.wait_for_timeout(10)

        def copies(bid):
            return [b for b in api_day()["blocks"] if b.get("conflict_of") == bid]

        def journals(p):
            return p.evaluate("Object.keys(localStorage).filter((k) => k.startsWith('daybook.journal.')).length")

        try:
            a = window()
            edit_block(a, "s-today-j1")
            a.keyboard.type(" typed before the crash")
            kill(a)
            b = window()
            assert not block_of("s-today-j1")["body"].endswith("before the crash"), "replayed while its window could be alive"
            tick(b, 35000)
            poll(lambda: block_of("s-today-j1")["body"].endswith("typed before the crash"), "the replay")
            assert not copies("s-today-j1"), copies("s-today-j1")
            edit_block(b, "s-today-j2")
            b.keyboard.type(" draft from the dead window")
            kill(b)
            write_as_other("s-today-j2", body="Crash check two, changed in another window")
            c = window()
            tick(c, 35000)
            copy = poll(lambda: next(iter(copies("s-today-j2")), None), "the conflicting copy")
            assert copy["body"].endswith("draft from the dead window"), copy
            assert block_of("s-today-j2")["body"] == "Crash check two, changed in another window"

            def lose_answer(route):
                route.fetch()                                # the server applies it ...
                route.abort()                                # ... and the answer never arrives
            c.route("**/api/days/*/ops", lose_answer)
            edit_block(c, "s-today-j3")
            c.keyboard.type(" saved once")
            c.keyboard.press("Escape")
            stored = poll(lambda: (lambda x: x if x["body"].endswith("saved once") else None)(block_of("s-today-j3")), "the save")
            kill(c)
            d = window()
            tick(d, 35000)
            poll(lambda: journals(d) == 0, "the journals to go")
            again = block_of("s-today-j3")
            assert again["updated_at"] == stored["updated_at"] and not copies("s-today-j3"), (stored, again)
        finally:
            context.close()

    def closing_window_resends():
        # Review: a window closed within 800 ms of a change sends it twice (the save when it hides, then the pagehide
        # keepalive) and leaves its crash journal, which the next window replays at launch: the same ops three times,
        # as the same editor. The privacy another window set stays, and a stale text makes one conflicting copy.
        top = max(b["position"] for b in api_day()["blocks"] if not b.get("parent_id"))
        status = page.evaluate("""async ([day, ops]) => (await fetch(`/api/days/${day}/ops`, {method: 'POST',
            headers: {'Content-Type': 'application/json', 'X-Daybook': '1', 'X-Daybook-Client': 'smoke-seed'},
            body: JSON.stringify({client_id: 'smoke-seed', ops})})).status""",
                               [_dates.today_iso(), [block("s-close-priv", "Closing check, budget ceiling 60k", None, top + 1),
                                                     block("s-close-copy", "Closing check draft", None, top + 2)]])
        assert status == 200, status
        context = run.browser.new_context(viewport={"width": 1440, "height": 900}, locale="en-US")

        def window():
            p = context.new_page()
            p.goto(run.origin + "/#/today", wait_until="domcontentloaded")
            p.wait_for_function("document.documentElement.dataset.booted === '1'", timeout=15000)
            p.wait_for_selector(".day-editor .ed-block[data-id='s-close-copy']")
            return p

        def copies():
            return [b["body"] for b in api_day()["blocks"] if b.get("conflict_of") == "s-close-copy"]

        try:
            a = window()                                     # loads both blocks as they are now
            write_as_other("s-close-priv", private=True)      # another window: Ctrl+Shift+P
            write_as_other("s-close-copy", body="Closing check draft, changed in another window")
            edit_block(a, "s-close-priv")
            a.keyboard.press("Alt+ArrowDown")                # a stale move, unsaved
            edit_block(a, "s-close-copy")
            a.keyboard.type(" and a stale addition")         # a stale text, unsaved
            a.goto("about:blank")                            # closed at once: hidden, then pagehide
            a.close()
            poll(lambda: len(copies()) >= 1, "the closing window's saves")
            page.wait_for_timeout(1000)
            assert block_of("s-close-priv")["private"] is True, block_of("s-close-priv")
            assert copies() == ["Closing check draft and a stale addition"], copies()
            b = window()                                     # the next window replays the journal at launch
            poll(lambda: b.evaluate("Object.keys(localStorage).filter((k) => k.startsWith('daybook.journal.')).length")
                 == 0, "the replay")
            assert block_of("s-close-priv")["private"] is True, block_of("s-close-priv")
            assert copies() == ["Closing check draft and a stale addition"], copies()
        finally:
            context.close()

    for name, fn in [("boot and bootstrap shape", boot), ("editor typing saves", editor_typing),
                     ("quick add", quick_add), ("radar check box", radar_check), ("palette to record", palette),
                     ("record composer", composer), ("every route", routes), ("search, odd input", search),
                     ("theme switch", theme), ("profile title, notice TBD", title_and_undated_notice),
                     ("coming up make task", make_task),
                     ("radar due, waiting, update", radar_actions), ("sync mode and recap save", sync_and_recap),
                     ("add person, history, pin", people_and_history), ("autocomplete midline", autocomplete_midline),
                     ("keepalive big block", keepalive_big_block), ("unload asks when unsaved", unload_asks_when_unsaved),
                     ("server back", server_back), ("privacy kept while editing", privacy_while_editing),
                     ("private parent delete", private_parent_delete), ("closed that day", closed_that_day),
                     ("make task with subtasks", make_task_with_subtasks),
                     ("undo after a conflict", undo_after_conflict), ("radar by task", radar_by_task),
                     ("crash journal replay", crash_journal), ("closing window resends", closing_window_resends)]:
        step(name, fn, failures)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Frontend smoke test against the real app on a temp profile")
    parser.add_argument("--port", type=int, default=8797)
    parser.add_argument("--keep", action="store_true", help="keep the temp profile folder")
    parser.add_argument("--headed", action="store_true")
    args = parser.parse_args(argv)
    if args.port in REFUSED_PORTS:
        print(f"Port {args.port} belongs to an app in use; pick another with --port (8782 to 8796).")
        return 2
    if not port_free(args.port):
        print(f"Port {args.port} is in use; pick another with --port (8782 to 8796).")
        return 2
    root = Path(tempfile.mkdtemp(prefix="daybook-smoke-"))
    print(f"Temp profile: {root}")
    failures = []
    ctx = None
    live = {}                     # the running server and its thread (the server back step stops and restarts it)

    def stop_server():
        live["server"].should_exit = True
        live["thread"].join(timeout=15)
        if live["thread"].is_alive():
            raise RuntimeError("the server did not stop")

    def start_server():
        live["server"], live["thread"] = serve(ctx, args.port)

    try:
        ctx = build(root, args.port)
        start_server()
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="msedge", headless=not args.headed)
            context = browser.new_context(viewport={"width": 1440, "height": 900}, locale="en-US")
            origin = f"http://127.0.0.1:{args.port}"
            outside = []
            context.on("request", lambda r: None if r.url.startswith((origin, "data:", "about:")) else outside.append(r.url))
            page = context.new_page()
            run = Run(page, origin)
            run.browser = browser
            run.stop_server = stop_server
            run.start_server = start_server
            page.on("popup", lambda pop: run.errors.append(f"a new window opened: {pop.url or 'about:blank'}"))
            run.saves = []
            page.on("response", lambda r: r.request.method == "POST" and "/ops" in r.url and r.status == 200 and run.saves.append(r.url))
            flows(run, failures)
            browser.close()
        run.errors += [f"outside request: {url}" for url in outside]
        for line in run.errors:
            print(f"ERROR {line}")
        for line in run.http:
            print(f"HTTP  {line}")
        bad = len(failures) + len(run.errors) + len(run.http)
        print(f"{bad} problem(s)")
        return 1 if bad else 0
    finally:
        if live.get("server") is not None:
            live["server"].should_exit = True
            time.sleep(0.5)
        if ctx is not None:
            ctx.close()
        if not args.keep:
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
