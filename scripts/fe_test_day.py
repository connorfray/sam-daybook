"""Scripted checks for the fe-day part: Day view, Radar panel, task detail (no server; mock API).

Run from the project root:
    .venv\\Scripts\\python.exe scripts\\fe_test_day.py              all checks, screenshots into scripts\\shots
    .venv\\Scripts\\python.exe scripts\\fe_test_day.py radar quick   only checks whose names contain these words

The editor modules belong to fe-editor. Every check except real_modules serves small stubs that follow
the CONTRACTS 13 API (createEditor, renderInline, displayText, attachTokenAutocomplete, and the day header's
daySaveState and flushAll) and log calls in window.__ed, so the day view and radar are tested on their own. A
stub that lacks a name the day view imports stops the page from loading. real_modules runs the main flows on the
real editor.js, tokens.js, and autocomplete.js once all three exist (it is skipped before that).
"""
from __future__ import annotations

import argparse
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import fe_mocks  # noqa: E402
from fe_harness import SHOTS, WEB, Harness, open_window  # noqa: E402
from fe_test_pages import CONTRAST_AUDIT_JS  # noqa: E402
from daybook.app import SERVER_ERROR  # noqa: E402  (the server's answer with a 500)

NOT_RUNNING_TRY = "SAM Daybook is not running. Start it, then click Try again."   # a view that got no answer

STUB_TOKENS = r"""
// Test stub for tokens.js (fe-editor ships the real module).
const TASK = /^\[([ xX-])\][ \t]/;
const HEAD = /^(#{1,3})[ \t]+/;
export function parseBlock(body) {
  const s = String(body || "");
  const t = TASK.exec(s);
  if (t) return { kind: "task", level: 0, status: { " ": "open", x: "done", X: "done", "-": "dropped" }[t[1]], prefixLen: t[0].length, tokens: [] };
  const m = HEAD.exec(s);
  if (m) return { kind: "heading", level: m[1].length, status: null, prefixLen: m[0].length, tokens: [] };
  return { kind: "bullet", level: 0, status: null, prefixLen: 0, tokens: [] };
}
export function displayText(body) {
  const s = String(body || "");
  return s.slice(parseBlock(s).prefixLen)
    .replace(/(?<![A-Za-z0-9_])wait:(\[[^\]]*\]|\S+)/gi, "")
    .replace(/(?<![A-Za-z0-9_])due:\S+/gi, "")
    .replace(/@\[([^\]]+)\]/g, "$1")
    .replace(/@([A-Za-z0-9][\w&'.-]*)/g, "$1")
    .replace(/\s+/g, " ").trim();
}
export function renderInline(body) {
  const frag = document.createDocumentFragment();
  const span = document.createElement("span");
  span.className = "stub-inline";
  span.textContent = displayText(body);
  frag.append(span);
  return frag;
}
export function formatCategoryToken(name) { return /^[A-Za-z0-9](?:[A-Za-z0-9&_'.-]*[A-Za-z0-9])?$/.test(name) ? "@" + name : "@[" + name + "]"; }
export function formatWaitToken(name) { return "wait:[" + name + "]"; }
"""

STUB_AUTOCOMPLETE = r"""
// Test stub for autocomplete.js.
export function attachTokenAutocomplete(input, opts) {
  window.__ac = (window.__ac || []).concat([[input.className, opts && opts.allowCreate]]);
  return { detach() {} };
}
"""

STUB_EDITOR = r"""
// Test stub for editor.js: renders bodies as plain rows and logs every call in window.__ed.log.
import { post } from "./api.js";
import { emit } from "./state.js";
window.__ed = window.__ed || { log: [], typing: false };
export function createEditor(root, { day, blocks }) {
  const log = (...a) => window.__ed.log.push(a);
  const map = new Map();
  for (const b of blocks || []) map.set(b.id, { ...b });
  log("create", day, map.size);
  function draw() {
    root.replaceChildren(...Array.from(map.values()).map((b) => {
      const d = document.createElement("div");
      d.className = "stub-block";
      d.dataset.id = b.id;
      d.textContent = b.body;
      return d;
    }));
  }
  draw();
  return {
    async flush() { log("flush", day); },
    flushKeepalive() { log("flushKeepalive", day); },
    focusBlock(id, opts) {
      log("focusBlock", id, opts || null);
      const el = root.querySelector(`[data-id="${CSS.escape(id)}"]`);
      if (el) el.classList.add("flash");
    },
    hasBlock(id) { return map.has(id); },
    async setTaskStatus(id, status) {
      log("setTaskStatus", id, status);
      const b = map.get(id);
      b.body = { open: "[ ] ", done: "[x] ", dropped: "[-] " }[status] + b.body.replace(/^\[[ xX-]\][ \t]/, "");
      const r = await post(`/api/days/${day}/ops`, { ops: [{ op: "upsert", base: b.updated_at, block: {
        id: b.id, parent_id: b.parent_id, position: b.position, body: b.body, private: b.private,
        collapsed: b.collapsed, task_ref: b.task_ref, conflict_of: b.conflict_of } }] });
      for (const nb of r.blocks || []) map.set(nb.id, { ...nb });
      draw();
      emit("day-saved", { date: day, tasksChanged: Boolean(r.tasks_changed) });
      if (r.tasks_changed) emit("tasks-changed");
    },
    syncFromServer(list, opts) {
      log("sync", day, (list || []).length, opts || null);
      map.clear();
      for (const b of list || []) map.set(b.id, { ...b });
      draw();
    },
    isTyping() { return Boolean(window.__ed.typing); },
    destroy() { log("destroy", day); },
  };
}
// The day header's save state (none: the stub never saves on its own) and its Try again.
export function daySaveState() { return null; }
export async function flushAll() { window.__ed.log.push(["flushAll"]); return true; }
"""

STUB_FILES = {
    "/static/js/tokens.js": STUB_TOKENS,
    "/static/js/autocomplete.js": STUB_AUTOCOMPLETE,
    "/static/js/editor.js": STUB_EDITOR,
}

def stubs():
    return dict(STUB_FILES)


def real_modules_ready():
    """True once fe-editor's editor.js, tokens.js, and autocomplete.js exist with their contract exports."""
    needed = {"js/editor.js": "createEditor", "js/tokens.js": "renderInline", "js/autocomplete.js": "attachTokenAutocomplete"}
    return all((WEB / f).is_file() and f"function {name}" in (WEB / f).read_text(encoding="utf-8") for f, name in needed.items())


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def opened(hz, route="#/today", **kw):
    return hz.open(route, files=stubs(), **kw)


def ed_log(page):
    return page.evaluate("window.__ed ? window.__ed.log : []")


def clean(errors):
    assert not list(errors), "\n".join(errors)


def wait_hash(page, value, timeout=3000):
    page.wait_for_function("h => location.hash === h", arg=value, timeout=timeout)


def ready(page):
    page.wait_for_selector(".day-title")
    page.wait_for_selector(".radar-row")
    page.wait_for_selector(".coming-row")


def row(page, task_id):
    return page.locator(f'.radar-row[data-id="{task_id}"]').first


def row_action(page, task_id, label):
    r = row(page, task_id)
    r.hover()
    r.locator(f'.radar-actions button[aria-label="{label}"]').click()


def group_titles(page):
    return [" ".join(t.split()) for t in page.locator(".radar-group-title").all_inner_texts()]


def shot(page, name):
    page.wait_for_timeout(250)
    page.screenshot(path=str(SHOTS / name))


def count(requests, method, path):
    return len([r for r in requests.find(method, path) if r["status"] is not None])


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------

def t_today_view(hz):
    with opened(hz) as (page, errors, requests):
        ready(page)
        assert page.evaluate("location.hash") == "#/day/2026-11-03"
        assert page.inner_text(".day-title") == "Tue, Nov 3, 2026"
        assert page.inner_text(".day-fy") == "FY27 Q2"
        assert page.inner_text(".day-counts") == "15 open, 3 overdue, 5 waiting", page.inner_text(".day-counts")
        assert page.locator(".day-counts .is-overdue").inner_text() == "3 overdue"
        assert page.locator(".day-banner").count() == 0
        assert page.is_disabled(".day-today")
        for label in ("Previous day (Alt+Left)", "Next day (Alt+Right)", "Go to a date"):
            assert page.locator(f'.day-nav [aria-label="{label}"]').count() == 1, label
        # Coming up: 8 of 19, soonest first, the past-due notice first and in red
        rows = page.locator(".coming-row")
        assert rows.count() == 8, rows.count()
        assert page.inner_text(".coming-count") == "19"
        assert page.inner_text(".coming-past") == "1 past due"
        first = rows.first
        assert "past-due" in first.get_attribute("class")
        text = " ".join(first.inner_text().split())
        assert text.startswith("Thu, Oct 29 Non-renewal notice by Kestrelware Archive Kestrelware Past due, 5d ago"), text
        color = page.evaluate("getComputedStyle(document.querySelector('.coming-row.past-due .coming-date')).color")
        assert color == "rgb(185, 28, 28)", color
        assert first.locator(".coming-make").count() == 1
        task_row = page.locator('.coming-row.is-task').first
        assert task_row.locator("a.coming-title").get_attribute("href") == "#/task/t-kestrelware-po-cut"
        assert task_row.locator(".coming-make").count() == 0
        quote = page.locator(".coming-row", has_text="Quote expiry").first
        assert quote.locator(".coming-title").count() == 0          # title equals the chip: chip only
        assert quote.locator(".chip-cat").inner_text() == "Quillstream"
        assert page.inner_text(".coming-more") == "Show 11 more"
        assert page.inner_text(".coming-asof") == "Dates as of 8:01 AM"
        # editor mounted with the day's blocks; state set
        n_blocks = len(requests.last("GET", "/api/days/2026-11-03")["response"]["blocks"])
        assert page.locator(".day-editor .stub-block").count() == n_blocks > 10
        st = page.evaluate("async () => { const s = await import('/static/js/state.js');"
                           " return [s.state.currentDay, !!s.state.currentEditor, s.state.radarAsOf]; }")
        assert st == ["2026-11-03", True, None], st
        assert ["create", "2026-11-03", n_blocks] in ed_log(page)
        # Radar
        assert page.inner_text(".radar-title") == "Radar"
        assert " ".join(page.inner_text(".radar-counts").split()) == "15 open 3 overdue"
        assert page.locator(".radar-late").inner_text() == "3 overdue"
        assert group_titles(page) == ["Overdue 2 tasks", "Today 1 task", "Next 7 days 2 tasks", "Later 2 tasks",
                                      "No date 3 tasks", "Waiting on 5 tasks"], group_titles(page)
        people = [" ".join(t.split()) for t in page.locator(".radar-person").all_inner_texts()]
        assert people == ["Priya Raman 2 tasks", "AP 1 task", "Bram de Vries 1 task", "Caleb Nwosu 1 task"], people
        assert page.locator(".radar-row").count() == 15
        assert page.locator(".radar-asof").is_hidden()
        assert page.locator(".radar-tabs .tab.active").inner_text() == "By date"
        # one row in detail: checkbox, text link, chips, age; waiting chip not repeated under its person
        r = row(page, "t-driftline-rider")
        assert r.locator(".radar-text").inner_text() == "Send Driftline AI rider to InfoSec"
        assert r.locator(".radar-text").get_attribute("href") == "#/day/2026-10-26?focus=t-driftline-rider"
        assert r.locator(".chip-cat").inner_text() == "Driftline"
        assert r.locator(".chip-due").inner_text() == "Thu, Oct 29"
        assert "overdue" in r.locator(".chip-due").get_attribute("class")
        assert r.locator(".radar-age").inner_text() == "8d"
        assert r.locator(".radar-check").get_attribute("aria-label") == "Mark done: Send Driftline AI rider to InfoSec"
        w = row(page, "t-quillstream-form")
        assert w.locator(".chip-wait").count() == 0 and w.locator(".chip-due.overdue").count() == 1
        assert row(page, "t-training-budget").locator(".radar-private").count() == 1
        # exactly one Tab stop in the list
        assert page.locator('.radar-text[tabindex="0"]').count() == 1
        page.wait_for_function("Array.isArray(window.__ac) && window.__ac.length > 0")
        assert page.evaluate("window.__ac") == [["input radar-add-input", True]]
        clean(errors)


def t_show_more_and_collapse(hz):
    with opened(hz) as (page, errors, requests):
        ready(page)
        page.click(".coming-more")
        assert page.locator(".coming-row").count() == 19
        # contract 2: a row whose notice date is not a date (TBD) flags its End Date item beside "PO not issued"
        talmere = page.locator('.coming-row[data-key="tracker:talmere data fabric#1|end"]')
        assert talmere.locator(".coming-flag").all_inner_texts() == ["PO not issued", "Notice date not set"]
        assert page.inner_text(".coming-more") == "Show fewer"
        assert page.get_attribute(".coming-more", "aria-expanded") == "true"
        page.click(".coming-more")
        assert page.locator(".coming-row").count() == 8
        assert page.get_attribute(".coming-toggle", "aria-expanded") == "true"
        page.click(".coming-toggle")
        requests.wait_for("PATCH", "/api/settings")
        assert requests.last("PATCH", "/api/settings")["body"] == {"coming_up_collapsed": True}
        assert page.locator(".coming-body").is_hidden()
        assert page.get_attribute(".coming-toggle", "aria-expanded") == "false"
        assert page.inner_text(".coming-past") == "1 past due"      # still visible when collapsed
        clean(errors)
    with opened(hz, settings={"coming_up_collapsed": True}) as (page, errors, requests):
        page.wait_for_selector(".radar-row")
        page.wait_for_selector(".coming-row", state="attached")
        assert page.locator(".coming-body").is_hidden()
        page.keyboard.press("Tab")    # main has focus after routing; Tab reaches header controls first
        page.focus(".coming-toggle")
        page.keyboard.press("Enter")
        requests.wait_for("PATCH", "/api/settings")
        assert requests.last("PATCH", "/api/settings")["body"] == {"coming_up_collapsed": False}
        assert page.locator(".coming-body").is_visible()
        clean(errors)


def t_past_day_and_asof(hz):
    with opened(hz, "#/day/2026-10-28") as (page, errors, requests):
        ready(page)
        assert page.inner_text(".day-title") == "Wed, Oct 28, 2026"
        assert page.inner_text(".day-fy") == "FY27 Q2"
        assert page.inner_text(".day-banner") == "Viewing Oct 28, 2026. Edits save to that day."
        assert not page.is_disabled(".day-today")
        seg = page.locator(".radar-asof .tab")
        assert seg.all_inner_texts() == ["Now", "As of Oct 28, 2026"], seg.all_inner_texts()
        assert seg.nth(0).get_attribute("aria-pressed") == "true"
        assert page.evaluate("location.hash") == "#/day/2026-10-28"
        before = count(requests, "GET", "/api/radar")
        days_before = count(requests, "GET", "/api/days/2026-10-28")
        seg.nth(1).click()
        found = requests.wait_for("GET", "/api/radar", count=before + 1)
        assert any(r["query"] == {"as_of": "2026-10-28"} for r in found[before:]), [r["query"] for r in found[before:]]
        page.wait_for_function("document.querySelector('.radar-counts').innerText.replace(/\\s+/g, ' ') === '8 open'")
        assert page.locator(".radar-asof .tab").nth(1).get_attribute("aria-pressed") == "true"
        # SPEC 2.1: a past day also shows the tasks closed that day (this one was written Oct 27, closed Oct 28)
        page.wait_for_selector(".radar-group.is-closed")
        assert group_titles(page) == ["Next 7 days 2 tasks", "Later 1 task", "No date 4 tasks", "Waiting on 1 task",
                                      "Closed that day 1 task"], group_titles(page)
        # F1: the list comes with the radar answer ("closed"): no radar as of the day before, no day or task reads
        page.wait_for_timeout(300)
        assert not [r for r in requests.find("GET", "/api/radar") if r["query"] == {"as_of": "2026-10-27"}]
        assert count(requests, "GET", "/api/days/2026-10-28") == days_before
        assert not requests.find("GET", "/api/tasks/*")
        closed = row(page, "t-kestrelware-call")
        assert "is-done" in closed.get_attribute("class") and closed.locator(".radar-closed").inner_text() == "Done Oct 28"
        assert closed.locator(".radar-age").inner_text() == "1d"
        assert closed.locator(".radar-check").is_checked() and closed.locator(".radar-check").is_disabled()
        # SPEC 2.1: open at the end of Oct 28 (closed Oct 30), so it shows open as it stood; the later close is
        # only noted, like the mirror's day file (acceptance item 5)
        later = row(page, "t-quillstream-scope")
        assert "is-done" not in later.get_attribute("class"), later.get_attribute("class")
        assert not later.locator(".radar-check").is_checked() and later.locator(".radar-check").is_disabled()
        assert later.locator(".radar-closed").inner_text() == "Done Oct 30"
        assert later.locator(".radar-check").get_attribute("aria-label").startswith("Open at the end of Oct 28, 2026: ")
        assert row(page, "t-quillstream-form").locator(".radar-age").inner_text() == "0d"
        # the As of view is a snapshot: no Drop or Reopen buttons, Space only says where to do it, and the row
        # menu has no Mark done, Reopen, or Drop
        assert later.locator(".radar-actions button[aria-label='Reopen'], .radar-actions button[aria-label='Drop']").count() == 0
        writes = len(requests.find("POST", "/api/tasks/*"))
        later.locator(".radar-text").focus()
        page.keyboard.press("Space")
        page.wait_for_selector(".toast >> text=Switch to Now to check off or drop tasks.")
        page.keyboard.press("Delete")
        page.keyboard.press(".")
        page.wait_for_selector("[role='menu'] .menu-label")
        labels = page.locator("[role='menu'] .menu-label").all_inner_texts()
        assert not {"Mark done", "Reopen", "Drop"} & set(labels) and "Add update" in labels, labels
        page.keyboard.press("Escape")
        page.wait_for_timeout(300)
        assert len(requests.find("POST", "/api/tasks/*")) == writes, requests.find("POST", "/api/tasks/*")[writes:]
        assert "is-done" not in row(page, "t-quillstream-scope").get_attribute("class")
        shot(page, "day_past_asof.png")
        # the header keeps the now counts (the as-of load triggers a now-counts fetch), labeled so they cannot be
        # read as Oct 28's beside the radar's "8 open"
        page.wait_for_timeout(400)
        assert page.inner_text(".day-counts") == "Now: 15 open, 3 overdue, 5 waiting", page.inner_text(".day-counts")
        # as-of follows the shown day
        before = count(requests, "GET", "/api/radar")
        page.keyboard.press("Alt+ArrowLeft")
        wait_hash(page, "#/day/2026-10-27")
        found = requests.wait_for("GET", "/api/radar", count=before + 1)
        page.wait_for_selector(".radar-asof .tab >> text=As of Oct 27, 2026")
        page.wait_for_timeout(300)
        queries = [r["query"] for r in requests.find("GET", "/api/radar")[before:]]
        assert {"as_of": "2026-10-27"} in queries and {"as_of": "2026-10-26"} not in queries, queries
        # back to today: as-of ends
        page.keyboard.press("Alt+Home")
        wait_hash(page, "#/day/2026-11-03")
        page.wait_for_function("document.querySelector('.radar-asof').hidden")
        st = page.evaluate("async () => (await import('/static/js/state.js')).state.radarAsOf")
        assert st is None
        page.wait_for_function("document.querySelector('.radar-counts').innerText.replace(/\\s+/g, ' ') === '15 open 3 overdue'")
        assert page.inner_text(".day-counts") == "15 open, 3 overdue, 5 waiting"     # today: no label
        clean(errors)


def t_header_counts_label(hz):
    """The header always shows the counts for now; on any day other than today they say so ("Now: ..."), on a
    future day too, and the label follows the date when the day rolls over while the note stays open."""
    with opened(hz, "#/day/2026-11-20") as (page, errors, requests):
        page.wait_for_selector(".day-title")
        page.wait_for_function("document.querySelector('.day-counts').innerText !== ''")
        assert page.inner_text(".day-counts") == "Now: 15 open, 3 overdue, 5 waiting", page.inner_text(".day-counts")
        assert page.locator(".day-counts .is-overdue").inner_text() == "3 overdue"
        clean(errors)
    with opened(hz) as (page, errors, requests):
        ready(page)
        assert page.inner_text(".day-counts") == "15 open, 3 overdue, 5 waiting"
        # midnight while typing: the note stays on Nov 3, which is now a past day
        page.evaluate("window.__ed.typing = true")
        page.evaluate("""async () => { const s = await import('/static/js/state.js');
            const previous = s.state.today; s.state.today = '2026-11-04'; s.emit('today-changed', {today: '2026-11-04', previous}); }""")
        page.wait_for_function("document.querySelector('.day-counts').innerText.startsWith('Now: ')")
        assert page.evaluate("location.hash") == "#/day/2026-11-03"
        clean(errors)


HINT_JS = """() => Array.from(document.querySelectorAll('.radar-text')).map((a) => {
  const id = a.getAttribute('aria-describedby');
  const el = id && document.getElementById(id);
  return [id, el ? el.textContent : null];
})"""


def t_asof_keys_hint(hz):
    """As of a past day the rows point screen readers at their own hint: status changes only in Now, while Enter,
    U, D, W and O still work; Now points back at the full hint. The disabled check boxes show the plain cursor."""
    cursor_js = "(sel) => getComputedStyle(document.querySelector(sel)).cursor"
    with opened(hz, "#/day/2026-10-28") as (page, errors, requests):
        ready(page)
        now = page.evaluate(HINT_JS)
        assert len(set(map(tuple, now))) == 1, now
        now_id, now_text = now[0]
        assert "Space marks done" in now_text and "Delete drops" in now_text, now_text
        assert page.evaluate(cursor_js, ".radar-row .radar-check") == "pointer"
        page.locator(".radar-asof .tab").nth(1).click()
        page.wait_for_selector(".radar-row.is-asof")
        asof = page.evaluate(HINT_JS)
        assert len(set(map(tuple, asof))) == 1, asof
        asof_id, asof_text = asof[0]
        assert asof_id != now_id and asof_text, asof
        assert "Space" not in asof_text and "Delete" not in asof_text, asof_text
        assert "only in Now" in asof_text, asof_text
        for part in ("Enter jumps to the note", "U adds an update", "D edits the due date", "W edits waiting on",
                     "O opens the record"):
            assert part in asof_text, (part, asof_text)
        assert page.evaluate(cursor_js, ".radar-row.is-asof .radar-check") == "default"
        page.click(".radar-asof .tab >> text=Now")
        page.wait_for_function("!document.querySelector('.radar-row.is-asof')")
        assert {tuple(x) for x in page.evaluate(HINT_JS)} == {(now_id, now_text)}
        clean(errors)


