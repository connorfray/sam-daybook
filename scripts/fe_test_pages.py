"""Scripted checks for the fe-pages views against the mock API (no server).

Views: Library, record, History, People, person, Recap, Search, Settings (web/js/views/*.js and
web/css/pages.css). Run from the project root:

    .venv\\Scripts\\python.exe scripts\\fe_test_pages.py                 every check
    .venv\\Scripts\\python.exe scripts\\fe_test_pages.py library record  checks whose names contain these words
    .venv\\Scripts\\python.exe scripts\\fe_test_pages.py --shots         also light and dark screenshots in scripts\\shots
    .venv\\Scripts\\python.exe scripts\\fe_test_pages.py --stub-editor   stub tokens.js and autocomplete.js even if present

Other owners' modules are isolated so their state cannot fail these checks: radar.js and
views/day.js are always small stubs (the day stub records focusBlock calls), and tokens.js and
autocomplete.js are stubbed only while the real files are missing (or with --stub-editor).
Screenshots (--shots) use every real module that exists, so they show the app as it is.
Each check opens fresh sessions, asserts on the request bodies the harness recorded, and fails
on any console error, page error, unmocked call, or blocked request.
"""
from __future__ import annotations

import argparse
import re
import sys
import time
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fe_harness import Harness, SHOTS, WEB  # noqa: E402

STUB_RADAR = "export function mountRadar(el) { el.textContent = 'Radar stub'; }\n"

STUB_DAY = """
import { state, emit } from '../state.js';
export async function mount(el, params, query) {
  window.__focus = window.__focus || [];
  state.currentDay = params.date;
  state.currentEditor = {
    flush: async () => {}, flushKeepalive() {}, isTyping: () => false, hasBlock: () => true,
    focusBlock: (id, opts) => window.__focus.push([params.date, id, Boolean(opts && opts.highlight)]),
  };
  el.textContent = 'Day stub ' + params.date;
  emit('day-shown', { date: params.date });
  // Like the real day.js: #/day/<date>?focus=<id> focuses and highlights the block, then drops the query.
  if (query && query.focus) {
    state.currentEditor.focusBlock(query.focus, { highlight: true });
    history.replaceState(null, '', '#/day/' + params.date);
  }
  return {};
}
"""

STUB_TOKENS = r"""
const CAT = /(?<![A-Za-z0-9_@.])@(?:\[([^\[\]\n]{1,120})\]|([A-Za-z0-9](?:[A-Za-z0-9&_'.\-]*[A-Za-z0-9])?))/g;
export function displayText(body) {
  return String(body || '').replace(/^(?:\[[ xX-]\][ \t]|#{1,3}[ \t]+)/, '')
    .replace(CAT, (m, a, b) => a || b).replace(/(?:due|wait):(?:\[[^\]]*\]|\S+)/gi, '')
    .replace(/\s+/g, ' ').trim();
}
export function renderInline(body) {
  const frag = document.createDocumentFragment();
  const span = document.createElement('span');
  span.className = 'stub-inline';
  span.textContent = displayText(body);
  frag.append(span);
  return frag;
}
export function parseBlock(body) { return { kind: 'bullet', level: 0, status: null, prefixLen: 0, tokens: [] }; }
export function formatCategoryToken(name) { return /^[A-Za-z0-9](?:[A-Za-z0-9&_'.\-]*[A-Za-z0-9])?$/.test(name) ? '@' + name : '@[' + name + ']'; }
export function formatWaitToken(name) { return 'wait:[' + name + ']'; }
"""

STUB_AUTOCOMPLETE = "export function attachTokenAutocomplete(input) { input.dataset.autocomplete = 'stub'; }\n"

FORCE_EDITOR_STUBS = False

# Interface copy that the checks below read
PAUSED_EDITED = ("Kestrelware_Notes.md was changed outside SAM Daybook, so the app stopped updating it. Open the file to "
                 "check the change, then overwrite it with the app's version or stop syncing Kestrelware.")
MOSSGATE_ERROR = ("Mossgate_Notes.md could not be written: The file is open in another program, or OneDrive is syncing it. "
              "Retrying on the next change or in 10 minutes.")
NOT_SAVED_TOAST = "SAM Daybook is not running, so this did not save. Start it, then try again."
JUMP_LABELS = ["Paths", "Vendor folders", "Categories", "Vendor sync", "Renewal dates", "Appearance", "App",
               "Recently deleted"]
SYNC_DESC = ("Keeps one notes file in each vendor folder, so your notes sit beside the vendor's contracts. Pause, "
             "overwrite, or stop a vendor on its page.")
SHARED_FOLDER = ("If a colleague's SAM Daybook uses the same Vendors folder, only one of you should turn on live sync. "
                 "Otherwise each app sees the other's changes as outside edits and pauses that vendor.")
LOGIN_HELP = "Starts SAM Daybook when you sign in to Windows."
NO_PEOPLE_FILES = ("No people loaded: no people file or contract matrix is set up. Add people by hand, or set the files "
                   "in Settings, Paths.")


def stub_files(isolate=True):
    """isolate=False (screenshots) keeps every real module and stubs only files that are missing."""
    files = {}
    if isolate or not (WEB / "js" / "radar.js").is_file():
        files["/static/js/radar.js"] = STUB_RADAR
    if isolate or not (WEB / "js" / "views" / "day.js").is_file():
        files["/static/js/views/day.js"] = STUB_DAY
    if FORCE_EDITOR_STUBS or not (WEB / "js" / "tokens.js").is_file():
        files["/static/js/tokens.js"] = STUB_TOKENS
    if FORCE_EDITOR_STUBS or not (WEB / "js" / "autocomplete.js").is_file():
        files["/static/js/autocomplete.js"] = STUB_AUTOCOMPLETE
    return files


def open_page(hz, route, theme=None, isolate=True, **kw):
    files = {**stub_files(isolate), **kw.pop("files", {})}
    return hz.open(route, theme, files=files, **kw)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def clean(errors):
    assert not list(errors), "\n".join(errors)


def wait_hash(page, value, timeout=3000):
    page.wait_for_function("h => location.hash === h", arg=value, timeout=timeout)


def last_body(requests, method, path):
    found = requests.find(method, path)
    assert found, f"no {method} {path}; saw {[r['method'] + ' ' + r['path'] for r in requests]}"
    return found[-1]["body"]


def wait_body(requests, method, path, count=1, timeout=4000):
    found = requests.wait_for(method, path, count=count, timeout=timeout)
    return found[-1]["body"]


def capture_clipboard(page):
    page.evaluate("""() => { window.__copied = [];
        navigator.clipboard.writeText = async (t) => { window.__copied.push(t); }; }""")


def toast_action(page, label):
    page.locator(".toast .toast-action", has_text=label).last.click()


def titles(page, selector):
    """First text of each matching element (a section title without its count badge)."""
    return page.evaluate("s => Array.from(document.querySelectorAll(s)).map(e => e.firstChild.textContent.trim())", selector)


TEXT_RULES_JS = """() => {
  const em = String.fromCharCode(0x2014), en = String.fromCharCode(0x2013);
  const attrs = Array.from(document.querySelectorAll('[aria-label],[title],[placeholder]'))
    .map(e => [e.getAttribute('aria-label'), e.getAttribute('title'), e.getAttribute('placeholder')].join(' ')).join(' ');
  const text = document.querySelector('#main').innerText + ' ' + document.getElementById('overlays').innerText + ' ' + attrs;
  const problems = [];
  if (text.includes(em)) problems.push('em dash');
  if (new RegExp('\\\\s' + en + '\\\\s').test(text)) problems.push('spaced en dash');
  if (text.includes('!')) problems.push('exclamation mark: ' + text.slice(Math.max(0, text.indexOf('!') - 40), text.indexOf('!') + 5));
  const unlabeled = Array.from(document.querySelectorAll('#main button, #main a[href], #main input:not([type=hidden]), #main select, #main textarea'))
    .filter(el => {
      if (el.getAttribute('aria-label') || el.getAttribute('aria-labelledby')) return false;
      if ((el.tagName === 'BUTTON' || el.tagName === 'A') && el.textContent.trim()) return false;
      if (el.id && document.querySelector('label[for="' + el.id + '"]')) return false;
      if (el.closest('label')) return false;
      return true;
    }).map(el => el.outerHTML.slice(0, 90));
  if (unlabeled.length) problems.push('unlabeled: ' + unlabeled.join(' | '));
  return problems;
}"""


CONTRAST_AUDIT_JS = r"""() => {
  const parse = (c) => { let m = /rgba?\(([^)]+)\)/.exec(c || '');
    if (m) { const p = m[1].split(',').map(s => parseFloat(s)); return {r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1}; }
    m = /color\(srgb\s+([^)]+)\)/.exec(c || ''); if (!m) return null;     /* color(srgb r g b / a): a color-mix(in srgb, ...) result */
    const q = m[1].split(/[\s\/]+/).filter(Boolean).map(s => s === 'none' ? 0 : parseFloat(s));     /* none paints as 0 */
    if (q.length < 3 || q.some(Number.isNaN)) return null;
    return {r: q[0] * 255, g: q[1] * 255, b: q[2] * 255, a: q.length > 3 ? q[3] : 1}; };
  const lum = ({r, g, b}) => { const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b); };
  const blend = (fg, bg) => ({ r: fg.r * fg.a + bg.r * (1 - fg.a), g: fg.g * fg.a + bg.g * (1 - fg.a), b: fg.b * fg.a + bg.b * (1 - fg.a), a: 1 });
  const out = []; const seen = new Set(); const unread = new Set();
  /* A fill or text color parse() cannot read (oklab(), oklch(), lab(), color(display-p3 ...), ...) is reported once,
     not skipped, so no text is measured against the wrong fill. */
  const read = (c, e) => { const v = parse(c);
    if (!v && !unread.has(c)) { unread.add(c); out.push(`unparsed ${c} on .${String(e.className).replace(/\s+/g, '.')}`); }
    return v; };
  const bgOf = (el) => { const chain = []; for (let e = el; e; e = e.parentElement) chain.push(e);
    let bg = parse(getComputedStyle(document.documentElement).backgroundColor) || {r: 255, g: 255, b: 255, a: 1};
    if (bg.a < 1) bg = {r: 255, g: 255, b: 255, a: 1};
    for (const e of chain.reverse()) { const c = read(getComputedStyle(e).backgroundColor, e); if (c && c.a > 0) bg = blend(c, bg); }
    return bg; };
  for (const root of [document.querySelector('#main'), document.getElementById('overlays')]) {
    if (!root) continue;
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    while (walker.nextNode()) {
      const tn = walker.currentNode; if (!tn.textContent.trim()) continue;
      const el = tn.parentElement; if (!el || seen.has(el)) continue; seen.add(el);
      if (el.closest('[aria-disabled="true"], :disabled, option, select')) continue;
      const r = el.getBoundingClientRect(); if (!r.width || !r.height) continue;
      const cs = getComputedStyle(el); if (cs.visibility === 'hidden') continue;
      let op = 1; for (let e = el; e; e = e.parentElement) op *= parseFloat(getComputedStyle(e).opacity);
      if (op === 0) continue;
      const bg = bgOf(el); let fg = read(cs.color, el); if (!fg) continue; fg = {...fg, a: fg.a * op};
      const fgc = blend(fg, bg); const L1 = lum(fgc), L2 = lum(bg);
      const ratio = (Math.max(L1, L2) + 0.05) / (Math.min(L1, L2) + 0.05);
      const size = parseFloat(cs.fontSize); const bold = parseInt(cs.fontWeight, 10) >= 700;
      const need = size >= 24 || (bold && size >= 18.66) ? 3 : 4.5;
      if (ratio < need) out.push(`${ratio.toFixed(2)} "${tn.textContent.trim().slice(0, 30)}" .${String(el.className).replace(/\s+/g, '.')} ${cs.color} on rgb(${bg.r | 0},${bg.g | 0},${bg.b | 0})`);
    }
  }
  return out;
}"""


def contrast_problems(page):
    """Text below WCAG AA (4.5:1, or 3:1 for large text) in #main and #overlays; disabled controls skipped. Colors are
    read from rgb() and rgba(), and from color(srgb r g b / a), the form Chromium gives a color-mix(in srgb, ...)
    result (a channel written none counts as 0). A fill or text color in any other form (oklab(), oklch(), lab(),
    color(display-p3 ...), ...) is reported as "unparsed", not skipped."""
    return page.evaluate(CONTRAST_AUDIT_JS)


def text_rules(page):
    problems = page.evaluate(TEXT_RULES_JS)
    assert not problems, problems


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------

ROUTES = [
    ("#/library/vendors", ".lib-table tbody tr.lib-row"),
    ("#/library/topics", ".lib-table tbody tr.lib-row"),
    ("#/category/1", ".rec-feed"),
    ("#/category/2", ".rec-banner"),
    ("#/category/4", ".rec-banner"),
    ("#/category/7", ".rec-banner.error"),
    ("#/category/8", ".rec-banner.error"),
    ("#/category/11", ".pg-day"),
    ("#/category/999", ".pg-failure"),
    ("#/history", ".hist-cell.has-notes"),
    ("#/history?month=2026-10", ".hist-cell.has-notes"),
    ("#/people", ".ppl-row"),
    ("#/person/1", ".per-card"),
    ("#/person/10", ".per-card"),
    ("#/person/17", ".per-card"),
    ("#/person/999", ".pg-failure"),
    ("#/recap", ".recap-section"),
    ("#/search?q=quillstream", ".srch-hit"),
    ("#/search", ".srch-input"),
    ("#/settings", ".set-section"),
]


def t_routes(hz):
    for route, marker in ROUTES:
        for theme in ("light", "dark"):
            with open_page(hz, route, theme) as (page, errors, requests):
                page.wait_for_selector(marker, timeout=4000)
                assert "could not load" not in page.inner_text("#main"), (route, page.inner_text("#main")[:200])
                text_rules(page)
                clean(errors)


def t_contrast(hz):
    routes = ["#/library/vendors", "#/category/1", "#/category/2", "#/category/8", "#/history", "#/people",
              "#/person/1", "#/person/17", "#/recap", "#/search?q=renewal", "#/settings"]
    problems = []
    for theme in ("light", "dark"):
        for route in routes:
            with open_page(hz, route, theme, height=2600) as (page, errors, requests):
                page.wait_for_timeout(200)
                if route == "#/category/1":
                    page.locator(".rec-closed summary").click()
                    page.locator(".rec-fields summary").first.click()
                problems += [f"{theme} {route}: {p}" for p in contrast_problems(page)]
                clean(errors)
    assert not problems, "; ".join(problems)


def t_library(hz):
    with open_page(hz, "#/library/vendors") as (page, errors, requests):
        q = requests.last("GET", "/api/library")["query"]
        assert q == {"kind": "vendor", "include_hidden": "0"}, q
        names = page.locator(".lib-row .lib-name").all_inner_texts()
        assert len(names) == 9 and "Sablepoint" not in names, names
        assert names[-1] == "Cobaltine", names                       # last activity: Oct 14 is oldest
        page.select_option(".lib-toolbar select", "name")
        names = page.locator(".lib-row .lib-name").all_inner_texts()
        assert names == sorted(names, key=str.lower), names
        page.select_option(".lib-toolbar select", "next")
        names = page.locator(".lib-row .lib-name").all_inner_texts()
        # soonest next date first (Mossgate and Cinderpath by their End Date: their notice dates are not dates), then
        # the vendors without one
        assert names == ["Quillstream", "Kestrelware", "Driftline", "Lumenfold", "Emberwick - Hosting", "Mossgate", "Cinderpath",
                         "Aldertree", "Cobaltine"], names
        page.fill(".lib-search", "talmere")
        assert page.locator(".lib-row .lib-name").all_inner_texts() == ["Mossgate"]
        page.fill(".lib-search", "")
        # pin Cobaltine: PATCH, then the sidebar lists it
        page.click("[data-fk='pin-9']")
        assert wait_body(requests, "PATCH", "/api/categories/9") == {"pinned": True}
        page.wait_for_selector(".nav-cat[data-category-id='9']")
        assert page.get_attribute("[data-fk='pin-9']", "aria-pressed") == "true"
        # hide Cobaltine, then Undo
        page.click("[data-fk='hide-9']")
        assert wait_body(requests, "PATCH", "/api/categories/9", count=2) == {"hidden": True}
        page.wait_for_selector(".lib-row[data-category-id='9']", state="detached")
        toast_action(page, "Undo")
        assert wait_body(requests, "PATCH", "/api/categories/9", count=3) == {"hidden": False}
        page.wait_for_selector(".lib-row[data-category-id='9']")
        # show hidden
        page.check("#lib-hidden")
        requests.wait_for("GET", "/api/library", count=3)
        assert requests.last("GET", "/api/library")["query"]["include_hidden"] == "1"
        page.wait_for_selector(".lib-row.is-hidden[data-category-id='10'] >> text=Hidden")
        # a row click opens the record; tabs switch kinds
        page.click(".lib-row[data-category-id='3'] td.num")
        wait_hash(page, "#/category/3")
        page.go_back()
        wait_hash(page, "#/library/vendors")
        page.click(".tab >> text=Topics")
        wait_hash(page, "#/library/topics")
        page.wait_for_selector(".lib-row >> text=Cloud suite rollout")
        assert requests.last("GET", "/api/library")["query"]["kind"] == "topic"
        assert page.locator(".lib-sync-col").count() == 0
        clean(errors)
    with open_page(hz, "#/library/nothing") as (page, errors, requests):
        wait_hash(page, "#/library/vendors")
        clean(errors)


def t_record_composer(hz):
    with open_page(hz, "#/category/1") as (page, errors, requests):
        page.wait_for_selector(".rec-composer-input")
        assert page.get_attribute(".rec-composer-input", "placeholder") == "Add a note to Quillstream"
        page.fill(".rec-composer-input", "Asked Caleb for the signed DPA")
        page.press(".rec-composer-input", "Enter")
        assert wait_body(requests, "POST", "/api/categories/1/note") == {"text": "Asked Caleb for the signed DPA"}
        page.wait_for_selector(".rec-timeline >> text=Asked Caleb for the signed DPA")
        assert page.input_value(".rec-composer-input") == ""
        page.fill(".rec-composer-input", "[ ] Chase the countersigned DPA due:fri")
        page.click(".rec-composer-add")
        assert wait_body(requests, "POST", "/api/categories/1/note", count=2) == {
            "text": "[ ] @Quillstream Chase the countersigned DPA due:fri"}
        page.wait_for_selector(".pg-task >> text=Chase the countersigned DPA")
        page.fill(".rec-composer-input", "@Osprey renewal call booked")       # alias: already tagged
        page.press(".rec-composer-input", "Enter")
        assert wait_body(requests, "POST", "/api/categories/1/note", count=3) == {"text": "@Osprey renewal call booked"}
        # an unsent draft survives leaving and coming back
        page.fill(".rec-composer-input", "draft text")
        page.click(".nav-item[data-nav='history']")
        wait_hash(page, "#/history")
        page.go_back()
        page.wait_for_selector(".rec-composer-input")
        assert page.input_value(".rec-composer-input") == "draft text"
        clean(errors)
    if not FORCE_EDITOR_STUBS and (WEB / "js" / "autocomplete.js").is_file():
        # With the real autocomplete: Enter picks a suggestion while the list is open, then Enter submits.
        with open_page(hz, "#/category/1") as (page, errors, requests):
            page.click(".rec-composer-input")
            page.keyboard.type("Looped in @Kes")
            page.wait_for_selector("[id^='ac-list-']")
            page.keyboard.press("Enter")
            page.wait_for_function("document.querySelector('.rec-composer-input').value.includes('@Kestrelware')")
            page.wait_for_timeout(150)
            assert not requests.find("POST", "/api/categories/1/note"), "Enter in the suggestion list must not submit"
            page.keyboard.press("Enter")
            body = wait_body(requests, "POST", "/api/categories/1/note")
            assert body["text"].startswith("Looped in @Kestrelware"), body
            clean(errors)
    failing = {"POST /api/categories/{id}/note": lambda req: (500, {"error": "The note could not be saved"})}
    with open_page(hz, "#/category/1", overrides=failing) as (page, errors, requests):
        page.fill(".rec-composer-input", "Keep this text")
        page.press(".rec-composer-input", "Enter")
        page.wait_for_selector(".toast.error >> text=The note could not be saved")
        page.wait_for_function("document.querySelector('.rec-composer-input').value === 'Keep this text'")
        assert errors.http and "500 POST /api/categories/1/note" in errors.http[-1], errors.http
        clean(errors)


def t_record_composer_one_enter_with_a_due_token(hz):
    """On a vendor's or topic's page, a due: token that already means a date
    ("due:tue") takes one Enter in the composer, as in quick add on the Radar. The list shows that date first and
    chosen; one Enter puts it in and sends one note with it, the box is empty again and the list is closed. The
    composer is not a form, so the autocomplete calls its submit; its own Enter handler sends nothing more.
    The list's own Enter still only chooses: an @ name being typed, or another date
    picked with the arrow keys, goes into the text and nothing is sent until the next Enter."""
    if FORCE_EDITOR_STUBS or not (WEB / "js" / "autocomplete.js").is_file():
        print("      (skipped: autocomplete.js is stubbed)")
        return
    from daybook import dates
    today = "2026-11-03"                                            # the mocks' today, a Tuesday
    tue = dates.parse_due("tue", today).isoformat()                 # the next Tuesday: Nov 10
    with open_page(hz, "#/category/1") as (page, errors, requests):
        page.click(".rec-composer-input")
        page.keyboard.type("Call the rep due:tue", delay=5)
        page.wait_for_selector(".ac-pop.ac-due .ac-item.active")
        assert page.inner_text(".ac-pop .ac-item.active .ac-label") == dates.fmt_date_short(tue)
        page.keyboard.press("Enter")
        try:
            sent = requests.wait_for("POST", "/api/categories/1/note", timeout=3000)
        except TimeoutError:
            raise AssertionError(f"one Enter sent no note; the box reads {page.input_value('.rec-composer-input')!r}")
        assert sent[0]["body"] == {"text": f"Call the rep due:{tue}"}, sent[0]["body"]
        page.wait_for_selector(".rec-timeline >> text=Call the rep")
        assert page.input_value(".rec-composer-input") == ""
        assert page.locator(".ac-pop").count() == 0

        def after_enter(what, expected):
            """The box after the list's own Enter, and no note sent after the first."""
            page.wait_for_timeout(300)
            box = page.input_value(".rec-composer-input")
            more = [r["body"] for r in requests.find("POST", "/api/categories/1/note")[1:]]
            assert (box, more) == (expected, []), f"Enter on {what}: the box reads {box!r}; sent {more}"

        # the list's own Enter: an @ name is completed, a date picked with the arrows goes in; nothing is sent
        page.click(".rec-composer-input")
        page.keyboard.type("Ask @Kes", delay=5)
        page.wait_for_selector(".ac-pop .ac-item.active >> text=Kestrelware")
        page.keyboard.press("Enter")
        after_enter("an @ name", "Ask @Kestrelware ")
        page.keyboard.type("due:tue", delay=5)
        page.wait_for_selector(".ac-pop.ac-due .ac-item.active")
        page.keyboard.press("ArrowDown")
        assert page.inner_text(".ac-pop .ac-item.active .ac-label") == "Today"
        page.keyboard.press("Enter")
        after_enter("a date picked with the arrows", f"Ask @Kestrelware due:{today} ")
        page.keyboard.press("Enter")                                   # the caret is past every token: Enter sends
        second = requests.wait_for("POST", "/api/categories/1/note", count=2)[1]
        assert second["body"] == {"text": f"Ask @Kestrelware due:{today}"}, second["body"]
        clean(errors)


def t_record_dates(hz):
    with open_page(hz, "#/category/1") as (page, errors, requests):
        record = requests.last("GET", "/api/categories/1/record")["response"]
        quote = next(d for d in record["key_dates"] if d["kind"] == "quote expiry")
        page.locator(".rec-feed", has_text="Contract matrix").locator("button", has_text="Make task").click()
        assert wait_body(requests, "POST", "/api/feed/make-task") == {"key": quote["key"]}
        page.wait_for_selector(".pg-task >> text=Quillstream: quote expiry")
        # unlink the tracker row, then Undo restores the automatic match
        page.click("[data-fk='unlink-tracker:quillstream#1']")
        assert wait_body(requests, "POST", "/api/categories/1/feed-links") == {"row_key": "tracker:quillstream#1", "action": "unlink"}
        page.wait_for_selector(".rec-feed[data-row-key='tracker:quillstream#1']", state="detached")
        toast_action(page, "Undo")
        assert wait_body(requests, "POST", "/api/categories/1/feed-links", count=2) == {"row_key": "tracker:quillstream#1", "action": "clear"}
        page.wait_for_selector(".rec-feed[data-row-key='tracker:quillstream#1']")
        # link a row by hand
        page.click("[data-fk='link-row']")
        page.wait_for_selector(".rec-link-pop .rec-link-row")
        page.fill(".rec-link-pop input", "tidewell")
        page.wait_for_selector(".rec-link-row >> text=Tidewell")
        page.wait_for_function("document.querySelectorAll('.rec-link-row').length === 1")
        page.click(".rec-link-row button:has-text('Link')")
        assert wait_body(requests, "POST", "/api/categories/1/feed-links", count=3) == {"row_key": "tracker:tidewell#1", "action": "link"}
        page.wait_for_selector(".rec-feed[data-row-key='tracker:tidewell#1'] >> text=Linked by hand")
        assert requests.last("GET", "/api/feed/rows")["query"] == {"q": "tidewell"}
        # details list key fields
        page.locator(".rec-feed[data-row-key='tracker:quillstream#1'] summary").click()
        details = page.inner_text(".rec-feed[data-row-key='tracker:quillstream#1'] .rec-fields")
        assert "Previous $" in details and "$52,000" in details and "Priya Raman" in details, details
        clean(errors)


def t_record_tasks_and_header(hz):
    with open_page(hz, "#/category/1") as (page, errors, requests):
        page.wait_for_selector(".pg-task[data-task-id='t-quillstream-form']")
        page.check(".pg-task[data-task-id='t-quillstream-form'] .pg-check")
        assert wait_body(requests, "POST", "/api/tasks/t-quillstream-form/status") == {"status": "done"}
        page.wait_for_selector(".rec-closed .pg-task[data-task-id='t-quillstream-form']", state="attached")
        toast_action(page, "Undo")
        assert wait_body(requests, "POST", "/api/tasks/t-quillstream-form/status", count=2) == {"status": "open"}
        # open folder and notes file
        page.click("[data-fk='open-folder']")
        assert wait_body(requests, "POST", "/api/open") == {"target": "folder", "category_id": 1}
        page.click("[data-fk='open-notes']")
        assert wait_body(requests, "POST", "/api/open", count=2) == {"target": "notes_file", "category_id": 1}
        # sync switch, keyboard focus stays on it after the header redraws
        loads = len(requests.find("GET", "/api/categories/1/record"))
        page.click("[data-fk='sync-switch']")
        assert wait_body(requests, "PATCH", "/api/categories/1") == {"sync_enabled": False}
        requests.wait_for("GET", "/api/categories/1/record", count=loads + 1)   # the header redrew twice by now
        page.wait_for_timeout(150)
        assert page.evaluate("document.activeElement.dataset.fk") == "sync-switch"
        assert page.is_checked("[data-fk='sync-switch']") is False
        # pin toggle (Quillstream starts pinned)
        assert page.get_attribute("[data-fk='pin']", "aria-pressed") == "true"
        page.click("[data-fk='pin']")
        assert wait_body(requests, "PATCH", "/api/categories/1", count=2) == {"pinned": False}
        page.wait_for_selector(".nav-cat[data-category-id='1']", state="detached")
        # closed tasks are collapsed
        assert page.locator(".rec-closed").get_attribute("open") is None
        # jump to a timeline entry: the day view gets focusBlock(id, highlight)
        page.locator(".rec-timeline .pg-node[data-block-id='d1028-quillstream'] .pg-jump").first.click()
        wait_hash(page, "#/day/2026-10-28")
        page.wait_for_function("(window.__focus || []).length > 0")
        assert page.evaluate("window.__focus") == [["2026-10-28", "d1028-quillstream", True]]
        clean(errors)


def t_record_sync_actions(hz):
    with open_page(hz, "#/category/2") as (page, errors, requests):
        banner = page.locator(".rec-banner")
        assert page.inner_text(".rec-banner .banner-text") == PAUSED_EDITED, page.inner_text(".rec-banner .banner-text")
        banner.locator("button", has_text="Overwrite with app version").click()
        page.wait_for_selector(".modal >> text=unless the folder keeps file history (OneDrive does)")
        assert page.inner_text(".modal .modal-title") == "Overwrite Kestrelware_Notes.md?", page.inner_text(".modal .modal-title")
        assert page.locator(".modal .modal-actions .btn").all_inner_texts() == ["Leave as is", "Overwrite file"]
        page.click(".modal .btn.danger")
        requests.wait_for("POST", "/api/sync/2/overwrite")
        page.wait_for_selector(".rec-banner", state="detached")
        assert "Synced" in page.inner_text(".rec-head")
        clean(errors)
    with open_page(hz, "#/category/2") as (page, errors, requests):
        page.locator(".rec-banner button", has_text="Overwrite with app version").click()
        page.click(".modal .btn.ghost")                      # Leave as is: nothing posted
        page.locator(".rec-banner button", has_text="Stop syncing this vendor").click()
        requests.wait_for("POST", "/api/sync/2/stop")
        assert not requests.find("POST", "/api/sync/2/overwrite")
        page.wait_for_selector(".rec-banner", state="detached")
        assert page.is_checked("[data-fk='sync-switch']") is False
        toast_action(page, "Undo")
        assert wait_body(requests, "PATCH", "/api/categories/2") == {"sync_enabled": True}
        clean(errors)
    with open_page(hz, "#/category/4") as (page, errors, requests):
        assert "conflict copy" in page.inner_text(".rec-banner")
        page.locator(".rec-banner button", has_text="Check again").click()
        requests.wait_for("POST", "/api/sync/4/resume")
        page.wait_for_selector(".rec-banner", state="detached")
        clean(errors)
    with open_page(hz, "#/category/8") as (page, errors, requests):
        page.locator(".rec-banner button", has_text="Remap folder").click()
        page.wait_for_selector(".modal #remap-path")
        page.fill(".modal #remap-path", r"C:\Vendors\Cinderpath Boards")
        page.press(".modal #remap-path", "Enter")
        assert wait_body(requests, "POST", "/api/categories/8/remap") == {"folder_path": r"C:\Vendors\Cinderpath Boards"}
        page.wait_for_selector(".modal", state="detached")
        page.wait_for_selector(".rec-path >> text=Cinderpath Boards")
        # Gm1: the folder is there now; the record does not keep saying it is missing until the next sync
        page.wait_for_function("!document.querySelector('.rec-banner') || !document.querySelector('.rec-banner').innerText.includes('is missing')", timeout=1500)
        assert "Folder missing" not in page.inner_text(".rec-head"), page.inner_text(".rec-head")
        clean(errors)


def t_history(hz):
    with open_page(hz, "#/history") as (page, errors, requests):
        assert requests.last("GET", "/api/history")["query"] == {"month": "2026-11"}
        cells = page.locator(".hist-cell.has-notes")
        assert [c.get_attribute("data-date") for c in cells.all()] == ["2026-11-02", "2026-11-03"]
        assert page.get_attribute(".hist-cell[data-date='2026-11-03']", "aria-current") == "date"
        rows = page.locator(".hist-row-link").all_inner_texts()
        assert rows[0].startswith("Tue, Nov 3, 2026") and "19 notes" in rows[0] and "6 opened" in rows[0], rows
        # keyboard: today has the roving tab stop; Left moves to Nov 2; Enter opens it as of that day
        page.focus(".hist-cell[data-date='2026-11-03']")
        page.keyboard.press("ArrowLeft")
        assert page.evaluate("document.activeElement.dataset.date") == "2026-11-02"
        page.evaluate("""async () => { const s = await import('/static/js/state.js'); window.__asof = [];
            s.on('radar-asof', (d) => window.__asof.push(d.asOf)); }""")
        page.keyboard.press("Enter")
        wait_hash(page, "#/day/2026-11-02")
        assert page.evaluate("async () => (await import('/static/js/state.js')).state.radarAsOf") == "2026-11-02"
        assert page.evaluate("window.__asof")[0] == "2026-11-02"
        page.go_back()
        wait_hash(page, "#/history")
        # previous month keeps its place in the hash
        page.click("button[aria-label='Previous month']")
        page.wait_for_function("location.hash === '#/history?month=2026-10'")
        page.wait_for_selector(".hist-cell.has-notes[data-date='2026-10-28']")
        assert requests.last("GET", "/api/history")["query"] == {"month": "2026-10"}
        assert page.locator(".hist-cell.has-notes").count() == 15
        page.click(".hist-row-link[data-date='2026-10-28']")
        wait_hash(page, "#/day/2026-10-28")
        assert page.evaluate("async () => (await import('/static/js/state.js')).state.radarAsOf") == "2026-10-28"
        page.go_back()
        page.wait_for_selector(".hist-month >> text=October 2026")
        page.focus(".hist-cell[data-date='2026-10-31']")
        page.keyboard.press("ArrowRight")                 # crosses into November
        page.wait_for_function("document.activeElement && document.activeElement.dataset.date === '2026-11-01'")
        assert page.inner_text(".hist-month") == "November 2026"
        page.click(".hist-cell[data-date='2026-11-03']")  # today: the radar shows now
        wait_hash(page, "#/day/2026-11-03")
        assert page.evaluate("async () => (await import('/static/js/state.js')).state.radarAsOf") is None
        clean(errors)


def t_people(hz):
    with open_page(hz, "#/people") as (page, errors, requests):
        names = page.locator(".ppl-name").all_inner_texts()
        assert len(names) == 17 and names[-1] == "Pat Morgan", names
        assert "Inactive" in page.locator(".ppl-row").last.inner_text()
        page.fill(".ppl-search", "procurement")
        names = page.locator(".ppl-name").all_inner_texts()
        assert names == ["Priya Raman", "Tomas Reyes", "Procurement", "Ingrid Solheim"], names
        page.fill(".ppl-search", "")
        page.select_option(".ppl .toolbar select", "Reseller")
        assert page.locator(".ppl-name").all_inner_texts() == ["Corvane orders and billing"]
        page.select_option(".ppl .toolbar select", "")
        # add a person: empty name is refused, then a real one posts
        page.click("button:has-text('Add person')")
        page.wait_for_selector(".modal #add-name")
        page.click(".modal .btn.primary")
        page.wait_for_selector(".modal .pg-error >> text=Type a name.")
        assert not requests.find("POST", "/api/people")
        page.fill("#add-name", "Jordan Lee")
        page.fill("#add-role", "Renewals manager")
        page.fill("#add-org", "Quillstream")
        page.select_option("#add-side", "Vendor")
        page.fill("#add-email", "jordan.lee@quillstream.example")
        page.select_option("#add-vendor", "1")
        page.press("#add-email", "Enter")
        body = wait_body(requests, "POST", "/api/people")
        assert body == {"name": "Jordan Lee", "role": "Renewals manager", "org": "Quillstream", "side": "Vendor",
                        "email": "jordan.lee@quillstream.example", "vendor_category_id": 1, "notes": None, "active": True}, body
        page.wait_for_selector(".modal", state="detached")
        page.wait_for_selector(".ppl-name >> text=Jordan Lee")
        # a taken name shows the reason in the form
        page.click("button:has-text('Add person')")
        page.fill("#add-name", "priya raman")
        page.click(".modal .btn.primary")
        page.wait_for_selector(".modal .pg-error >> text=already in People")
        page.keyboard.press("Escape")
        # reload people from files (the people file and the matrix are set up) from the More menu
        page.click("button[aria-label='More people actions']")
        page.click(".menu-item >> text=Reload people from files")
        requests.wait_for("POST", "/api/people/refresh-seed")
        page.wait_for_selector(".toast >> text=People refreshed")
        assert errors.http and "409 POST /api/people" in errors.http[-1], errors.http
        clean(errors)