def t_coming_up_skips_undated(hz):
    """Contract 2: an item without a date never shows in Coming up, even if an answer lists one."""
    def coming(req):
        import fe_mocks
        r = fe_mocks.coming_up(req.db)
        extra = {"key": "tracker:cinderpath#1|notice", "type": "feed", "date": None, "date_text": "",
                 "label": "Non-renewal notice by", "title": "Cinderpath", "category_ids": [8], "flags": [],
                 "past_due": False, "source": "tracker", "task_id": None, "feed_key": "tracker:cinderpath#1|notice"}
        return dict(r, items=r["items"] + [extra])
    with opened(hz, overrides={"GET /api/coming-up": coming}) as (page, errors, requests):
        ready(page)
        assert page.inner_text(".coming-count") == "19", page.inner_text(".coming-count")
        page.click(".coming-more")
        assert page.locator(".coming-row").count() == 19
        assert page.locator('.coming-row[data-key="tracker:cinderpath#1|notice"]').count() == 0
        clean(errors)


def t_history_asof(hz):
    """History (fe-pages) sets the as-of day, then opens the day: the radar keeps it."""
    with opened(hz, "#/history") as (page, errors, requests):
        page.wait_for_selector(".radar-row")
        page.evaluate("""async () => { const s = await import('/static/js/state.js'); const r = await import('/static/js/router.js');
            s.setRadarAsOf('2026-10-28'); r.navigate('#/day/2026-10-28'); }""")
        wait_hash(page, "#/day/2026-10-28")
        page.wait_for_selector(".radar-asof .tab[aria-pressed='true'] >> text=As of Oct 28, 2026")
        page.wait_for_function("document.querySelector('.radar-counts').innerText.replace(/\\s+/g, ' ') === '8 open'")
        # leaving the day view keeps as-of visible so it can be switched back
        page.click(".nav-item[data-nav='library']")
        page.wait_for_function("location.hash.startsWith('#/library')")
        assert page.locator(".radar-asof").is_visible()
        page.click(".radar-asof .tab >> text=Now")
        page.wait_for_function("document.querySelector('.radar-asof').hidden")
        clean(errors)


def t_quick_add(hz):
    with opened(hz) as (page, errors, requests):
        ready(page)
        page.fill(".radar-add-input", "Call AP about the held invoice @Aldertree due:fri")
        days_before = count(requests, "GET", "/api/days/2026-11-03")
        page.press(".radar-add-input", "Enter")
        found = requests.wait_for("POST", "/api/tasks/quick")
        assert found[0]["body"] == {"text": "Call AP about the held invoice @Aldertree due:fri"}, found[0]["body"]
        new_id = found[0]["response"]["id"]
        requests.wait_for("GET", "/api/days/2026-11-03", count=days_before + 1)
        page.wait_for_selector(f'.radar-row[data-id="{new_id}"]')
        new_row = row(page, new_id)
        assert new_row.locator(".radar-text").inner_text() == "Call AP about the held invoice Aldertree"
        assert new_row.locator(".chip-due").inner_text() == "Fri, Nov 6"
        assert page.input_value(".radar-add-input") == ""
        page.wait_for_function("(id) => !!document.querySelector(`.day-editor .stub-block[data-id='${id}']`)", arg=new_id)
        assert any(e[0] == "sync" and e[1] == "2026-11-03" for e in ed_log(page)), ed_log(page)
        assert page.locator(".toast").count() == 0            # on today the new block shows in the note
        # empty input does nothing; Escape never erases typed text (F4: SPEC 7.8, Esc closes popovers)
        before = count(requests, "POST", "/api/tasks/quick")
        page.press(".radar-add-input", "Enter")
        page.fill(".radar-add-input", "Call the rep about the order form")
        page.press(".radar-add-input", "Escape")
        assert page.input_value(".radar-add-input") == "Call the rep about the order form"
        page.wait_for_timeout(150)
        assert count(requests, "POST", "/api/tasks/quick") == before
        clean(errors)
    # text typed while the previous quick add is still saving is kept (Fm1)
    with opened(hz) as (page, errors, requests):
        ready(page)
        held = []
        page.route("**/api/tasks/quick", lambda route: held.append(route))
        page.fill(".radar-add-input", "Race task A0")
        page.press(".radar-add-input", "Enter")
        page.wait_for_function("() => true")
        deadline = time.monotonic() + 3
        while not held and time.monotonic() < deadline:
            page.wait_for_timeout(20)
        assert held, "the quick add request did not start"
        page.focus(".radar-add-input")
        page.keyboard.press("Control+a")
        page.keyboard.type("Second task the user keeps typing")
        held[0].fallback()
        requests.wait_for("POST", "/api/tasks/quick")
        page.wait_for_timeout(300)
        assert page.input_value(".radar-add-input") == "Second task the user keeps typing", page.input_value(".radar-add-input")
        page.unroute("**/api/tasks/quick")
        clean(errors)
    # a failed quick add puts its text back without dropping what was typed since
    failing = {"POST /api/tasks/quick": lambda req: (500, {"error": SERVER_ERROR})}
    with opened(hz, overrides=failing) as (page, errors, requests):
        ready(page)
        held = []
        page.route("**/api/tasks/quick", lambda route: held.append(route))
        page.fill(".radar-add-input", "First task")
        page.press(".radar-add-input", "Enter")
        deadline = time.monotonic() + 3
        while not held and time.monotonic() < deadline:
            page.wait_for_timeout(20)
        page.focus(".radar-add-input")
        page.keyboard.press("End")
        page.keyboard.type("Next")
        held[0].fallback()
        page.wait_for_selector(".toast.error")
        value = page.input_value(".radar-add-input")
        assert "First task" in value and "Next" in value, value
        page.unroute("**/api/tasks/quick")
        errors.http.clear()
        clean(errors)
    with opened(hz, "#/day/2026-10-28") as (page, errors, requests):
        ready(page)
        page.fill(".radar-add-input", "Check the Cobaltine cap")
        page.press(".radar-add-input", "Enter")
        requests.wait_for("POST", "/api/tasks/quick")
        page.wait_for_selector(".toast >> text=Task added to today's note.")
        page.click(".toast-action >> text=Show")
        page.wait_for_function("location.hash === '#/day/2026-11-03'")
        new_id = requests.last("POST", "/api/tasks/quick")["response"]["id"]
        page.wait_for_function("(id) => (window.__ed.log || []).some(e => e[0] === 'focusBlock' && e[1] === id)", arg=new_id)
        clean(errors)


def t_checkbox(hz):
    with opened(hz) as (page, errors, requests):
        ready(page)
        # a task from another day: the API, then the radar reloads without it
        before = count(requests, "GET", "/api/radar")
        row(page, "t-quillstream-form").locator(".radar-check").click()
        found = requests.wait_for("POST", "/api/tasks/t-quillstream-form/status")
        assert found[0]["body"] == {"status": "done"}
        requests.wait_for("GET", "/api/radar", count=before + 1)
        page.wait_for_function("!document.querySelector('.radar-row[data-id=\"t-quillstream-form\"]')")
        assert not any(e[0] == "setTaskStatus" for e in ed_log(page))
        page.wait_for_selector(".toast >> text=Task marked done.")
        page.wait_for_function("document.querySelector('.radar-counts').innerText.replace(/\\s+/g, ' ') === '14 open 2 overdue'")
        page.wait_for_function("document.querySelector('.day-counts').innerText === '14 open, 2 overdue, 4 waiting'")
        page.click(".toast-action >> text=Undo")
        found = requests.wait_for("POST", "/api/tasks/t-quillstream-form/status", count=2)
        assert found[1]["body"] == {"status": "open"}
        page.wait_for_selector('.radar-row[data-id="t-quillstream-form"]')
        # a task in today's note: through the editor, no status call
        row(page, "t-joonho-v3").locator(".radar-check").click()
        page.wait_for_function("(window.__ed.log || []).some(e => e[0] === 'setTaskStatus' && e[1] === 't-joonho-v3' && e[2] === 'done')")
        page.wait_for_function("!document.querySelector('.radar-row[data-id=\"t-joonho-v3\"]')")
        assert not requests.find("POST", "/api/tasks/t-joonho-v3/status")
        ops = requests.last("POST", "/api/days/2026-11-03/ops")
        assert ops["body"]["ops"][0]["block"]["body"].startswith("[x] Send Joon-ho v3 comments"), ops["body"]
        assert any(e[0] == "flush" for e in ed_log(page))
        clean(errors)


def t_update(hz):
    with opened(hz) as (page, errors, requests):
        ready(page)
        days_before = count(requests, "GET", "/api/days/2026-11-03")
        row_action(page, "t-quillstream-form", "Add update")
        found = requests.wait_for("POST", "/api/tasks/t-quillstream-form/update")
        block = found[0]["response"]
        assert block["task_ref"] == "t-quillstream-form" and block["day"] == "2026-11-03" and block["body"] == ""
        requests.wait_for("GET", "/api/days/2026-11-03", count=days_before + 1)
        page.wait_for_function("(id) => (window.__ed.log || []).some(e => e[0] === 'focusBlock' && e[1] === id && e[2].highlight)",
                               arg=block["id"])
        assert page.evaluate("location.hash") == "#/day/2026-11-03"
        clean(errors)
    with opened(hz, "#/day/2026-10-28") as (page, errors, requests):
        ready(page)
        row_action(page, "t-aldertree-baa", "Add update")
        block = requests.wait_for("POST", "/api/tasks/t-aldertree-baa/update")[0]["response"]
        wait_hash(page, "#/day/2026-11-03")       # navigated with ?focus=, then the query is dropped
        page.wait_for_function("(id) => (window.__ed.log || []).some(e => e[0] === 'focusBlock' && e[1] === id)", arg=block["id"])
        log = ed_log(page)
        assert ["flush", "2026-10-28"] in log and ["destroy", "2026-10-28"] in log, log
        assert log.index(["flush", "2026-10-28"]) < log.index(["destroy", "2026-10-28"])
        clean(errors)


def t_due_waiting_drop(hz):
    with opened(hz) as (page, errors, requests):
        ready(page)
        row_action(page, "t-driftline-rider", "Edit due date")
        page.wait_for_selector(".datepicker")
        assert page.evaluate("document.activeElement.getAttribute('aria-label')") == "Thu, Oct 29, 2026"
        page.click('.datepicker [data-iso="2026-11-05"]')
        found = requests.wait_for("POST", "/api/tasks/t-driftline-rider/due")
        assert found[0]["body"] == {"due": "2026-11-05"}
        page.wait_for_function("document.querySelector('.radar-row[data-id=\"t-driftline-rider\"] .chip-due').innerText === 'Thu, Nov 5'")
        row_action(page, "t-driftline-rider", "Edit due date")
        page.click(".datepicker .dp-clear")
        found = requests.wait_for("POST", "/api/tasks/t-driftline-rider/due", count=2)
        assert found[1]["body"] == {"due": None}
        # waiting on: search, then Enter picks the first match
        row_action(page, "t-joonho-v3", "Edit waiting on")
        page.wait_for_selector(".people-pop .people-search")
        assert page.evaluate("document.activeElement.classList.contains('people-search')")
        page.keyboard.type("bram")
        page.wait_for_selector(".people-option.active >> text=Bram de Vries")
        shot(page, "radar_people_picker.png")
        flush_before = len([e for e in ed_log(page) if e[0] == "flush"])
        page.keyboard.press("Enter")
        found = requests.wait_for("POST", "/api/tasks/t-joonho-v3/waiting")
        assert found[0]["body"] == {"name": "Bram de Vries"}
        assert len([e for e in ed_log(page) if e[0] == "flush"]) > flush_before    # local edits saved first
        page.wait_for_selector('.radar-group.is-waiting .radar-row[data-id="t-joonho-v3"]')
        # create a person inline
        row_action(page, "t-tracker-cleanup", "Edit waiting on")
        page.keyboard.type("Dana Lee")
        page.wait_for_selector(".people-option.create.active >> text=Create person Dana Lee")
        page.keyboard.press("Enter")
        found = requests.wait_for("POST", "/api/tasks/t-tracker-cleanup/waiting")
        assert requests.last("POST", "/api/people")["body"] == {"name": "Dana Lee"}
        assert found[0]["body"] == {"name": "Dana Lee"}
        page.wait_for_selector('.radar-group.is-waiting .radar-row[data-id="t-tracker-cleanup"]')
        assert "Dana Lee" in page.locator(".radar-person").all_inner_texts()[-1] or any(
            "Dana Lee" in t for t in page.locator(".radar-person").all_inner_texts())
        # clear waiting on
        row_action(page, "t-tracker-cleanup", "Edit waiting on")
        page.click(".people-pop .popover-foot .btn")
        found = requests.wait_for("POST", "/api/tasks/t-tracker-cleanup/waiting", count=2)
        assert found[1]["body"] == {"name": None}
        # drop with undo
        row_action(page, "t-card-receipts", "Drop")
        found = requests.wait_for("POST", "/api/tasks/t-card-receipts/status")
        assert found[0]["body"] == {"status": "dropped"}
        page.wait_for_selector(".toast >> text=Task dropped.")
        page.wait_for_function("!document.querySelector('.radar-row[data-id=\"t-card-receipts\"]')")
        # open record: one category navigates, several show a menu
        row_action(page, "t-kestrelware-brief", "Open record")
        wait_hash(page, "#/category/2")
        clean(errors)


def t_jump(hz):
    with opened(hz) as (page, errors, requests):
        ready(page)
        # same day, block in the editor: focus in place, no navigation
        row(page, "t-joonho-v3").locator(".radar-text").click()
        page.wait_for_function("(window.__ed.log || []).some(e => e[0] === 'focusBlock' && e[1] === 't-joonho-v3' && e[2].highlight === true)")
        assert page.evaluate("location.hash") == "#/day/2026-11-03"
        # another day: navigate, focus, highlight, and drop the ?focus= query
        row(page, "t-quillstream-form").locator(".radar-text").click()
        wait_hash(page, "#/day/2026-10-28")
        page.wait_for_function("(window.__ed.log || []).some(e => e[0] === 'focusBlock' && e[1] === 't-quillstream-form' && e[2].highlight === true)")
        assert page.locator('.day-editor .stub-block[data-id="t-quillstream-form"].flash').count() == 1
        clean(errors)
    with opened(hz, "#/day/2026-10-30?focus=u1030-quillstream") as (page, errors, requests):
        ready(page)
        page.wait_for_function("(window.__ed.log || []).some(e => e[0] === 'focusBlock' && e[1] === 'u1030-quillstream')")
        wait_hash(page, "#/day/2026-10-30")
        clean(errors)


def t_keyboard(hz):
    with opened(hz) as (page, errors, requests):
        ready(page)
        page.focus(".radar-add-input")
        page.keyboard.press("Tab")
        active = page.evaluate("document.activeElement.closest('.radar-row') && document.activeElement.closest('.radar-row').dataset.id")
        assert active == "t-driftline-rider", active
        page.keyboard.press("ArrowDown")
        assert page.evaluate("document.activeElement.closest('.radar-row').dataset.id") == "t-cinderpath-notice"
        assert page.locator('.radar-text[tabindex="0"]').count() == 1
        page.keyboard.press("End")
        last = page.evaluate("document.activeElement.closest('.radar-row').dataset.id")
        assert last == "t-quillstream-form", last           # Waiting on, Caleb Nwosu is listed last
        page.keyboard.press("Home")
        page.keyboard.press("ArrowDown")
        page.keyboard.press("ArrowDown")                  # Today: Confirm PO cut date
        assert page.evaluate("document.activeElement.closest('.radar-row').dataset.id") == "t-kestrelware-po-cut"
        page.keyboard.press(".")
        page.wait_for_selector(".menu .menu-item")
        labels = page.locator(".menu .menu-label").all_inner_texts()
        assert labels == ["Mark done", "Add update", "Edit due date", "Edit waiting on", "Drop", "Open record",
                          "Task details", "Jump to note"], labels
        page.keyboard.press("Escape")
        assert page.evaluate("document.activeElement.closest('.radar-row').dataset.id") == "t-kestrelware-po-cut"
        page.keyboard.press("d")
        page.wait_for_selector(".datepicker")
        page.keyboard.press("Escape")
        page.keyboard.press("w")
        page.wait_for_selector(".people-pop")
        page.keyboard.press("Escape")
        assert page.locator(".popover").count() == 0
        # Space marks done (block in today's editor), focus moves to the row that took its place
        page.keyboard.press("Space")
        page.wait_for_function("(window.__ed.log || []).some(e => e[0] === 'setTaskStatus' && e[1] === 't-kestrelware-po-cut')")
        page.wait_for_function("!document.querySelector('.radar-row[data-id=\"t-kestrelware-po-cut\"]')")
        assert page.evaluate("document.activeElement.classList.contains('radar-text')")
        # Enter jumps to the block
        focused = page.evaluate("document.activeElement.closest('.radar-row').dataset.id")
        page.keyboard.press("Enter")
        page.wait_for_function("(id) => (window.__ed.log || []).some(e => e[0] === 'focusBlock' && e[1] === id)", arg=focused)
        # tabs: arrow keys switch grouping
        page.focus(".radar-tabs .tab.active")
        page.keyboard.press("ArrowRight")
        requests.wait_for("PATCH", "/api/settings")
        assert requests.last("PATCH", "/api/settings")["body"] == {"radar_mode": "category"}
        assert page.evaluate("document.activeElement.dataset.mode") == "category"
        clean(errors)


def t_by_category(hz):
    with opened(hz) as (page, errors, requests):
        ready(page)
        page.click(".radar-tabs .tab >> text=By category")
        requests.wait_for("PATCH", "/api/settings")
        titles = group_titles(page)
        assert titles == ["Cinderpath 1 task", "Driftline 3 tasks", "Quillstream 2 tasks", "Aldertree 2 tasks",
                          "Cloud suite rollout 1 task", "Kestrelware 3 tasks", "Receipts and purchasing card 1 task",
                          "Tooling and trackers 1 task", "Team check-ins 1 task"], titles
        dd = page.locator(".radar-group", has=page.locator(".radar-group-title >> text=Driftline"))
        assert dd.locator(".chip-cat").count() == 0            # the group's own chip is not repeated
        assert page.locator(".radar-group-link").first.get_attribute("href") == "#/category/8"
        shot(page, "radar_by_category.png")
        clean(errors)
    with opened(hz, settings={"radar_mode": "category"}) as (page, errors, requests):
        ready(page)
        assert page.locator(".radar-tabs .tab.active").inner_text() == "By category"
        clean(errors)


def t_make_task(hz):
    with opened(hz) as (page, errors, requests):
        ready(page)
        first = page.locator(".coming-row").first
        first.hover()
        days_before = count(requests, "GET", "/api/days/2026-11-03")
        coming_before = count(requests, "GET", "/api/coming-up")
        first.locator(".coming-make").click()
        found = requests.wait_for("POST", "/api/feed/make-task")
        assert found[0]["body"] == {"key": "tracker:kestrelware archive#1|notice"}, found[0]["body"]
        assert found[0]["response"]["body"] == "[ ] Kestrelware Archive: non-renewal notice by @Kestrelware due:2026-10-29"
        page.wait_for_selector(".toast >> text=Task added to today's note.")
        requests.wait_for("GET", "/api/days/2026-11-03", count=days_before + 1)
        requests.wait_for("GET", "/api/coming-up", count=coming_before + 1)
        page.wait_for_function("document.querySelector('.radar-group.is-overdue .radar-count').firstChild.textContent === '3'")
        page.click(".toast-action >> text=Show")
        new_id = found[0]["response"]["id"]
        page.wait_for_function("(id) => (window.__ed.log || []).some(e => e[0] === 'focusBlock' && e[1] === id)", arg=new_id)
        # keyboard: Enter on Make task; after the strip reloads, focus is back on that row's button
        quote = page.locator(".coming-row", has_text="Quote expiry").first
        key = quote.get_attribute("data-key")
        quote.locator(".coming-make").focus()
        coming_before = count(requests, "GET", "/api/coming-up")
        page.keyboard.press("Enter")
        found = requests.wait_for("POST", "/api/feed/make-task", count=2)
        assert found[1]["body"] == {"key": key}, found[1]["body"]
        requests.wait_for("GET", "/api/coming-up", count=coming_before + 1)
        page.wait_for_timeout(100)
        assert page.evaluate("document.activeElement.classList.contains('coming-make') && "
                             "document.activeElement.closest('.coming-row').dataset.key") == key
        clean(errors)


def t_remote_and_midnight(hz):
    with opened(hz) as (page, errors, requests):
        ready(page)
        before = count(requests, "GET", "/api/days/2026-11-03")
        page.evaluate("""async () => { const s = await import('/static/js/state.js');
            s.emit('day-remote-changed', {date: '2026-11-03'}); s.emit('day-remote-changed', {date: '2026-11-03'});
            s.emit('day-remote-changed', {date: '2026-10-28'}); }""")
        requests.wait_for("GET", "/api/days/2026-11-03", count=before + 1)
        page.wait_for_timeout(200)
        assert count(requests, "GET", "/api/days/2026-11-03") <= before + 2
        assert not requests.find("GET", "/api/days/2026-10-28")
        log = ed_log(page)
        n = len(requests.last("GET", "/api/days/2026-11-03")["response"]["blocks"])
        assert any(e[:3] == ["sync", "2026-11-03", n] and e[3].get("full") is True for e in log), log
        # midnight while not typing: the view moves to the new today
        page.clock.fast_forward("08:20:00")
        wait_hash(page, "#/day/2026-11-04")
        page.wait_for_selector(".day-title >> text=Wed, Nov 4, 2026")
        assert page.locator(".day-banner").count() == 0
        clean(errors)
    with opened(hz, "#/day/2026-10-28") as (page, errors, requests):
        ready(page)
        page.clock.fast_forward("08:20:00")
        page.wait_for_timeout(300)
        assert page.evaluate("location.hash") == "#/day/2026-10-28"       # another day stays put
        assert page.inner_text(".day-banner") == "Viewing Oct 28, 2026. Edits save to that day."
        clean(errors)