def t_person(hz):
    with open_page(hz, "#/person/1") as (page, errors, requests):
        capture_clipboard(page)
        page.click("button[aria-label='Copy email: priya.raman@larkfield.example']")
        page.click("button:has-text('Copy name and email')")
        page.wait_for_function("window.__copied.length === 2")
        assert page.evaluate("window.__copied") == ["priya.raman@larkfield.example", "Priya Raman <priya.raman@larkfield.example>"]
        # edit sends only the changed fields
        page.click("[data-fk='edit']")
        page.wait_for_selector("#edit-role")
        page.fill("#edit-role", "IT Strategic Sourcing Manager")
        page.fill("#edit-notes", "Signs most SAM paper")
        page.click(".per-edit button[type=submit]")
        assert wait_body(requests, "PATCH", "/api/people/1") == {"role": "IT Strategic Sourcing Manager", "notes": "Signs most SAM paper"}
        page.wait_for_selector(".per-card >> text=Edited here: role, notes")
        # Escape cancels an edit without a request
        page.click("[data-fk='edit']")
        page.fill("#edit-org", "Something else")
        page.keyboard.press("Escape")
        page.wait_for_selector("#edit-org", state="detached")
        assert len(requests.find("PATCH", "/api/people/1")) == 1
        # active switch
        page.click("[data-fk='active']")
        assert wait_body(requests, "PATCH", "/api/people/1", count=2) == {"active": False}
        page.wait_for_selector(".per-header >> text=Inactive")
        # open tasks waiting on Priya, without his own wait chip
        rows = page.locator(".per-section").first.locator(".pg-task")
        assert rows.count() == 2 and "Waiting on" not in rows.first.inner_text()
        page.check(".pg-task[data-task-id='t-quillstream-dpa'] .pg-check")
        assert wait_body(requests, "POST", "/api/tasks/t-quillstream-dpa/status") == {"status": "done"}
        page.wait_for_selector(".per-closed .pg-task[data-task-id='t-quillstream-dpa']", state="attached")
        # mentions jump to their block
        page.locator(".per-mentions .pg-node[data-block-id='t-driftline-coterm'] .pg-jump").click()
        wait_hash(page, "#/day/2026-11-03")
        page.wait_for_function("(window.__focus || []).length > 0")
        assert page.evaluate("window.__focus") == [["2026-11-03", "t-driftline-coterm", True]]
        clean(errors)
    with open_page(hz, "#/person/10") as (page, errors, requests):
        page.click("[data-fk='edit']")
        page.fill("#edit-name", "Hannah Lindqvist")
        page.click(".per-edit button[type=submit]")
        page.wait_for_selector(".per-edit .pg-error >> text=already in People")
        page.fill("#edit-name", "Caleb Nwosu-Lee")
        page.click(".per-edit button[type=submit]")
        assert wait_body(requests, "PATCH", "/api/people/10", count=2) == {"name": "Caleb Nwosu-Lee"}
        page.wait_for_selector(".per-header >> text=Caleb Nwosu-Lee")
        assert errors.http, "expected the 409 for the taken name"
        clean(errors)


def t_recap(hz):
    with open_page(hz, "#/recap") as (page, errors, requests):
        first = requests.last("GET", "/api/recap")
        assert first["query"] == {"start": "2026-11-02", "end": "2026-11-03", "include_private": "0"}, first["query"]
        got = titles(page, ".recap-section .section-title")
        assert got == ["Closed", "Overdue", "Due in the next 7 days", "Waiting on others",
                       "Coming up in the next 14 days", "Notes logged"], got
        assert page.inner_text(".recap .page-subtitle") == "Nov 2, 2026 to Nov 3, 2026"
        capture_clipboard(page)
        page.click("button:has-text('Copy plain text')")
        page.click("button:has-text('Copy Markdown')")
        page.wait_for_function("window.__copied.length === 2")
        copied = page.evaluate("window.__copied")
        assert copied == [first["response"]["text"], first["response"]["markdown"]]
        assert copied[1].startswith("# Recap, Nov 2, 2026 to Nov 3, 2026")
        page.check("#recap-private")
        requests.wait_for("GET", "/api/recap", count=2)
        assert requests.last("GET", "/api/recap")["query"]["include_private"] == "1"
        page.wait_for_function("!document.querySelector('.recap-actions .btn.primary').hasAttribute('aria-disabled')")
        page.click("button:has-text('Save to Recaps')")
        assert wait_body(requests, "POST", "/api/recap/save") == {"start": "2026-11-02", "end": "2026-11-03", "include_private": True}
        page.wait_for_selector(".recap-saved >> text=Recap_2026-11-03.md")
        page.click("button:has-text('Last week')")
        requests.wait_for("GET", "/api/recap", count=3)
        assert requests.last("GET", "/api/recap")["query"] == {"start": "2026-10-26", "end": "2026-11-01", "include_private": "1"}
        assert page.locator(".recap-saved").inner_text() == ""
        # pick an end date with the date picker (keyboard)
        page.click(".recap-date >> nth=1")
        page.wait_for_selector(".datepicker")
        page.keyboard.press("ArrowRight")
        page.keyboard.press("Enter")
        requests.wait_for("GET", "/api/recap", count=4)
        assert requests.last("GET", "/api/recap")["query"]["end"] == "2026-11-02"
        clean(errors)


def t_search(hz):
    with open_page(hz, "#/search") as (page, errors, requests):
        assert page.evaluate("document.activeElement.classList.contains('srch-input')")
        assert not requests.find("GET", "/api/search")
        page.keyboard.type("renewal")
        requests.wait_for("GET", "/api/search")
        page.wait_for_selector(".srch-status >> text=results in")
        assert requests.last("GET", "/api/search")["query"] == {"q": "renewal", "open_only": "0"}
        wait_hash(page, "#/search?q=renewal")
        groups = titles(page, ".srch-group .section-title")
        assert groups[0] == "Notes", groups
        assert page.locator(".srch-snippet mark").count() > 0
        page.check("#srch-open")
        requests.wait_for("GET", "/api/search", count=2)
        assert requests.last("GET", "/api/search")["query"]["open_only"] == "1"
        page.select_option(".srch-cat", "2")
        requests.wait_for("GET", "/api/search", count=3)
        assert requests.last("GET", "/api/search")["query"]["category"] == "2"
        wait_hash(page, "#/search?q=renewal&category=2&open=1")
        page.click("button:has-text('Clear filters')")
        requests.wait_for("GET", "/api/search", count=4)
        assert requests.last("GET", "/api/search")["query"] == {"q": "renewal", "open_only": "0"}
        # date filters
        page.click(".srch-date >> nth=0")
        page.wait_for_selector(".datepicker")
        page.keyboard.press("Enter")                       # today
        requests.wait_for("GET", "/api/search", count=5)
        assert requests.last("GET", "/api/search")["query"]["from"] == "2026-11-03"
        page.click("button:has-text('Clear filters')")
        requests.wait_for("GET", "/api/search", count=6)
        # click a note: jump to its block
        page.fill(".srch-input", "population basis")
        page.keyboard.press("Enter")
        page.wait_for_selector(".srch-hit >> text=Oct 28, 2026")
        page.locator(".srch-hit", has_text="Oct 28, 2026").click()
        wait_hash(page, "#/day/2026-10-28")
        page.wait_for_function("(window.__focus || []).length > 0")
        assert page.evaluate("window.__focus") == [["2026-10-28", "d1028-kestrelware", True]]
        page.go_back()
        page.wait_for_selector(".srch-hit")
        assert page.input_value(".srch-input") == "population basis"
        clean(errors)
    evil = {"GET /api/search": lambda req: {"q": "x", "took_ms": 1.0, "notes": [{
        "block_id": "b1", "day": "2026-11-03", "kind": "bullet", "categories": [], "eff_private": False,
        "snippet": 'safe <mark>hit</mark> <img src=x onerror="window.__pwned=1"><b>bold</b>'}],
        "tasks": [], "categories": [], "people": []}}
    with open_page(hz, "#/search?q=x", overrides=evil) as (page, errors, requests):
        page.wait_for_selector(".srch-snippet mark >> text=hit")
        assert page.locator(".srch-snippet img, .srch-snippet b").count() == 0
        assert page.inner_text(".srch-snippet") == "safe hit bold"
        page.wait_for_timeout(100)
        assert page.evaluate("window.__pwned") is None
        clean(errors)


def t_settings_basics(hz):
    with open_page(hz, "#/settings") as (page, errors, requests):
        sections = page.locator(".set-section .set-title").all_inner_texts()
        assert sections == ["Paths", "Vendor folders", "Categories", "Vendor sync", "Renewal dates",
                            "Appearance and notes", "App", "Recently deleted"], sections
        assert page.locator(".set-jump button").all_inner_texts() == JUMP_LABELS, page.locator(".set-jump button").all_inner_texts()
        # theme
        page.click(".set-seg button:has-text('Dark')")
        assert wait_body(requests, "PATCH", "/api/settings") == {"theme": "dark"}
        page.wait_for_function("document.documentElement.dataset.theme === 'dark'")
        # paths: only changed keys, Revert, Save
        page.fill("#set-user_name", "C. Whitlock")
        page.click("#set-paths .set-group-actions button:has-text('Save')")
        assert wait_body(requests, "PATCH", "/api/settings", count=2) == {"user_name": "C. Whitlock"}
        page.fill("#set-mirror_root", r"C:\Elsewhere")
        page.click("#set-paths button:has-text('Revert')")
        assert "acceptance" in page.input_value("#set-mirror_root")
        page.fill("#set-vendors_root", r"C:\Vendors2")
        page.press("#set-vendors_root", "Enter")
        assert wait_body(requests, "PATCH", "/api/settings", count=3) == {"vendors_root": r"C:\Vendors2"}
        page.wait_for_selector(".set-seg[aria-label='Sync mode'] button[aria-pressed='true'] >> text=Dry run")
        page.wait_for_selector("#set-sync button:has-text('Turn on live sync')")
        # rescan and hidden folders
        page.click("button:has-text('Rescan vendor folders')")
        requests.wait_for("POST", "/api/categories/rescan")
        page.wait_for_selector(".set-result >> text=Missing: Cinderpath.")
        page.fill("#set-hidden_folders", "_Old contracts")
        page.press("#set-hidden_folders", "Enter")
        assert wait_body(requests, "PATCH", "/api/settings", count=4) == {"hidden_folders": ["_Old contracts"]}
        page.click("button[aria-label='Remove _Old contracts']")
        assert wait_body(requests, "PATCH", "/api/settings", count=5) == {"hidden_folders": []}
        # notes: ServiceNow URL validation, day template
        page.fill("#set-servicenow_base_url", "larkfield.service-now.example")
        page.press("#set-servicenow_base_url", "Enter")
        page.wait_for_selector("#set-look .pg-error >> text=https://")
        page.fill("#set-servicenow_base_url", "https://larkfield.service-now.example/")
        page.press("#set-servicenow_base_url", "Enter")
        assert wait_body(requests, "PATCH", "/api/settings", count=6) == {"servicenow_base_url": "https://larkfield.service-now.example"}
        page.fill("#set-day_template", "## Top of mind\n  - ")
        page.locator("#set-look .set-group", has=page.locator("#set-day_template")).locator("button:has-text('Save')").click()
        assert wait_body(requests, "PATCH", "/api/settings", count=7) == {"day_template": "## Top of mind\n  - "}
        # app: port with the restart note, start at login, folders
        page.fill("#set-port", "80")
        page.press("#set-port", "Enter")
        page.wait_for_selector("#set-app .pg-error >> text=1024 to 65535")
        page.fill("#set-port", "8767")
        page.press("#set-port", "Enter")
        assert wait_body(requests, "PATCH", "/api/settings", count=8) == {"port": 8767}
        page.wait_for_selector("#set-app .set-warning >> text=To use port 8767, quit, then start SAM Daybook again.")
        page.wait_for_selector(".toast >> text=Saved. Quit, then start SAM Daybook again to use the new port.")
        page.click("#set-start_at_login")
        assert wait_body(requests, "PATCH", "/api/settings", count=9) == {"start_at_login": True}
        for i, (label, target) in enumerate((("Open folder Claude reads", "mirror"), ("Open backups folder", "backups"),
                                             ("Open logs folder", "logs"))):
            page.click(f"button:has-text('{label}')")
            assert wait_body(requests, "POST", "/api/open", count=i + 1) == {"target": target}
        clean(errors)


def t_settings_categories(hz):
    with open_page(hz, "#/settings") as (page, errors, requests):
        row = page.locator(".set-cat-row[data-category-id='9']")
        name = row.locator("input.set-cell").first
        name.fill("Cobaltine Inc")
        name.press("Enter")
        assert wait_body(requests, "PATCH", "/api/categories/9") == {"name": "Cobaltine Inc"}
        aliases = row.locator("input.set-cell").nth(1)
        aliases.fill("CobalTine, Cobaltine Events")
        aliases.press("Tab")
        assert wait_body(requests, "PATCH", "/api/categories/9", count=2) == {"aliases": ["CobalTine", "Cobaltine Events"]}
        # the row's labels follow the new name at once
        page.wait_for_selector(".set-cat-row[data-category-id='9'] input[aria-label='Name of Cobaltine Inc']")
        row.locator("input[aria-label='Pin Cobaltine Inc to the sidebar']").check()
        assert wait_body(requests, "PATCH", "/api/categories/9", count=3) == {"pinned": True}
        page.wait_for_selector(".nav-cat[data-category-id='9'] >> text=Cobaltine Inc")
        row = page.locator(".set-cat-row[data-category-id='9']")
        row.locator("input[aria-label='Sync notes file for Cobaltine Inc']").uncheck()
        assert wait_body(requests, "PATCH", "/api/categories/9", count=4) == {"sync_enabled": False}
        row.locator("input[aria-label='Hide Cobaltine Inc from the Library']").check()
        assert wait_body(requests, "PATCH", "/api/categories/9", count=5) == {"hidden": True}
        row.locator(".set-color").click()
        page.click(".set-swatches button[aria-label='Violet']")
        assert wait_body(requests, "PATCH", "/api/categories/9", count=6) == {"color": 4}
        page.wait_for_selector(".set-cat-row[data-category-id='9'] .set-color[aria-label*='Violet']")
        # a taken name is refused by the server and the field goes back
        name = page.locator(".set-cat-row[data-category-id='3'] input.set-cell").first
        name.fill("Quillstream")
        name.press("Enter")
        requests.wait_for("PATCH", "/api/categories/3")
        page.wait_for_selector(".toast.error >> text=already a category")
        page.wait_for_function("document.querySelector(\".set-cat-row[data-category-id='3'] input.set-cell\").value === 'Driftline'")
        # filter and remap a missing folder
        page.fill(".set-cat-filter", "crash")
        assert page.locator(".set-cat-row").count() == 1
        page.click(".set-cat-row[data-category-id='8'] button:has-text('Remap')")
        page.fill(".modal #remap-path", r"C:\Vendors\Cinderpath")
        page.click(".modal .btn.primary")
        assert wait_body(requests, "POST", "/api/categories/8/remap") == {"folder_path": r"C:\Vendors\Cinderpath"}
        page.wait_for_selector(".modal", state="detached")
        assert errors.http and "409 PATCH /api/categories/3" in errors.http[-1], errors.http
        clean(errors)


CATS_FIT_JS = """() => {
  const wrap = document.querySelector('#set-categories .set-table-wrap'), table = wrap.querySelector('table');
  const right = wrap.getBoundingClientRect().right;
  const cut = Array.from(table.querySelectorAll('td span, td div')).filter((e) => { const cs = getComputedStyle(e);
    return e.clientWidth > 0 && e.scrollWidth > e.clientWidth + 1 && (cs.overflowX === 'hidden' || cs.textOverflow === 'ellipsis'); });
  return {table: table.getBoundingClientRect().width, wrap: wrap.clientWidth, scroll: wrap.scrollWidth,
          radar: document.getElementById('radar').getBoundingClientRect().width,
          columns: Array.from(table.querySelectorAll('thead th'), (th) => [th.textContent, th.getBoundingClientRect().right <= right + 0.5]),
          cut: cut.map((e) => e.textContent),
          edges: Array.from(table.querySelectorAll('.set-cell'), (e) => { const cs = getComputedStyle(e);
            return [cs.borderTopStyle, cs.borderTopWidth, Math.round(e.getBoundingClientRect().height)]; }),
          kind: table.querySelector('select.set-cell').getBoundingClientRect().width,
          name: table.querySelector('.set-cat-name .set-cell').getBoundingClientRect().width,
          notes: getComputedStyle(table.querySelector('.set-notes-file')).whiteSpace};
}"""


def t_settings_categories_fit_at_1280_with_the_radar_open(hz):
    """At 1280x800 with the Radar open, Settings, Categories is no wider than its
    column (741 px in 590 px before, so Sync, Color, Pin and Hide sat past a sideways scroll). There the Kind list takes
    the width of its words, the Aliases field and the folder column narrow, and the folder and notes file names and
    the headers wrap, so no text is cut off with an ellipsis; every field keeps its edge and its 28 px height. At
    1440x900, where it fit (750 in 750), the table is as it was: the Kind list keeps its 120 px, the names one line.
    It fits with room to spare: the Name column
    gives way first, so a 1280 window that is not maximized (its frame takes about 16 px) fits too, checked here at a
    page of 1,250 px with the Radar docked (it fits from 1,244); at 1280 and 1440 the Name field keeps its width (152
    and 150 px), and it never goes under its own 120 px."""
    for width, height, narrow in ((1280, 800, True), (1250, 800, True), (1440, 900, False)):
        with open_page(hz, "#/settings", isolate=False, width=width, height=height) as (page, errors, requests):
            page.wait_for_selector("#set-categories .set-cat-row")
            got = page.evaluate(CATS_FIT_JS)
            assert got["radar"] >= 300, (width, got["radar"])                    # the Radar is open
            assert got["table"] <= got["wrap"] + 0.5 and got["scroll"] <= got["wrap"], (width, got["table"], got["wrap"])
            assert all(inside for _, inside in got["columns"]), (width, got["columns"])
            assert not got["cut"], (width, got["cut"])
            assert all(e == ["solid", "1px", 28] for e in got["edges"]), (width, got["edges"])
            assert (got["kind"] < 120, got["notes"]) == ((True, "normal") if narrow else (False, "nowrap")), (width, got)
            assert got["name"] >= (120 if width < 1280 else 149.5), (width, got["name"])
            clean(errors)