def t_task_page(hz):
    with opened(hz, "#/task/t-quillstream-form") as (page, errors, requests):
        page.wait_for_selector(".task-title")
        page.wait_for_selector(".radar-row")
        title = page.inner_text(".task-title")      # the real renderInline adds the due and waiting chips
        assert title.startswith("Send revised order form to the rep"), title
        fields = page.evaluate("""() => Array.from(document.querySelectorAll('.task-fields dt')).map(dt =>
            [dt.textContent, dt.nextElementSibling.innerText.replace(/\\s+/g, ' ').trim()])""")
        assert fields == [["Status", "Open"], ["Due", "Fri, Oct 30"], ["Waiting on", "Waiting on Caleb Nwosu since Oct 28, 2026"],
                          ["Opened", "Oct 28, 2026 6 days ago"], ["Categories", "Quillstream"]], fields
        assert page.get_attribute(".task-fields .chip-wait", "href") == "#/person/10"
        assert page.get_attribute(".task-fields .chip-cat", "href") == "#/category/1"
        assert page.locator(".task-fields .chip-due.overdue").count() == 1
        assert " ".join(page.inner_text(".task-updates .section-title").split()) == "Updates 2"
        days = page.locator(".task-update-date").all_inner_texts()
        assert days == ["Tue, Nov 3, 2026", "Fri, Oct 30, 2026"], days
        jumps = [page.locator(".task-jump").nth(i).get_attribute("href") for i in range(2)]
        assert jumps == ["#/day/2026-11-03?focus=u1103-quillstream", "#/day/2026-10-30?focus=u1030-quillstream"], jumps
        entries = [" ".join(e.split()) for e in page.locator(".task-update-day .entry-body").all_inner_texts()]
        assert entries == ["Caleb confirmed annual invoicing in writing", "Caleb sent the revised quote, still 36 months"], entries
        assert [b.strip() for b in page.locator(".task-actions .btn").all_inner_texts()] == [
            "Add update", "Due date", "Waiting on", "Drop", "Open record", "Jump to note"]
        shot(page, "task_page.png")
        # actions
        page.click(".task-actions .btn >> text=Due date")
        page.click('.datepicker [data-iso="2026-11-06"]')
        assert requests.wait_for("POST", "/api/tasks/t-quillstream-form/due")[0]["body"] == {"due": "2026-11-06"}
        page.wait_for_function("document.querySelector('.task-fields .chip-due').innerText === 'Fri, Nov 6'")
        page.click(".task-actions .btn >> text=Drop")
        assert requests.wait_for("POST", "/api/tasks/t-quillstream-form/status")[0]["body"] == {"status": "dropped"}
        page.wait_for_selector(".task-status.is-dropped >> text=Dropped")
        assert page.locator(".task-title.is-dropped").count() == 1
        page.wait_for_selector(".task-actions .btn >> text=Reopen")
        page.click(".task-check")                      # a dropped task's box reopens it, as its label says (F3)
        assert requests.wait_for("POST", "/api/tasks/t-quillstream-form/status", count=2)[1]["body"] == {"status": "open"}
        page.wait_for_selector(".task-status.is-open >> text=Open")
        page.check(".task-check")
        assert requests.wait_for("POST", "/api/tasks/t-quillstream-form/status", count=3)[2]["body"] == {"status": "done"}
        page.wait_for_selector(".task-status.is-done >> text=Done")
        page.wait_for_selector(".task-fields dt >> text=Closed")
        page.click(".task-actions .btn >> text=Add update")
        block = requests.wait_for("POST", "/api/tasks/t-quillstream-form/update")[0]["response"]
        wait_hash(page, "#/day/2026-11-03")
        page.wait_for_function("(id) => (window.__ed.log || []).some(e => e[0] === 'focusBlock' && e[1] === id)", arg=block["id"])
        clean(errors)
    with opened(hz, "#/task/no-such-task") as (page, errors, requests):
        page.wait_for_selector("#main >> text=This task was not found.")
        assert not list(errors) and any("404" in x for x in errors.http)
    with opened(hz, "#/task/t-driftline-orgs", theme="dark") as (page, errors, requests):
        page.wait_for_selector(".task-title")
        assert page.inner_text(".task-status") == "Dropped"
        assert page.locator(".task-updates .empty").inner_text().startswith("No updates yet.")
        clean(errors)


def t_failures(hz):
    over = {"GET /api/radar": lambda req: (500, {"error": "Radar failed"}),
            "GET /api/coming-up": lambda req: (500, {"error": "Feed failed"})}
    with opened(hz, overrides=over) as (page, errors, requests):
        page.wait_for_selector("#radar >> text=The radar could not load: Radar failed.")
        page.wait_for_selector(".coming-empty >> text=Coming up could not load: Feed failed.")
        page.wait_for_selector(".day-editor .stub-block")
        assert not list(errors), list(errors)
        # no answer at all: each says SAM Daybook is not running, and its Try again asks again
        for pattern, retry, where in (("**/api/coming-up*", ".coming-empty .coming-retry", ".coming-empty"),
                                      ("**/api/radar*", "#radar .radar-error .btn", "#radar .radar-error")):
            page.route(pattern, lambda route: route.abort())
            page.click(retry)
            page.wait_for_function("([sel, text]) => document.querySelector(sel).innerText.includes(text)",
                                   arg=[where, NOT_RUNNING_TRY], timeout=3000)
            page.unroute(pattern)
            page.click(retry)
            page.wait_for_selector(f"{where} >> text=could not load:")
        assert all("coming-up" in e or "radar" in e or "Failed to fetch" in e for e in errors), list(errors)
    from fe_mocks import MockError

    def quick_fail(req):
        raise MockError(400, "Type a task first")
    with opened(hz, overrides={"POST /api/tasks/quick": quick_fail}) as (page, errors, requests):
        ready(page)
        page.fill(".radar-add-input", "x")
        page.press(".radar-add-input", "Enter")
        page.wait_for_selector(".toast.error >> text=Type a task first")
        assert page.input_value(".radar-add-input") == "x"      # text kept
        assert not list(errors)
    with opened(hz, "#/day/2026-02-30") as (page, errors, requests):
        page.wait_for_selector("#main >> text=That date is not valid.")
        assert not list(errors)


def t_text_and_labels(hz):
    with opened(hz, "#/day/2026-10-28") as (page, errors, requests):
        ready(page)
        page.click(".coming-more")
        row(page, "t-driftline-rider").hover()
        bad = page.evaluate("""() => { const em = String.fromCharCode(0x2014), en = String.fromCharCode(0x2013);
            const els = Array.from(document.querySelectorAll('#main, #radar'));
            const text = els.map(e => e.innerText).join(' ') + ' ' + Array.from(document.querySelectorAll('#main [aria-label], #main [title], #main [placeholder], #radar [aria-label], #radar [title], #radar [placeholder]'))
                .map(e => [e.getAttribute('aria-label'), e.getAttribute('title'), e.getAttribute('placeholder')].join(' ')).join(' ');
            return [text.includes(em), new RegExp('\\\\s' + en + '\\\\s').test(text), text.includes('!')]; }""")
        assert bad == [False, False, False], bad
        unlabeled = page.evaluate("""() => Array.from(document.querySelectorAll('#main button, #main a[href], #main input, #radar button, #radar a[href], #radar input'))
            .filter(b => !(b.getAttribute('aria-label') || b.textContent.trim() || (b.labels && b.labels.length))).map(b => b.outerHTML.slice(0, 90))""")
        assert unlabeled == [], unlabeled
        clean(errors)


def t_shots(hz):
    """Light and dark day view (with the real editor once it exists), plus the narrow radar overlay."""
    real = real_modules_ready()
    for theme in ("light", "dark"):
        with hz.open("#/today", theme=theme, files=None if real else stubs()) as (page, errors, requests):
            ready(page)
            page.wait_for_function("document.querySelector('.day-editor').innerText.includes('call with Procurement')")
            page.mouse.move(0, 0)
            shot(page, f"day_{theme}.png")
            clean(errors)
    with opened(hz, width=1050, height=800) as (page, errors, requests):
        page.wait_for_selector(".day-title")
        page.keyboard.press("Control+j")
        page.wait_for_selector(".radar-row")
        shot(page, "day_narrow_radar.png")
        row(page, "t-joonho-v3").locator(".radar-text").click()
        page.wait_for_function("!document.getElementById('app').classList.contains('radar-open')")
        clean(errors)


def t_real_modules(hz):
    """The main flows on fe-editor's real editor.js, tokens.js, and autocomplete.js (skipped until all exist)."""
    if not real_modules_ready():
        print("      (skipped: editor modules not complete on disk yet)")
        return
    with hz.open("#/today") as (page, errors, requests):
        ready(page)
        page.wait_for_function("document.querySelector('.day-editor').innerText.includes('call with Procurement')")
        assert page.locator(".radar-row").count() == 15
        st = page.evaluate("async () => { const s = await import('/static/js/state.js'); const e = s.state.currentEditor;"
                           " return [s.state.currentDay, ['flush', 'flushKeepalive', 'focusBlock', 'hasBlock', 'setTaskStatus',"
                           " 'syncFromServer', 'isTyping', 'destroy'].filter(k => typeof e[k] !== 'function'), e.hasBlock('t-joonho-v3')]; }")
        assert st == ["2026-11-03", [], True], st
        # quick add through the real autocomplete (caret outside a token, so Enter submits)
        page.fill(".radar-add-input", "Ask @Aldertree AR due:fri to release the held invoice")
        page.press(".radar-add-input", "End")
        page.press(".radar-add-input", "Enter")
        added = requests.wait_for("POST", "/api/tasks/quick")[0]
        assert added["body"] == {"text": "Ask @Aldertree AR due:fri to release the held invoice"}, added["body"]
        page.wait_for_function("document.querySelector('.day-editor').innerText.includes('to release the held invoice')")
        page.wait_for_selector(f'.radar-row[data-id="{added["response"]["id"]}"]')
        # a task in today's note checks through the editor
        row(page, "t-joonho-v3").locator(".radar-check").click()
        page.wait_for_function("!document.querySelector('.radar-row[data-id=\"t-joonho-v3\"]')", timeout=8000)
        assert not requests.find("POST", "/api/tasks/t-joonho-v3/status")
        bodies = [op["block"]["body"] for r in requests.find("POST", "/api/days/2026-11-03/ops")
                  for op in (r["body"] or {}).get("ops", []) if op.get("op") == "upsert" and op["block"]["id"] == "t-joonho-v3"]
        assert bodies and bodies[-1].startswith("[x] "), bodies
        # a task from another day: the "re:" pill of its update in today's note shows it closed at once (F5)
        assert page.locator('.ed-block[data-id="u1103-quillstream"] .ed-ref.is-closed').count() == 0
        row(page, "t-quillstream-form").locator(".radar-check").click()
        requests.wait_for("POST", "/api/tasks/t-quillstream-form/status")
        page.wait_for_selector('.ed-block[data-id="u1103-quillstream"] .ed-ref.is-closed', timeout=3000)
        # Update on a task from another day: new block in today's note, focused
        row_action(page, "t-quillstream-form", "Add update")
        block = requests.wait_for("POST", "/api/tasks/t-quillstream-form/update")[0]["response"]
        page.wait_for_function("document.activeElement && !!document.activeElement.closest('.day-editor')", timeout=5000)
        assert page.evaluate("location.hash") == "#/day/2026-11-03"
        assert block["task_ref"] == "t-quillstream-form"
        # jump to a block on another day
        row(page, "t-aldertree-baa").locator(".radar-text").click()
        wait_hash(page, "#/day/2026-10-28")
        page.wait_for_function("document.activeElement && !!document.activeElement.closest('.day-editor')"
                               " && (document.activeElement.value || '').includes('Review @Aldertree DPA redlines')")
        clean(errors)
    with hz.open("#/task/t-quillstream-form") as (page, errors, requests):
        page.wait_for_selector(".task-title")
        assert "Send revised order form to the rep" in page.inner_text(".task-title")
        assert page.locator(".task-title .chip-due").count() == 1
        clean(errors)


def t_offline_keeps_day(hz):
    """Real editor: while the server cannot be reached, leaving the day is refused (the text stays on screen);
    a save that fails for another reason lets the navigation go ahead (the editor keeps retrying)."""
    if not real_modules_ready():
        print("      (skipped: editor modules not complete on disk yet)")
        return
    with hz.open("#/today") as (page, errors, requests):
        ready(page)
        page.wait_for_function("document.querySelector('.day-editor').innerText.includes('call with Procurement')")
        page.route("**/api/days/*/ops", lambda route: route.abort())          # the server is gone
        # a block that starts with plain text (a leading chip would be a link)
        page.locator(".day-editor .ed-text", has_text="AI data addendum").first.click(position={"x": 4, "y": 8})
        page.wait_for_function("document.activeElement && document.activeElement.classList.contains('ed-input')")
        page.keyboard.press("End")
        page.keyboard.type(" offline words")
        page.keyboard.press("Alt+ArrowLeft")
        page.wait_for_selector(".toast.error >> text=Your notes are not saved yet, so this day stays open. Start SAM Daybook, then try again.")
        page.wait_for_selector(".banner.error >> text=SAM Daybook is not running. Your typing is safe in this window")
        assert page.evaluate("location.hash") == "#/day/2026-11-03", page.evaluate("location.hash")
        on_screen = page.evaluate("(() => { const ed = document.querySelector('.day-editor');"
                                  " const ta = ed.querySelector('.ed-input'); return ed.innerText + ' ' + (ta ? ta.value : ''); })()")
        assert "offline words" in on_screen, on_screen
        page.unroute("**/api/days/*/ops")                                     # back: the save goes through
        page.keyboard.press("Alt+ArrowLeft")
        requests.wait_for("POST", "/api/days/2026-11-03/ops")
        page.wait_for_selector(".day-title >> text=Mon, Nov 2, 2026")
        assert page.evaluate("location.hash") == "#/day/2026-11-02"
        saved = [op["block"]["body"] for r in requests.find("POST", "/api/days/2026-11-03/ops")
                 for op in (r["body"] or {}).get("ops", []) if op.get("op") == "upsert"]
        assert any("offline words" in b for b in saved), [(r["method"], r["path"], r["status"]) for r in requests if r["method"] != "GET"]
        page.wait_for_selector(".banner.error", state="detached")
        # request failures in the console are the point of this check; anything else still fails it
        assert all("ops" in e or "Failed to fetch" in e for e in errors), list(errors)
    # the server answers but refuses the save: the navigation goes ahead and the banner stays, naming the day it is
    # about (the editor that closed keeps the text), with Show
    refuse = {"POST /api/days/{date}/ops": lambda req: (500, {"error": SERVER_ERROR})}
    with hz.open("#/today", overrides=refuse) as (page, errors, requests):
        ready(page)
        page.wait_for_function("document.querySelector('.day-editor').innerText.includes('call with Procurement')")
        page.locator(".day-editor .ed-text", has_text="AI data addendum").first.click(position={"x": 4, "y": 8})
        page.wait_for_function("document.activeElement && document.activeElement.classList.contains('ed-input')")
        page.keyboard.press("End")
        page.keyboard.type(" refused words")
        page.keyboard.press("Alt+ArrowLeft")
        page.wait_for_selector(".day-title >> text=Mon, Nov 2, 2026")
        text = page.inner_text(".banner.error")
        assert f"Notes for Nov 3, 2026 not saved yet: {SERVER_ERROR} They stay in this window, and the app keeps trying." in text, text
        assert page.locator(".banner.error .btn >> text=Show").count() == 1
        assert page.locator(".toast >> text=Your notes are not saved yet").count() == 0
        assert not list(errors), list(errors)


def t_dropped_checkbox(hz):
    """The box of a dropped task reopens it, as its label says, on the task page (F3). The radar lists dropped
    tasks only As of a past day, a read-only snapshot: there a task dropped later shows open, as it stood."""
    with opened(hz, "#/day/2026-10-28") as (page, errors, requests):
        ready(page)
        page.click(".radar-asof .tab >> text=As of Oct 28, 2026")
        page.wait_for_selector('.radar-row.is-asof[data-id="t-driftline-orgs"]')
        r = row(page, "t-driftline-orgs")
        assert "is-dropped" not in r.get_attribute("class"), r.get_attribute("class")
        box = r.locator(".radar-check")
        assert box.is_disabled() and not box.is_checked()
        assert not page.evaluate('document.querySelector(".radar-row[data-id=t-driftline-orgs] .radar-check").indeterminate')
        assert r.locator(".radar-closed").inner_text().startswith("Dropped "), r.locator(".radar-closed").inner_text()
        box.click(force=True)
        page.wait_for_timeout(300)
        assert not requests.find("POST", "/api/tasks/t-driftline-orgs/status")
        clean(errors)
    with opened(hz, "#/task/t-driftline-orgs") as (page, errors, requests):
        page.wait_for_selector(".task-title")
        assert page.get_attribute(".task-check", "aria-label") == "Reopen"
        page.click(".task-check")
        assert requests.wait_for("POST", "/api/tasks/t-driftline-orgs/status")[0]["body"] == {"status": "open"}
        clean(errors)


def t_update_once(hz):
    """A double-click on Update adds one update, not two (Fm2)."""
    with opened(hz) as (page, errors, requests):
        ready(page)
        r = row(page, "t-quillstream-form")
        r.hover()
        r.locator('.radar-actions button[aria-label="Add update"]').dblclick()
        requests.wait_for("POST", "/api/tasks/t-quillstream-form/update")
        page.wait_for_timeout(500)
        assert count(requests, "POST", "/api/tasks/t-quillstream-form/update") == 1
        clean(errors)


def t_task_page_focus(hz):
    """Drop and Reopen on the task page keep keyboard focus on the status button (Fm3)."""
    with opened(hz, "#/task/t-quillstream-form") as (page, errors, requests):
        page.wait_for_selector(".task-actions .btn >> text=Drop")
        page.focus(".task-actions .btn >> text=Drop")
        page.keyboard.press("Enter")
        requests.wait_for("POST", "/api/tasks/t-quillstream-form/status")
        page.wait_for_selector(".task-actions .btn >> text=Reopen")
        page.wait_for_timeout(400)
        assert page.evaluate("document.activeElement.textContent.trim()") == "Reopen", page.evaluate("document.activeElement.outerHTML")
        page.keyboard.press("Space")
        requests.wait_for("POST", "/api/tasks/t-quillstream-form/status", count=2)
        page.wait_for_selector(".task-actions .btn >> text=Drop")
        page.wait_for_timeout(400)
        assert page.evaluate("document.activeElement.textContent.trim()") == "Drop", page.evaluate("document.activeElement.outerHTML")
        clean(errors)


FOCUS_JS = "() => { const a = document.activeElement; return a ? (a === document.body ? 'BODY' : a.className || a.tagName) : null; }"


def t_radar_focus(hz):
    """Ctrl+J never drops keyboard focus to the page body: hiding the radar from inside it moves focus to the rail
    button, showing it again from there moves focus into it (Fm4); closing the narrow overlay returns focus to the
    note (H6)."""
    with opened(hz) as (page, errors, requests):
        ready(page)
        page.focus(".radar-add-input")
        page.keyboard.press("Tab")
        assert page.evaluate("document.activeElement.classList.contains('radar-text')")
        page.keyboard.press("Control+j")
        page.wait_for_function("document.getElementById('app').classList.contains('radar-collapsed')")
        assert page.evaluate("!!document.activeElement.closest('.radar-rail')"), page.evaluate(FOCUS_JS)
        page.keyboard.press("Control+j")
        page.wait_for_function("!document.getElementById('app').classList.contains('radar-collapsed')")
        assert page.evaluate("document.getElementById('radar').contains(document.activeElement)"), page.evaluate(FOCUS_JS)
        clean(errors)
    if not real_modules_ready():
        return
    with hz.open("#/today", width=900, height=700) as (page, errors, requests):
        page.wait_for_selector(".day-title")
        page.wait_for_function("document.querySelector('.day-editor').innerText.includes('call with Procurement')")
        page.locator(".day-editor .ed-text", has_text="AI data addendum").first.click(position={"x": 4, "y": 8})
        page.wait_for_function("document.activeElement && document.activeElement.classList.contains('ed-input')")
        page.keyboard.press("End")
        page.keyboard.press("Control+j")
        page.wait_for_function("document.getElementById('app').classList.contains('radar-open')")
        page.wait_for_selector(".radar-row")
        page.focus(".radar-text[tabindex='0']")
        page.keyboard.press("Escape")
        page.wait_for_function("!document.getElementById('app').classList.contains('radar-open')")
        page.wait_for_timeout(100)
        assert page.evaluate("document.activeElement.classList.contains('ed-input')"), page.evaluate(FOCUS_JS)
        assert page.evaluate("document.activeElement.value").startswith("AI data addendum")
        clean(errors)


def t_coming_up_narrow(hz):
    """In the narrow center column (1100 px, radar docked) a long Coming up label wraps instead of running under
    the relative date (H3)."""
    with opened(hz, width=1100, height=700) as (page, errors, requests):
        ready(page)
        overlaps = page.evaluate("""() => Array.from(document.querySelectorAll('.coming-row')).map((row) => {
            const label = row.querySelector('.coming-label'); const rel = row.querySelector('.coming-rel');
            const r = document.createRange(); r.selectNodeContents(label);
            const a = Array.from(r.getClientRects()); const b = rel.getBoundingClientRect();
            return a.some((x) => x.right > b.left + 0.5 && x.left < b.right && x.bottom > b.top && x.top < b.bottom) ? label.textContent : null;
          }).filter(Boolean)""")
        assert not overlaps, overlaps
        clean(errors)