def t_settings_sync_feed_deleted(hz):
    cand = r"C:\Trackers\Renewals_Tracker_11.2.26.xlsx"
    with open_page(hz, "#/settings") as (page, errors, requests):
        rows = page.locator(".set-planned-table tbody tr")
        assert rows.count() == 8, rows.count()
        assert "Quillstream_Notes.md" in rows.first.inner_text() and "Update" in rows.first.inner_text()
        assert "Quillstream\\Quillstream_Notes.md" in rows.first.inner_text(), rows.first.inner_text()   # G8: where it goes
        page.wait_for_selector("#set-sync .set-live-on >> text=Live sync is on.")
        page.click(".set-seg[aria-label='Sync mode'] button:has-text('Dry run')")
        assert wait_body(requests, "POST", "/api/sync/mode") == {"mode": "dry_run"}
        # the explanation shows before the switch; then one click turns live sync on (SPEC 8.2)
        page.wait_for_selector("#set-sync .set-explain >> text=never renames, moves, or deletes anything")
        page.wait_for_selector("#set-sync .set-explain >> text=so you and Claude can read your notes beside the contracts.")
        page.wait_for_selector("#set-sync .set-explain >> text=Right now that means 4 files to write, and 3 paused")
        assert len(requests.find("POST", "/api/sync/mode")) == 1
        page.click("#set-sync .set-explain button:has-text('Turn on live sync')")
        assert wait_body(requests, "POST", "/api/sync/mode", count=2) == {"mode": "live"}
        assert page.locator(".modal").count() == 0
        page.wait_for_selector("#set-sync .set-live-on")
        page.wait_for_selector(".nav-sync >> text=2 errors, 3 paused")
        page.click(".set-seg[aria-label='Sync mode'] button:has-text('Off')")
        assert wait_body(requests, "POST", "/api/sync/mode", count=3) == {"mode": "off"}
        page.wait_for_selector(".nav-sync >> text=Sync off")
        before = len(requests.find("GET", "/api/sync/planned"))
        page.click("button[aria-label='Refresh planned writes']")
        requests.wait_for("GET", "/api/sync/planned", count=before + 1)
        # feed
        page.click("button:has-text('Refresh now')")
        requests.wait_for("POST", "/api/feed/refresh")
        page.wait_for_selector(".set-feed-asof >> text=As of Nov 3, 2026")
        page.click("#set-feed_matrix_enabled")
        assert wait_body(requests, "PATCH", "/api/settings") == {"feed_matrix_enabled": False}
        page.fill("#set-feed_refresh_minutes", "2")
        page.press("#set-feed_refresh_minutes", "Enter")
        page.wait_for_selector("#set-feed .pg-error >> text=5 to 1440")
        page.fill("#set-feed_refresh_minutes", "30")
        page.press("#set-feed_refresh_minutes", "Enter")
        assert wait_body(requests, "PATCH", "/api/settings", count=2) == {"feed_refresh_minutes": 30}
        page.fill("#set-feed_done_statuses", "Cancelled")
        page.click("#set-feed .set-list-add button")
        assert wait_body(requests, "PATCH", "/api/settings", count=3) == {"feed_done_statuses": ["PO Issued", "Cancelled"]}
        # recently deleted
        items = page.locator(".set-deleted-row")
        assert items.count() == 2 and "Old note about Tide licensing" in items.first.inner_text()
        items.first.locator("button:has-text('Restore')").click()
        requests.wait_for("POST", "/api/deleted/x-deleted-box/restore")
        page.wait_for_function("document.querySelectorAll('.set-deleted-row').length === 1")
        page.wait_for_selector(".toast >> text=Restored to Nov 2, 2026.")
        clean(errors)

    missing = ("Tracker file not found: missing.xlsx. Pick the file in Settings, Paths, or turn the tracker off in "
               "Settings, Renewal dates.")      # feed.py, as the server words it

    def status(req):
        return {"as_of": None, "last_attempt": "2026-11-03T08:01:12.000000", "tracker_file": r"C:\Trackers\missing.xlsx",
                "tracker_enabled": True, "matrix_enabled": True, "candidates": [cand], "warnings": [missing]}

    def refresh(req):
        return {"ok": False, "as_of": None, "warnings": [missing]}
    with open_page(hz, "#/settings", overrides={"GET /api/feed/status": status, "POST /api/feed/refresh": refresh}) as (page, errors, requests):
        # never read, and the last try did not find the file
        page.wait_for_selector(".set-feed-asof >> text=Never read")
        assert page.inner_text(".set-feed-try") == "Last try Nov 3, 2026, 8:01 AM. The files below were not found."
        page.wait_for_selector(f".set-warning >> text={missing}")
        page.click("button:has-text('Refresh now')")
        page.wait_for_selector(".toast >> text=Renewal dates not updated. See the lines above.")
        page.click(".set-candidate button:has-text('Use this file')")
        assert wait_body(requests, "PATCH", "/api/settings") == {"tracker_path": cand}
        # G2: the Paths field shows the new file, and saving another field never sends the old path back
        page.wait_for_function("document.querySelector('#set-tracker_path').value.endsWith('11.2.26.xlsx')")
        page.fill("#set-user_name", "Dana Whitlock Jr")
        page.click("#set-paths .set-group-actions button:has-text('Save')")
        assert wait_body(requests, "PATCH", "/api/settings", count=2) == {"user_name": "Dana Whitlock Jr"}
        clean(errors)
    # G5: only the newest file is offered, worded for both cases (missing file, or a newer one beside it)
    older = r"C:\Trackers\Renewals_Tracker_6.1.25.xlsx"

    def status2(req):
        return {"as_of": "2026-11-03T08:01:12.000000", "last_attempt": "2026-11-03T08:01:12.000000",
                "tracker_file": r"C:\Trackers\Renewals_Tracker_TEST.xlsx", "tracker_enabled": True,
                "matrix_enabled": True, "candidates": [cand, older],
                "warnings": ["More than one tracker file in its folder. Still using Renewals_Tracker_TEST.xlsx; the newest is Renewals_Tracker_11.2.26.xlsx."]}
    with open_page(hz, "#/settings", overrides={"GET /api/feed/status": status2}) as (page, errors, requests):
        page.wait_for_selector(".set-candidate")
        assert page.locator(".set-candidate").count() == 1
        text = page.inner_text(".set-candidate")
        assert "11.2.26.xlsx" in text and "Newer tracker file found" not in text and "FY26" not in page.inner_text("#set-feed"), text
        clean(errors)
    # typing in one field while another field's save is in flight: the typed text stays
    with open_page(hz, "#/settings") as (page, errors, requests):
        page.fill("#set-user_name", "C. Whitlock")
        page.click("#set-paths .set-group-actions button:has-text('Save')")
        page.fill("#set-mirror_root", r"C:\Elsewhere")
        wait_body(requests, "PATCH", "/api/settings")
        page.wait_for_timeout(300)
        assert page.input_value("#set-mirror_root") == r"C:\Elsewhere", page.input_value("#set-mirror_root")
        assert page.get_attribute("#set-paths .set-group-actions button:has-text('Save')", "aria-disabled") is None
        clean(errors)


def t_settings_background_jobs(hz):
    """The server may run rescan, feed refresh, and seed refresh as background jobs (no result body)."""
    over = {
        "POST /api/categories/rescan": lambda req: {"queued": True},
        "POST /api/feed/refresh": lambda req: {"queued": True},
        "POST /api/people/refresh-seed": lambda req: {"queued": True},
    }
    with open_page(hz, "#/settings", overrides=over) as (page, errors, requests):
        page.click("button:has-text('Rescan vendor folders')")
        page.wait_for_selector(".set-result >> text=Rescan started.")
        page.click("button:has-text('Refresh now')")
        page.wait_for_selector(".toast >> text=Refresh started.")
        assert "As of Nov 3, 2026, 8:01 AM" in page.inner_text(".set-feed-status")
        clean(errors)
    with open_page(hz, "#/people", overrides=over) as (page, errors, requests):
        page.click("button[aria-label='More people actions']")
        page.click(".menu-item >> text=Reload people from files")
        page.wait_for_selector(".toast >> text=People refresh started.")
        clean(errors)


def t_settings_quit(hz):
    with open_page(hz, "#/settings") as (page, errors, requests):
        page.click("#set-app button:has-text('Quit SAM Daybook')")
        requests.wait_for("POST", "/api/quit")
        page.wait_for_selector(".shell-screen >> text=SAM Daybook has stopped.")
        clean(errors)


STALE_BANNER = ("The last backup is from Oct 30, 2026. SAM Daybook tries again every 10 minutes; details are in "
                "Settings, App.")


def t_settings_last_backup_line(hz):
    """Settings, App: the last backup on this PC, its folder, and the copy in the folder Claude reads,
    read fresh from GET /api/settings. A stale backup shows the Today banner, on today only."""
    import fe_mocks

    def backup_is(**status):
        def handler(req, base):
            req.db["backup"].update(status)
            return base(req)
        return handler

    with open_page(hz, "#/settings") as (page, errors, requests):
        folder = requests.db["backup"]["folder"]
        text = page.inner_text("#set-app .set-backup")
        assert f"Last backup Nov 3, 2026 in {folder}. The newest 30 are kept." in text, text
        assert "Copy in the folder Claude reads: Nov 3, 2026." in text and "failed" not in text, text
        page.click("#set-app button:has-text('Open backups folder')")
        assert wait_body(requests, "POST", "/api/open") == {"target": "backups"}
        assert requests.last("POST", "/api/open")["response"]["path"] == folder
        text_rules(page)
        clean(errors)
    failing = backup_is(last_date="2026-10-30", error="database or disk is full", mirror_last_date="2026-10-30",
                        mirror_error="The folder Claude reads is not reachable", stale=True)
    over = {"GET /api/settings": lambda req: failing(req, fe_mocks.h_settings)}
    with open_page(hz, "#/settings", isolate=False, overrides=over) as (page, errors, requests):
        text = page.inner_text("#set-app .set-backup")
        assert "Last backup Oct 30, 2026 in" in text and "The last try failed: database or disk is full" in text, text
        assert "Copy in the folder Claude reads failed: The folder Claude reads is not reachable" in text, text
        # the window's bootstrap said not stale; Settings read a fresher status that is: Today follows Settings
        page.evaluate("location.hash = '#/today'")
        page.wait_for_selector(".day-backup-banner")
        assert page.inner_text(".day-backup-banner") == STALE_BANNER
        clean(errors)
    # a new install: no backup yet, and no folder for Claude, so no line about a copy there
    first = backup_is(last_date=None, mirror_last_date=None)
    over = {"GET /api/settings": lambda req: first(req, fe_mocks.h_settings)}
    with open_page(hz, "#/settings", overrides=over, settings={"mirror_root": ""}) as (page, errors, requests):
        folder = requests.db["backup"]["folder"]
        text = page.inner_text("#set-app .set-backup")
        assert text.strip() == f"No backup yet. Daily backups go to {folder}. The newest 30 are kept.", text
        clean(errors)
    # stale at launch: the banner on today in both themes, never on another day; not stale: none
    stale = backup_is(last_date="2026-10-30", stale=True)
    for theme in ("light", "dark"):
        over = {"GET /api/bootstrap": lambda req: stale(req, fe_mocks.h_bootstrap)}
        with open_page(hz, "#/today", theme, isolate=False, overrides=over) as (page, errors, requests):
            page.wait_for_selector(".day-backup-banner")
            assert page.inner_text(".day-backup-banner") == STALE_BANNER
            assert page.get_attribute(".day-backup-banner", "role") == "status"
            assert [p for p in contrast_problems(page) if "banner" in p] == []
            page.evaluate("location.hash = '#/day/2026-10-28'")
            page.wait_for_selector(".day-banner >> text=Viewing Oct 28, 2026.")
            assert page.locator(".day-backup-banner").count() == 0
            clean(errors)
    with open_page(hz, "#/today", isolate=False) as (page, errors, requests):
        page.wait_for_selector(".day-title")
        assert page.locator(".day-backup-banner").count() == 0
        clean(errors)


REMOVABLE_LOGIN = "Not available while SAM Daybook runs from a removable drive."
# Settings, App: the Start at login row's help, its switch (the input's id, or None) and the text in its control column
LOGIN_ROW_JS = """() => { const row = Array.from(document.querySelectorAll('#set-app .set-row'))
    .find((r) => r.querySelector('.set-label').textContent.startsWith('Start at login'));
  if (!row) return null;
  const help = row.querySelector('.set-help'); const sw = row.querySelector('.set-control input');
  return {help: help ? help.textContent : null, switch: sw ? sw.id : null,
          control: row.querySelector('.set-control').textContent.trim()}; }"""
# a PATCH /api/settings sent by hand: [status, error]
PATCH_LOGIN_JS = """() => fetch('/api/settings', {method: 'PATCH', headers: {'X-Daybook': '1',
  'Content-Type': 'application/json'}, body: JSON.stringify({start_at_login: true})})
  .then(async (r) => [r.status, (await r.json()).error || null])"""


def t_start_at_login_hidden_on_removable(hz):
    """A copy started on a removable drive (app_on_removable_drive in GET /api/settings): Settings, App shows the
    sentence where the Start at login switch would be, in both themes, and sends nothing; the mock
    refuses the setting there as the server does. On a fixed disk the switch is there."""
    import fe_mocks

    def on_the_drive(base):
        def handler(req):
            req.db["app_on_removable_drive"] = True
            return base(req)
        return handler

    over = {"GET /api/settings": on_the_drive(fe_mocks.h_settings),
            "GET /api/bootstrap": on_the_drive(fe_mocks.h_bootstrap)}
    for theme in ("light", "dark"):
        with open_page(hz, "#/settings", theme, overrides=over) as (page, errors, requests):
            page.wait_for_selector("#set-app .set-row")
            assert requests.last("GET", "/api/settings")["response"]["app_on_removable_drive"] is True
            row = page.evaluate(LOGIN_ROW_JS)
            assert row == {"help": LOGIN_HELP, "switch": None, "control": REMOVABLE_LOGIN}, row
            assert page.locator("#set-start_at_login").count() == 0
            assert [p for p in contrast_problems(page) if "Not available" in p] == [], theme
            text_rules(page)
            assert page.evaluate(PATCH_LOGIN_JS) == [400, REMOVABLE_LOGIN]
            assert requests.db["settings"]["start_at_login"] is False
            clean(errors)
    with open_page(hz, "#/settings") as (page, errors, requests):
        page.wait_for_selector("#set-app .set-row")
        assert requests.last("GET", "/api/settings")["response"]["app_on_removable_drive"] is False
        assert page.evaluate(LOGIN_ROW_JS)["switch"] == "set-start_at_login"
        assert page.evaluate(LOGIN_ROW_JS)["help"] == LOGIN_HELP
        assert REMOVABLE_LOGIN not in page.inner_text("#set-app")
        clean(errors)


# Settings, Paths: each path field's label and help
PATHS_DESC = "Where the app looks for optional files. Leave a path empty if you do not use it."
PATH_ROWS = [
    ("mirror_root", "Folder Claude reads (optional)",
     "Plain-text copies of your notes and recaps, kept up to date. Point Claude at this folder. The app works fully "
     "without it."),
    ("vendors_root", "Vendors folder (optional)",
     "A folder with one subfolder per vendor, like Vendors\\Quillstream. Changing it puts vendor notes files in Dry run."),
    ("tracker_path", "Renewals tracker (optional)",
     "An Excel renewals sheet. The app reads a copy and never changes the file."),
    ("matrix_path", "Contract matrix (optional)", "An Excel workbook with Deadlines and Contacts sheets. Read only."),
    ("people_seed_path", "People file (optional)",
     "A Markdown file with a people table, read once. Most people leave this empty and add people as they go."),
]
NAME_HELP = 'Goes in the files the app writes, as in "from {}daily notes".'

# One Settings row by its field id: label, help, the state line about the saved path (None while hidden), and
# whether Clear shows
PATH_ROW_JS = """(id) => { const input = document.getElementById(id); const row = input.closest('.set-row');
  const status = row.querySelector('.set-path-status'); const clear = row.querySelector('.set-path-clear');
  const help = row.querySelector('.set-help');
  return {label: row.querySelector('.set-label label').textContent, help: help ? help.textContent : null,
          status: status && !status.hidden ? status.textContent.trim() : null, state: status ? status.dataset.state : null,
          clear: !!clear && !clear.hidden, placeholder: input.getAttribute('placeholder')}; }"""


def path_row(page, key):
    return page.evaluate(PATH_ROW_JS, f"set-{key}")


def t_settings_path_status(hz):
    """Settings, Paths: the labels and help, and under each path the state of the saved path (GET
    /api/settings "sources"): Found (with the last copy for the folder Claude reads), Not found, Not set, Will be
    created, Not reachable. Clear shows while a path is set and saves the blank path at once (Undo puts it back); a
    field being edited hides the line about the saved path. Your name's help follows the field."""
    import fe_mocks

    def states(**given):
        def boot(req):
            req.db["source_states"].update(given)
            return fe_mocks.h_bootstrap(req)
        return boot

    with open_page(hz, "#/settings") as (page, errors, requests):
        assert page.inner_text("#set-paths .set-desc") == PATHS_DESC
        for key, label, help_text in PATH_ROWS:
            status = "Found. Last copy Nov 3, 2026, 3:40 PM." if key == "mirror_root" else "Found"
            want = {"label": label, "help": help_text, "status": status, "state": "found", "clear": True,
                    "placeholder": None}
            assert path_row(page, key) == want, (key, path_row(page, key))
        name = path_row(page, "user_name")
        assert (name["label"], name["placeholder"], name["status"], name["clear"]) == ("Your name", "Your name", None, False)
        assert name["help"] == NAME_HELP.format("Dana Whitlock's "), name["help"]
        page.fill("#set-user_name", "Pat Doe")
        assert path_row(page, "user_name")["help"] == NAME_HELP.format("Pat Doe's ")
        page.fill("#set-user_name", "")
        assert path_row(page, "user_name")["help"] == NAME_HELP.format("")
        clean(errors)
    over = {"GET /api/bootstrap": states(mirror="will_be_created", vendors="not_reachable", tracker="not_found")}
    for theme in ("light", "dark"):
        with open_page(hz, "#/settings", theme, overrides=over, settings={"people_seed_path": ""}) as (page, errors, requests):
            got = {key: path_row(page, key) for key, _, _ in PATH_ROWS}
            assert {key: (row["status"], row["clear"]) for key, row in got.items()} == {
                "mirror_root": ("Will be created", True), "vendors_root": ("Not reachable (no answer within 1 s)", True),
                "tracker_path": ("Not found", True), "matrix_path": ("Found", True),
                "people_seed_path": ("Not set", False)}, got
            assert [p for p in contrast_problems(page) if "set-path" in p] == [], theme
            text_rules(page)
            clean(errors)
    with open_page(hz, "#/settings", overrides=over) as (page, errors, requests):
        tracker = page.input_value("#set-tracker_path")
        page.click("#set-paths .set-path-clear[aria-label='Clear the renewals tracker']")
        assert wait_body(requests, "PATCH", "/api/settings") == {"tracker_path": ""}
        page.wait_for_function("document.getElementById('set-tracker_path').value === ''")
        page.wait_for_function("(id) => !document.getElementById(id).closest('.set-row').querySelector('.set-path-status').hidden",
                               arg="set-tracker_path")
        assert (path_row(page, "tracker_path")["status"], path_row(page, "tracker_path")["clear"]) == ("Not set", False)
        toast_action(page, "Undo")
        assert wait_body(requests, "PATCH", "/api/settings", count=2) == {"tracker_path": tracker}
        page.wait_for_function("(v) => document.getElementById('set-tracker_path').value === v", arg=tracker)
        assert (path_row(page, "tracker_path")["status"], path_row(page, "tracker_path")["clear"]) == ("Not found", True)
        # an edit hides the line about the saved path until it is saved or reverted
        page.fill("#set-matrix_path", r"C:\Other\Matrix.xlsx")
        assert path_row(page, "matrix_path")["status"] is None
        page.click("#set-paths button:has-text('Revert')")
        assert path_row(page, "matrix_path")["status"] == "Found"
        clean(errors)
    with open_page(hz, "#/settings", width=1100, height=700, overrides=over) as (page, errors, requests):
        got = page.evaluate(FITS_JS, "#main .set-path-line, #main .set-path-status")
        assert got["overflow"] <= 1 and not got["cut"], got
        clean(errors)


PRIVATE_LABEL = "Private lines for Claude"
PRIVATE_HELP = ("On: private lines are copied to the folder Claude reads too, marked (private). Off: they are left "
                "out, but the daily backups there still hold every line. Recaps you saved with Include private keep "
                "them.")
# The switch for private lines: its row's label and help, the field in the row above it, and the switch's state
PRIVATE_ROW_JS = """() => { const sw = document.getElementById('set-claude_include_private');
  if (!sw) return null; const row = sw.closest('.set-row'); const above = row.previousElementSibling;
  return {label: row.querySelector('.set-label label').textContent, help: row.querySelector('.set-help').textContent,
          role: sw.getAttribute('role'), checked: sw.checked, section: sw.closest('.set-section').id,
          above: above && above.querySelector('input') ? above.querySelector('input').id : null}; }"""


def t_settings_private_switch(hz):
    """Settings, Paths: right under the folder Claude reads, the switch for private lines. It is on,
    as private lines have always been copied there, and its label and help say what happens either way (the label is
    the name Help and the files give it). A click saves {"claude_include_private": false} at once, and the page shows
    the saved state when it opens again; Space turns it back on. Light and dark: contrast and text rules."""
    from daybook import help_text
    assert help_text.PRIVATE_SWITCH == PRIVATE_LABEL
    want = {"label": PRIVATE_LABEL, "help": PRIVATE_HELP, "role": "switch", "checked": True, "section": "set-paths",
            "above": "set-mirror_root"}
    for theme in ("light", "dark"):
        with open_page(hz, "#/settings", theme) as (page, errors, requests):
            assert page.evaluate(PRIVATE_ROW_JS) == want, page.evaluate(PRIVATE_ROW_JS)
            mine = [p for p in contrast_problems(page) if "Private lines for" in p or "On: private lines" in p]
            assert mine == [], (theme, mine)
            text_rules(page)
            clean(errors)
    with open_page(hz, "#/settings") as (page, errors, requests):
        page.click("#set-claude_include_private")
        assert wait_body(requests, "PATCH", "/api/settings") == {"claude_include_private": False}
        page.wait_for_function("!document.getElementById('set-claude_include_private').checked")
        assert requests.db["settings"]["claude_include_private"] is False
        assert len(requests.find("PATCH", "/api/settings")) == 1          # saved at once: no Save button involved
        page.evaluate("location.hash = '#/library/vendors'")
        page.wait_for_selector(".lib-table tbody tr.lib-row")
        page.evaluate("location.hash = '#/settings'")
        page.wait_for_selector("#set-claude_include_private")
        assert page.evaluate(PRIVATE_ROW_JS)["checked"] is False
        page.focus("#set-claude_include_private")
        page.keyboard.press("Space")
        assert wait_body(requests, "PATCH", "/api/settings", count=2) == {"claude_include_private": True}
        page.wait_for_function("document.getElementById('set-claude_include_private').checked")
        assert requests.db["settings"]["claude_include_private"] is True
        clean(errors)


def t_keyboard(hz):
    with open_page(hz, "#/library/vendors") as (page, errors, requests):
        page.focus(".lib-search")
        page.keyboard.press("Tab")            # sort select
        page.keyboard.press("Tab")            # show hidden
        page.keyboard.press("Tab")            # first row link
        assert page.evaluate("document.activeElement.classList.contains('lib-name')")
        page.keyboard.press("Tab")            # its pin button, visible while focused
        assert page.evaluate("document.activeElement.dataset.fk").startswith("pin-")
        opacity = page.evaluate("getComputedStyle(document.activeElement).opacity")
        assert opacity == "1", opacity
        ring = page.evaluate("getComputedStyle(document.activeElement).outlineStyle")
        assert ring == "solid", ring
        page.keyboard.press("Enter")
        requests.wait_for("PATCH", "/api/categories/*")
        clean(errors)
    with open_page(hz, "#/category/1") as (page, errors, requests):
        page.focus("[data-fk='more']")
        page.keyboard.press("Enter")
        page.wait_for_selector(".menu .menu-item")
        page.keyboard.press("ArrowDown")
        page.keyboard.press("Enter")          # Hide from the Library
        assert wait_body(requests, "PATCH", "/api/categories/1") == {"hidden": True}
        page.wait_for_selector(".rec-sub >> text=Hidden")
        clean(errors)


def t_record_composer_late_failure(hz):
    """A note whose save fails after the next one was started is put back, never dropped (G3)."""
    with open_page(hz, "#/category/1") as (page, errors, requests):
        page.wait_for_selector(".rec-composer-input")
        page.evaluate(FAIL_FIRST_NOTE_JS)
        page.fill(".rec-composer-input", "Keep this text")
        page.press(".rec-composer-input", "Enter")
        page.keyboard.type("Next")
        page.wait_for_selector(f".toast.error >> text={NOT_SAVED_TOAST}")
        value = page.input_value(".rec-composer-input")
        assert "Keep this text" in value and "Next" in value, value
        page.click(".nav-item[data-nav='history']")
        wait_hash(page, "#/history")
        page.go_back()
        page.wait_for_selector(".rec-composer-input")
        assert "Keep this text" in page.input_value(".rec-composer-input"), page.input_value(".rec-composer-input")
        clean(errors)


def t_person_topic_link(hz):
    """Editing a person linked to a topic keeps the link: the form lists it and Save sends only what changed (G4)."""
    with open_page(hz, "#/people") as (page, errors, requests):
        requests.db["people"][2]["vendor_category_id"] = 12          # Marcus Oyelaran, linked to the AI tools intake topic
        page.evaluate("async () => (await import('/static/js/state.js')).refreshPeople()")
        page.evaluate("location.hash = '#/person/3'")
        page.wait_for_selector(".per-card >> text=AI tools intake")
        page.click("[data-fk='edit']")
        page.wait_for_selector("#edit-vendor")
        assert page.input_value("#edit-vendor") == "12", page.input_value("#edit-vendor")
        page.fill("#edit-role", "M365 business owner")
        page.click(".per-edit button[type='submit']")
        assert wait_body(requests, "PATCH", "/api/people/3") == {"role": "M365 business owner"}
        clean(errors)


def t_record_sync_outcomes(hz):
    """A conflict copy offers no Overwrite (the server cannot overwrite then), and a sync action that leaves the
    vendor paused says so instead of reporting success (G6)."""
    with open_page(hz, "#/category/4") as (page, errors, requests):
        banner = page.locator(".rec-banner")
        assert "conflict copy" in banner.inner_text()
        assert banner.locator("button", has_text="Overwrite with app version").count() == 0
        clean(errors)

    def still_paused(req):
        import fe_mocks
        v = fe_mocks.sync_vendor(req.db, req.params["category_id"])     # the server's state changes too
        v["status"] = "paused_conflict"
        v["detail"] = "Conflict copy: Kestrelware_Notes (1).md"
        return dict(v)
    over = {"POST /api/sync/{category_id}/overwrite": still_paused, "POST /api/sync/{category_id}/resume": still_paused}
    with open_page(hz, "#/category/2", overrides=over) as (page, errors, requests):
        page.locator(".rec-banner button", has_text="Overwrite with app version").click()
        page.click(".modal .btn.danger")
        requests.wait_for("POST", "/api/sync/2/overwrite")
        page.wait_for_selector(".toast >> text=Still paused")
        assert page.locator(".toast", has_text="now matches the app").count() == 0
        page.wait_for_selector(".rec-banner >> text=conflict copy")
        page.locator(".rec-banner button", has_text="Check again").click()
        requests.wait_for("POST", "/api/sync/2/resume")
        page.wait_for_timeout(300)
        assert page.locator(".toast", has_text="Checked again").count() == 0
        clean(errors)


def t_record_paused_reason_once(hz):
    """A paused vendor's record gives the reason once, for every pause reason: the banner's sentence says it, the
    server's detail (which restates it, "Edited outside the app") is not shown under it, and the sync line above
    says only "Paused". A conflict copy's name goes into the sentence (the detail is where the server names it).
    A missing folder's banner says so once too, and a file not written says when it is tried again once: the server's
    detail says it ."""
    for cid, reason in ((2, "changed outside sam daybook"), (6, "already"), (4, "conflict cop"), (8, "not where it was")):
        with open_page(hz, f"#/category/{cid}") as (page, errors, requests):
            page.wait_for_selector(".rec-banner")
            text = page.inner_text(".rec-banner .banner-text")
            assert text.lower().count(reason) == 1, (cid, text)
            assert page.locator(".rec-banner-detail").count() == 0, (cid, text)
            if cid == 4:
                assert "Aldertree_Notes-LAPTOP-7Q2.md" in text and "check again" in text, text
            if cid != 8:
                line = page.inner_text(".rec-sync-text")
                assert line.startswith("Paused, last written") or line == "Paused", (cid, line)
                assert reason not in line.lower(), (cid, line)
            clean(errors)
    with open_page(hz, "#/category/7") as (page, errors, requests):
        page.wait_for_selector(".rec-banner.error")
        assert page.inner_text(".rec-banner .banner-text") == MOSSGATE_ERROR, page.inner_text(".rec-banner .banner-text")
        clean(errors)


# Each node's own marker in the record timeline: [block id, depth, "<shape> <width>" or "hidden"].
OUTLINE_MARKERS_JS = """(ids) => ids.map((id) => {
  const li = document.querySelector(`.rec-timeline .pg-node[data-block-id="${id}"]`);
  if (!li) return [id, null, 'missing'];
  let depth = -1;
  for (let n = li.parentElement; n; n = n.parentElement) if (n.matches('ul.pg-outline')) depth += 1;
  const s = getComputedStyle(li.querySelector(':scope > .pg-line .pg-bullet'), '::before');
  if (s.visibility === 'hidden') return [id, depth, 'hidden'];
  const shape = parseFloat(s.borderTopWidth) > 0 && s.backgroundColor === 'rgba(0, 0, 0, 0)' ? 'ring'
    : s.borderTopLeftRadius === '50%' ? 'dot' : s.borderTopLeftRadius === '1px' ? 'square' : 'other';
  return [id, depth, `${shape} ${s.width}`];
})"""


def t_outline_bullet_depths(hz):
    """Read-only outlines use the day note's markers: dot, ring, small square, then again at every depth (0 to 9
    here; an empty block's children show at its depth), and headings keep no marker."""
    def node(bid, body, kids=(), kind="bullet", level=0):
        stamp = "2026-11-03T09:00:00.000000"
        block = {"id": bid, "day": "2026-11-03", "parent_id": None, "position": 1.0, "kind": kind, "level": level,
                 "body": body, "private": False, "eff_private": False, "task_ref": None, "collapsed": False,
                 "conflict_of": None, "created_at": stamp, "updated_at": stamp, "deleted_at": None,
                 "categories": [{"id": 1, "inherited": False}], "task": None, "ref_task": None}
        return {"block": block, "children": list(kids)}

    deep = node("deep-9", "Depth nine")
    for i in range(8, 4, -1):
        deep = node(f"deep-{i}", f"Depth {i}", [deep])
    deep = node("deep-4", "## Sub heading", [deep], kind="heading", level=2)
    deep = node("deep-3", "Depth three", [deep])
    deep = node("deep-e", "", [deep])                       # empty: its child shows at its depth
    deep = node("deep-2", "Depth two", [deep])
    deep = node("deep-1", "Depth one", [deep])
    deep = node("deep-0", "## @Quillstream deep outline", [deep], kind="heading", level=2)
    top = node("deep-r", "Top-level bullet")

    def rec(req):
        import fe_mocks
        r = fe_mocks.h_record(req)
        timeline = [dict(d) for d in r["timeline"]]
        timeline[0]["entries"] = list(timeline[0]["entries"]) + [deep, top]
        return dict(r, timeline=timeline)

    expected = [["deep-r", 0, "dot 5px"], ["deep-0", 0, "hidden"], ["deep-1", 1, "ring 6px"],
                ["deep-2", 2, "square 4px"], ["deep-3", 3, "dot 5px"], ["deep-4", 4, "hidden"],
                ["deep-5", 5, "square 4px"], ["deep-6", 6, "dot 5px"], ["deep-7", 7, "ring 6px"],
                ["deep-8", 8, "square 4px"], ["deep-9", 9, "dot 5px"]]
    with open_page(hz, "#/category/1", overrides={"GET /api/categories/{id}/record": rec}) as (page, errors, requests):
        page.wait_for_selector(".rec-timeline .pg-node[data-block-id='deep-9']")
        got = page.evaluate(OUTLINE_MARKERS_JS, [e[0] for e in expected])
        assert got == expected, got
        assert page.locator(".pg-node[data-block-id='deep-e']").count() == 0
        clean(errors)


def t_record_undated_notice(hz):
    """Contract 2: a notice date that is not a date shows in Key dates as "Non-renewal notice by: TBD" (or "not set"
    for an empty cell), after the dated items and never past due; the End Date item's "Notice date not set" flag
    shows wherever "PO not issued" does; Make task sends the item's key (the server makes a task without a due)."""
    talmere = ".rec-feed[data-row-key='tracker:talmere data fabric#1']"
    with open_page(hz, "#/category/7") as (page, errors, requests):
        rows = page.locator(f"{talmere} .rec-date")
        assert rows.count() == 2, rows.count()
        end, undated = rows.nth(0), rows.nth(1)
        assert end.locator(".rec-date-label").inner_text() == "Term ends"
        assert " ".join(end.locator(".rec-date-when").inner_text().split()) == "Dec 31, 2026 in 58 days"
        assert end.locator(".rec-date-flags .badge").all_inner_texts() == ["PO not issued", "Notice date not set"]
        assert undated.locator(".rec-date-label").inner_text() == "Non-renewal notice by: TBD"
        assert "is-past" not in (undated.get_attribute("class") or "") and undated.locator(".badge").count() == 0
        assert undated.locator(".rec-date-when").count() == 0
        page.locator(f"{talmere} summary").click()
        details = page.inner_text(f"{talmere} .rec-fields")
        assert "Non-renewal Notice By" not in details and "TBD" not in details, details   # the row shows it
        # the link picker lists the row with the text, not an empty date
        page.click("[data-fk='link-row']")
        page.fill(".rec-link-pop input", "talmere")
        page.wait_for_function("document.querySelectorAll('.rec-link-row').length === 1")
        meta = page.inner_text(".rec-link-row .rec-link-text .meta")
        assert meta.endswith("Term ends Dec 31, Non-renewal notice by: TBD"), meta
        page.keyboard.press("Escape")
        undated.locator("button", has_text="Make task").click()
        assert wait_body(requests, "POST", "/api/feed/make-task") == {"key": "tracker:talmere data fabric#1|notice"}
        made = requests.last("POST", "/api/feed/make-task")["response"]
        assert "due:" not in made["body"], made["body"]
        page.wait_for_selector(".pg-task >> text=Talmere Data Fabric: non-renewal notice by TBD")
        task = page.locator(".pg-task", has_text="Talmere Data Fabric: non-renewal notice by TBD")
        assert task.locator(".chip-due").count() == 0                    # no due date
        clean(errors)
    with open_page(hz, "#/category/8") as (page, errors, requests):
        labels = page.locator(".rec-feed[data-row-key='tracker:cinderpath#1'] .rec-date-label").all_inner_texts()
        assert labels == ["Term ends", "Non-renewal notice by: not set"], labels
        clean(errors)

    def undated_first(req):
        import fe_mocks
        r = fe_mocks.h_record(req)
        return dict(r, key_dates=sorted(r["key_dates"], key=lambda it: it["date"] is not None))
    with open_page(hz, "#/category/7", overrides={"GET /api/categories/{id}/record": undated_first}) as (page, errors, requests):
        labels = page.locator(f"{talmere} .rec-date-label").all_inner_texts()
        assert labels == ["Term ends", "Non-renewal notice by: TBD"], labels
        clean(errors)
    with open_page(hz, "#/library/vendors") as (page, errors, requests):
        cell = page.locator(".lib-row", has=page.locator(".lib-name", has_text="Mossgate")).locator(".lib-next")
        assert cell.locator(".badge").all_inner_texts() == ["PO not issued", "Notice date not set"]
        clean(errors)


def t_record_text_dates(hz):
    """A notice-by value that is not a date (TBD) still shows in the row's details (G7)."""
    def rec(req):
        import fe_mocks
        r = fe_mocks.h_record(req)
        items = [dict(it) for it in r["key_dates"] if not (it["row_key"] == "tracker:quillstream#1" and it["kind"] == "notice")]
        for it in items:
            if it["row_key"] == "tracker:quillstream#1":
                it["fields"] = dict(it["fields"], **{"Non-renewal Notice By": "TBD"})
        return dict(r, key_dates=items)
    with open_page(hz, "#/category/1", overrides={"GET /api/categories/{id}/record": rec}) as (page, errors, requests):
        card = page.locator(".rec-feed[data-row-key='tracker:quillstream#1']")
        card.locator("summary").click()
        text = card.inner_text()
        assert "Non-renewal Notice By" in text and "TBD" in text, text
        assert "End Date" not in text, text                      # shown as the Term ends date already
        clean(errors)


def t_search_task_titles(hz):
    """Task results show the task text (dates as chips, not ISO in the title), with the matched words marked (G9)."""
    def search(req):
        import fe_mocks
        r = fe_mocks.search(req.db, "revised")
        for t in r["tasks"]:
            t["snippet"] = "Send <mark>revised</mark> order form to the rep 2026-10-30 Oct 30, 2026 Caleb Nwosu"
        return r
    with open_page(hz, "#/search?q=revised", overrides={"GET /api/search": search}) as (page, errors, requests):
        page.wait_for_selector(".srch-group .pg-task-text")
        title = page.locator(".srch-group .pg-task-text").first
        text = title.text_content()
        assert text.startswith("Send revised order form") and not re.search("[0-9]{4}-[0-9]{2}-[0-9]{2}", text), text
        assert title.locator("mark").all_inner_texts() == ["revised"], title.inner_html()
        clean(errors)