def t_radar_controls_keep_focus(hz):
    """A radar reload (an autosave, a task change) keeps keyboard focus on the By date tab or the Now / As of
    buttons: they are updated in place, not redrawn (H6)."""
    with opened(hz, "#/day/2026-10-28") as (page, errors, requests):
        ready(page)
        for sel in (".radar-tabs .tab.active", ".radar-asof .tab >> nth=1"):
            page.focus(sel)
            before = count(requests, "GET", "/api/radar")
            page.evaluate("async () => (await import('/static/js/state.js')).emit('tasks-changed')")
            requests.wait_for("GET", "/api/radar", count=before + 1)
            page.wait_for_timeout(300)
            assert page.evaluate("document.activeElement.classList.contains('tab')"), (sel, page.evaluate("document.activeElement.tagName"))
        page.keyboard.press("Enter")                       # the focused As of button still works
        page.wait_for_selector(".radar-asof .tab[aria-pressed='true'] >> text=As of Oct 28, 2026")
        clean(errors)


def t_closed_that_day_fallback(hz):
    """F1: against a server whose radar answer has no "closed" list, the As of view still lists the tasks closed that
    day, worked out the earlier way (the radar as of the day before and the day's note)."""
    import fe_mocks

    def old_radar(req):
        answer = fe_mocks.h_radar(req)
        answer.pop("closed", None)
        return answer

    with opened(hz, "#/day/2026-10-28", overrides={"GET /api/radar": old_radar}) as (page, errors, requests):
        ready(page)
        page.click(".radar-asof .tab >> text=As of Oct 28, 2026")
        page.wait_for_selector(".radar-group.is-closed")
        assert group_titles(page)[-1] == "Closed that day 1 task", group_titles(page)
        assert row(page, "t-kestrelware-call").locator(".radar-age").inner_text() == "1d"
        assert any(r["query"] == {"as_of": "2026-10-27"} for r in requests.find("GET", "/api/radar"))
        clean(errors)


ROW_FOCUS_JS = """() => { const a = document.activeElement;
  return a && a.classList.contains('ed-text') ? a.closest('.ed-block').dataset.id : null; }"""


def wait_row_focus(page, bid=None):
    """Wait until a block row (not its text box) has keyboard focus; returns its id."""
    page.wait_for_function("(id) => { const a = document.activeElement; return !!a && a.classList.contains('ed-text')"
                           " && (!id || a.closest('.ed-block').dataset.id === id); }", arg=bid, timeout=5000)
    return page.evaluate(ROW_FOCUS_JS)


def t_day_opens_with_row_focus(hz):
    """Hm2 (SPEC 13, keyboard first): when a day opens (launch, Alt+Left/Right, Today, Alt+Home, a picked date) and no
    text field, dialog, or popover has focus, the day's last block row has keyboard focus (roving, not edit mode):
    typing adds at its end, never replacing its text, and Enter edits it; an empty day focuses its placeholder.
    Focus does not jump while the user types or picks elsewhere as the day loads."""
    if not real_modules_ready():
        print("      (skipped: editor modules not complete on disk yet)")
        return
    budget = "[ ] Ask about the FY28 training budget"
    with hz.open("#/today") as (page, errors, requests):
        ready(page)
        assert wait_row_focus(page) == "t-training-budget", page.evaluate(FOCUS_JS)
        assert page.locator(".ed-input").count() == 0
        page.keyboard.type("x")
        assert page.evaluate("[document.activeElement.className, document.activeElement.value]") == ["ed-input", budget + "x"]
        assert page.evaluate("document.activeElement.selectionStart") == len(budget) + 1
        page.keyboard.press("Escape")
        page.keyboard.press("Alt+ArrowLeft")
        wait_hash(page, "#/day/2026-11-02")
        wait_row_focus(page, "d1102-team")
        body = next(b["body"] for b in requests.last("GET", "/api/days/2026-11-02")["response"]["blocks"] if b["id"] == "d1102-team")
        page.keyboard.press("Enter")
        assert page.evaluate("[document.activeElement.value, document.activeElement.selectionStart]") == [body, len(body)]
        page.keyboard.press("Escape")
        page.keyboard.press("Alt+ArrowRight")
        wait_hash(page, "#/day/2026-11-03")
        wait_row_focus(page, "t-training-budget")
        page.keyboard.press("Alt+ArrowRight")                     # an empty day: its placeholder
        wait_hash(page, "#/day/2026-11-04")
        page.wait_for_selector(".day-title >> text=Wed, Nov 4, 2026")
        page.wait_for_function("document.querySelectorAll('.day-editor .ed-block').length === 1")
        placeholder = wait_row_focus(page)
        assert page.evaluate("document.activeElement.closest('.day-editor').contains(document.activeElement)")
        assert page.get_attribute(f'.ed-block[data-id="{placeholder}"] > .ed-row .ed-text', "data-placeholder").startswith("Type a note.")
        page.keyboard.type("Hi")
        page.keyboard.press("Escape")
        saved = requests.wait_for("POST", "/api/days/2026-11-04/ops")[0]
        assert saved["body"]["ops"][0]["block"]["body"] == "Hi", saved["body"]
        page.click(".day-today")                                  # the Today button
        wait_hash(page, "#/day/2026-11-03")
        wait_row_focus(page, "t-training-budget")
        page.focus(".radar-tabs .tab.active")                     # not a text field: Alt+Home still moves focus
        page.keyboard.press("Alt+Home")
        wait_row_focus(page, "t-training-budget")
        page.click('.day-nav [aria-label="Go to a date"]')
        page.click('.datepicker [data-iso="2026-11-02"]')
        wait_hash(page, "#/day/2026-11-02")
        wait_row_focus(page, "d1102-team")
        clean(errors)
    # typing in quick add, or a date picker open, while the day loads: focus stays where the user put it
    with hz.open("#/today") as (page, errors, requests):
        ready(page)
        wait_row_focus(page, "t-training-budget")
        held = []

        def wait_held():
            deadline = time.monotonic() + 3
            while not held and time.monotonic() < deadline:
                page.wait_for_timeout(20)
            assert held, "the day request did not start"

        def early_days(url):
            return url.endswith(("/api/days/2026-11-01", "/api/days/2026-11-02"))

        page.route(early_days, lambda route: held.append(route))
        page.keyboard.press("Alt+ArrowLeft")
        wait_held()
        page.focus(".radar-add-input")
        page.keyboard.type("Call the rep")
        held.pop().fallback()
        page.wait_for_function("document.querySelector('.day-editor').innerText.includes('Standup')")
        page.wait_for_timeout(200)
        assert page.evaluate("document.activeElement.classList.contains('radar-add-input')"), page.evaluate(FOCUS_JS)
        assert page.input_value(".radar-add-input") == "Call the rep"
        page.keyboard.press("Alt+ArrowLeft")                      # Nov 1: its header is up before its note
        wait_held()
        page.click('.day-nav [aria-label="Go to a date"]')
        page.wait_for_selector(".datepicker")
        held.pop().fallback()
        page.wait_for_selector(".day-editor .ed-block")
        page.wait_for_timeout(200)
        assert page.evaluate("!!document.activeElement.closest('.datepicker')"), page.evaluate(FOCUS_JS)
        page.keyboard.press("Escape")
        page.unroute(early_days)
        clean(errors)


def t_space_on_the_row_focused_at_open(hz):
    """Hm2 review: the day opens with focus on its last row, often a task. Space there is typing like any other key
    (before, it scrolled the page); it must not check the task off the radar. A row the user moved to keeps Space as
    the check box key."""
    if not real_modules_ready():
        print("      (skipped: editor modules not complete on disk yet)")
        return
    budget = "[ ] Ask about the FY28 training budget"
    with hz.open("#/today") as (page, errors, requests):
        ready(page)
        assert wait_row_focus(page) == "t-training-budget", page.evaluate(FOCUS_JS)
        page.keyboard.press("Space")
        page.keyboard.type("x")
        assert page.evaluate("[document.activeElement.className, document.activeElement.value]") == [
            "ed-input", budget + " x"], page.evaluate(FOCUS_JS)
        page.keyboard.press("Escape")
        saved = requests.wait_for("POST", "/api/days/2026-11-03/ops")[0]
        sent = next(o["block"]["body"] for o in saved["body"]["ops"] if o["block"]["id"] == "t-training-budget")
        assert sent == budget + " x", saved["body"]
        page.keyboard.press("ArrowUp")                             # the user moves to a row: Space checks it
        page.keyboard.press("ArrowDown")
        wait_row_focus(page, "t-training-budget")
        page.keyboard.press("Space")
        page.wait_for_selector('.ed-block.status-done[data-id="t-training-budget"]')
        clean(errors)


def add_block(requests, bid, day, parent, position, body):
    """A block in the mock data, as another window wrote it."""
    stamp = f"{day}T10:{int(position):02d}:00.000000"
    requests.db["blocks"][bid] = {
        "id": bid, "day": day, "parent_id": parent, "position": float(position), "body": body, "private": False,
        "task_ref": None, "collapsed": False, "conflict_of": None, "created_at": stamp, "updated_at": stamp,
        "updated_by": "other-window", "deleted_at": None, "_task": {}}


PARENT_LONG = "Collect every signed order form for the FY27 Quillstream renewal packet"


def t_subtask_parent(hz):
    """A subtask (a task nested under a task) shows its parent muted in its meta line, "in: <parent text>", cut to
    about 40 characters with the full text in a title, linking to the parent's task page; the task page shows the
    same link. Every task from the server carries parent_task (null when it sits under no task)."""
    with opened(hz) as (page, errors, requests):
        ready(page)
        add_block(requests, "t-sub-po", "2026-10-28", "t-quillstream-form", 1, "[ ] Confirm the PO number with AP")
        add_block(requests, "t-long-parent", "2026-11-02", None, 9, f"[ ] {PARENT_LONG}")
        add_block(requests, "t-long-note", "2026-11-02", "t-long-parent", 1, "Caleb has two of them")
        add_block(requests, "t-long-child", "2026-11-02", "t-long-note", 1, "[ ] Ask Caleb for the countersigned copy")
        page.evaluate("async () => (await import('/static/js/state.js')).emit('tasks-changed')")
        page.wait_for_selector('.radar-row[data-id="t-long-child"]')
        tasks = {t["id"]: t for t in requests.last("GET", "/api/radar")["response"]["tasks"]}
        assert all("parent_task" in t for t in tasks.values()), tasks
        assert tasks["t-sub-po"]["parent_task"] == {"id": "t-quillstream-form", "text": "Send revised order form to the rep"}
        assert tasks["t-long-child"]["parent_task"] == {"id": "t-long-parent", "text": PARENT_LONG}
        assert tasks["t-long-parent"]["parent_task"] is None and tasks["t-joonho-v3"]["parent_task"] is None
        short = row(page, "t-sub-po").locator(".radar-meta .radar-parent")
        assert short.inner_text() == "in: Send revised order form to the rep", short.inner_text()
        assert short.get_attribute("title") == "Send revised order form to the rep"
        assert short.get_attribute("href") == "#/task/t-quillstream-form"
        assert short.get_attribute("tabindex") == "-1"
        long = row(page, "t-long-child").locator(".radar-meta .radar-parent")
        text = long.inner_text()
        assert text.startswith("in: Collect every signed order form") and text.endswith("\u2026"), text
        assert 30 <= len(text) - len("in: ") <= 41, text
        assert long.get_attribute("title") == PARENT_LONG
        for tid in ("t-long-parent", "t-joonho-v3", "t-driftline-rider"):
            assert row(page, tid).locator(".radar-parent").count() == 0, tid
        look = page.evaluate("""() => { const p = document.querySelector('.radar-row[data-id="t-sub-po"] .radar-parent');
            const age = document.querySelector('.radar-row[data-id="t-sub-po"] .radar-age');
            const text = document.querySelector('.radar-row[data-id="t-sub-po"] .radar-text');
            return [getComputedStyle(p).color === getComputedStyle(age).color, getComputedStyle(p).color !== getComputedStyle(text).color,
                    getComputedStyle(p).fontSize, p.parentElement.firstElementChild === p]; }""")
        assert look == [True, True, "12px", True], look        # muted like the age, first in the meta line
        page.click(".radar-tabs .tab >> text=By category")       # the category view shows it too
        page.wait_for_function("document.querySelectorAll('.radar-row[data-id=\"t-sub-po\"] .radar-parent').length > 0")
        page.click(".radar-tabs .tab >> text=By date")
        row(page, "t-sub-po").locator(".radar-parent").click()
        wait_hash(page, "#/task/t-quillstream-form")
        page.wait_for_selector(".task-title")
        assert page.locator(".task-fields .task-parent").count() == 0     # a top-level task has no parent field
        page.evaluate("location.hash = '#/task/t-sub-po'")
        page.wait_for_selector(".task-fields .task-parent")
        fields = page.evaluate("""() => Array.from(document.querySelectorAll('.task-fields dt')).map(dt =>
            [dt.textContent, dt.nextElementSibling.innerText.replace(/\\s+/g, ' ').trim()])""")
        assert fields[0] == ["Subtask of", "Send revised order form to the rep"], fields
        assert page.get_attribute(".task-fields .task-parent", "href") == "#/task/t-quillstream-form"
        clean(errors)


UNITS_JS = """(sel) => { const a = document.querySelector(sel);
  return [a.title, Array.from({length: a.textContent.length}, (_, i) => a.textContent.charCodeAt(i))]; }"""


def t_subtask_parent_emoji(hz):
    """The "in:" line is cut between characters, never inside one: an emoji (two UTF-16 units) at the cut stays
    whole or is left out, and is never shown as half a character (a replacement box)."""
    with opened(hz) as (page, errors, requests):
        ready(page)
        for n, bid in ((39, "t-emoji-a"), (38, "t-emoji-b")):       # the emoji's two units straddle the cut, or end it
            parent = "a" * n + chr(0x1F600) + "b" * 20
            add_block(requests, f"{bid}-parent", "2026-11-02", None, 9 + n, f"[ ] {parent}")
            add_block(requests, f"{bid}-child", "2026-11-02", f"{bid}-parent", 1, "[ ] A subtask under an emoji")
        page.evaluate("async () => (await import('/static/js/state.js')).emit('tasks-changed')")
        for n, bid in ((39, "t-emoji-a"), (38, "t-emoji-b")):
            sel = f'.radar-row[data-id="{bid}-child"] .radar-parent'
            page.wait_for_selector(sel)
            title, units = page.evaluate(UNITS_JS, sel)
            assert title == "a" * n + chr(0x1F600) + "b" * 20, title
            assert units[-1] == 0x2026 and units[:4] == [ord(c) for c in "in: "], units
            for i, u in enumerate(units):
                if 0xD800 <= u <= 0xDBFF:
                    assert i + 1 < len(units) and 0xDC00 <= units[i + 1] <= 0xDFFF, (bid, i, units)
                elif 0xDC00 <= u <= 0xDFFF:
                    assert i > 0 and 0xD800 <= units[i - 1] <= 0xDBFF, (bid, i, units)
        clean(errors)


def add_families(requests):
    """Subtask families for the By task view, as another window wrote them: t-quillstream-form > t-sub-po and
    t-long-parent > (a note) > t-long-child, as in t_subtask_parent; a deeper family whose grandchild t-deep-b is the
    most overdue task, listed by the server before its earlier sibling t-deep-a; and a closed parent (done Nov 2)
    over two open subtasks."""
    add_block(requests, "t-sub-po", "2026-10-28", "t-quillstream-form", 1, "[ ] Confirm the PO number with AP")
    add_block(requests, "t-long-parent", "2026-11-02", None, 9, f"[ ] {PARENT_LONG}")
    add_block(requests, "t-long-note", "2026-11-02", "t-long-parent", 1, "Caleb has two of them")
    add_block(requests, "t-long-child", "2026-11-02", "t-long-note", 1, "[ ] Ask Caleb for the countersigned copy")
    add_block(requests, "t-deep-top", "2026-11-02", None, 20, "[ ] Renew the @Kestrelware Archive contract")
    add_block(requests, "t-deep-note", "2026-11-02", "t-deep-top", 1, "Contract work")
    add_block(requests, "t-deep-mid", "2026-11-02", "t-deep-note", 1, "[ ] Settle the MSA redlines")
    add_block(requests, "t-deep-a", "2026-11-02", "t-deep-mid", 1, "[ ] Mark up the data addendum")
    add_block(requests, "t-deep-b", "2026-11-02", "t-deep-mid", 2, "[ ] Send the redlines to Bram due:2026-10-27")
    add_block(requests, "t-deep-side", "2026-11-02", "t-deep-top", 2, "[ ] Confirm the population count due:2026-11-05")
    add_block(requests, "t-ctx-parent", "2026-11-02", None, 21, "[x] Plan the @Driftline true-up")
    add_block(requests, "t-ctx-a", "2026-11-02", "t-ctx-parent", 1, "[ ] Send the true-up report to InfoSec due:2026-11-04")
    add_block(requests, "t-ctx-b", "2026-11-02", "t-ctx-parent", 2, "[ ] File the true-up PO")


def show_families(page, requests):
    """add_families, then the radar reloads with them."""
    add_families(requests)
    page.evaluate("async () => (await import('/static/js/state.js')).emit('tasks-changed')")
    page.wait_for_selector('.radar-row[data-id="t-deep-b"]')


# The By task outline with add_families, now: (row, depth), a context row as "ctx:<id>". Families in the order of
# their first task in the server's list (t-deep-b, due Oct 27, leads; t-ctx-a, due Nov 4, brings the closed
# parent's family up; t-long-child, no date, comes after t-release-invoice); siblings in note order.
FAMILIES = [
    ("t-deep-top", 0), ("t-deep-mid", 1), ("t-deep-a", 2), ("t-deep-b", 2), ("t-deep-side", 1),
    ("t-driftline-rider", 0),
    ("t-quillstream-form", 0), ("t-sub-po", 1),
    ("t-cinderpath-notice", 0), ("t-kestrelware-po-cut", 0),
    ("ctx:t-ctx-parent", 0), ("t-ctx-a", 1), ("t-ctx-b", 1),
    ("t-joonho-v3", 0), ("t-fin-counts", 0), ("t-aldertree-baa", 0), ("t-kestrelware-brief", 0), ("t-claude-wave3", 0),
    ("t-tracker-cleanup", 0), ("t-card-receipts", 0), ("t-quillstream-dpa", 0), ("t-release-invoice", 0),
    ("t-long-parent", 0), ("t-long-child", 1),
    ("t-driftline-coterm", 0), ("t-training-budget", 0),
]

OUTLINE_JS = """() => Array.from(document.querySelectorAll('.radar-outline .radar-row, .radar-outline .radar-context')).map((el) => {
  let depth = -1;
  for (let li = el.closest('li'); li; li = li.parentElement.closest('li')) depth += 1;
  return [el.dataset.id || 'ctx:' + el.dataset.contextId, depth];
})"""

ACTIVE_ROW_JS = "(() => { const r = document.activeElement && document.activeElement.closest('.radar-row'); return r ? r.dataset.id : null; })()"


def outline_rows(page):
    """The By task outline in the order shown: (task id, or "ctx:<id>" for a context row; depth of task nesting)."""
    return [tuple(x) for x in page.evaluate(OUTLINE_JS)]


def save_count(requests):
    return count(requests, "PATCH", "/api/settings")


def t_by_task_tab(hz):
    """By task is the third tab: a click saves radar_mode "task" and shows one outline (no groups); opening with the
    setting shows it active. The three tabs fit the 380 px panel; As of a past day the Now / As of toggle wraps
    below them."""
    with opened(hz) as (page, errors, requests):
        ready(page)
        assert page.locator(".radar-tabs .tab").all_inner_texts() == ["By date", "By category", "By task"]
        page.click(".radar-tabs .tab >> text=By task")
        requests.wait_for("PATCH", "/api/settings")
        assert requests.last("PATCH", "/api/settings")["body"] == {"radar_mode": "task"}
        page.wait_for_selector(".radar-outline")
        active = page.locator(".radar-tabs .tab.active")
        assert active.inner_text() == "By task" and active.get_attribute("aria-selected") == "true"
        assert group_titles(page) == [], group_titles(page)
        # no subtasks in the shared data: every task is a family of one, in the server's order
        ids = [t["id"] for t in requests.last("GET", "/api/radar")["response"]["tasks"]]
        assert outline_rows(page) == [(i, 0) for i in ids], outline_rows(page)
        assert page.locator(".radar-outline .radar-row").count() == 15
        clean(errors)
    with opened(hz, "#/day/2026-10-28", settings={"radar_mode": "task"}) as (page, errors, requests):
        ready(page)
        assert page.locator(".radar-tabs .tab.active").inner_text() == "By task"
        assert page.locator(".radar-outline").count() == 1
        fit = page.evaluate("""() => { const r = (s) => document.querySelector(s).getBoundingClientRect();
            const panel = r('#radar'), tabs = r('.radar-tabs'), asof = r('.radar-asof'), last = r('.radar-tabs .tab:last-child');
            return [Math.round(panel.width), last.right <= tabs.right, tabs.right <= panel.right - 16, asof.top >= tabs.bottom,
                    asof.right <= panel.right - 16]; }""")
        assert fit == [380, True, True, True, True], fit
        clean(errors)


def t_by_task_outline(hz):
    """By task: one outline of nested lists. A family (a top-level task and every listed task under it) comes in the
    order of its first task in the server's list, so the deep family whose grandchild is most overdue leads; each task
    sits under its parent, siblings in note order (not the server's), one step in per level of task nesting (a
    subtask's box lines up with its parent's text). No "in:" links; the hover tint and actions cover one row."""
    with opened(hz, settings={"radar_mode": "task"}) as (page, errors, requests):
        ready(page)
        show_families(page, requests)
        assert outline_rows(page) == FAMILIES, outline_rows(page)
        tasks = requests.last("GET", "/api/radar")["response"]["tasks"]
        firsts = list(dict.fromkeys(t["ancestors"][0]["id"] if t["ancestors"] else t["id"] for t in tasks))
        tops = [x.replace("ctx:", "") for x, depth in outline_rows(page) if depth == 0]
        assert tops == firsts, (tops, firsts)
        order = [t["id"] for t in tasks]
        assert order.index("t-deep-b") < order.index("t-deep-a") and order.index("t-deep-side") < order.index("t-deep-mid")
        # a list item holds the row and the list of its subtasks, so screen readers announce the level
        nest = page.evaluate("""() => { const row = document.querySelector('.radar-row[data-id="t-deep-mid"]'); const li = row.parentElement;
            return [li.tagName, row.tagName, li.lastElementChild.tagName, li.closest('ul').closest('li').firstElementChild.dataset.id,
                    Array.from(li.lastElementChild.children).map((c) => [c.tagName, c.firstElementChild.dataset.id])]; }""")
        assert nest == ["LI", "DIV", "UL", "t-deep-top", [["LI", "t-deep-a"], ["LI", "t-deep-b"]]], nest
        assert page.locator(".radar-outline .radar-parent").count() == 0       # the parent is right above
        # a subtask's box lines up with its parent's text; a context row's text with the task rows' text
        x = page.evaluate("""() => { const r = (s) => document.querySelector(s).getBoundingClientRect().left;
            const box = (id) => r(`.radar-row[data-id="${id}"] .radar-check`), text = (id) => r(`.radar-row[data-id="${id}"] .radar-text`);
            const ctx = r('.radar-context[data-context-id="t-ctx-parent"] .radar-context-text');
            return [box('t-deep-mid') - text('t-deep-top'), box('t-deep-a') - text('t-deep-mid'), box('t-sub-po') - text('t-quillstream-form'),
                    box('t-long-child') - text('t-long-parent'), ctx - text('t-driftline-rider'), box('t-ctx-a') - ctx,
                    box('t-deep-mid') - box('t-deep-top')]; }""")
        assert all(abs(d) < 1 for d in x[:6]) and abs(x[6] - 26) < 1, x
        # long text wraps inside its row instead of running under the next level
        wide = page.evaluate("""() => { const t = document.querySelector('.radar-row[data-id="t-long-parent"] .radar-text');
            const range = document.createRange(); range.selectNodeContents(t); const lines = Array.from(range.getClientRects());
            const row = t.closest('.radar-row').getBoundingClientRect();
            return [new Set(lines.map((l) => Math.round(l.top))).size > 1, lines.every((l) => l.right <= row.right - 8)]; }""")
        assert wide == [True, True], wide
        # the hover tint and the action bar belong to the hovered row, not to its parent or its subtree
        row(page, "t-deep-mid").hover()
        page.wait_for_timeout(250)
        look = page.evaluate("""() => { const s = (id) => document.querySelector(`.radar-row[data-id="${id}"]`);
            const bg = (id) => getComputedStyle(s(id)).backgroundColor, bar = (id) => getComputedStyle(s(id).querySelector('.radar-actions')).opacity;
            const r = s('t-deep-mid').getBoundingClientRect(), a = s('t-deep-mid').querySelector('.radar-actions').getBoundingClientRect();
            return [bg('t-deep-mid') !== 'rgba(0, 0, 0, 0)', bg('t-deep-a'), bg('t-deep-top'), bar('t-deep-mid'), bar('t-deep-a'),
                    bar('t-deep-top'), a.top >= r.top && a.bottom <= r.bottom && a.right <= r.right]; }""")
        assert look == [True, "rgba(0, 0, 0, 0)", "rgba(0, 0, 0, 0)", "1", "0", "0", True], look
        clean(errors)


def t_by_task_context_row(hz):
    """A closed task with open subtasks stays above them as a muted context row: its text links to its task page,
    "Done Nov 2", no check box, no actions, no data-id; Up and Down skip it."""
    with opened(hz, settings={"radar_mode": "task"}) as (page, errors, requests):
        ready(page)
        show_families(page, requests)
        ctx = page.locator('.radar-context[data-context-id="t-ctx-parent"]')
        link = ctx.locator(".radar-context-text")
        assert link.inner_text() == "Plan the Driftline true-up" and link.get_attribute("href") == "#/task/t-ctx-parent"
        assert link.get_attribute("tabindex") == "-1"
        assert ctx.locator(".radar-closed").inner_text() == "Done Nov 2"
        assert ctx.locator("input, button, .radar-actions, .radar-text").count() == 0
        assert ctx.get_attribute("data-id") is None and page.locator('#radar [data-id="t-ctx-parent"]').count() == 0
        look = page.evaluate("""() => { const c = document.querySelector('.radar-context-text'), t = document.querySelector('.radar-row .radar-text');
            const age = document.querySelector('.radar-row .radar-age');
            return [getComputedStyle(c).color !== getComputedStyle(t).color, getComputedStyle(c).fontSize, getComputedStyle(c.nextElementSibling).color === getComputedStyle(age).color]; }""")
        assert look == [True, "14px", True], look                  # muted text, the rows' size; the label like the age
        # Up and Down skip it: from the row above straight to its first subtask, and back
        row(page, "t-kestrelware-po-cut").locator(".radar-text").focus()
        page.keyboard.press("ArrowDown")
        assert page.evaluate(ACTIVE_ROW_JS) == "t-ctx-a"
        page.keyboard.press("ArrowUp")
        assert page.evaluate(ACTIVE_ROW_JS) == "t-kestrelware-po-cut"
        unlabeled = page.evaluate("""() => Array.from(document.querySelectorAll('#radar button, #radar a[href], #radar input'))
            .filter(b => !(b.getAttribute('aria-label') || b.textContent.trim() || (b.labels && b.labels.length))).map(b => b.outerHTML.slice(0, 90))""")
        assert unlabeled == [], unlabeled
        link.click()                                               # the closed task's page
        wait_hash(page, "#/task/t-ctx-parent")
        page.wait_for_selector(".task-status.is-done")
        clean(errors)


def t_by_task_space_parent(hz):
    """Space on a parent row in By task marks it done; after the reload it is a context row ("Done Nov 3") with its
    subtask still under it. The family now ranks by that undated subtask, so it moves down the list, and focus goes
    with it to the subtask, the row that took the parent's place."""
    with opened(hz, settings={"radar_mode": "task"}) as (page, errors, requests):
        ready(page)
        show_families(page, requests)
        row(page, "t-quillstream-form").locator(".radar-text").focus()
        before = count(requests, "GET", "/api/radar")
        page.keyboard.press("Space")
        assert requests.wait_for("POST", "/api/tasks/t-quillstream-form/status")[0]["body"] == {"status": "done"}
        requests.wait_for("GET", "/api/radar", count=before + 1)
        page.wait_for_selector('.radar-context[data-context-id="t-quillstream-form"]')
        assert page.locator('#radar .radar-row[data-id="t-quillstream-form"]').count() == 0
        ctx = page.locator('.radar-context[data-context-id="t-quillstream-form"]')
        assert ctx.locator(".radar-context-text").inner_text() == "Send revised order form to the rep"
        assert ctx.locator(".radar-closed").inner_text() == "Done Nov 3"
        rows = outline_rows(page)
        i = rows.index(("ctx:t-quillstream-form", 0))
        assert rows[i - 1] == ("t-card-receipts", 0) and rows[i + 1] == ("t-sub-po", 1), rows
        assert rows[5:7] == [("t-driftline-rider", 0), ("t-cinderpath-notice", 0)], rows
        page.wait_for_function("document.activeElement && document.activeElement.classList.contains('radar-text')")
        assert page.evaluate(ACTIVE_ROW_JS) == "t-sub-po"
        page.wait_for_selector(".toast >> text=Task marked done.")
        clean(errors)


def t_by_task_tab_keys(hz):
    """Tab keys: ArrowRight and ArrowLeft go to the next or previous tab and wrap around, Home and End to the first and
    last; each switches the view and keeps focus on the new tab."""
    with opened(hz, settings={"radar_mode": "category"}) as (page, errors, requests):
        ready(page)
        page.focus(".radar-tabs .tab.active")
        for key, mode in (("ArrowRight", "task"), ("ArrowRight", "date"), ("ArrowLeft", "task"), ("Home", "date"),
                          ("End", "task")):
            n = save_count(requests)
            page.keyboard.press(key)
            requests.wait_for("PATCH", "/api/settings", count=n + 1)
            assert requests.last("PATCH", "/api/settings")["body"] == {"radar_mode": mode}, (key, mode)
            assert page.evaluate("document.activeElement.dataset.mode") == mode, (key, mode)
            assert page.locator(".radar-tabs .tab.active").get_attribute("data-mode") == mode
            assert page.locator(".radar-outline").count() == (1 if mode == "task" else 0), (key, mode)
        # a key with a modifier is the app's (Alt+Home opens today), not the tabs'
        n = save_count(requests)
        page.keyboard.press("Alt+Home")
        page.wait_for_timeout(200)
        assert save_count(requests) == n and page.locator(".radar-tabs .tab.active").get_attribute("data-mode") == "task"
        clean(errors)


def t_by_task_row_keys(hz):
    """The row keys work in the outline as in the other views: Up, Down, Home and End in the order shown, the period
    menu, D, W, Delete and X (focus moves to the row below, which took its place, also when its family moves),
    Enter; focus stays on its row across a reload; a quick add flashes its new row."""
    with opened(hz, settings={"radar_mode": "task"}) as (page, errors, requests):
        ready(page)
        show_families(page, requests)
        shown = [x for x, _ in outline_rows(page) if not x.startswith("ctx:")]
        page.focus(".radar-add-input")
        page.keyboard.press("Tab")                    # the list's one Tab stop: the row active before the reload
        assert page.evaluate(ACTIVE_ROW_JS) == "t-driftline-rider"
        page.keyboard.press("Home")
        seen = [page.evaluate(ACTIVE_ROW_JS)]
        for _ in range(len(shown) - 1):
            page.keyboard.press("ArrowDown")
            seen.append(page.evaluate(ACTIVE_ROW_JS))
        assert seen == shown, seen
        assert page.locator('.radar-text[tabindex="0"]').count() == 1
        for _ in range(len(shown) - 1):
            page.keyboard.press("ArrowUp")
        assert page.evaluate(ACTIVE_ROW_JS) == shown[0]
        page.keyboard.press("End")
        assert page.evaluate(ACTIVE_ROW_JS) == shown[-1]
        row(page, "t-deep-a").locator(".radar-text").focus()
        page.keyboard.press(".")
        page.wait_for_selector(".menu .menu-item")
        labels = page.locator(".menu .menu-label").all_inner_texts()
        assert labels == ["Mark done", "Add update", "Edit due date", "Edit waiting on", "Drop", "Open record",
                          "Task details", "Jump to note"], labels
        page.keyboard.press("Escape")
        page.keyboard.press("d")
        page.wait_for_selector(".datepicker")
        page.keyboard.press("Escape")
        page.keyboard.press("w")
        page.wait_for_selector(".people-pop")
        page.keyboard.press("Escape")
        assert page.locator(".popover").count() == 0 and page.evaluate(ACTIVE_ROW_JS) == "t-deep-a"
        before = count(requests, "GET", "/api/radar")
        page.evaluate("async () => (await import('/static/js/state.js')).emit('tasks-changed')")
        requests.wait_for("GET", "/api/radar", count=before + 1)
        page.wait_for_timeout(100)
        assert page.evaluate(ACTIVE_ROW_JS) == "t-deep-a"
        page.keyboard.press("Delete")
        assert requests.wait_for("POST", "/api/tasks/t-deep-a/status")[0]["body"] == {"status": "dropped"}
        page.wait_for_function("!document.querySelector('.radar-row[data-id=\"t-deep-a\"]')")
        assert page.evaluate(ACTIVE_ROW_JS) == "t-deep-b"
        page.keyboard.press("x")              # t-deep-b ranked its family: the family moves after t-ctx-a's (Nov 4)
        assert requests.wait_for("POST", "/api/tasks/t-deep-b/status")[0]["body"] == {"status": "done"}
        page.wait_for_function("!document.querySelector('.radar-row[data-id=\"t-deep-b\"]')")
        assert outline_rows(page)[5:11] == [("ctx:t-ctx-parent", 0), ("t-ctx-a", 1), ("t-ctx-b", 1), ("t-deep-top", 0),
                                            ("t-deep-mid", 1), ("t-deep-side", 1)], outline_rows(page)
        assert page.evaluate(ACTIVE_ROW_JS) == "t-deep-side"
        page.fill(".radar-add-input", "Call AP about the held invoice due:fri")
        page.press(".radar-add-input", "Enter")
        new_id = requests.wait_for("POST", "/api/tasks/quick")[0]["response"]["id"]
        page.wait_for_selector(f'.radar-outline .radar-row.flash[data-id="{new_id}"]')
        row(page, "t-deep-side").locator(".radar-text").focus()
        page.keyboard.press("Enter")
        wait_hash(page, "#/day/2026-11-02")
        page.wait_for_function("(window.__ed.log || []).some(e => e[0] === 'focusBlock' && e[1] === 't-deep-side')")
        clean(errors)


def t_by_task_asof(hz):
    """As of a past day the outline follows the As of rules (rows shown open, boxes disabled, the as-of hint); a parent
    closed by the end of that day is a context row; "Closed that day" stays a flat group after the outline, with its
    "in:" lines."""
    with opened(hz, "#/day/2026-10-28", settings={"radar_mode": "task"}) as (page, errors, requests):
        ready(page)
        add_block(requests, "t-sub-po", "2026-10-28", "t-quillstream-form", 1, "[ ] Confirm the PO number with AP")
        add_block(requests, "t-asof-sub", "2026-10-28", "t-quillstream-form", 2, "[x] Ask Caleb for the signed quote")
        add_block(requests, "t-asof-child", "2026-10-27", "t-kestrelware-call", 1, "[ ] Send the call agenda to Bram")
        page.click(".radar-asof .tab >> text=As of Oct 28, 2026")
        page.wait_for_selector('.radar-row.is-asof[data-id="t-asof-child"]')
        assert outline_rows(page) == [
            ("t-driftline-rider", 0), ("t-quillstream-form", 0), ("t-sub-po", 1), ("t-cinderpath-notice", 0),
            ("t-aldertree-baa", 0), ("t-tracker-cleanup", 0), ("t-driftline-orgs", 0), ("t-card-receipts", 0),
            ("ctx:t-kestrelware-call", 0), ("t-asof-child", 1), ("t-quillstream-scope", 0)], outline_rows(page)
        rules = page.evaluate("""() => Array.from(document.querySelectorAll('.radar-outline .radar-row')).map((r) =>
            [r.classList.contains('is-asof'), r.querySelector('.radar-check').disabled, r.querySelector('.radar-check').checked,
             r.querySelector('.radar-text').getAttribute('aria-describedby')])""")
        assert {tuple(x) for x in rules} == {(True, True, False, "radar-keys-asof")}, rules
        assert row(page, "t-quillstream-scope").locator(".radar-closed").inner_text() == "Done Oct 30"
        ctx = page.locator('.radar-context[data-context-id="t-kestrelware-call"]')
        assert ctx.locator(".radar-context-text").inner_text() == "Book the Kestrelware renewal call"
        assert ctx.locator(".radar-closed").inner_text() == "Done Oct 28"
        assert group_titles(page) == ["Closed that day 2 tasks"], group_titles(page)
        after = page.evaluate("""() => { const o = document.querySelector('.radar-outline'), g = document.querySelector('.radar-group.is-closed');
            return [Boolean(o.compareDocumentPosition(g) & Node.DOCUMENT_POSITION_FOLLOWING), g.querySelectorAll('.radar-sub, .radar-context').length,
                    Array.from(g.querySelectorAll('li.radar-row')).map((r) => r.dataset.id).sort()]; }""")
        assert after == [True, 0, ["t-asof-sub", "t-kestrelware-call"]], after
        closed = page.locator('.radar-group.is-closed .radar-row[data-id="t-asof-sub"]')
        assert closed.locator(".radar-parent").inner_text() == "in: Send revised order form to the rep"
        assert closed.locator(".radar-check").is_checked() and closed.locator(".radar-check").is_disabled()
        writes = len(requests.find("POST", "/api/tasks/*"))
        row(page, "t-sub-po").locator(".radar-text").focus()
        page.keyboard.press("Space")
        page.wait_for_selector(".toast >> text=Switch to Now to check off or drop tasks.")
        assert len(requests.find("POST", "/api/tasks/*")) == writes
        clean(errors)


def t_by_task_old_server(hz):
    """An older server whose tasks have parent_task but no ancestors or outline still draws a sensible outline: each
    task under its parent, a listed parent under its own parent, a closed parent as a context row (its status is not
    known, so no "Done"), and siblings in the server's order."""
    import fe_mocks

    def old_radar(req):
        answer = fe_mocks.h_radar(req)
        for t in answer["tasks"] + answer["closed"]:
            t.pop("ancestors", None)
            t.pop("outline", None)
        return answer

    with opened(hz, settings={"radar_mode": "task"}, overrides={"GET /api/radar": old_radar}) as (page, errors, requests):
        ready(page)
        show_families(page, requests)
        tasks = requests.last("GET", "/api/radar")["response"]["tasks"]
        assert not [t for t in tasks if "ancestors" in t or "outline" in t]
        expected = list(FAMILIES)
        i = expected.index(("t-deep-a", 2))
        expected[i:i + 2] = [("t-deep-b", 2), ("t-deep-a", 2)]     # the server's order: the overdue one first
        assert outline_rows(page) == expected, outline_rows(page)
        ctx = page.locator('.radar-context[data-context-id="t-ctx-parent"]')
        assert ctx.locator(".radar-context-text").inner_text() == "Plan the Driftline true-up"
        assert ctx.locator(".radar-closed").count() == 0
        assert page.locator(".radar-outline .radar-parent").count() == 0
        clean(errors)


# Color helpers for the look checks, put inside a page function: parse a computed color (rgb(), rgba(), or
# color(srgb r g b / a), the form Chromium gives a color-mix(in srgb, ...) result, a channel written none as 0), WCAG
# contrast, the opaque fill behind an element (its own fill and its ancestors', composited from the page down), a
# token's color in the Radar, and hex.
COLOR_JS = r"""
  const parse = (c) => {
    let m = /^rgba?\(([^)]*)\)$/.exec(c || '');
    if (m) { const p = m[1].split(/[\s,\/]+/).filter(Boolean).map(parseFloat); return {r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1}; }
    m = /^color\(srgb ([^)]*)\)$/.exec(c || '');
    if (!m) return null;
    const p = m[1].split(/[\s\/]+/).filter(Boolean).map((s) => (s === 'none' ? 0 : parseFloat(s)));
    return p.length < 3 || p.some(Number.isNaN) ? null : {r: p[0] * 255, g: p[1] * 255, b: p[2] * 255, a: p.length > 3 ? p[3] : 1}; };
  const lum = ({r, g, b}) => { const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b); };
  const blend = (fg, bg) => ({r: fg.r * fg.a + bg.r * (1 - fg.a), g: fg.g * fg.a + bg.g * (1 - fg.a), b: fg.b * fg.a + bg.b * (1 - fg.a), a: 1});
  const ratio = (a, b) => { const x = lum(a), y = lum(b); return Math.round((Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05) * 100) / 100; };
  const fillOf = (el) => { const chain = []; for (let e = el; e; e = e.parentElement) chain.push(e);
    let bg = {r: 255, g: 255, b: 255, a: 1};
    for (const e of chain.reverse()) { const c = parse(getComputedStyle(e).backgroundColor); if (c && c.a > 0) bg = blend(c, bg); }
    return bg; };
  const token = (name) => { const s = document.createElement('span'); s.style.color = `var(${name})`; document.getElementById('radar').append(s);
    const c = getComputedStyle(s).color; s.remove(); return c; };
  const hex = (c) => '#' + [c.r, c.g, c.b].map((v) => Math.round(v).toString(16).padStart(2, '0')).join('').toUpperCase();
"""

# The Radar's own colors (day.css), as computed: the cards' outline, the card, the tray under a family's subtasks.
RADAR_TOKENS = {
    "light": {"edge": "rgb(183, 194, 209)", "surface": "rgb(255, 255, 255)", "tray": "rgb(241, 245, 249)"},
    "dark": {"edge": "rgb(68, 83, 104)", "surface": "rgb(30, 41, 59)", "tray": "rgb(22, 31, 50)"},
}


def rgb_hex(rgb):
    """ "rgb(241, 245, 249)" as "#F1F5F9"."""
    return "#" + "".join(f"{int(v):02X}" for v in rgb[rgb.index("(") + 1:-1].split(","))


# The top-level items of the By task outline with add_families that hold subtasks (the families), in the order shown.
FAMILY_TOPS = [x for i, (x, depth) in enumerate(FAMILIES) if depth == 0 and i + 1 < len(FAMILIES) and FAMILIES[i + 1][1] == 1]

# The By task outline's look: each top-level item (its id, whether it holds subtasks, its border on each side, corner
# radius, fill, the weight of its heading text, and its tray's fill), and each guide inside a tray (a sub-list in a
# sub-list: its stroke and its contrast against the fill behind it).
CARDS_JS = "() => {" + COLOR_JS + r"""
  const items = Array.from(document.querySelectorAll('.radar-outline > .radar-node')).map((li) => {
    const cs = getComputedStyle(li), first = li.firstElementChild, sub = li.querySelector(':scope > .radar-sub');
    const head = first.querySelector('.radar-text, .radar-context-text');
    return {id: first.dataset.id || `ctx:${first.dataset.contextId}`, family: Boolean(sub),
            border: ['Top', 'Right', 'Bottom', 'Left'].map((s) => `${cs[`border${s}Width`]} ${cs[`border${s}Style`]} ${cs[`border${s}Color`]}`),
            radius: cs.borderRadius, fill: cs.backgroundColor, weight: getComputedStyle(head).fontWeight,
            tray: sub ? getComputedStyle(sub).backgroundColor : null};
  });
  const guides = Array.from(document.querySelectorAll('.radar-outline .radar-sub .radar-sub')).map((ul) => {
    const cs = getComputedStyle(ul), behind = fillOf(ul);
    return {stroke: `${cs.borderLeftWidth} ${cs.borderLeftStyle}`, color: cs.borderLeftColor, behind: hex(behind),
            ratio: ratio(parse(cs.borderLeftColor), behind)};
  });
  return {items, guides};
}"""