def t_palette_pages(hz):
    """Typing a page name in the palette and pressing Enter opens that page; Search for comes last (G10)."""
    for q, target in (("settings", "#/settings"), ("recap", "#/recap"), ("history", "#/history"), ("people", "#/people"),
                      ("hyl", "#/category/2")):
        with open_page(hz, "#/library/vendors") as (page, errors, requests):
            page.keyboard.press("Control+k")
            page.wait_for_selector(".palette-input")
            page.keyboard.type(q)
            page.wait_for_timeout(150)
            labels = page.locator(".palette-item-label").all_inner_texts()
            assert labels[-1].startswith("Search for"), labels
            page.keyboard.press("Enter")
            wait_hash(page, target)
            clean(errors)


def t_library_hide_keeps_focus(hz):
    """Hiding a row from the keyboard moves focus to the next row's name, not the page body (G11)."""
    with open_page(hz, "#/library/vendors") as (page, errors, requests):
        rows = page.locator(".lib-row")
        names = rows.locator(".lib-name").all_inner_texts()
        cid = rows.nth(1).get_attribute("data-category-id")
        page.focus(f"[data-fk='hide-{cid}']")
        page.keyboard.press("Enter")
        page.wait_for_selector(f".lib-row[data-category-id='{cid}']", state="detached")
        assert page.evaluate("document.activeElement.classList.contains('lib-name')"), page.evaluate("document.activeElement.tagName")
        assert page.evaluate("document.activeElement.textContent") == names[2], (names, page.evaluate("document.activeElement.textContent"))
        clean(errors)


def t_settings_planned_async(hz):
    """Settings draws at once; Planned writes loads into its own slot (H1)."""
    with open_page(hz, "#/library/vendors") as (page, errors, requests):
        held = []
        page.route("**/api/sync/planned", lambda route: held.append(route))
        page.evaluate("location.hash = '#/settings'")
        page.wait_for_selector("#main .set-cats tbody tr", timeout=1000)
        assert "Loading planned writes." in page.inner_text("#main .set-planned")
        assert page.get_attribute(".nav-item[data-nav='settings']", "aria-current") == "page"
        deadline = time.monotonic() + 3
        while not held and time.monotonic() < deadline:
            page.wait_for_timeout(20)
        held[0].fallback()
        page.wait_for_selector("#main .set-planned-table tbody tr")
        page.unroute("**/api/sync/planned")
        clean(errors)


def t_settings_focus(hz):
    """Choosing a theme or a sync mode with the keyboard, or refreshing Planned writes, keeps focus on that button (H6)."""
    with open_page(hz, "#/settings") as (page, errors, requests):
        page.focus("#main .set-seg button[data-value='dark']")
        page.keyboard.press("Enter")
        wait_body(requests, "PATCH", "/api/settings")
        page.wait_for_timeout(500)
        assert page.evaluate("document.activeElement.dataset.value") == "dark"
        page.focus("#main .set-seg button[data-value='dry_run']")
        page.keyboard.press("Enter")
        requests.wait_for("POST", "/api/sync/mode")
        page.wait_for_timeout(500)
        assert page.evaluate("document.activeElement.dataset.value") == "dry_run"
        page.focus("button[aria-label='Refresh planned writes']")
        before = len(requests.find("GET", "/api/sync/planned"))
        page.keyboard.press("Enter")
        requests.wait_for("GET", "/api/sync/planned", count=before + 1)
        page.wait_for_timeout(300)
        assert page.evaluate("document.activeElement.getAttribute('aria-label')") == "Refresh planned writes"
        clean(errors)


def t_record_first_write(hz):
    """When a vendor's first notes file is written while its record is open, Open notes file turns on (Gm2)."""
    import fe_mocks
    with open_page(hz, "#/category/5") as (page, errors, requests):
        page.wait_for_selector("[data-fk='open-notes']")
        assert page.is_disabled("[data-fk='open-notes']")
        v = fe_mocks.sync_vendor(requests.db, 5)
        v.update(status="ok", last_written_at="2026-11-03T15:44:00.000000", detail=None)
        page.evaluate("async () => (await import('/static/js/state.js')).refreshSync()")
        page.wait_for_function("!document.querySelector(\"[data-fk='open-notes']\").disabled")
        page.click("[data-fk='open-notes']")
        assert wait_body(requests, "POST", "/api/open") == {"target": "notes_file", "category_id": 5}
        clean(errors)


FAIL_FIRST_NOTE_JS = """() => { const orig = window.fetch; let first = true;
  window.fetch = function (url, init) {
    if (first && String(url).includes('/api/categories/1/note') && init && init.method === 'POST') {
      first = false;
      return new Promise((_, reject) => setTimeout(() => reject(new TypeError('Failed to fetch')), 1500));
    }
    return orig.apply(this, arguments);
  }; }"""


def t_contrast_hover_and_active(hz):
    """Secondary text stays AA on a hovered row and on the keyboard-selected row of the palette and menus (H5, Hm1)."""
    problems = []
    for theme in ("light", "dark"):
        for route, row in (("#/library/vendors", ".lib-row"), ("#/history", ".hist-day, .list-row"), ("#/people", ".ppl-row"),
                           ("#/category/1", ".pg-task"), ("#/settings", ".set-deleted-row")):
            with open_page(hz, route, theme, height=1600) as (page, errors, requests):
                page.wait_for_selector(row)
                rows = page.locator(row)
                for i in range(min(3, rows.count())):
                    if not rows.nth(i).is_visible():
                        continue
                    rows.nth(i).hover()
                    page.wait_for_timeout(200)          # hover transitions
                    problems += [f"{theme} {route} hover {i}: {p}" for p in contrast_problems(page)]
                clean(errors)
        with open_page(hz, "#/library/vendors", theme) as (page, errors, requests):
            page.keyboard.press("Control+k")
            page.wait_for_selector(".palette-input")
            page.keyboard.type("val")
            page.wait_for_selector(".palette-item.active .palette-item-sub")
            page.mouse.move(0, 0)
            page.wait_for_timeout(200)
            problems += [f"{theme} palette: {p}" for p in contrast_problems(page)]
            page.keyboard.press("Escape")
            page.focus(".nav-foot .icon-btn[aria-label='More']")
            page.keyboard.press("Enter")
            page.wait_for_selector(".menu .menu-item:focus")
            page.wait_for_timeout(200)
            problems += [f"{theme} menu: {p}" for p in contrast_problems(page)]
            clean(errors)
    assert not problems, "; ".join(problems[:8])


LONG_NAME = "Thomson_Reuters_Westlaw_Edge_Academic_License"

FITS_JS = """(sel) => { const m = document.getElementById('main'); const edge = m.getBoundingClientRect().left + m.clientWidth;
  const out = Array.from(document.querySelectorAll(sel)).filter((el) => el.getClientRects().length)
    .map((el) => [el.textContent.trim().slice(0, 30), Math.round(el.getBoundingClientRect().right), Math.round(edge)])
    .filter(([, right, e]) => right > e + 1);
  return {overflow: m.scrollWidth - m.clientWidth, cut: out}; }"""

TITLE_JS = """() => { const t = document.querySelector('.rec-title'); const r = document.createRange(); r.selectNodeContents(t);
  const a = document.querySelector('.rec-header .pg-header-actions').getBoundingClientRect();
  return [Math.round(r.getBoundingClientRect().right), Math.round(a.left)]; }"""

# The parts of every Key dates row (label, date, each flag, Make task), measured by their text as drawn (a word too
# wide for its column spills out of its box): pairs that overlap, text that spills out of its part, parts outside
# the card.
KEY_DATE_ROWS_JS = """() => {
  const hits = [], spill = [], out = [];
  const box = (el) => { const r = document.createRange(); r.selectNodeContents(el); return r.getBoundingClientRect(); };
  for (const row of document.querySelectorAll('.rec-date')) {
    const card = row.closest('.rec-feed').getBoundingClientRect();
    const parts = [row.querySelector('.rec-date-label'), row.querySelector('.rec-date-when'),
                   ...row.querySelectorAll('.rec-date-flags .badge'), row.querySelector('.btn')]
      .filter(Boolean).map((el) => [el.textContent.trim(), el.getBoundingClientRect(), box(el)]);
    for (let i = 0; i < parts.length; i++) {
      const [ta, ea, a] = parts[i];
      if (a.left < ea.left - 0.5 || a.right > ea.right + 0.5 || a.top < ea.top - 0.5 || a.bottom > ea.bottom + 0.5) spill.push(ta);
      if (ea.left < card.left - 0.5 || ea.right > card.right + 0.5) out.push(ta);
      for (let j = i + 1; j < parts.length; j++) {
        const [tb, , b] = parts[j];
        if (a.left < b.right - 0.5 && b.left < a.right - 0.5 && a.top < b.bottom - 0.5 && b.top < a.bottom - 0.5) hits.push([ta, tb]);
      }
    }
  }
  return {hits, spill, out};
}"""


def t_layout_narrow(hz):
    """At 1100 to 1440 px with the radar docked, and with a long single-word vendor name, the Library table, the
    record header, and Settings fit the center column: nothing is cut off or hidden under the radar (H3, H4). Key
    dates rows with two flags ("PO not issued", "Notice date not set") keep every part apart inside the card."""
    for width, height in ((1100, 700), (1150, 800), (1280, 800), (1440, 900)):
        with open_page(hz, "#/people", width=width, height=height) as (page, errors, requests):
            requests.db["categories"][0]["name"] = LONG_NAME
            page.evaluate("async () => (await import('/static/js/state.js')).refreshCategories()")
            page.evaluate("location.hash = '#/library/vendors'")
            page.wait_for_selector(".lib-row")
            got = page.evaluate(FITS_JS, "#main thead th")
            assert got["overflow"] <= 1 and not got["cut"], (width, got)
            page.evaluate("location.hash = '#/category/1'")
            page.wait_for_selector(".rec-title")
            text_right, actions_left = page.evaluate(TITLE_JS)
            assert text_right <= actions_left, (width, text_right, actions_left)
            got = page.evaluate(FITS_JS, "#main .page-header")
            assert got["overflow"] <= 1 and not got["cut"], (width, got)
            for cid in (1, 7):
                page.evaluate(f"location.hash = '#/category/{cid}'")
                page.wait_for_selector(f".rec-title >> text={'Mossgate' if cid == 7 else LONG_NAME}")
                page.wait_for_selector(".rec-date")
                got = page.evaluate(KEY_DATE_ROWS_JS)
                assert not got["hits"] and not got["spill"] and not got["out"], (width, cid, got)
            clean(errors)
    with open_page(hz, "#/settings", width=1100, height=700) as (page, errors, requests):
        page.wait_for_selector(".set-feed-status .mono")
        got = page.evaluate(FITS_JS, "#main .set-seg, #main .set-feed-status .mono, #main .set-planned-head")
        assert got["overflow"] <= 1 and not got["cut"], got
        clean(errors)


# Sources drive the screens: what a path that is not set up hides, and the lines it shows
NO_RENEWAL_SOURCE = {"tracker_path": "", "matrix_path": ""}
NO_TRACKER_ROWS = "No tracker rows are loaded. Set up a renewals tracker in Settings, Renewal dates."
NO_PEOPLE = "No people yet. Click Add person, or type wait: and a name in a task to add someone as you go."
NO_VENDORS_FOLDER = "Set a Vendors folder in Paths to use vendor notes files."
NO_RENEWAL_SOURCES_JS = """async () => { const s = await import('/static/js/state.js');
  s.setSources({...s.state.sources, tracker: {state: 'not_set_up', path: ''}, matrix: {state: 'not_set_up', path: ''}}); }"""
HEADS_JS = "() => Array.from(document.querySelectorAll('.lib-table thead th'), (th) => th.textContent.trim())"
SORTS_JS = "() => Array.from(document.querySelectorAll('.lib-toolbar select option'), (o) => o.value)"
SHOWN_JS = "(sel) => Array.from(document.querySelectorAll(sel)).filter((e) => e.getClientRects().length > 0).length"


def lines_of(page, selector):
    """The element's text, one entry per line on screen."""
    return [line.strip() for line in page.inner_text(selector).split("\n") if line.strip()]


def t_record_without_renewal_source(hz):
    """Neither renewal source is set up: a record page has no Key dates section and no Link a row; the other sections
    stay. The matrix alone brings both back. With a source set up but no rows loaded at all, Link a row says so
   ; a search that finds nothing still says No rows match."""
    with open_page(hz, "#/category/1", settings=NO_RENEWAL_SOURCE) as (page, errors, requests):
        page.wait_for_selector(".rec-timeline")
        assert page.locator("section[aria-label='Key dates']").count() == 0
        assert page.locator("[data-fk='link-row']").count() == 0
        text = page.inner_text("#main")
        assert "Key dates" not in text and "Link a row" not in text, text[:300]
        assert page.locator("section[aria-label='Open tasks']").count() == 1
        assert requests.last("GET", "/api/categories/1/record")["response"]["key_dates"] == []   # as the server
        text_rules(page)
        clean(errors)
    with open_page(hz, "#/category/1", settings={"tracker_path": ""}) as (page, errors, requests):
        page.wait_for_selector(".rec-feed >> text=Contract matrix")
        assert page.locator("section[aria-label='Key dates']").count() == 1
        assert page.locator("[data-fk='link-row']").count() == 1
        clean(errors)
    with open_page(hz, "#/category/1", overrides={"GET /api/feed/rows": lambda req: {"rows": []}}) as (page, errors, requests):
        page.click("[data-fk='link-row']")
        page.wait_for_selector(f".rec-link-pop .empty >> text={NO_TRACKER_ROWS}", timeout=2000)
        page.fill(".rec-link-pop input", "tidewell")
        page.wait_for_selector(".rec-link-pop .empty >> text=No rows match.", timeout=2000)
        assert NO_TRACKER_ROWS not in page.inner_text(".rec-link-pop")
        clean(errors)


def t_people_without_people_source(hz):
    """No people file and no contract matrix: People has no Reload people from files, so its More button goes (Add
    person stays), and with nobody added yet the empty line names only what works without files.
    Either file alone brings the menu item back."""
    import fe_mocks

    def nobody(req):
        req.db["people"].clear()
        return fe_mocks.h_bootstrap(req)

    settings = {"people_seed_path": "", "matrix_path": ""}
    for theme in ("light", "dark"):
        with open_page(hz, "#/people", theme, settings=settings, overrides={"GET /api/bootstrap": nobody}) as (page, errors, requests):
            page.wait_for_selector(".ppl-list .empty")
            assert page.inner_text(".ppl-list") == NO_PEOPLE
            assert page.evaluate(SHOWN_JS, "button[aria-label='More people actions']") == 0
            assert page.is_visible(".ppl button:has-text('Add person')")
            assert [p for p in contrast_problems(page) if "empty" in p] == [], theme
            text_rules(page)
            clean(errors)
    for blank in ("people_seed_path", "matrix_path"):
        with open_page(hz, "#/people", settings={blank: ""}) as (page, errors, requests):
            page.click("button[aria-label='More people actions']")
            assert page.locator(".menu-item").all_inner_texts() == ["Reload people from files"], blank
            page.click(".menu-item >> text=Reload people from files")
            requests.wait_for("POST", "/api/people/refresh-seed")
            page.wait_for_selector(".toast >> text=People refreshed")
            clean(errors)
    # the server read neither file (they were cleared after the page drew): one toast that says so, not "0 added"
    nothing = {"POST /api/people/refresh-seed": lambda req: {"added": 0, "updated": 0, "skipped": 0, "warnings": [],
                                                             "sources_read": 0}}
    with open_page(hz, "#/people", overrides=nothing) as (page, errors, requests):
        page.click("button[aria-label='More people actions']")
        page.click(".menu-item >> text=Reload people from files")
        requests.wait_for("POST", "/api/people/refresh-seed")
        page.wait_for_selector(f".toast >> text={NO_PEOPLE_FILES}")
        page.wait_for_timeout(200)
        assert page.locator(".toast .toast-text").all_inner_texts() == [NO_PEOPLE_FILES], page.locator(".toast").all_inner_texts()
        clean(errors)


def t_library_without_vendors_folder(hz):
    """No Vendors folder: the Library has no Sync column. No renewal source: no Next date column and no Next date
    sort (a sort picked earlier falls back to last activity). Each follows its own source."""
    with open_page(hz, "#/library/vendors", settings={"vendors_root": ""}) as (page, errors, requests):
        page.wait_for_selector(".lib-row")
        assert page.evaluate(HEADS_JS) == ["Name", "Open tasks", "Last note", "Next date", "Actions"], page.evaluate(HEADS_JS)
        assert page.locator(".lib-sync-col").count() == 0
        assert page.locator(".lib-next").count() == page.locator(".lib-row").count() == 9
        clean(errors)
    with open_page(hz, "#/library/vendors", settings=NO_RENEWAL_SOURCE) as (page, errors, requests):
        page.wait_for_selector(".lib-row")
        assert page.evaluate(HEADS_JS) == ["Name", "Open tasks", "Last note", "Sync", "Actions"], page.evaluate(HEADS_JS)
        assert page.locator(".lib-next").count() == 0
        assert page.evaluate(SORTS_JS) == ["activity", "name"], page.evaluate(SORTS_JS)
        assert "Next date" not in page.inner_text("#main")
        text_rules(page)
        clean(errors)
    with open_page(hz, "#/library/topics", settings={"vendors_root": "", **NO_RENEWAL_SOURCE}) as (page, errors, requests):
        page.wait_for_selector(".lib-row")
        assert page.evaluate(HEADS_JS) == ["Name", "Open tasks", "Last note", "Actions"], page.evaluate(HEADS_JS)
        clean(errors)
    # Next date picked, then both renewal sources cleared (as a settings save answers): the Library sorts by last activity
    with open_page(hz, "#/library/vendors") as (page, errors, requests):
        page.wait_for_selector(".lib-row")
        page.select_option(".lib-toolbar select", "next")
        assert page.locator(".lib-row .lib-name").first.inner_text() == "Quillstream"
        page.evaluate(NO_RENEWAL_SOURCES_JS)
        # Each tab is its own page, mounted after the hash changes: wait for each one's own table, so the rows read
        # are the new Vendors page's (not the Topics rows still on screen, nor a page whose rows have not loaded)
        page.click(".tab >> text=Topics")
        wait_hash(page, "#/library/topics")
        page.wait_for_selector(".lib-table.is-topics .lib-row")
        page.click(".tab >> text=Vendors")
        wait_hash(page, "#/library/vendors")
        page.wait_for_selector(".lib-table.is-vendors .lib-row")
        assert page.input_value(".lib-toolbar select") == "activity"
        names = page.locator(".lib-table.is-vendors .lib-row .lib-name").all_inner_texts()
        assert names[-1] == "Cobaltine", names                       # last activity: Oct 14 is oldest
        clean(errors)