def t_by_task_shots(hz):
    """Light and dark By task view at the panel's normal width (380 px): subtask families and a closed parent. Each
    family is a card (a 1 px --edge outline, the --surface fill, 8 px corners) whose heading (its top task, or a closed
    parent's text) is semibold and whose subtasks sit in a tray of another fill (--tray); a task with nothing under it
    stays a plain row (no outline, no fill, regular weight). The guides inside a tray (second level and deeper) are at
    least 3:1 against it."""
    for theme in ("light", "dark"):
        tok = RADAR_TOKENS[theme]
        with opened(hz, theme=theme, settings={"radar_mode": "task"}) as (page, errors, requests):
            ready(page)
            show_families(page, requests)
            page.mouse.move(0, 0)
            assert abs(page.evaluate("document.getElementById('radar').getBoundingClientRect().width") - 380) < 1
            look = page.evaluate(CARDS_JS)
            cards = [x for x in look["items"] if x["family"]]
            assert [x["id"] for x in cards] == FAMILY_TOPS, (theme, cards)
            for x in cards:
                assert x["border"] == [f"1px solid {tok['edge']}"] * 4 and x["radius"] == "8px", (theme, x)
                assert x["fill"] == tok["surface"] and x["weight"] == "600", (theme, x)
                assert x["tray"] == tok["tray"] and x["tray"] != x["fill"], (theme, x)
            for x in look["items"]:
                if not x["family"]:
                    assert all(side.startswith("0px") for side in x["border"]), (theme, x)
                    assert x["fill"] == "rgba(0, 0, 0, 0)" and x["weight"] == "400", (theme, x)
            assert look["guides"], look
            for g in look["guides"]:
                assert g["stroke"] == "1px solid" and g["behind"] == rgb_hex(tok["tray"]) and g["ratio"] >= 3, (theme, g)
            shot(page, f"radar_by_task_{theme}.png")
            clean(errors)


def add_mark_subtasks(requests):
    """MARK_SUBTASKS under t-quillstream-form (Quillstream, Oct 28), and t-mark-plain under a task with no category (its "in:"
    line has no chip beside it), as another window wrote them: added in the check's own session, so the shared mock
    data stays as the other checks count on it."""
    for i, (bid, text) in enumerate(MARK_SUBTASKS.items(), 1):
        add_block(requests, bid, "2026-10-28", "t-quillstream-form", i, f"[ ] {text}")
    add_block(requests, "t-mark-top", "2026-11-02", None, 40, "[ ] Plan the team offsite")
    add_block(requests, "t-mark-plain", "2026-11-02", "t-mark-top", 1, "[ ] Book the room")


# Subtask texts that wrap to 1, 2 and 3 lines in a 380 px panel's group card.
MARK_SUBTASKS = {
    "t-mark-1": "Ask AP for the PO number",
    "t-mark-2": "Ask Caleb Nwosu to confirm in writing that the revised order form keeps annual invoicing",
    "t-mark-3": "Collect the countersigned order form and the updated quote, then file both in the FY27 Quillstream renewal folder",
}
MARK_LINES = {"t-mark-1": 1, "t-mark-2": 2, "t-mark-3": 3, "t-mark-plain": 1}

# Every task row in the Radar: its box, its "in:" link, the lines its text wraps to, its height, the --muted color in
# it, and every ::before and ::after on the row or inside it (the mark's pieces), each placed from its resolved top,
# left, width and height in its containing block (the nearest positioned element, from its padding edge). For each
# piece also what would keep it from showing although it is there: every element from its host (which clips its own
# ::before) up to the panel that clips its overflow, or its paint, on an axis where the piece reaches past that
# element's padding box; the piece's visibility; and its opacity times every ancestor's.
MARKS_JS = r"""() => {
  const cbOf = (el) => { for (let e = el; e; e = e.parentElement) if (getComputedStyle(e).position !== 'static') return e; return document.documentElement; };
  const radar = document.getElementById('radar');
  const desc = (e) => e.tagName.toLowerCase() + (String(e.className || '').trim() ? '.' + String(e.className).trim().replace(/\s+/g, '.') : '');
  const shown = (host, cs, box) => {
    const clipped = [];
    for (let e = host; e && e !== radar; e = e.parentElement) {
      const s = getComputedStyle(e);
      if (s.display === 'inline' || s.display === 'contents') continue;       // overflow does not apply
      const paint = /paint|strict|content/.test(s.contain), r = e.getBoundingClientRect();
      const left = r.left + e.clientLeft, top = r.top + e.clientTop;
      const outX = box.left < left - 0.5 || box.right > left + e.clientWidth + 0.5;
      const outY = box.top < top - 0.5 || box.bottom > top + e.clientHeight + 0.5;
      if (((paint || s.overflowX !== 'visible') && outX) || ((paint || s.overflowY !== 'visible') && outY))
        clipped.push(`${desc(e)}: overflow ${s.overflowX} ${s.overflowY}, contain ${s.contain}`);
    }
    let opacity = parseFloat(cs.opacity);
    for (let e = host; e; e = e.parentElement) opacity *= parseFloat(getComputedStyle(e).opacity);
    return {clipped, visibility: cs.visibility, opacity};
  };
  return Array.from(document.querySelectorAll('#radar .radar-row')).map((row) => {
    const pieces = [];
    for (const el of [row, ...row.querySelectorAll('*')]) {
      for (const which of ['::before', '::after']) {
        const cs = getComputedStyle(el, which);
        if (cs.content === 'none' || cs.content === 'normal' || cs.display === 'none') continue;
        const cb = cbOf(el), r = cb.getBoundingClientRect();
        const left = r.left + cb.clientLeft + parseFloat(cs.left), top = r.top + cb.clientTop + parseFloat(cs.top);
        const right = left + parseFloat(cs.width), bottom = top + parseFloat(cs.height);
        pieces.push({position: cs.position, content: cs.content, events: cs.pointerEvents, left, top, right, bottom,
                     bl: parseFloat(cs.borderLeftWidth), bb: parseFloat(cs.borderBottomWidth), style: [cs.borderLeftStyle, cs.borderBottomStyle],
                     color: cs.borderLeftColor, ...shown(el, cs, {left, top, right, bottom})});
      }
    }
    const range = document.createRange(); range.selectNodeContents(row.querySelector('.radar-text'));
    const lines = new Set(Array.from(range.getClientRects()).map((l) => Math.round(l.top))).size;
    const probe = document.createElement('span'); probe.style.color = 'var(--muted)'; row.append(probe);
    const muted = getComputedStyle(probe).color; probe.remove();
    const box = row.querySelector('.radar-check').getBoundingClientRect(), parent = row.querySelector('.radar-parent');
    const p = parent && parent.getBoundingClientRect();
    return {id: row.dataset.id, lines, height: row.getBoundingClientRect().height, muted, pieces,
            box: {left: box.left, right: box.right, bottom: box.bottom}, inLine: p && {left: p.left, middle: p.top + p.height / 2}};
  });
}"""


def mark_shown(piece):
    """A MARKS_JS piece draws: nothing clips it away, it is visible, and it and its ancestors are fully opaque."""
    return not piece["clipped"] and piece["visibility"] == "visible" and piece["opacity"] >= 0.999


def mark_problems(rows, where):
    """What is wrong with the corner marks in MARKS_JS rows: none on a row without an "in:" line; on a row with one, an
    L of decorative pieces (empty content, absolutely placed, no pointer events) that draws (mark_shown), in the row's
    --muted color, its 1.5 px stroke (Edge computes it as 1 px: it rounds border widths down to whole CSS pixels),
    starting at most 4 px under the box (inside its width), turning within 2 px of the "in:" line's middle, and ending
    before the "in:" text."""
    problems = []
    for r in rows:
        ps = r["pieces"]
        if not r["inLine"]:
            if ps:
                problems.append((where, r["id"], "a mark without an in: line", ps))
            continue
        if not ps:
            problems.append((where, r["id"], "no mark"))
            continue
        if not all(p["content"] == '""' and p["position"] == "absolute" and p["events"] == "none" for p in ps):
            problems.append((where, r["id"], "not decorative", ps))
        hidden = [{k: p[k] for k in ("clipped", "visibility", "opacity")} for p in ps if not mark_shown(p)]
        if hidden:
            problems.append((where, r["id"], "clipped or hidden", hidden))
        upright = min(ps, key=lambda p: p["left"])
        low = max(ps, key=lambda p: p["bottom"])
        box, line = r["box"], r["inLine"]
        got = {"start": round(min(p["top"] for p in ps) - box["bottom"], 2),
               "x": round(upright["left"] + upright["bl"] / 2, 2), "box": [round(box["left"], 2), round(box["right"], 2)],
               "turn": round(low["bottom"] - low["bb"] / 2 - line["middle"], 2),
               "end": round(line["left"] - max(p["right"] for p in ps), 2),
               "stroke": [upright["bl"], low["bb"]], "style": upright["style"][0], "color": upright["color"]}
        if not (0 <= got["start"] <= 4 and box["left"] <= got["x"] <= box["right"] and abs(got["turn"]) <= 2 and got["end"] > 0
                and all(1 <= w <= 1.5 for w in got["stroke"]) and got["style"] == "solid" and got["color"] == r["muted"]):
            problems.append((where, r["id"], got, r["muted"]))
    return problems


def open_radar_rows(page, width):
    """Wait for the day view and the Radar's rows; in a window under 1100 px, open the Radar's overlay first."""
    page.wait_for_selector(".day-title")
    if width < 1100:
        page.click(".radar-rail button")
        page.wait_for_function("document.getElementById('app').classList.contains('radar-open')")
    page.wait_for_selector(".radar-row")


def t_subtask_corner_mark(hz):
    """By date and By category, in the 380 px panel and in the narrow window's overlay: a subtask's corner mark is an L
    from just under its check box down the side of its text, however many lines that wraps to (1, 2, 3), into the
    middle of its "in:" line, ending before it, and nothing clips or hides it (mark_problems). It takes no room: with
    the marks hidden every row keeps its height and its lines. A row without "in:" has none."""
    for width in (1440, 800):
        for mode in ("date", "category"):
            with opened(hz, settings={"radar_mode": mode}, width=width, height=1000) as (page, errors, requests):
                open_radar_rows(page, width)
                add_mark_subtasks(requests)
                page.evaluate("async () => (await import('/static/js/state.js')).emit('tasks-changed')")
                page.wait_for_selector('.radar-row[data-id="t-mark-plain"]')
                page.mouse.move(0, 0)
                page.wait_for_timeout(200)
                where = f"{mode} {width}"
                rows = page.evaluate(MARKS_JS)
                assert {r["id"]: r["lines"] for r in rows if r["id"] in MARK_LINES} == MARK_LINES, (where, rows)
                assert {r["id"] for r in rows if r["inLine"]} >= set(MARK_LINES), where
                assert page.evaluate("document.getElementById('radar').getBoundingClientRect().width") == 380, where
                problems = mark_problems(rows, where)
                assert not problems, problems
                page.add_style_tag(content="#radar *::before, #radar *::after { display: none !important; }")
                page.wait_for_timeout(50)
                hidden = page.evaluate(MARKS_JS)
                assert all(not r["pieces"] for r in hidden), where
                moved = [(a["id"], a["height"], b["height"], a["lines"], b["lines"]) for a, b in zip(rows, hidden)
                         if a["id"] != b["id"] or abs(a["height"] - b["height"]) > 0.01 or a["lines"] != b["lines"]]
                assert len(rows) == len(hidden) and not moved, (where, moved)
                clean(errors)


# Each group card's header in the Radar: its group's key (its is-* class); its name (a category's link, else the
# title's first span) with color, contrast on the card, classes and the --cat-fg color it carries; its count's color,
# contrast, weight and numerals; its type, height and divider; and the colors of the tokens the headers use.
HEADERS_JS = "() => {" + COLOR_JS + r"""
  const tokens = {};
  for (const t of ['--text', '--muted', '--overdue-text', '--soon-text', '--waiting-text', '--border']) tokens[t] = token(t);
  const groups = Array.from(document.querySelectorAll('#radar .radar-group')).map((g) => {
    const title = g.querySelector('.radar-group-title'), ts = getComputedStyle(title);
    const link = title.querySelector('.radar-group-link'), name = link || title.firstElementChild;
    const count = title.querySelector('.radar-count'), card = fillOf(title), ns = getComputedStyle(name), cs = getComputedStyle(count);
    const dot = title.querySelector('.cat-dot');
    let catFg = null;
    if (link) {
      const s = document.createElement('span'); s.style.color = getComputedStyle(link).getPropertyValue('--cat-fg').trim() || 'transparent';
      title.append(s); catFg = getComputedStyle(s).color; s.remove();
    }
    return {key: Array.from(g.classList).find((c) => c.startsWith('is-')).slice(3), name: name.textContent, color: ns.color,
            ratio: ratio(parse(ns.color), card), link: link ? link.className : null, dot: dot ? dot.className : null, catFg,
            count: [cs.color, ratio(parse(cs.color), card), cs.fontWeight, cs.fontVariantNumeric],
            type: [ts.fontSize, ts.fontWeight, ts.minHeight], height: title.getBoundingClientRect().height,
            divider: `${ts.borderBottomWidth} ${ts.borderBottomStyle} ${ts.borderBottomColor}`};
  });
  return {tokens, groups};
}"""

# A title's color by its group's key; every other group (Next 7 days, Later, No date, No category, Closed that day)
# is --text, and a category's name takes its palette's --cat-fg.
GROUP_TITLE_COLOR = {"overdue": "--overdue-text", "today": "--soon-text", "waiting": "--waiting-text"}

CATEGORIES_JS = "async () => (await import('/static/js/state.js')).state.categories.map((c) => [c.name, c.color])"


def palette_class(color):
    """cat-0 to cat-9 for a category color; cat-0 for a missing or out-of-range one (as ui.js colorIndex)."""
    try:
        n = float(color)
    except (TypeError, ValueError):
        return "cat-0"
    return f"cat-{int(n)}" if n.is_integer() and 0 <= n <= 9 else "cat-0"


def header_problems(page, where):
    """The group headers' keys, and what is wrong with them: the Coming up strip's type (13 px, semibold), 28 px high
    with its 1 px --border divider; the title's color by its key, a category's name in its own --cat-fg (the name and
    the dot carry the same palette class); the count --muted (Overdue's --overdue-text) in regular tabular numerals;
    title and count at least 4.5:1 on the card."""
    got = page.evaluate(HEADERS_JS)
    tok, problems = got["tokens"], []
    cats = dict(page.evaluate(CATEGORIES_JS))
    for g in got["groups"]:
        want = {"type": ["13px", "600", "28px"], "divider": f"1px solid {tok['--border']}",
                "count": [tok["--overdue-text" if g["key"] == "overdue" else "--muted"], "400", "tabular-nums"]}
        have = {"type": g["type"], "divider": g["divider"], "count": [g["count"][0], g["count"][2], g["count"][3]]}
        if g["key"] == "category":
            cls = palette_class(cats.get(g["name"]))
            want.update(link=f"radar-group-link {cls}", dot=f"cat-dot {cls}", color=g["catFg"])
            have.update(link=g["link"], dot=g["dot"], color=g["color"])
        else:
            want.update(link=None, color=tok[GROUP_TITLE_COLOR.get(g["key"], "--text")])
            have.update(link=g["link"], color=g["color"])
        if have != want or g["height"] < 28 or g["ratio"] < 4.5 or g["count"][1] < 4.5:
            problems.append((where, g["key"], g["name"], have, want, g["height"], g["ratio"], g["count"][1]))
    return [g["key"] for g in got["groups"]], problems


def t_radar_group_headers(hz):
    """By date and By category (and Closed that day, as of a past day), light and dark: each group is a card headed like
    the Coming up strip (header_problems). Overdue red, Today amber, Waiting on indigo, a category's name in its own
    palette color, the rest --text. A category whose color is missing or out of range takes palette 0 on its dot and
    its name alike. A hovered category name turns --text and underlined, still at least 4.5:1."""
    for theme in ("light", "dark"):
        with opened(hz, theme=theme) as (page, errors, requests):
            ready(page)
            keys, problems = header_problems(page, f"{theme} date")
            assert keys == ["overdue", "today", "next7", "later", "nodate", "waiting"] and not problems, (keys, problems)
            page.click(".radar-tabs .tab >> text=By category")
            add_block(requests, "t-no-cat", "2026-11-02", None, 41, "[ ] Water the office plants")
            page.evaluate("async () => (await import('/static/js/state.js')).emit('tasks-changed')")
            page.wait_for_selector('.radar-group.is-none .radar-row[data-id="t-no-cat"]')
            keys, problems = header_problems(page, f"{theme} category")
            assert keys.count("category") >= 8 and keys[-1] == "none" and not problems, (keys, problems)
            # out-of-range colors: palette 0 for the dot and the name alike
            colors = {c["id"]: c["color"] for c in requests.db["categories"]}
            odd = [cid for cid in (1, 2, 3) if colors[cid] != 0]
            assert len(odd) >= 2, colors
            for cid, color in zip(odd, (12, -1, "teal")):
                next(c for c in requests.db["categories"] if c["id"] == cid)["color"] = color
            page.evaluate("document.querySelector('.radar-group-title').dataset.old = '1'")
            page.evaluate("async () => (await import('/static/js/state.js')).refreshCategories()")
            page.wait_for_function("!document.querySelector('.radar-group-title').dataset.old")      # drawn again
            keys, problems = header_problems(page, f"{theme} category, odd colors")
            classes = page.evaluate("(ids) => ids.map((id) => { const a = document.querySelector(`.radar-group-link[href=\"#/category/${id}\"]`);"
                                    " return [a.className, a.parentElement.querySelector('.cat-dot').className]; })", odd)
            assert not problems and classes == [["radar-group-link cat-0", "cat-dot cat-0"]] * len(odd), (problems, classes)
            # hover: --text and underlined, still AA
            link = page.locator(".radar-group-link").first
            before = link.evaluate("(a) => getComputedStyle(a).color")
            link.hover()
            page.wait_for_timeout(250)
            hover = link.evaluate("(a) => { " + COLOR_JS + " const cs = getComputedStyle(a); return [cs.color, cs.textDecorationLine, "
                                  "ratio(parse(cs.color), fillOf(a)), token('--text')]; }")
            assert hover[0] != before and hover[0] == hover[3] and hover[1] == "underline" and hover[2] >= 4.5, (theme, before, hover)
            clean(errors)
        with opened(hz, "#/day/2026-10-28", theme=theme) as (page, errors, requests):
            ready(page)
            page.click(".radar-asof .tab >> text=As of Oct 28, 2026")
            page.wait_for_selector(".radar-group.is-closed")
            keys, problems = header_problems(page, f"{theme} as of")
            assert keys[-1] == "closed" and not problems, (keys, problems)
            clean(errors)


# The contrast audit of the pages (fe_test_pages), over the Radar.
RADAR_AUDIT_JS = CONTRAST_AUDIT_JS.replace("[document.querySelector('#main'), document.getElementById('overlays')]",
                                           "[document.getElementById('radar')]")
assert RADAR_AUDIT_JS != CONTRAST_AUDIT_JS, "the contrast audit's roots changed; update the replacement"

# The opaque fills behind the Radar's task text, as hex: what the audit measured that text against.
TEXT_FILLS_JS = "() => {" + COLOR_JS + r"""
  return Array.from(new Set(Array.from(document.querySelectorAll('#radar .radar-text')).map((a) => hex(fillOf(a))))).sort();
}"""

# Lines of text put in the Radar for the audit to catch, then taken out (on = false): dark text on dark
# color-mix(in srgb, ...) fills (computed as color(srgb r g b) and color(srgb r g b / a)), light text on a fill with a
# channel written none (painted as 0, so cyan), and a line on an oklab() fill, which the audit cannot read and reports.
AUDIT_PROBES_JS = r"""(on) => {
  document.querySelectorAll('.audit-probe').forEach((p) => p.remove());
  if (!on) return;
  for (const [bg, color, text] of [['color-mix(in srgb, #0F172A 92%, #FFFFFF)', '#334155', 'probe on an opaque mix'],
                                   ['color-mix(in srgb, #0F172A 92%, transparent)', '#334155', 'probe on a see-through mix'],
                                   ['color(srgb none 0.95 0.95)', '#E2E8F0', 'probe on a missing channel'],
                                   ['color-mix(in oklab, #0F172A 92%, #FFFFFF)', '#334155', 'probe on an oklab mix']]) {
    const d = document.createElement('div'); d.className = 'audit-probe'; d.style.background = bg; d.style.color = color;
    d.textContent = text; document.querySelector('.radar-groups').append(d);
  }
}"""


def t_radar_contrast(hz):
    """No text below WCAG AA inside the Radar: its three tabs in light and dark, as drawn, with a subtask hovered, and
    with a row focused from the keyboard; and By task as of a past day. The audit reads every fill (rgb() and the
    color(srgb ...) Chromium gives a color-mix(in srgb, ...), a channel written none as 0) and reports one it cannot
    read (an oklab() mix), and the task text it measured sat on the cards (in By task also on the trays)."""
    problems = []
    for theme in ("light", "dark"):
        tok = RADAR_TOKENS[theme]
        for mode in ("date", "category", "task"):
            with opened(hz, theme=theme, settings={"radar_mode": mode}, height=1400) as (page, errors, requests):
                ready(page)
                show_families(page, requests)
                page.mouse.move(0, 0)
                page.wait_for_timeout(200)
                fills = page.evaluate(TEXT_FILLS_JS)
                want = {rgb_hex(tok["surface"])} | ({rgb_hex(tok["tray"])} if mode == "task" else set())
                assert want <= set(fills), (theme, mode, fills)
                if mode == "date":
                    # the audit reads color(srgb ...) fills, with and without alpha and with a channel written none,
                    # and reports a fill it cannot read
                    page.evaluate(AUDIT_PROBES_JS, True)
                    audit = page.evaluate(RADAR_AUDIT_JS)
                    page.evaluate(AUDIT_PROBES_JS, False)
                    caught = {p.split('"')[1] for p in audit if '"probe on' in p}
                    unread = [p for p in audit if p.startswith("unparsed oklab(") and p.endswith(" on .audit-probe")]
                    assert {"probe on an opaque mix", "probe on a see-through mix", "probe on a missing channel"} <= caught and len(unread) == 1, (
                        theme, audit)
                problems += [f"{theme} {mode}: {p}" for p in page.evaluate(RADAR_AUDIT_JS)]
                row(page, "t-deep-a").hover()
                page.wait_for_timeout(250)
                problems += [f"{theme} {mode} hovered: {p}" for p in page.evaluate(RADAR_AUDIT_JS)]
                page.mouse.move(0, 0)
                page.locator("#radar .radar-text").first.focus()
                page.keyboard.press("ArrowDown")              # by key, so the row draws its focus ring
                page.wait_for_timeout(250)
                assert page.evaluate("!!document.querySelector('#radar .radar-text:focus-visible')"), (theme, mode)
                problems += [f"{theme} {mode} focused: {p}" for p in page.evaluate(RADAR_AUDIT_JS)]
                clean(errors)
        with opened(hz, "#/day/2026-10-28", theme=theme, settings={"radar_mode": "task"}) as (page, errors, requests):
            ready(page)
            add_block(requests, "t-sub-po", "2026-10-28", "t-quillstream-form", 1, "[ ] Confirm the PO number with AP")
            add_block(requests, "t-asof-sub", "2026-10-28", "t-quillstream-form", 2, "[x] Ask Caleb for the signed quote")
            page.click(".radar-asof .tab >> text=As of Oct 28, 2026")
            page.wait_for_selector('.radar-row.is-asof[data-id="t-sub-po"]')
            page.mouse.move(0, 0)
            page.wait_for_timeout(200)
            assert {rgb_hex(tok["surface"]), rgb_hex(tok["tray"])} <= set(page.evaluate(TEXT_FILLS_JS)), theme
            problems += [f"{theme} as of: {p}" for p in page.evaluate(RADAR_AUDIT_JS)]
            clean(errors)
    assert not problems, "; ".join(problems[:8])


# Forced colors (a Windows contrast theme): the panel's fill, each family card's border, each first-level subtask's
# guide (a left border on its item or on its list), and each group card's border.
FORCED_JS = r"""() => {
  const side = (cs, s) => [cs[`border${s}Width`], cs[`border${s}Style`], cs[`border${s}Color`]];
  const cards = Array.from(document.querySelectorAll('.radar-outline > .radar-node')).filter((li) => li.querySelector(':scope > .radar-sub'))
    .map((li) => ['Top', 'Right', 'Bottom', 'Left'].map((s) => side(getComputedStyle(li), s)));
  const guides = Array.from(document.querySelectorAll('.radar-outline > .radar-node > .radar-sub > .radar-node')).map((li) => {
    for (const el of [li, li.parentElement]) { const g = side(getComputedStyle(el), 'Left'); if (parseFloat(g[0]) >= 1 && g[1] !== 'none') return g; }
    return null; });
  const groups = Array.from(document.querySelectorAll('#radar .radar-group')).map((g) => ['Top', 'Bottom'].map((s) => side(getComputedStyle(g), s)));
  return {canvas: getComputedStyle(document.getElementById('radar')).backgroundColor, cards, guides, groups};
}"""


def t_radar_forced_colors(hz):
    """With forced colors (a Windows contrast theme drops fills and keeps borders), light and dark: each family card
    keeps its 1 px border, each first-level subtask gets a guide (the tray's fill is gone), group cards keep their
    borders, and a subtask's corner mark stays visible (solid, not clipped or hidden: mark_shown), all in a color
    other than the panel's."""
    for theme in ("light", "dark"):
        with opened(hz, theme=theme, settings={"radar_mode": "task"}) as (page, errors, requests):
            page.emulate_media(forced_colors="active")
            ready(page)
            show_families(page, requests)
            got = page.evaluate(FORCED_JS)
            canvas = got["canvas"]
            assert len(got["cards"]) == len(FAMILY_TOPS), (theme, got)
            for card in got["cards"]:
                assert all(w == "1px" and s == "solid" and c != canvas for w, s, c in card), (theme, card, canvas)
            assert got["guides"] and all(g and g[2] != canvas for g in got["guides"]), (theme, got["guides"], canvas)
            page.click(".radar-tabs .tab >> text=By date")
            page.wait_for_selector(".radar-group")
            got = page.evaluate(FORCED_JS)
            for group in got["groups"]:
                assert all(w == "1px" and s == "solid" and c != canvas for w, s, c in group), (theme, group, canvas)
            rows = page.evaluate(MARKS_JS)
            marked = [r for r in rows if r["inLine"]]
            assert len(marked) >= 5, rows
            for r in marked:
                assert r["pieces"] and all(p["bl"] >= 1 and p["style"][0] == "solid" and p["color"] != canvas and mark_shown(p)
                                           for p in r["pieces"]), (theme, r["id"], r["pieces"], canvas)
            clean(errors)


def add_mid_family(requests, middle):
    """A family with a task in the middle: t-mid-top > t-mid-quotes (body middle) > t-mid-leaf, and t-mid-side under
    t-mid-top after t-mid-quotes, as another window wrote them."""
    add_block(requests, "t-mid-top", "2026-11-02", None, 30, "[ ] Plan the @Mossgate renewal")
    add_block(requests, "t-mid-quotes", "2026-11-02", "t-mid-top", 1, middle)
    add_block(requests, "t-mid-leaf", "2026-11-02", "t-mid-quotes", 1, "[ ] Ask Meridian for the 3-year quote")
    add_block(requests, "t-mid-side", "2026-11-02", "t-mid-top", 2, "[ ] Check the cap")


# add_mid_family with the middle task closed: a context row at its own level, before its sibling, its subtask under it
MID_FAMILY = [("t-mid-top", 0), ("ctx:t-mid-quotes", 1), ("t-mid-leaf", 2), ("t-mid-side", 1)]


def mid_rows(page):
    return [x for x in outline_rows(page) if x[0].replace("ctx:", "").startswith("t-mid-")]


def t_by_task_closed_middle(hz):
    """A closed task in the middle of a family (an open subtask under it, an open sibling after it) keeps its place in
    By task: a context row at its own level, before its sibling (note order), with its subtask under it and "Dropped
    Nov 2". Marking such a task done there gives the same outline ("Done Nov 3"), and focus goes to its subtask, the
    row that was below it."""
    with opened(hz, settings={"radar_mode": "task"}) as (page, errors, requests):
        ready(page)
        add_mid_family(requests, "[-] Get the quotes")
        page.evaluate("async () => (await import('/static/js/state.js')).emit('tasks-changed')")
        page.wait_for_selector('.radar-row[data-id="t-mid-leaf"]')
        assert mid_rows(page) == MID_FAMILY, outline_rows(page)
        ctx = page.locator('.radar-context[data-context-id="t-mid-quotes"]')
        assert ctx.locator(".radar-context-text").inner_text() == "Get the quotes"
        assert ctx.locator(".radar-closed").inner_text() == "Dropped Nov 2"
        clean(errors)
    with opened(hz, settings={"radar_mode": "task"}) as (page, errors, requests):
        ready(page)
        add_mid_family(requests, "[ ] Get the quotes")
        page.evaluate("async () => (await import('/static/js/state.js')).emit('tasks-changed')")
        page.wait_for_selector('.radar-row[data-id="t-mid-leaf"]')
        assert mid_rows(page) == [("t-mid-top", 0), ("t-mid-quotes", 1), ("t-mid-leaf", 2), ("t-mid-side", 1)], outline_rows(page)
        row(page, "t-mid-quotes").locator(".radar-text").focus()
        page.keyboard.press("Space")
        assert requests.wait_for("POST", "/api/tasks/t-mid-quotes/status")[0]["body"] == {"status": "done"}
        page.wait_for_selector('.radar-context[data-context-id="t-mid-quotes"]')
        assert mid_rows(page) == MID_FAMILY, outline_rows(page)
        assert page.locator('.radar-context[data-context-id="t-mid-quotes"] .radar-closed').inner_text() == "Done Nov 3"
        page.wait_for_function("document.activeElement && document.activeElement.classList.contains('radar-text')")
        assert page.evaluate(ACTIVE_ROW_JS) == "t-mid-leaf"
        clean(errors)


# By category rows in the order shown: (task id, the name of the group it is listed in)
LISTINGS_JS = """() => Array.from(document.querySelectorAll('#radar .radar-text')).map((a) => {
  const t = a.closest('.radar-group').querySelector('.radar-group-title');
  return [a.closest('.radar-row').dataset.id, (t.querySelector('.radar-group-link') || t.firstElementChild).textContent]; })"""

# The focused row: [task id, its index among the rows, its group's name]
FOCUS_PLACE_JS = """(() => { const a = document.activeElement, i = Array.from(document.querySelectorAll('#radar .radar-text')).indexOf(a);
  if (i < 0) return null; const t = a.closest('.radar-group').querySelector('.radar-group-title');
  return [a.closest('.radar-row').dataset.id, i, (t.querySelector('.radar-group-link') || t.firstElementChild).textContent]; })()"""

SCROLL_JS = "document.getElementById('radar').scrollTop"


def t_by_category_focus_stays_in_group(hz):
    """By category lists a task under each of its categories. Closing the row right above a task's second listing
    (Space, or a click on its box) moves focus to that listing, the row that took the closed one's place, not to the
    task's first listing in another group higher up, and the list does not scroll; a reload keeps focus on the
    listing it is on."""
    for how in ("Space", "click"):
        with opened(hz, settings={"radar_mode": "category"}, height=700) as (page, errors, requests):
            ready(page)
            add_block(requests, "t-two-cats", "2026-11-02", None, 30, "[ ] Compare @Driftline and @Kestrelware renewal dates")
            page.evaluate("async () => (await import('/static/js/state.js')).emit('tasks-changed')")
            page.wait_for_selector('.radar-row[data-id="t-two-cats"]')
            listed = [tuple(x) for x in page.evaluate(LISTINGS_JS)]
            where = [i for i, (rid, _) in enumerate(listed) if rid == "t-two-cats"]
            assert [listed[i][1] for i in where] == ["Driftline", "Kestrelware"], listed
            at = where[1] - 1
            closing = listed[at][0]
            assert listed[at][1] == "Kestrelware" and closing != "t-two-cats", listed
            link = page.locator("#radar .radar-text").nth(at)
            link.evaluate("(a) => a.closest('.radar-row').scrollIntoView({ block: 'end' })")
            link.focus()
            scroll = page.evaluate(SCROLL_JS)
            # the Driftline listing is out of view above, and the list can lose a row without its scroll moving
            setup = page.evaluate("""(i) => { const p = document.getElementById('radar');
                const r = document.querySelectorAll('#radar .radar-text')[i].closest('.radar-row').getBoundingClientRect();
                return [r.bottom <= document.querySelector('.radar-top').getBoundingClientRect().bottom,
                        p.scrollHeight - p.clientHeight - p.scrollTop > 100]; }""", where[0])
            assert setup == [True, True], setup
            before = count(requests, "GET", "/api/radar")
            if how == "click":
                row(page, closing).locator(".radar-check").click()
            else:
                page.keyboard.press("Space")
            requests.wait_for("GET", "/api/radar", count=before + 1)
            page.wait_for_function("(id) => !document.querySelector(`.radar-row[data-id=\"${id}\"]`)", arg=closing)
            assert page.evaluate(FOCUS_PLACE_JS) == ["t-two-cats", at, "Kestrelware"], (how, page.evaluate(FOCUS_PLACE_JS))
            assert page.evaluate(SCROLL_JS) == scroll, (how, scroll, page.evaluate(SCROLL_JS))
            before = count(requests, "GET", "/api/radar")
            page.evaluate("async () => (await import('/static/js/state.js')).emit('tasks-changed')")
            requests.wait_for("GET", "/api/radar", count=before + 1)
            page.wait_for_timeout(100)
            assert page.evaluate(FOCUS_PLACE_JS) == ["t-two-cats", at, "Kestrelware"], (how, page.evaluate(FOCUS_PLACE_JS))
            clean(errors)


# True when the task's row is in view below the panel's sticky header (.radar-top), not under it or below the panel.
CLEAR_JS = """(id) => { const r = document.querySelector(`#radar .radar-row[data-id="${id}"]`).getBoundingClientRect();
  const head = document.querySelector('.radar-top').getBoundingClientRect(), panel = document.getElementById('radar').getBoundingClientRect();
  return r.top >= head.bottom - 0.5 && r.bottom <= panel.bottom + 0.5; }"""


def rows_hidden_by_keys(page):
    """End, then Up to the first row and Down back to the last: the (key, task) moves that left the focused row under
    the header or out of view."""
    n = page.locator("#radar .radar-text").count()
    page.locator("#radar .radar-text").first.focus()
    page.keyboard.press("End")
    hidden = []
    for key in ["ArrowUp"] * (n - 1) + ["ArrowDown"] * (n - 1):
        page.keyboard.press(key)
        rid = page.evaluate(ACTIVE_ROW_JS)
        if not page.evaluate(CLEAR_JS, rid):
            hidden.append((key, rid))
    return hidden


def t_radar_rows_clear_the_header(hz):
    """The panel scrolls under its sticky header (.radar-top). A row brought into view never ends up under it: by the
    row keys (also As of a past day, whose header is taller, and in the narrow overlay), by focus following a task that
    moved up after a reload, and by a quick add's flash. Home also shows the top of the list. Focus moving to the
    header's own controls (the add input, a tab) never scrolls the list."""
    with opened(hz, settings={"radar_mode": "task"}, height=600) as (page, errors, requests):
        ready(page)
        show_families(page, requests)
        assert page.evaluate("(() => { const p = document.getElementById('radar'); return p.scrollHeight > 2 * p.clientHeight; })()")
        hidden = rows_hidden_by_keys(page)
        assert hidden == [], hidden
        page.keyboard.press("Home")
        home = [page.evaluate(SCROLL_JS), page.evaluate(CLEAR_JS, page.evaluate(ACTIVE_ROW_JS))]
        assert home == [0, True], home
        # D, then Today, on a subtask near the end: its family moves up, and focus follows it into view
        page.keyboard.press("End")
        row(page, "t-long-child").locator(".radar-text").focus()
        index = page.evaluate("Array.from(document.querySelectorAll('#radar .radar-text')).indexOf(document.activeElement)")
        page.keyboard.press("d")
        page.wait_for_selector(".datepicker")
        page.click(".datepicker .dp-quick button >> text=Today")
        assert requests.wait_for("POST", "/api/tasks/t-long-child/due")[0]["body"] == {"due": "2026-11-03"}
        page.wait_for_function("(i) => Array.from(document.querySelectorAll('#radar .radar-text')).indexOf(document.activeElement) < i - 5",
                               arg=index)
        assert page.evaluate(ACTIVE_ROW_JS) == "t-long-child" and page.evaluate(CLEAR_JS, "t-long-child")
        # a quick add's row flashes below the header
        page.evaluate("document.getElementById('radar').scrollTop = 100000")
        page.fill(".radar-add-input", "Ask Amara about the cap due:2026-10-20")
        page.press(".radar-add-input", "Enter")
        new_id = requests.wait_for("POST", "/api/tasks/quick")[0]["response"]["id"]
        page.wait_for_selector(f'.radar-outline .radar-row.flash[data-id="{new_id}"]')
        assert page.evaluate(CLEAR_JS, new_id)
        # Shift+Tab from a row to the add input, and a click on the active tab, leave the list where it is
        page.evaluate("document.getElementById('radar').scrollTop = 400")
        page.evaluate("""() => { const head = document.querySelector('.radar-top').getBoundingClientRect().bottom;
            Array.from(document.querySelectorAll('#radar .radar-text')).find((a) => a.getBoundingClientRect().top > head + 40)
              .focus({ preventScroll: true }); }""")
        page.keyboard.press("Shift+Tab")
        assert page.evaluate("document.activeElement.classList.contains('radar-add-input')")
        page.click(".radar-tabs .tab.active")
        page.wait_for_timeout(100)
        assert page.evaluate(SCROLL_JS) == 400, page.evaluate(SCROLL_JS)
        clean(errors)
    with opened(hz, "#/day/2026-10-28", settings={"radar_mode": "task"}, height=500) as (page, errors, requests):
        ready(page)
        page.click(".radar-asof .tab >> text=As of Oct 28, 2026")
        page.wait_for_selector(".radar-row.is-asof")
        assert page.evaluate("document.querySelector('.radar-top').offsetHeight") > 160    # the Now / As of row
        hidden = rows_hidden_by_keys(page)
        assert hidden == [], hidden
        clean(errors)
    with opened(hz, width=800, height=600) as (page, errors, requests):
        page.wait_for_selector(".day-title")
        page.click(".radar-rail button")
        page.wait_for_function("document.getElementById('app').classList.contains('radar-open')")
        page.wait_for_selector(".radar-row")
        hidden = rows_hidden_by_keys(page)
        assert hidden == [], hidden
        clean(errors)


# ---------------------------------------------------------------------------
# First run and the folder Claude reads
# ---------------------------------------------------------------------------

# a recipient's first launch (tests/conftest.py fresh_profile): no name and no source paths
FRESH = {"user_name": "", "mirror_root": "", "vendors_root": "", "tracker_path": "", "matrix_path": "",
         "people_seed_path": ""}
WITHOUT_CLAUDE = ("SAM Daybook works fully without Claude. To let Claude read your notes, set the folder Claude reads "
                  "in Settings, Paths, and add that folder in Claude. Claude reads copies there and cannot change your "
                  "notes.")
# the first-run card from top to bottom
FIRST_RUN_LINES = ["Set up SAM Daybook", "Your name", "For the files the app writes.", "Folder Claude reads",
                   fe_mocks.SUGGESTED_MIRROR,
                   "Plain-text copies of your notes for your Claude to read. Untick to skip; you can set it later.",
                   "Renewal dates and vendor folders are optional. Set them up later in Settings.", WITHOUT_CLAUDE,
                   "Start"]

CARD_RULES_JS = """() => { const card = document.querySelector('.firstrun');
  const em = String.fromCharCode(0x2014), en = String.fromCharCode(0x2013); const text = card.innerText;
  const unlabeled = Array.from(card.querySelectorAll('button, input')).filter((el) => !(el.getAttribute('aria-label')
    || (el.tagName === 'BUTTON' && el.textContent.trim()) || (el.labels && el.labels.length))).map((el) => el.outerHTML.slice(0, 80));
  return [text.includes(em), new RegExp('\\\\s' + en + '\\\\s').test(text), text.includes('!'), unlabeled]; }"""


def card_lines(page):
    """The card's text, one entry per line on screen."""
    return [line.strip() for line in page.inner_text(".firstrun").split("\n") if line.strip()]


def t_first_run_card(hz):
    """A recipient's first launch (no name, no paths): Today shows the first-run card with the name field
    focused, keyboard first, and the suggested folder for Claude ticked. Start with no name asks for one and sends
    nothing; with a name it saves the name and the folder in one PATCH, the card goes, and focus moves to the note.
    Another window then opens without the card. On the real editor (focus in the note), skipped until it exists."""
    if not real_modules_ready():
        print("      (skipped: editor modules not complete on disk yet)")
        return
    with hz.open("#/today", settings=FRESH) as (page, errors, requests):
        page.wait_for_selector(".firstrun")
        setup = requests.last("GET", "/api/bootstrap")["response"]["setup"]
        assert setup == {"needs_name": True, "suggested_mirror": fe_mocks.SUGGESTED_MIRROR}, setup
        assert card_lines(page) == FIRST_RUN_LINES, card_lines(page)
        assert page.get_attribute("#firstrun-name", "autocomplete") == "name"
        assert page.is_checked(".firstrun input[type='checkbox']")
        assert page.evaluate(CARD_RULES_JS) == [False, False, False, []]
        page.wait_for_function("document.activeElement && document.activeElement.id === 'firstrun-name'", timeout=5000)
        before = len(requests.find("PATCH", "/api/settings"))
        page.click(".firstrun button:has-text('Start')")
        page.wait_for_selector(".firstrun .pg-error >> text=Type your name.")
        assert page.evaluate("document.activeElement.id") == "firstrun-name"
        assert page.get_attribute("#firstrun-name", "aria-invalid") == "true"
        assert len(requests.find("PATCH", "/api/settings")) == before
        page.fill("#firstrun-name", "Pat Doe")
        page.click(".firstrun button:has-text('Start')")
        saved = requests.wait_for("PATCH", "/api/settings", count=before + 1)[-1]
        assert saved["body"] == {"user_name": "Pat Doe", "mirror_root": fe_mocks.SUGGESTED_MIRROR}, saved["body"]
        page.wait_for_selector(".firstrun", state="detached")
        page.wait_for_function("document.activeElement && !!document.activeElement.closest('.day-editor')", timeout=5000)
        other = open_window(page, "#/today")
        other.wait_for_selector(".day-editor .ed-block")
        assert other.locator(".firstrun").count() == 0
        other.close()
        clean(errors)


def t_first_run_card_without_claude_folder(hz):
    """Unticked, Start saves the name alone (Enter in the name field is Start). A folder for Claude that is set already
    is never offered again. A folder the server refuses keeps the card and its name, so the user can untick it. The
    card meets AA contrast in light and dark."""
    for theme in ("light", "dark"):
        with opened(hz, theme=theme, settings=FRESH) as (page, errors, requests):
            page.wait_for_selector(".firstrun")
            problems = [p for p in page.evaluate(CONTRAST_AUDIT_JS) if "firstrun" in p]
            assert problems == [], (theme, problems)
            page.uncheck(".firstrun input[type='checkbox']")
            page.fill("#firstrun-name", "Pat Doe")
            page.press("#firstrun-name", "Enter")
            assert requests.wait_for("PATCH", "/api/settings")[-1]["body"] == {"user_name": "Pat Doe"}
            page.wait_for_selector(".firstrun", state="detached")
            clean(errors)
    # a folder for Claude is set (the mocks' profile) but no name: the card asks for the name only
    with opened(hz, settings={"user_name": ""}) as (page, errors, requests):
        page.wait_for_selector(".firstrun")
        assert requests.last("GET", "/api/bootstrap")["response"]["setup"]["suggested_mirror"] == ""
        assert page.locator(".firstrun input[type='checkbox']").count() == 0
        assert "Folder Claude reads" not in page.inner_text(".firstrun")
        page.fill("#firstrun-name", "Pat Doe")
        page.click(".firstrun button:has-text('Start')")
        assert requests.wait_for("PATCH", "/api/settings")[-1]["body"] == {"user_name": "Pat Doe"}
        page.wait_for_selector(".firstrun", state="detached")
        clean(errors)
    # the server refuses the suggested folder (it holds other files): the card stays, the user unticks it
    refused = f"{fe_mocks.SUGGESTED_MIRROR} already has other files in it. Pick an empty folder or a new one."

    def patch(req):
        if "mirror_root" in (req.body or {}):
            return 400, {"error": refused}
        return fe_mocks.h_settings_patch(req)
    with opened(hz, settings=FRESH, overrides={"PATCH /api/settings": patch}) as (page, errors, requests):
        page.wait_for_selector(".firstrun")
        page.fill("#firstrun-name", "Pat Doe")
        page.click(".firstrun button:has-text('Start')")
        page.locator(".toast.error", has_text="already has other files in it").wait_for()
        assert page.locator(".firstrun").count() == 1 and page.input_value("#firstrun-name") == "Pat Doe"
        page.uncheck(".firstrun input[type='checkbox']")
        page.click(".firstrun button:has-text('Start')")
        assert requests.wait_for("PATCH", "/api/settings", count=2)[-1]["body"] == {"user_name": "Pat Doe"}
        page.wait_for_selector(".firstrun", state="detached")
        assert errors.http and "400 PATCH /api/settings" in errors.http[0], errors.http
        clean(errors)