def t_settings_vendor_sync_without_folder(hz):
    """No Vendors folder: Settings, Vendor sync is its heading and one line, with no mode, live sync or
    planned writes, in light and dark. A folder saved in Paths brings the section back in Dry run, and Clear makes
    it one line again."""
    for theme in ("light", "dark"):
        with open_page(hz, "#/settings", theme, settings={"vendors_root": ""}) as (page, errors, requests):
            page.wait_for_selector("#set-sync")
            assert requests.last("GET", "/api/settings")["response"]["sources"]["vendors"]["state"] == "not_set_up"
            assert lines_of(page, "#set-sync") == ["Vendor sync", NO_VENDORS_FOLDER], lines_of(page, "#set-sync")
            assert page.evaluate(SHOWN_JS, "#set-sync .set-row, #set-sync .set-live, #set-sync .set-planned") == 0
            assert [p for p in contrast_problems(page) if "set-desc" in p] == [], theme
            text_rules(page)
            clean(errors)
    with open_page(hz, "#/settings", settings={"vendors_root": ""}) as (page, errors, requests):
        page.wait_for_selector("#set-sync")
        page.fill("#set-vendors_root", r"C:\Vendors")
        page.press("#set-vendors_root", "Enter")
        assert wait_body(requests, "PATCH", "/api/settings") == {"vendors_root": r"C:\Vendors"}
        page.wait_for_selector(".set-seg[aria-label='Sync mode'] button[aria-pressed='true'] >> text=Dry run")
        page.wait_for_selector("#set-sync button:has-text('Turn on live sync')")
        page.wait_for_selector("#set-sync .set-planned-table")
        assert NO_VENDORS_FOLDER not in page.inner_text("#set-sync")
        assert lines_of(page, "#set-sync")[:3] == ["Vendor sync", SYNC_DESC, SHARED_FOLDER], lines_of(page, "#set-sync")[:3]
        page.click("#set-paths .set-path-clear[aria-label='Clear the Vendors folder']")
        assert wait_body(requests, "PATCH", "/api/settings", count=2) == {"vendors_root": ""}
        page.wait_for_function("([sel, line]) => document.querySelector(sel).innerText.includes(line)",
                               arg=["#set-sync", NO_VENDORS_FOLDER], timeout=2000)
        assert lines_of(page, "#set-sync") == ["Vendor sync", NO_VENDORS_FOLDER], lines_of(page, "#set-sync")
        clean(errors)


# Vendors without folders
NO_VENDORS_YET = ("No vendors yet. Click Add vendor, or set a Vendors folder in Settings, Paths, to list one vendor "
                  "per subfolder.")
KIND_TOPIC_TAKEN = ("Cloud suite rollout is already a topic. To make it a vendor, set its Kind to Vendor in "
                    "Settings, Categories.")
VENDOR_WITH_FOLDER = "A vendor with a folder stays a vendor. Hide it instead."


def t_library_add_vendor(hz):
    """Library, Vendors has Add vendor (Topics has not): a short form that makes a vendor with no folder, so no Vendors
    folder is needed. With no vendors at all, the empty line names both ways, in light and dark. A name is
    required, and a taken name keeps the form open with the reason."""
    import fe_mocks

    def no_vendors(req):
        req.db["categories"][:] = [c for c in req.db["categories"] if c["kind"] != "vendor"]
        return fe_mocks.h_bootstrap(req)

    for theme in ("light", "dark"):
        with open_page(hz, "#/library/vendors", theme, settings={"vendors_root": ""},
                       overrides={"GET /api/bootstrap": no_vendors}) as (page, errors, requests):
            page.wait_for_selector(".lib-list .empty")
            assert page.inner_text(".lib-list") == NO_VENDORS_YET, page.inner_text(".lib-list")
            assert page.locator(".page.lib button:has-text('Add vendor')").count() == 1
            assert [p for p in contrast_problems(page) if "empty" in p or "btn" in p] == [], theme
            text_rules(page)
            clean(errors)
    with open_page(hz, "#/library/vendors", settings={"vendors_root": ""},
                   overrides={"GET /api/bootstrap": no_vendors}) as (page, errors, requests):
        page.wait_for_selector(".lib-list .empty")
        page.click(".page.lib button:has-text('Add vendor')")
        page.wait_for_selector(".modal .modal-title >> text=Add vendor")
        assert page.evaluate("document.activeElement.id") == "lib-add-name"
        page.press("#lib-add-name", "Enter")
        page.wait_for_selector(".modal .pg-error >> text=Type a name.")
        assert not requests.find("POST", "/api/categories")
        page.fill("#lib-add-name", "Cloud suite rollout")                  # a topic has that name
        page.press("#lib-add-name", "Enter")
        requests.wait_for("POST", "/api/categories")
        page.wait_for_selector(f".modal .pg-error >> text={KIND_TOPIC_TAKEN}")
        page.fill("#lib-add-name", "Lowmoor")
        page.press("#lib-add-name", "Enter")
        assert wait_body(requests, "POST", "/api/categories", count=2) == {"name": "Lowmoor", "kind": "vendor"}
        page.wait_for_selector(".modal", state="detached")
        page.wait_for_selector(".lib-row .lib-name >> text=Lowmoor")
        page.wait_for_selector(".toast >> text=Added Lowmoor.")
        assert page.inner_text(".lib-count") == "1 vendor"
        assert page.evaluate("document.activeElement.textContent.trim()") == "Add vendor"
        added = requests.last("POST", "/api/categories")["response"]
        assert (added["kind"], added["folder_path"]) == ("vendor", None), added
        toast_action(page, "Open")
        wait_hash(page, f"#/category/{added['id']}")
        assert errors.http and "409 POST /api/categories" in errors.http[0], errors.http
        clean(errors)
    with open_page(hz, "#/library/topics") as (page, errors, requests):
        page.wait_for_selector(".lib-table.is-topics .lib-row")
        assert page.locator(".page.lib button:has-text('Add vendor')").count() == 0
        clean(errors)


def t_settings_category_kind(hz):
    """Settings, Categories: Kind is a select named for its row. A topic becomes a vendor and a vendor with no folder
    goes back to topic, each saved at once with a toast; once focus leaves the table the row shows the new kind's
    folder cell. A vendor with a folder stays a vendor: the server's reason shows and the select goes back."""
    with open_page(hz, "#/settings") as (page, errors, requests):
        kind = page.locator("select[aria-label='Kind of Cloud suite rollout']")
        assert kind.input_value() == "topic"
        assert kind.locator("option").all_inner_texts() == ["Vendor", "Topic"]
        kind.select_option("vendor")
        assert wait_body(requests, "PATCH", "/api/categories/11") == {"kind": "vendor"}
        page.wait_for_selector(".toast >> text=Cloud suite rollout is now a vendor.")
        requests.wait_for("GET", "/api/categories")
        page.click(".set-cat-filter")                                            # focus leaves the table: it redraws
        row = page.locator(".set-cat-row[data-category-id='11']")
        row.locator("td >> text=No folder").wait_for()
        assert row.locator("select").input_value() == "vendor"
        row.locator("select").select_option("topic")
        assert wait_body(requests, "PATCH", "/api/categories/11", count=2) == {"kind": "topic"}
        page.wait_for_selector(".toast >> text=Cloud suite rollout is now a topic.")
        page.locator("select[aria-label='Kind of Quillstream']").select_option("topic")
        assert wait_body(requests, "PATCH", "/api/categories/1") == {"kind": "topic"}
        page.wait_for_selector(f".toast.error >> text={VENDOR_WITH_FOLDER}")
        page.wait_for_function("document.querySelector(\"select[aria-label='Kind of Quillstream']\").value === 'vendor'")
        assert [c["kind"] for c in requests.db["categories"] if c["id"] in (1, 11)] == ["vendor", "topic"]
        assert errors.http and "400 PATCH /api/categories/1" in errors.http[-1], errors.http
        text_rules(page)
        clean(errors)


NO_FOLDER_LINE = "No vendor folder. Remap to link one."
MENU_ITEMS_JS = "() => Array.from(document.querySelectorAll('.menu .menu-item'), (e) => e.textContent.trim())"


def t_record_vendor_without_folder_needs_vendors_folder_to_remap(hz):
    """A vendor with no folder (made with Add vendor): with no Vendors folder set up, its page says nothing about a
    folder and offers no Remap folder, on the page or in its More menu (the server refuses a remap without a Vendors
    folder). With a Vendors folder set up, the line, its button and the menu item are there, as before."""
    import fe_mocks

    def with_lowmoor(req):
        if fe_mocks.find_category(req.db, 17) is None:
            req.db["categories"].append(fe_mocks._cat(17, "Lowmoor", "vendor", source="user"))
        return fe_mocks.h_bootstrap(req)

    over = {"GET /api/bootstrap": with_lowmoor}
    for settings, remap in (({"vendors_root": ""}, False), ({}, True)):
        with open_page(hz, "#/category/17", settings=settings, overrides=over) as (page, errors, requests):
            page.wait_for_selector(".rec-title >> text=Lowmoor")
            page.wait_for_selector("section[aria-label='Timeline'] >> text=Nothing tagged yet.")
            assert requests.last("GET", "/api/categories/17/record")["response"]["category"]["folder_path"] is None
            head = page.inner_text(".rec-head")
            assert ("Remap" in head, NO_FOLDER_LINE in head) == (remap, remap), (settings, head)
            assert page.locator("[data-fk='remap']").count() == int(remap), settings
            page.click("[data-fk='more']")
            page.wait_for_selector(".menu .menu-item")
            items = page.evaluate(MENU_ITEMS_JS)
            assert ("Remap folder" in items) == remap, (settings, items)
            if not remap:
                assert "Remap" not in page.inner_text("#main") and "Remap" not in page.inner_text(".menu"), items
                assert items == ["Pin to sidebar", "Hide from the Library", "Edit in Settings"], items
            page.keyboard.press("Escape")
            clean(errors)


TASK_TEXT_JS ="() => document.querySelector('#main .task-page').innerText.replace(/\\s+/g, ' ').trim()"
EMIT_JS = "async (name) => (await import('/static/js/state.js')).emit(name)"


def t_task_page_keeps_data_on_failed_reload(hz):
    """A task page loads again on tasks-changed and day-saved. When that reload fails (a server error, or no answer
    at all), the task it shows stays on screen as it was; the next answer draws it again. An answer that the task is
    gone (404) says so, as the first load does."""
    import fe_mocks
    from fe_mocks import MockError

    answer = {"status": 200}

    def task(req):
        if answer["status"] != 200:
            raise MockError(answer["status"], "Task not found" if answer["status"] == 404 else "Service Unavailable")
        return fe_mocks.task_detail(req.db, req.params["id"])

    path = "/api/tasks/t-quillstream-form"
    # task.js imports the Radar's task actions: the real radar.js, not this file's stub
    with open_page(hz, "#/task/t-quillstream-form", isolate=False, overrides={"GET /api/tasks/{id}": task}) as (page, errors, requests):
        page.wait_for_selector(".task-page .task-title")
        page.wait_for_selector(".task-page .task-update-day")
        shown = page.evaluate(TASK_TEXT_JS)
        assert shown.startswith("Task Send revised order form to the rep"), shown
        # a server error
        answer["status"] = 503
        page.evaluate(EMIT_JS, "tasks-changed")
        requests.wait_for("GET", path, count=2)
        page.wait_for_timeout(200)
        assert page.evaluate(TASK_TEXT_JS) == shown, page.evaluate(TASK_TEXT_JS)
        assert page.locator("#main .view-placeholder").count() == 0
        # no answer at all (the server stopped)
        gone = []

        def no_answer(route):
            gone.append(route.request.url)
            route.abort()
        page.route(f"**{path}", no_answer)
        page.evaluate(EMIT_JS, "day-saved")
        deadline = time.monotonic() + 3
        while not gone:
            assert time.monotonic() < deadline, "the page did not load again"
            page.wait_for_timeout(50)
        page.wait_for_timeout(200)
        assert page.evaluate(TASK_TEXT_JS) == shown, page.evaluate(TASK_TEXT_JS)
        assert page.locator("#main .view-placeholder").count() == 0
        page.unroute(f"**{path}")
        # the next answer draws the task again (here with its new due date)
        answer["status"] = 200
        fe_mocks.h_task_due(fe_mocks.MockRequest("POST", path + "/due", {"id": "t-quillstream-form"}, {}, {"due": "2026-11-06"},
                                                 {}, requests.db))
        page.evaluate(EMIT_JS, "tasks-changed")
        page.wait_for_function("document.querySelector('.task-fields .chip-due').innerText === 'Fri, Nov 6'")
        # the task is gone: the page says so
        answer["status"] = 404
        page.evaluate(EMIT_JS, "tasks-changed")
        page.wait_for_selector("#main .view-placeholder >> text=This task was not found.")
        assert page.locator("#main .task-title").count() == 0
        assert all(path in e for e in errors), list(errors)        # the request that got no answer
        assert [line.split(" ", 1)[0] for line in errors.http] == ["503", "404"], errors.http


# The mocks hold an organization's values (July, Larkfield, its ServiceNow address), so every other check is that
# view; these also check a new install's.
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December"]
FISCAL_HELP = "Sets the fiscal year and quarter shown on each day, like FY27 Q2."
ORGANIZATION_HELP = "Your own colleagues show under this name on People. Leave it empty to show Internal."
SIDE_VALUES = ["Internal", "Vendor", "Reseller"]
INTERNAL_PEOPLE = 12              # the mocks' 17 people less 4 vendor contacts and 1 reseller order desk


def row_labels(page, section):
    return page.locator(f"{section} .set-label > label, {section} .set-label > .set-label-text").all_inner_texts()


def t_settings_fiscal_year_and_organization(hz):
    """Settings, Appearance and notes: after Theme, Fiscal year starts in (the 12 months, saved when one is picked, put
    back when the save fails) and Organization (saved with its Save button; the server tidies its spaces). They show
    the mocks' values (July, Larkfield) or a new install's (January, empty), and the ServiceNow field suggests no one's
    address."""
    with open_page(hz, "#/settings") as (page, errors, requests):
        # The Look row is above Theme, so the section has 6 rows; the other 5 are as they were
        assert row_labels(page, "#set-look") == ["Look", "Theme", "Fiscal year starts in", "Organization",
                                                 "ServiceNow base URL", "Day template"], row_labels(page, "#set-look")
        month = page.locator("#set-fiscal_year_start_month")
        assert month.locator("option").all_inner_texts() == MONTHS
        assert month.locator("option").evaluate_all("os => os.map((o) => o.value)") == [str(m) for m in range(1, 13)]
        assert (month.input_value(), page.input_value("#set-organization_name")) == ("7", "Larkfield")
        assert page.inner_text("#set-fiscal_year_start_month-help") == FISCAL_HELP
        assert page.inner_text("#set-organization_name-help") == ORGANIZATION_HELP
        assert page.get_attribute("#set-servicenow_base_url", "placeholder") == "https://your-instance.service-now.com"
        assert page.input_value("#set-servicenow_base_url") == "https://larkfield.service-now.example"
        page.select_option("#set-fiscal_year_start_month", "10")
        assert wait_body(requests, "PATCH", "/api/settings") == {"fiscal_year_start_month": 10}
        page.fill("#set-organization_name", "  Acme   Health ")
        page.press("#set-organization_name", "Enter")
        assert wait_body(requests, "PATCH", "/api/settings", count=2) == {"organization_name": "Acme   Health"}
        page.wait_for_function("document.getElementById('set-organization_name').value === 'Acme Health'")
        page.fill("#set-organization_name", "")
        page.locator("#set-look .set-group", has=page.locator("#set-organization_name")).locator("button:has-text('Save')").click()
        assert wait_body(requests, "PATCH", "/api/settings", count=3) == {"organization_name": ""}
        saved = page.evaluate("async () => { const s = (await import('/static/js/state.js')).state.settings;"
                              " return [s.fiscal_year_start_month, s.organization_name]; }")
        assert saved == [10, ""], saved
        clean(errors)

    def refused(req):
        from fe_mocks import MockError
        raise MockError(400, "The fiscal year must start in a month from 1 (January) to 12 (December)")

    with open_page(hz, "#/settings", overrides={"PATCH /api/settings": refused}) as (page, errors, requests):
        page.select_option("#set-fiscal_year_start_month", "3")
        requests.wait_for("PATCH", "/api/settings")
        page.wait_for_function("document.getElementById('set-fiscal_year_start_month').value === '7'")
        assert [line.split(" ", 1)[0] for line in errors.http] == ["400"], errors.http
        clean(errors)
    from fe_mocks import NEW_INSTALL_SETTINGS
    with open_page(hz, "#/settings", settings=NEW_INSTALL_SETTINGS) as (page, errors, requests):
        assert page.input_value("#set-fiscal_year_start_month") == "1"
        assert page.input_value("#set-organization_name") == page.input_value("#set-servicenow_base_url") == ""
        clean(errors)


def held_routes(page, pattern, method):
    """Hold every request of that method to pattern (route.fallback() lets one through to the mocks); others go on."""
    held = []
    page.route(pattern, lambda route: held.append(route) if route.request.method == method else route.fallback())
    return held


def wait_held(page, held, count):
    deadline = time.monotonic() + 3
    while len(held) < count and time.monotonic() < deadline:
        page.wait_for_timeout(20)
    assert len(held) == count, f"{len(held)} requests held, not {count}"


def t_settings_fiscal_month_keeps_the_latest_pick(hz):
    """Each arrow key on Fiscal year starts in saves, so an answer can come back
    after the next press. A late answer never moves the select: it keeps the latest pick, and a pick back to a month
    saved while a later save is out is saved again. Only a refused save of the latest pick puts the saved month back
    (t_settings_fiscal_year_and_organization); an earlier one refused leaves the select to the later save."""
    month = "#set-fiscal_year_start_month"
    with open_page(hz, "#/settings") as (page, errors, requests):
        page.evaluate("async () => { window.__state = (await import('/static/js/state.js')).state; }")
        held = held_routes(page, "**/api/settings", "PATCH")
        page.focus(month)
        page.keyboard.press("ArrowDown")                  # July to August: saved, its answer held
        wait_held(page, held, 1)
        page.keyboard.press("ArrowDown")                  # September, while August's save is out
        wait_held(page, held, 2)
        assert page.input_value(month) == "9"
        held.pop(0).fallback()                            # August's answer comes back after the second press
        requests.wait_for("PATCH", "/api/settings")
        page.wait_for_function("() => window.__state.settings.fiscal_year_start_month === 8")
        page.wait_for_timeout(100)
        assert page.input_value(month) == "9", page.input_value(month)
        page.keyboard.press("ArrowUp")                    # back to August, saved before; September's save is out
        wait_held(page, held, 2)
        while held:
            held.pop(0).fallback()                        # September's answer, then the second August's
        requests.wait_for("PATCH", "/api/settings", count=3)
        page.wait_for_timeout(300)
        assert [r["body"] for r in requests.find("PATCH", "/api/settings")] == [
            {"fiscal_year_start_month": m} for m in (8, 9, 8)]
        assert (page.input_value(month), requests.db["settings"]["fiscal_year_start_month"]) == ("8", 8)
        assert page.evaluate("() => window.__state.settings.fiscal_year_start_month") == 8
        page.unroute("**/api/settings")
        clean(errors)

    def refuse_august(req):
        import fe_mocks
        if (req.body or {}).get("fiscal_year_start_month") == 8:
            raise fe_mocks.MockError(400, "The fiscal year must start in a month from 1 (January) to 12 (December)")
        return fe_mocks.h_settings_patch(req)

    # a refused save that is not the latest pick's leaves the select alone: the later save decides
    with open_page(hz, "#/settings", overrides={"PATCH /api/settings": refuse_august}) as (page, errors, requests):
        held = held_routes(page, "**/api/settings", "PATCH")
        page.focus(month)
        page.keyboard.press("ArrowDown")                  # August, which the server refuses
        wait_held(page, held, 1)
        page.keyboard.press("ArrowDown")                  # September
        wait_held(page, held, 2)
        held.pop(0).fallback()
        page.wait_for_selector(".toast.error")            # August's refusal is in
        page.wait_for_timeout(100)
        assert page.input_value(month) == "9", page.input_value(month)
        held.pop(0).fallback()
        requests.wait_for("PATCH", "/api/settings", count=2)
        page.wait_for_timeout(300)
        assert (page.input_value(month), requests.db["settings"]["fiscal_year_start_month"]) == ("9", 9)
        assert [line.split(" ", 1)[0] for line in errors.http] == ["400"], errors.http
        page.unroute("**/api/settings")
        clean(errors)


# the Look row of Settings, Appearance and notes (the interface's words)
LOOK = "#set-look-select"
LOOK_NAMES = ["Classic", "Paper", "Vivid", "Editorial", "Blueprint", "Pixel"]
LOOK_HELP = "Colors and type for the whole app. Each look has a light and a dark version; Theme picks which."
THEME_HELP = "System follows the Windows setting."
PAGE_LOOK_JS = "document.documentElement.getAttribute('data-look')"
SAVED_LOOK_JS = "async () => (await import('/static/js/state.js')).state.settings.look"


def t_settings_look_row(hz):
    """Settings, Appearance and notes: Look, above Theme, lists the 6 looks and shows the saved one. A pick, by pointer
    or arrow key, is saved at once and the window changes look with no restart; Classic takes the attribute off again.
    A refused save puts the saved look back, in the list and on the page. Theme and its words stay as they were."""
    with open_page(hz, "#/settings") as (page, errors, requests):
        assert row_labels(page, "#set-look")[:3] == ["Look", "Theme", "Fiscal year starts in"], row_labels(page, "#set-look")
        look = page.locator(LOOK)
        assert look.evaluate("el => el.tagName") == "SELECT"
        assert look.locator("option").all_inner_texts() == LOOK_NAMES
        assert look.locator("option").evaluate_all("os => os.map((o) => o.value)") == [n.lower() for n in LOOK_NAMES]
        assert look.input_value() == "classic" and page.evaluate(PAGE_LOOK_JS) is None
        assert page.inner_text(f"{LOOK}-help") == LOOK_HELP
        assert page.locator("#set-look .set-row").nth(1).locator(".set-help").inner_text() == THEME_HELP
        assert page.locator(".set-seg[aria-label='Theme'] button").all_inner_texts() == ["System", "Light", "Dark"]
        page.select_option(LOOK, "editorial")
        assert wait_body(requests, "PATCH", "/api/settings") == {"look": "editorial"}
        page.wait_for_function("document.documentElement.dataset.look === 'editorial'")
        assert requests.db["settings"]["look"] == "editorial"
        page.focus(LOOK)
        page.keyboard.press("ArrowDown")                                       # the next look in the list: Blueprint
        assert wait_body(requests, "PATCH", "/api/settings", count=2) == {"look": "blueprint"}
        page.wait_for_function("document.documentElement.dataset.look === 'blueprint'")
        page.click(".set-seg[aria-label='Theme'] button:has-text('Dark')")     # Theme picks the night version
        assert wait_body(requests, "PATCH", "/api/settings", count=3) == {"theme": "dark"}
        page.wait_for_function("document.documentElement.dataset.theme === 'dark'")
        assert page.evaluate(PAGE_LOOK_JS) == "blueprint" and look.input_value() == "blueprint"
        page.select_option(LOOK, "classic")
        assert wait_body(requests, "PATCH", "/api/settings", count=4) == {"look": "classic"}
        page.wait_for_function("!document.documentElement.hasAttribute('data-look')")
        assert page.evaluate(SAVED_LOOK_JS) == "classic" and len(requests.find("PATCH", "/api/settings")) == 4
        clean(errors)
    with open_page(hz, "#/settings", settings={"look": "pixel"}) as (page, errors, requests):
        assert page.input_value(LOOK) == "pixel" and page.evaluate(PAGE_LOOK_JS) == "pixel"
        clean(errors)

    def refused(req):
        from fe_mocks import LOOK_ERROR, MockError
        raise MockError(400, LOOK_ERROR)

    with open_page(hz, "#/settings", settings={"look": "paper"}, overrides={"PATCH /api/settings": refused}) as (page, errors, requests):
        page.select_option(LOOK, "vivid")
        requests.wait_for("PATCH", "/api/settings")
        page.wait_for_function(f"document.querySelector('{LOOK}').value === 'paper'")
        page.wait_for_function("document.documentElement.dataset.look === 'paper'")
        page.wait_for_selector(".toast.error")
        assert page.evaluate(SAVED_LOOK_JS) == "paper"
        assert [line.split(" ", 1)[0] for line in errors.http] == ["400"], errors.http
        clean(errors)


def refuse_look(name):
    """A settings handler that refuses one look and saves any other."""
    def handler(req):
        import fe_mocks
        if (req.body or {}).get("look") == name:
            raise fe_mocks.MockError(400, fe_mocks.LOOK_ERROR)
        return fe_mocks.h_settings_patch(req)
    return handler


def t_settings_look_keeps_the_latest_pick(hz):
    """A second and third pick while the first save is out: the list keeps the latest pick, which is saved once the
    first answer is in (the pick between them is never sent), and the page ends on it. When the first save is refused,
    the later pick still wins; when the latest is refused, the list and the page go back to the saved look."""
    with open_page(hz, "#/settings") as (page, errors, requests):
        held = held_routes(page, "**/api/settings", "PATCH")
        page.select_option(LOOK, "paper")                 # saved, its answer held
        wait_held(page, held, 1)
        page.select_option(LOOK, "vivid")                 # while Paper's save is out
        page.select_option(LOOK, "pixel")
        page.wait_for_timeout(150)
        assert len(held) == 1 and page.input_value(LOOK) == "pixel"
        held.pop(0).fallback()                            # Paper's answer: now the latest pick goes
        wait_held(page, held, 1)
        held.pop(0).fallback()
        requests.wait_for("PATCH", "/api/settings", count=2)
        page.wait_for_function("document.documentElement.dataset.look === 'pixel'")
        page.wait_for_timeout(200)
        assert [r["body"] for r in requests.find("PATCH", "/api/settings")] == [{"look": "paper"}, {"look": "pixel"}]
        assert (page.input_value(LOOK), requests.db["settings"]["look"]) == ("pixel", "pixel")
        assert page.evaluate(SAVED_LOOK_JS) == "pixel"
        page.unroute("**/api/settings")
        clean(errors)
    # the first save refused, a later pick waiting: the later pick is saved and shown
    with open_page(hz, "#/settings", overrides={"PATCH /api/settings": refuse_look("paper")}) as (page, errors, requests):
        held = held_routes(page, "**/api/settings", "PATCH")
        page.select_option(LOOK, "paper")
        wait_held(page, held, 1)
        page.select_option(LOOK, "vivid")
        held.pop(0).fallback()
        page.wait_for_selector(".toast.error")
        wait_held(page, held, 1)
        held.pop(0).fallback()
        requests.wait_for("PATCH", "/api/settings", count=2)
        page.wait_for_function("document.documentElement.dataset.look === 'vivid'")
        assert (page.input_value(LOOK), requests.db["settings"]["look"]) == ("vivid", "vivid")
        page.unroute("**/api/settings")
        assert [line.split(" ", 1)[0] for line in errors.http] == ["400"], errors.http
        clean(errors)
    # the latest pick refused after an earlier one was saved: back to the saved look, here the earlier pick
    with open_page(hz, "#/settings", overrides={"PATCH /api/settings": refuse_look("vivid")}) as (page, errors, requests):
        held = held_routes(page, "**/api/settings", "PATCH")
        page.select_option(LOOK, "paper")
        wait_held(page, held, 1)
        page.select_option(LOOK, "vivid")
        held.pop(0).fallback()
        wait_held(page, held, 1)
        held.pop(0).fallback()
        page.wait_for_selector(".toast.error")
        page.wait_for_function(f"document.querySelector('{LOOK}').value === 'paper'")
        page.wait_for_function("document.documentElement.dataset.look === 'paper'")
        assert requests.db["settings"]["look"] == "paper" and page.evaluate(SAVED_LOOK_JS) == "paper"
        page.unroute("**/api/settings")
        clean(errors)


def t_settings_organization_counts_characters_as_the_server_does(hz):
    """Organization's own check counts characters as app.clean_setting does,
    after its spaces are tidied and by character, not UTF-16 unit (an emoji is one), and words its two problems as the
    server does, with no period, as Your name's and the ServiceNow field's errors end. Nothing is sent while one
    shows; the field is marked invalid."""
    from daybook.app import MAX_NAME, ORGANIZATION_IS_A_SIDE
    field = "#set-organization_name"
    with open_page(hz, "#/settings") as (page, errors, requests):
        group = page.locator("#set-look .set-group", has=page.locator(field))
        error = group.locator(".pg-error")
        too_long = f"Organization can be at most {MAX_NAME} characters"
        for typed, problem in (("x" * (MAX_NAME + 1), too_long), ("\U0001F3E5" * (MAX_NAME + 1), too_long),
                               (" reseller ", ORGANIZATION_IS_A_SIDE)):
            page.fill(field, typed)
            page.press(field, "Enter")
            page.wait_for_function("(el) => !el.hidden", arg=error.element_handle())
            assert error.inner_text() == problem, (typed, error.inner_text())
            assert page.get_attribute(field, "aria-invalid") == "true"
        assert requests.find("PATCH", "/api/settings") == []
        # 120 emoji are 240 UTF-16 units and 120 characters. 122 typed with a run of 3 spaces, or of 2 next lines
        # (U+0085, a space to Python's str.split, not to a JavaScript \s), are 120 once tidied
        emoji, tidied = "\U0001F3E5" * MAX_NAME, "x" * 60 + " " + "y" * 59
        for count, typed in enumerate((emoji, "x" * 60 + "   " + "y" * 59, "x" * 60 + "\x85\x85" + "y" * 59), start=1):
            page.fill(field, typed)
            page.press(field, "Enter")
            assert wait_body(requests, "PATCH", "/api/settings", count=count) == {"organization_name": typed}
            stored = emoji if typed == emoji else tidied
            # the saved answer clears the error line (still up from Reseller before the first save)
            page.wait_for_function("([el, err, v]) => el.value === v && err.hidden",
                                   arg=[page.query_selector(field), error.element_handle(), stored])
            assert page.get_attribute(field, "aria-invalid") is None
        assert requests.db["settings"]["organization_name"] == tidied
        clean(errors)


def side_of_card(page):
    return page.evaluate("""() => { const dt = [...document.querySelectorAll('.per-card dt')].find((d) => d.textContent === 'Side');
        return dt ? dt.nextElementSibling.textContent : null; }""")


def t_people_sides_follow_the_organization(hz):
    """the internal side shows as the organization in Settings, Internal while none is set: the side
    filter, each row's badge, a person's page and the Side select of both forms. The value filtered on and sent is
    Internal either way (the API's name for it, stored rows from before included)."""
    for org, label in (("Larkfield", "Larkfield"), ("", "Internal"), ("  Acme   Health ", "Acme Health")):
        with open_page(hz, "#/people", settings={"organization_name": org}) as (page, errors, requests):
            options = page.locator(".ppl .toolbar select option")
            assert options.all_inner_texts() == ["All sides", label, "Vendor", "Reseller"], (org, options.all_inner_texts())
            assert options.evaluate_all("os => os.map((o) => o.value)") == [""] + SIDE_VALUES
            page.select_option(".ppl .toolbar select", "Internal")
            assert page.locator(".ppl-row").count() == INTERNAL_PEOPLE
            badges = [b for b in page.locator(".ppl-row .badge").all_inner_texts() if b != "Inactive"]
            assert badges == [label] * INTERNAL_PEOPLE, badges
            page.click("button:has-text('Add person')")
            page.wait_for_selector(".modal #add-name")
            assert page.locator("#add-side option").all_inner_texts() == ["Not set", label, "Vendor", "Reseller"]
            page.fill("#add-name", "Jordan Lee")
            page.select_option("#add-side", "Internal")
            page.click(".modal .btn.primary")
            assert wait_body(requests, "POST", "/api/people")["side"] == "Internal"
            page.wait_for_selector(".modal", state="detached")
            clean(errors)
        with open_page(hz, "#/person/1", settings={"organization_name": org}) as (page, errors, requests):
            page.wait_for_selector(".per-card")
            assert side_of_card(page) == label, org
            page.click("[data-fk='edit']")
            page.wait_for_selector("#edit-side")
            assert page.locator("#edit-side option").all_inner_texts() == ["Not set", label, "Vendor", "Reseller"]
            assert page.input_value("#edit-side") == "Internal"
            clean(errors)


CHECKS = [t_routes, t_contrast, t_library, t_record_composer, t_record_composer_one_enter_with_a_due_token,
          t_record_dates, t_record_tasks_and_header, t_record_sync_actions,
          t_history, t_people, t_person, t_recap, t_search, t_settings_basics, t_settings_categories,
          t_settings_categories_fit_at_1280_with_the_radar_open,
          t_settings_sync_feed_deleted, t_settings_background_jobs, t_settings_quit, t_settings_last_backup_line,
          t_start_at_login_hidden_on_removable, t_settings_path_status, t_settings_private_switch, t_keyboard,
          t_record_composer_late_failure, t_person_topic_link, t_record_sync_outcomes, t_record_text_dates,
          t_record_paused_reason_once, t_outline_bullet_depths, t_record_undated_notice,
          t_search_task_titles, t_palette_pages, t_library_hide_keeps_focus, t_settings_planned_async,
          t_settings_focus, t_record_first_write, t_contrast_hover_and_active, t_layout_narrow,
          t_record_without_renewal_source, t_people_without_people_source, t_library_without_vendors_folder,
          t_settings_vendor_sync_without_folder, t_library_add_vendor, t_settings_category_kind,
          t_task_page_keeps_data_on_failed_reload, t_record_vendor_without_folder_needs_vendors_folder_to_remap,
          t_settings_fiscal_year_and_organization, t_people_sides_follow_the_organization,
          t_settings_fiscal_month_keeps_the_latest_pick, t_settings_organization_counts_characters_as_the_server_does,
          t_settings_look_row, t_settings_look_keeps_the_latest_pick]


def shots(hz):
    """Light and dark screenshots of Library, record, and Settings (full page height) in scripts/shots."""
    SHOTS.mkdir(parents=True, exist_ok=True)
    out = []
    for name, route, full in (("library", "#/library/vendors", False), ("record", "#/category/1", True),
                              ("record_paused", "#/category/2", False), ("settings", "#/settings", True)):
        for theme in ("light", "dark"):
            if name == "record_paused" and theme == "dark":
                continue
            with open_page(hz, route, theme, isolate=False, height=900) as (page, errors, requests):
                if full:
                    height = page.evaluate("document.getElementById('main').scrollHeight")
                    page.set_viewport_size({"width": 1440, "height": min(max(900, height), 6000)})
                page.wait_for_timeout(350)
                path = SHOTS / f"pages_{name}_{theme}.png"
                page.screenshot(path=str(path))
                clean(errors)
                out.append(path)
    return out


def main(argv=None) -> int:
    global FORCE_EDITOR_STUBS
    parser = argparse.ArgumentParser(description="fe-pages checks against the mock API")
    parser.add_argument("only", nargs="*", help="run checks whose names contain these words")
    parser.add_argument("--shots", action="store_true", help="write light and dark screenshots to scripts/shots")
    parser.add_argument("--stub-editor", action="store_true", help="stub tokens.js and autocomplete.js even if present")
    parser.add_argument("--headed", action="store_true")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)
    FORCE_EDITOR_STUBS = args.stub_editor
    chosen = [c for c in CHECKS if not args.only or any(o in c.__name__ for o in args.only)]
    stubbed = sorted(k.rsplit("/", 1)[-1] for k in stub_files())
    print(f"Stubbed modules: {', '.join(stubbed)}")
    failures = 0
    with Harness(headless=not args.headed) as hz:
        for check in chosen:
            started = time.monotonic()
            try:
                check(hz)
                print(f"PASS  {check.__name__[2:]:28} {time.monotonic() - started:5.1f} s")
            except Exception as exc:  # report and keep going
                failures += 1
                print(f"FAIL  {check.__name__[2:]:28} {exc!r}"[:2000])
                if args.verbose:
                    traceback.print_exc()
        if args.shots:
            for path in shots(hz):
                print(f"Saved {path}")
    print(f"{len(chosen) - failures} passed, {failures} failed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