def t_mirror_missing_banner(hz):
    """The folder Claude reads is set but missing, or does not answer within 1 s: Today says so, names the folder, and
    offers Open Settings, on today only. Found, will be created, or not set up: no banner."""
    def mirror_is(state):
        def boot(req):
            req.db["source_states"]["mirror"] = state
            return fe_mocks.h_bootstrap(req)
        return boot

    for theme, state in (("light", "not_found"), ("dark", "not_reachable")):
        with opened(hz, theme=theme, overrides={"GET /api/bootstrap": mirror_is(state)}) as (page, errors, requests):
            ready(page)
            folder = requests.db["settings"]["mirror_root"]
            text = page.inner_text(".day-mirror-banner .banner-text")
            assert text == f"The folder Claude reads cannot be reached: {folder}. Check it in Settings, Paths.", text
            assert page.get_attribute(".day-mirror-banner", "role") == "status"
            assert [p for p in page.evaluate(CONTRAST_AUDIT_JS) if "banner" in p] == [], theme
            page.evaluate("location.hash = '#/day/2026-10-28'")
            page.wait_for_selector(".day-banner >> text=Viewing Oct 28, 2026.")
            assert page.locator(".day-mirror-banner").count() == 0
            page.evaluate("location.hash = '#/today'")
            page.click(".day-mirror-banner button:has-text('Open Settings')")
            wait_hash(page, "#/settings")
            page.wait_for_selector("#set-mirror_root")
            clean(errors)
    for state in ("found", "will_be_created"):
        with opened(hz, overrides={"GET /api/bootstrap": mirror_is(state)}) as (page, errors, requests):
            ready(page)
            assert page.locator(".day-banner").count() == 0, state
            clean(errors)
    with opened(hz, settings={"mirror_root": ""}) as (page, errors, requests):
        ready(page)
        assert requests.last("GET", "/api/bootstrap")["response"]["sources"]["mirror"]["state"] == "not_set_up"
        assert page.locator(".day-banner").count() == 0
        clean(errors)


REMOVABLE_BANNER = ("SAM Daybook is running from a removable drive. Your notes are saved on this PC. To keep the app "
                    "on this PC, quit, then run Set up SAM Daybook on the drive.")


def t_removable_drive_banner(hz):
    """A copy started on a removable drive (bootstrap app_on_removable_drive): Today says the notes are saved on this
    PC and how to keep the app here, in both themes, on today only, before the other banners. On a
    fixed disk: no such banner."""
    def boot(req):
        req.db["app_on_removable_drive"] = True
        req.db["backup"].update(last_date="2026-10-30", stale=True)           # a second banner, to check the order
        return fe_mocks.h_bootstrap(req)

    for theme in ("light", "dark"):
        with opened(hz, theme=theme, overrides={"GET /api/bootstrap": boot}) as (page, errors, requests):
            ready(page)
            assert requests.last("GET", "/api/bootstrap")["response"]["app_on_removable_drive"] is True
            text = page.inner_text(".day-removable-banner .banner-text")
            assert text == REMOVABLE_BANNER, text
            assert page.get_attribute(".day-removable-banner", "role") == "status"
            order = page.evaluate("Array.from(document.querySelectorAll('.day-banner-slot > .day-banner'), (b) => b.className)")
            assert len(order) == 2 and "day-removable-banner" in order[0] and "day-backup-banner" in order[1], order
            assert [p for p in page.evaluate(CONTRAST_AUDIT_JS) if "banner" in p] == [], theme
            page.evaluate("location.hash = '#/day/2026-10-28'")
            page.wait_for_selector(".day-banner >> text=Viewing Oct 28, 2026.")
            assert page.locator(".day-removable-banner").count() == 0
            page.evaluate("location.hash = '#/today'")
            page.wait_for_selector(".day-removable-banner")
            clean(errors)
    with opened(hz) as (page, errors, requests):
        ready(page)
        assert requests.last("GET", "/api/bootstrap")["response"]["app_on_removable_drive"] is False
        assert page.locator(".day-removable-banner").count() == 0 and page.locator(".day-banner").count() == 0
        clean(errors)


COMING_UP_FOOT = "Renewal dates are not set up. Add a renewals tracker in Settings, Renewal dates."
NO_RENEWAL_SOURCE = {"tracker_path": "", "matrix_path": ""}
# what the feed state can still hold from before both paths were cleared
STALE_WARNINGS = ["Tracker file not found: Renewals.xlsx."]
SET_TRACKER_JS = """async () => { const s = await import('/static/js/state.js');
  s.setSources({...s.state.sources, tracker: {state: 'found', path: 'C:/Trackers/Renewals.xlsx'}}); }"""


def t_coming_up_not_set_up_line(hz):
    """Neither renewal source is set up (tracker and matrix not_set_up): Coming up shows the foot line in
    place of warnings and of the renewal dates' as-of, in light and dark at AA contrast, and an empty strip says it
    lists task due dates. A source set up (the matrix alone is enough, or a settings save that finds the tracker)
    brings the warnings and the as-of back, and the foot line goes."""
    def coming(items=None):
        def handler(req):
            answer = fe_mocks.coming_up(req.db)
            if items is not None:
                answer["items"] = list(items)
            answer["warnings"] = list(STALE_WARNINGS)
            return answer
        return handler

    for theme in ("light", "dark"):
        with opened(hz, theme=theme, settings=NO_RENEWAL_SOURCE, overrides={"GET /api/coming-up": coming()}) as (page, errors, requests):
            page.wait_for_selector(".coming-row")
            sources = requests.last("GET", "/api/bootstrap")["response"]["sources"]
            assert (sources["tracker"]["state"], sources["matrix"]["state"]) == ("not_set_up", "not_set_up"), sources
            assert page.locator(".coming-warn-line").count() == 0
            assert page.inner_text(".coming-foot-line", timeout=2000) == COMING_UP_FOOT
            assert page.locator(".coming-asof:visible").count() == 0
            assert [p for p in page.evaluate(CONTRAST_AUDIT_JS) if "coming" in p] == [], theme
            kinds = {it["type"] for it in requests.last("GET", "/api/coming-up")["response"]["items"]}
            assert kinds == {"task"}, kinds          # like the server, no feed dates without a source
            clean(errors)
    with opened(hz, settings=NO_RENEWAL_SOURCE, overrides={"GET /api/coming-up": coming(items=[])}) as (page, errors, requests):
        page.wait_for_selector(".coming-empty")
        assert page.inner_text(".coming-empty") == "No task due dates in the next 60 days."
        assert page.inner_text(".coming-foot-line", timeout=2000) == COMING_UP_FOOT
        assert page.locator(".coming-warn-line").count() == 0
        page.evaluate(SET_TRACKER_JS)
        page.wait_for_selector(".coming-foot-line", state="hidden", timeout=2000)
        assert page.inner_text(".coming-empty") == "Nothing due in the next 60 days."
        assert page.locator(".coming-warn-line").all_inner_texts() == STALE_WARNINGS
        clean(errors)
    with opened(hz, settings={"tracker_path": ""}, overrides={"GET /api/coming-up": coming()}) as (page, errors, requests):
        ready(page)
        assert page.locator(".coming-foot-line:visible").count() == 0
        assert page.locator(".coming-warn-line").all_inner_texts() == STALE_WARNINGS
        assert page.inner_text(".coming-asof") == "Dates as of 8:01 AM"
        clean(errors)


# Vendors without folders, and tags that are not created yet
LOWMOOR_TITLE = "No vendor or topic named Lowmoor yet. Click to create it."
CHIP_LOOK_JS = r"""(el) => { const cs = getComputedStyle(el);
  const lum = (c) => { const [r, g, b] = (/rgba?\(([^)]+)\)/.exec(c) || [null, '0,0,0'])[1].split(',').map((v) => {
    v = parseFloat(v) / 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
  const edge = lum(cs.borderTopColor), fill = lum(cs.backgroundColor);
  return {tag: el.tagName, title: el.title, popup: el.getAttribute('aria-haspopup'), border: cs.borderTopStyle,
          edge: Math.round((Math.max(edge, fill) + 0.05) / (Math.min(edge, fill) + 0.05) * 100) / 100}; }"""
FOCUSED_CHIP_JS = """(name) => { const el = document.activeElement;
  return Boolean(el && el.matches('a.chip-cat') && el.textContent === name); }"""


def with_line(body, day="2026-11-03"):
    """GET /api/bootstrap (the first call of a window) adds a line with body to the day once, so the day loads with it."""
    def boot(req):
        if not req.db.get("added_line"):
            req.db["added_line"] = fe_mocks.append_block(req.db, day, body)["id"]
        return fe_mocks.h_bootstrap(req)
    return boot


def t_at_list_offers_vendor_and_topic(hz):
    """Real editor: a name that is no vendor or topic yet offers Create topic and Create vendor in the @ list, neither
    preselected. Create vendor makes a vendor with no folder and puts its tag in the line, which then shows the new
    vendor's chip."""
    if not real_modules_ready():
        print("      (skipped: editor modules not complete on disk yet)")
        return
    with hz.open("#/today") as (page, errors, requests):
        ready(page)
        page.wait_for_function("document.querySelector('.day-editor').innerText.includes('call with Procurement')")
        page.locator(".day-editor .ed-text", has_text="AI data addendum").first.click(position={"x": 4, "y": 8})
        page.wait_for_function("document.activeElement && document.activeElement.classList.contains('ed-input')")
        page.keyboard.press("End")
        page.keyboard.type(" for @Lowmoor")
        page.wait_for_selector(".ac-pop .ac-create")
        labels = page.locator(".ac-pop .ac-item .ac-label").all_inner_texts()
        assert labels[-2:] == ["Create topic Lowmoor", "Create vendor Lowmoor"], labels
        assert page.locator(".ac-pop .ac-item.active").count() == 0
        page.keyboard.press("ArrowUp")                          # nothing chosen yet: Up picks the last item
        assert page.inner_text(".ac-pop .ac-item.active .ac-label") == "Create vendor Lowmoor"
        page.keyboard.press("Enter")
        created = requests.wait_for("POST", "/api/categories")[0]
        assert created["body"] == {"name": "Lowmoor", "kind": "vendor"}, created["body"]
        cat = created["response"]
        assert (cat["kind"], cat["folder_path"]) == ("vendor", None), cat
        page.wait_for_function("document.querySelector('.ed-input').value.endsWith('one more pass for @Lowmoor ')")
        page.keyboard.press("Escape")
        page.locator(f".day-editor .ed-text a.chip-cat[href='#/category/{cat['id']}']", has_text="Lowmoor").wait_for()
        kinds = page.evaluate("async () => (await import('/static/js/state.js')).state.categories"
                              ".filter((c) => c.name === 'Lowmoor').map((c) => c.kind)")
        assert kinds == ["vendor"], kinds
        clean(errors)


def t_unresolved_tag_chip_offers_create(hz):
    """A tag that names no vendor or topic yet is a chip button with a dashed edge (at least 3:1, light and dark) and
    the tooltip. It offers both: Create vendor (mouse), Create topic (keyboard: Enter on the chip, Enter on
    the item). Clicking it never starts editing the line; the new category's chip replaces it and takes the focus. On a
    record page, which does not draw its notes again, the chip turns into the link in place."""
    if not real_modules_ready():
        print("      (skipped: editor modules not complete on disk yet)")
        return
    line = with_line("Renewal call with @Lowmoor and @[Tide Inc] about the bundle")
    for theme in ("light", "dark"):
        with hz.open("#/today", theme=theme, overrides={"GET /api/bootstrap": line}) as (page, errors, requests):
            ready(page)
            lowmoor = page.locator(".day-editor .ed-text .chip-unresolved", has_text="Lowmoor")
            lowmoor.wait_for()
            look = lowmoor.evaluate(CHIP_LOOK_JS)
            assert (look["tag"], look["title"], look["popup"], look["border"]) == ("BUTTON", LOWMOOR_TITLE, "menu", "dashed"), look
            assert look["edge"] >= 3, (theme, look)
            assert [p for p in page.evaluate(CONTRAST_AUDIT_JS) if "chip" in p] == [], theme
            clean(errors)
    with hz.open("#/today", overrides={"GET /api/bootstrap": line}) as (page, errors, requests):
        ready(page)
        page.locator(".day-editor .ed-text .chip-unresolved", has_text="Lowmoor").click()
        page.wait_for_selector(".menu .menu-item")
        assert page.locator(".menu .menu-item").all_inner_texts() == ["Create topic Lowmoor", "Create vendor Lowmoor"]
        assert page.locator(".day-editor .ed-block.is-editing").count() == 0      # the click opened the menu only
        page.click(".menu .menu-item >> text=Create vendor Lowmoor")
        created = requests.wait_for("POST", "/api/categories")[0]
        assert created["body"] == {"name": "Lowmoor", "kind": "vendor"}, created["body"]
        page.locator(f".day-editor .ed-text a.chip-cat[href='#/category/{created['response']['id']}']").wait_for()
        page.wait_for_function(FOCUSED_CHIP_JS, arg="Lowmoor", timeout=3000)
        assert page.locator(".day-editor .chip-unresolved").all_inner_texts() == ["Tide Inc"]
        page.locator(".day-editor .ed-text .chip-unresolved", has_text="Tide Inc").focus()
        page.keyboard.press("Enter")
        page.wait_for_selector(".menu .menu-item")
        assert page.evaluate("document.activeElement.textContent") == "Create topic Tide Inc"
        page.keyboard.press("Enter")
        created = requests.wait_for("POST", "/api/categories", count=2)[-1]
        assert created["body"] == {"name": "Tide Inc", "kind": "topic"}, created["body"]
        page.wait_for_function(FOCUSED_CHIP_JS, arg="Tide Inc", timeout=3000)
        assert page.locator(".day-editor .chip-unresolved").count() == 0
        assert page.locator(".day-editor .ed-block.is-editing").count() == 0
        assert not requests.find("POST", "/api/days/2026-11-03/ops")              # the line itself never changed
        clean(errors)
    with hz.open("#/category/1", overrides={"GET /api/bootstrap": with_line("@Quillstream call with @Lowmoor")}) as (page, errors, requests):
        chip = page.locator(".rec-timeline .chip-unresolved", has_text="Lowmoor")
        chip.wait_for()
        chip.click()
        page.click(".menu .menu-item >> text=Create topic Lowmoor")
        created = requests.wait_for("POST", "/api/categories")[0]
        assert created["body"] == {"name": "Lowmoor", "kind": "topic"}, created["body"]
        page.locator(f".rec-timeline a.chip-cat[href='#/category/{created['response']['id']}']").wait_for()
        assert page.locator(".rec-timeline .chip-unresolved").count() == 0
        page.wait_for_function(FOCUSED_CHIP_JS, arg="Lowmoor", timeout=3000)
        clean(errors)


def t_quick_add_one_enter_with_a_due_token(hz):
    """Real autocomplete: in quick add, a due: token that already means a date ("due:tue") takes one Enter. The list
    shows that date first and chosen; Enter puts it in and adds the task, which took a second Enter before. The list's
    own Enter still only chooses: an @ name being typed, or another date picked with the arrow keys, goes into the
    text and nothing is added until the next Enter."""
    if not real_modules_ready():
        print("      (skipped: editor modules not complete on disk yet)")
        return
    from daybook import dates
    tue = dates.parse_due("tue", "2026-11-03").isoformat()          # the next Tuesday: Nov 10
    with hz.open("#/today") as (page, errors, requests):
        ready(page)
        page.click(".radar-add-input")
        page.keyboard.type("Confirm the PO due:tue", delay=5)
        page.wait_for_selector(".ac-pop.ac-due .ac-item.active")
        assert page.inner_text(".ac-pop .ac-item.active .ac-label") == dates.fmt_date_short(tue)
        page.keyboard.press("Enter")
        try:
            added = requests.wait_for("POST", "/api/tasks/quick", timeout=3000)
        except TimeoutError:
            raise AssertionError(f"one Enter added no task; the box reads {page.input_value('.radar-add-input')!r}")
        assert added[0]["body"] == {"text": f"Confirm the PO due:{tue}"}, added[0]["body"]
        page.wait_for_selector(f'.radar-row[data-id="{added[0]["response"]["id"]}"]')
        assert page.input_value(".radar-add-input") == ""
        assert page.locator(".ac-pop").count() == 0
        assert page.evaluate("document.activeElement.classList.contains('radar-add-input')")
        # the list's own Enter: an @ name is completed, a date picked with the arrows goes in; nothing is added
        page.keyboard.type("Ask @Quil", delay=5)
        page.wait_for_selector(".ac-pop .ac-item.active >> text=Quillstream")
        page.keyboard.press("Enter")
        assert page.input_value(".radar-add-input") == "Ask @Quillstream "
        page.keyboard.type("due:tue", delay=5)
        page.wait_for_selector(".ac-pop.ac-due .ac-item.active")
        page.keyboard.press("ArrowDown")
        assert page.inner_text(".ac-pop .ac-item.active .ac-label") == "Today"
        page.keyboard.press("Enter")
        assert page.input_value(".radar-add-input") == "Ask @Quillstream due:2026-11-03 "
        page.wait_for_timeout(300)
        assert count(requests, "POST", "/api/tasks/quick") == 1
        page.keyboard.press("Enter")                                   # the caret is past every token: Enter adds
        second = requests.wait_for("POST", "/api/tasks/quick", count=2)[1]
        assert second["body"] == {"text": "Ask @Quillstream due:2026-11-03"}, second["body"]
        clean(errors)


SET_MONTH_JS = """async (m) => { const s = await import('/static/js/state.js'); await s.saveSetting('fiscal_year_start_month', m); }"""


def t_fiscal_quarter_follows_the_setting(hz):
    """The day header's quarter counts from Settings, Fiscal year starts in: July in the
    mocks (t_today_view), January for a new install. A change shows at once on the
    day on screen and on every day shown after it, with no restart."""
    with hz.open("#/day/2026-11-03", settings={"fiscal_year_start_month": 1}) as (page, errors, requests):
        page.wait_for_selector(".day-fy")
        assert page.inner_text(".day-fy") == "FY26 Q4"
        page.evaluate(SET_MONTH_JS, 10)
        page.wait_for_function("document.querySelector('.day-fy').textContent === 'FY27 Q1'")
        assert requests.wait_for("PATCH", "/api/settings")[0]["body"] == {"fiscal_year_start_month": 10}
        page.evaluate("location.hash = '#/settings'")
        page.wait_for_selector("#set-fiscal_year_start_month")
        page.select_option("#set-fiscal_year_start_month", "7")
        assert requests.wait_for("PATCH", "/api/settings", count=2)[-1]["body"] == {"fiscal_year_start_month": 7}
        for day, title, quarter in (("2026-07-01", "Wed, Jul 1, 2026", "FY27 Q1"), ("2026-06-30", "Tue, Jun 30, 2026", "FY26 Q4"),
                                    ("2026-11-03", "Tue, Nov 3, 2026", "FY27 Q2")):
            page.evaluate("(d) => { location.hash = '#/day/' + d; }", day)
            page.wait_for_selector(f".day-title >> text={title}")
            assert page.inner_text(".day-fy") == quarter, (day, page.inner_text(".day-fy"))
        clean(errors)


CHECKS = [t_today_view, t_show_more_and_collapse, t_past_day_and_asof, t_header_counts_label, t_asof_keys_hint,
          t_coming_up_skips_undated, t_history_asof, t_quick_add, t_checkbox,
          t_update, t_due_waiting_drop, t_jump, t_keyboard, t_by_category, t_make_task, t_remote_and_midnight,
          t_task_page, t_failures, t_text_and_labels, t_shots, t_real_modules, t_offline_keeps_day,
          t_dropped_checkbox, t_update_once, t_task_page_focus, t_radar_focus, t_coming_up_narrow,
          t_radar_controls_keep_focus, t_closed_that_day_fallback, t_day_opens_with_row_focus,
          t_space_on_the_row_focused_at_open, t_subtask_parent, t_subtask_parent_emoji, t_by_task_tab,
          t_by_task_outline, t_by_task_context_row, t_by_task_space_parent, t_by_task_tab_keys, t_by_task_row_keys,
          t_by_task_asof, t_by_task_old_server, t_by_task_shots, t_by_task_closed_middle,
          t_by_category_focus_stays_in_group, t_radar_rows_clear_the_header, t_subtask_corner_mark,
          t_radar_group_headers, t_radar_contrast, t_radar_forced_colors, t_first_run_card,
          t_first_run_card_without_claude_folder, t_mirror_missing_banner, t_removable_drive_banner,
          t_coming_up_not_set_up_line, t_at_list_offers_vendor_and_topic, t_unresolved_tag_chip_offers_create,
          t_quick_add_one_enter_with_a_due_token, t_fiscal_quarter_follows_the_setting]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="fe-day checks (Day view, Radar, task detail) against the mock API.")
    parser.add_argument("only", nargs="*", help="run checks whose names contain these words")
    parser.add_argument("--headed", action="store_true")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)
    SHOTS.mkdir(parents=True, exist_ok=True)
    chosen = [c for c in CHECKS if not args.only or any(o in c.__name__ for o in args.only)]
    failures = 0
    with Harness(headless=not args.headed) as hz:
        for check in chosen:
            started = time.monotonic()
            try:
                check(hz)
                print(f"PASS  {check.__name__[2:]:24} {time.monotonic() - started:5.1f} s")
            except Exception as exc:  # report and keep going
                failures += 1
                print(f"FAIL  {check.__name__[2:]:24} {exc!r}")
                if args.verbose:
                    traceback.print_exc()
    print(f"{len(chosen) - failures} passed, {failures} failed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
