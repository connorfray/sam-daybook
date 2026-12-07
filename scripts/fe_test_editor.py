"""Scripted checks for the fe-editor part: tokens.js, editor.js, autocomplete.js (headless Edge + mocks).

Run from the project root:
    .venv\\Scripts\\python.exe scripts\\fe_test_editor.py              every check
    .venv\\Scripts\\python.exe scripts\\fe_test_editor.py paste due    only checks whose name contains a word
    .venv\\Scripts\\python.exe scripts\\fe_test_editor.py --headed     watch the browser

The editor is mounted on a test route (#/edtest/<date>) with stub day and radar modules, so these checks
do not depend on the fe-day part. Keys are real keystrokes; saves are read from the recorded API calls.
"""
from __future__ import annotations

import ast
import sys
import time
import traceback
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for _p in (str(ROOT / "scripts"), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from fe_harness import Harness, SHOTS, crash, open_window, step_clock  # noqa: E402
from daybook import dates, parse  # noqa: E402
from daybook.app import SERVER_ERROR  # noqa: E402  (the server's answer with a 500)

TODAY = "2026-11-03"
EMPTY = "2026-11-10"          # a day with no blocks in the mocks
OPS = "/api/days/{}/ops"
# The empty note's placeholder, the open editor's banner while the server does not answer, and the
# banner after another window's change
PLACEHOLDER = ("Type a note. [ ] makes a task, @ tags a vendor or topic, due:fri sets a date, wait: names who you "
               "wait on.")
OFFLINE_BANNER = ("SAM Daybook is not running. Your typing is safe in this window and saves when the app is back. "
                  "Do not reload this window.")
CONFLICT_1 = ("Another SAM Daybook window changed 1 line. Both versions are kept; yours is marked Conflicting copy. "
              "Delete the one you do not want.")
STUBS = {
    "/static/js/views/day.js": "export async function mount(el) { el.textContent = 'stub day'; return {}; }",
    "/static/js/radar.js": "export function mountRadar(el) {}",
}

MOUNT_JS = """async ([date, readOnly]) => {
  const r = await import('/static/js/router.js');
  const api = await import('/static/js/api.js');
  const s = await import('/static/js/state.js');
  const ed = await import('/static/js/editor.js');
  window.__events = [];
  for (const name of ['day-saved', 'tasks-changed']) s.on(name, (d) => window.__events.push([name, d || null]));
  r.route('/edtest/:date', async () => ({ async mount(el, params) {
    const data = await api.get(`days/${params.date}`);
    const page = document.createElement('div'); page.className = 'page'; el.append(page);
    const root = document.createElement('div'); page.append(root);
    const editor = ed.createEditor(root, {day: params.date, blocks: data.blocks, readOnly});
    s.state.currentEditor = editor; s.state.currentDay = params.date; window.__editor = editor;
    return { beforeLeave: () => editor.flush(), unmount: () => editor.destroy() };
  }}), 'edtest');
  location.hash = '#/edtest/' + date;
}"""

MODEL_JS = """() => window.__editor.order().map(r => ({id: r.id, parent: r.parent_id, pos: r.position, body: r.body,
  private: r.private, collapsed: r.collapsed, dirty: r.dirty, conflict_of: r.conflict_of,
  depth: window.__editor.ancestors(r).length}))"""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def mount(page, day=TODAY, read_only=False):
    page.evaluate(MOUNT_JS, [day, read_only])
    page.wait_for_function("() => window.__editor && document.querySelector('.editor .ed-block')", timeout=5000)
    page.wait_for_timeout(50)


def model(page):
    return page.evaluate(MODEL_JS)


def bodies(page):
    return [b["body"] for b in model(page)]


def by_body(page, body):
    found = [b for b in model(page) if b["body"] == body]
    assert len(found) == 1, (body, model(page))
    return found[0]


def text_sel(bid):
    return f'.ed-block[data-id="{bid}"] > .ed-row .ed-text'


def row_sel(bid):
    return f'.ed-block[data-id="{bid}"] > .ed-row'


def editing(page):
    return page.evaluate("() => window.__editor.editingId")


def caret(page):
    return page.evaluate("() => document.activeElement.classList.contains('ed-input') ? document.activeElement.selectionStart : -1")


def input_value(page):
    return page.evaluate("() => document.querySelector('.ed-input') ? document.querySelector('.ed-input').value : null")


def start_editing_empty(page):
    """On an empty day: click the placeholder block and return its id."""
    blocks = model(page)
    assert len(blocks) == 1 and blocks[0]["body"] == "", blocks
    page.click(text_sel(blocks[0]["id"]))
    page.wait_for_function("() => document.activeElement && document.activeElement.classList.contains('ed-input')")
    return blocks[0]["id"]


def ops_calls(requests, day=TODAY):
    return [r for r in requests.find("POST", OPS.format(day)) if r["status"] is not None]


def wait_ops(requests, count, day=TODAY, timeout=5000):
    return requests.wait_for("POST", OPS.format(day), count=count, timeout=timeout)


def flush(page):
    return page.evaluate("() => window.__editor.flush()")


def upserts(call):
    return [op for op in call["body"]["ops"] if op["op"] == "upsert"]


def clean(errors):
    assert not list(errors), "\n".join(errors)


def type_text(page, text):
    page.keyboard.type(text, delay=5)


# ---------------------------------------------------------------------------
# tokens.js
# ---------------------------------------------------------------------------

PARSE_JS = """async (bodies) => { const t = await import('/static/js/tokens.js');
  return bodies.map((b) => { const p = t.parseBlock(b);
    return [p.kind, p.level, p.status, p.prefixLen, p.tokens.map((x) => [x.type, b.slice(x.start, x.end), x.value, x.bracketed]),
            t.displayText(b), t.searchText(b)]; }); }"""


def py_parse(body):
    p = parse.parse_block(body)
    return [p.kind, p.level, p.status, p.prefix_len, [[t.type, body[t.start:t.end], t.value, t.bracketed] for t in p.tokens],
            parse.display_text(body), parse.search_text(body)]


def t_tokens_parity(hz):
    """Every string in tests/test_parse.py, the mock outline, and extra edge cases parse the same in JS."""
    import fe_mocks
    import tests.test_parse as tp
    src = (ROOT / "tests" / "test_parse.py").read_text(encoding="utf-8")
    cases = [n.value for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    cases += [row[0] for row in tp.test_kinds.pytestmark[0].args[1]]
    cases += [b["body"] for b in fe_mocks.build_db()["blocks"].values()]
    cases += [
        "x@y @z_ @-a @a- @T-Works @Tide.io @B&K's", "wait:[ Bob ] due:+3d! DUE:Fri) due:[x]", "@[a `b]` c",
        "see https://x.com/a_(b) and `code @Kestrelware` and **@Quillstream**", "[x]\tdone tab", "##\theading tab",
        "@" + "[" + "A" * 121 + "]", "@" + "[" + "A" * 120 + "]", "wait:Caleb's", "e-mail me@quillstream.example @quillstream.",
        "due:2026-02-30 due:11/16/2026", "\u00a0due:fri\u3000@x", "emoji \U0001F600 @Quillstream due:fri",
        "due:\u0661\u0661/\u0661\u0666", "#  spaced", "[ ] ", "[-]", "@[Cloud suite rollout]'s plan",
    ]
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        got = page.evaluate(PARSE_JS, cases)
        bad = [(c, py_parse(c), js) for c, js in zip(cases, got) if py_parse(c) != js]
        assert not bad, "\n".join(f"{c!r}\n  py={p}\n  js={j}" for c, p, j in bad[:5])
        # offsets are identical for text without astral characters
        offs = page.evaluate("""async (bodies) => { const t = await import('/static/js/tokens.js');
            return bodies.map((b) => t.parseBlock(b).tokens.map((x) => [x.start, x.end])); }""", cases)
        for c, js in zip(cases, offs):
            if all(ord(ch) < 0x10000 for ch in c):
                assert js == [[t.start, t.end] for t in parse.parse_block(c).tokens], c
        edits = page.evaluate("""async () => { const t = await import('/static/js/tokens.js');
            return [t.setTaskStatus('[ ] a', 'done'), t.setTaskStatus('[x] a', 'open'), t.setTaskStatus('[ ] a', 'dropped'),
              t.setTaskStatus('a', 'open'), t.setDue('[ ] a due:2026-11-06', '2026-11-09'), t.setDue('[ ] a', '2026-11-09'),
              t.setDue('[ ] a due:2026-11-06 b', null), t.setWait('[ ] a', 'Caleb Nwosu'), t.setWait('[ ] a wait:[AP]', 'Caleb Nwosu'),
              t.setWait('[ ] a wait:[AP]', null), t.makeTaskBody('call AP'), t.makeTaskBody('[x] done'), t.makeTaskBody(' [-] '),
              t.formatCategoryToken('Quillstream'), t.formatCategoryToken('Emberwick - Hosting'), t.formatCategoryToken('B&K'),
              t.formatWaitToken('AP'), t.validName('Quillstream'), t.validName('a[b]'), t.validName('  '), t.validName('x'.repeat(121)),
              t.stripPrefix('## Title'), t.setDue('', '2026-11-09'), t.setWait('a  ', 'AP')]; }""")
        py = [parse.set_task_status("[ ] a", "done"), parse.set_task_status("[x] a", "open"), parse.set_task_status("[ ] a", "dropped"),
              parse.set_task_status("a", "open"), parse.set_due("[ ] a due:2026-11-06", "2026-11-09"), parse.set_due("[ ] a", "2026-11-09"),
              parse.set_due("[ ] a due:2026-11-06 b", None), parse.set_wait("[ ] a", "Caleb Nwosu"),
              parse.set_wait("[ ] a wait:[AP]", "Caleb Nwosu"), parse.set_wait("[ ] a wait:[AP]", None), parse.make_task_body("call AP"),
              parse.make_task_body("[x] done"), parse.make_task_body(" [-] "), parse.format_category_token("Quillstream"),
              parse.format_category_token("Emberwick - Hosting"), parse.format_category_token("B&K"), parse.format_wait_token("AP"),
              parse.valid_name("Quillstream"), parse.valid_name("a[b]"), parse.valid_name("  "), parse.valid_name("x" * 121),
              parse.strip_prefix("## Title"), parse.set_due("", "2026-11-09"), parse.set_wait("a  ", "AP")]
        assert edits == py, list(zip(edits, py))
        lookup = {"quillstream": "Quillstream", "osprey": "Quillstream"}
        res = page.evaluate("""async () => { const t = await import('/static/js/tokens.js');
            const lk = (v) => ({quillstream: 'Quillstream', osprey: 'Quillstream'})[v.trim().toLowerCase()] || null;
            return ["Quillstream's", 'osprey', "x's", "'s", 'Quillstream'].map((v) => t.resolveCategoryValue(v, lk)); }""")
        assert res == [list(parse.resolve_category_value(v, lambda s: lookup.get(s.strip().lower())))
                       for v in ["Quillstream's", "osprey", "x's", "'s", "Quillstream"]], res
        exprs = ["2026-11-16", "11/16", "11/16/26", "11/16/2026", "today", "tod", "now", "tom", "tmrw", "tmr", "tmw", "yesterday",
                 "yday", "+3", "+3d", "+2w", "-1", "+999", "fri", "friday", "tue", "Tues", "mon", "sun", "Fri.", "FRI!", "12/31", "1/2",
                 "2/29", "2/30", "13/1", "0/1", "someday", "", "   wed  ", "11/16/0026", "1/1/99", "2026-1-5", "+3x", "\u0661\u0661/\u0661\u0666"]
        for base in ("2026-11-03", "2026-11-06", "2024-02-28", "2026-12-31"):
            js = page.evaluate("""async ([xs, base]) => { const t = await import('/static/js/tokens.js');
                return xs.map((x) => t.parseDue(x, base)); }""", [exprs, base])
            for x, j in zip(exprs, js):
                d = dates.parse_due(x, date.fromisoformat(base))
                assert (d.isoformat() if d else None) == j, (x, base, d, j)
        clean(errors)


def t_render_inline(hz):
    """Chips, inline formatting, escaping, links, ID chips (copy and ServiceNow search)."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        page.context.grant_permissions(["clipboard-read", "clipboard-write"])
        info = page.evaluate("""async () => { const t = await import('/static/js/tokens.js');
          const host = document.createElement('div'); host.id = 'ri'; document.body.append(host);
          const render = (body, opts) => { const d = document.createElement('div'); d.append(t.renderInline(body, opts)); host.append(d); return d; };
          const a = render('[ ] RITM0012345 and PO-0098765 for @[Emberwick - Hosting]; see https://larkfield.service-now.example/x?q=1. Done');
          const b = render('**Renewal queue** at 14; `Renewals_Tracker` refreshed _this morning_ and snake_case_name, 2 ** 3');
          const c = render('<img src=x onerror="window.__xss=1"> & <b>bold</b> **@Quillstream** @NewThing @Quillstream\\'s quote');
          const d = render('[ ] late due:2026-10-30 soon due:2026-11-05 later due:2026-11-20 rel due:fri bad due:someday wait:[caleb nwosu] wait:Nobody');
          const e = render('[x] closed due:2026-10-30');
          const f = render('## @Driftline call');
          const q = (el, s) => Array.from(el.querySelectorAll(s));
          return {
            a: {text: a.textContent, ids: q(a, '.chip-id').map((x) => [x.tagName, x.textContent, x.getAttribute('href'), x.getAttribute('target'), x.getAttribute('rel')]),
                cat: q(a, '.chip-cat').map((x) => [x.textContent, x.getAttribute('href'), x.className]),
                link: q(a, 'a.tok-link').map((x) => [x.getAttribute('href'), x.getAttribute('target'), x.getAttribute('rel'), x.textContent])},
            b: {strong: q(b, 'strong').map((x) => x.textContent), code: q(b, 'code').map((x) => x.textContent), em: q(b, 'em').map((x) => x.textContent), text: b.textContent},
            c: {img: c.querySelectorAll('img, b').length, text: c.textContent, strongChip: q(c, 'strong .chip-cat').length,
                unresolved: q(c, '.chip-unresolved').map((x) => x.textContent), cats: q(c, '.chip-cat').map((x) => x.textContent)},
            d: q(d, '.chip').map((x) => [x.textContent, x.className.replace(/\\s+/g, ' ')]),
            dLinks: q(d, '.chip-wait').map((x) => x.getAttribute('href')),
            e: q(e, '.chip-due').map((x) => x.className),
            f: f.textContent,
          }; }""")
        a = info["a"]
        assert a["text"] == "RITM0012345 and PO-0098765 for Emberwick - Hosting; see https://larkfield.service-now.example/x?q=1. Done", a["text"]
        assert a["ids"] == [["A", "RITM0012345", "https://larkfield.service-now.example/now/nav/ui/search?q=RITM0012345", "_blank", "noopener noreferrer"],
                            ["BUTTON", "PO-0098765", None, None, None]], a["ids"]
        assert a["cat"][0][:2] == ["Emberwick - Hosting", "#/category/5"] and "cat-" in a["cat"][0][2], a["cat"]
        assert a["link"] == [["https://larkfield.service-now.example/x?q=1", "_blank", "noopener noreferrer", "https://larkfield.service-now.example/x?q=1"]], a["link"]
        b = info["b"]
        assert b["strong"] == ["Renewal queue"] and b["code"] == ["Renewals_Tracker"] and b["em"] == ["this morning"], b
        assert "snake_case_name, 2 ** 3" in b["text"], b["text"]
        c = info["c"]
        assert c["img"] == 0 and c["text"].startswith('<img src=x onerror="window.__xss=1"> & <b>bold</b> '), c
        assert c["strongChip"] == 1 and c["unresolved"] == ["NewThing"] and c["cats"][-1] == "Quillstream", c
        assert c["text"].endswith("Quillstream's quote"), c["text"]
        assert page.evaluate("window.__xss") is None
        chips = info["d"]
        labels = [x[0] for x in chips]
        assert labels == ["Fri, Oct 30", "Thu, Nov 5", "Fri, Nov 20", "Fri, Nov 6", "due:someday", "Waiting on Caleb Nwosu",
                          "Waiting on Nobody"], labels
        assert "overdue" in chips[0][1] and "soon" in chips[1][1] and "overdue" not in chips[2][1] and "soon" not in chips[2][1], chips
        assert "chip-invalid" in chips[4][1], chips
        assert info["dLinks"] == ["#/person/10", None], info["dLinks"]
        assert all("overdue" not in cls for cls in info["e"]), info["e"]
        assert info["f"] == "Driftline call", info["f"]
        # an ID chip copies its number
        page.click("#ri .chip-id >> text=PO-0098765")
        page.wait_for_selector(".toast >> text=Copied PO-0098765")
        assert page.evaluate("navigator.clipboard.readText()") == "PO-0098765"
        clean(errors)


# ---------------------------------------------------------------------------
# Editing (empty day: every block is new, so the ops are easy to read)
# ---------------------------------------------------------------------------

def t_typing_and_save(hz):
    """Placeholder, typing, the 800 ms idle save, headers, base values, day-saved."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, EMPTY)
        bid = model(page)[0]["id"]
        ph = page.get_attribute(text_sel(bid), "data-placeholder")
        assert ph == PLACEHOLDER, ph
        page.wait_for_timeout(1000)
        assert not ops_calls(requests, EMPTY), "an untouched placeholder must not be saved"
        start_editing_empty(page)
        assert page.get_attribute(".ed-input", "placeholder").startswith("Type a note.")
        type_text(page, "Hello world")
        assert page.evaluate("() => window.__editor.isTyping()") is True
        page.wait_for_timeout(400)
        assert not ops_calls(requests, EMPTY), "saved before 800 ms of idle"
        first = wait_ops(requests, 1, EMPTY)[0]
        assert first["headers"].get("x-daybook") == "1" and first["headers"].get("x-daybook-client"), first["headers"]
        # each editor saves as its own client: the window id plus the page load and editor number (E5)
        assert first["body"]["client_id"].startswith(first["headers"]["x-daybook-client"] + ":"), first["body"]["client_id"]
        assert first["body"]["ops"] == [{"op": "upsert", "base": None, "block": {
            "id": bid, "parent_id": None, "position": 1, "body": "Hello world", "private": False, "collapsed": False,
            "task_ref": None, "conflict_of": None}}], first["body"]
        stamp = first["response"]["blocks"][0]["updated_at"]
        type_text(page, " again")
        second = wait_ops(requests, 2, EMPTY)[1]
        assert upserts(second)[0]["base"] == stamp and upserts(second)[0]["block"]["body"] == "Hello world again", second["body"]
        # the harness answers before the page has handled the response: wait for the event itself
        page.wait_for_function("(window.__events || []).filter(e => e[0] === 'day-saved').length >= 2", timeout=3000)
        events = page.evaluate("window.__events")
        assert [e[0] for e in events].count("day-saved") == 2 and events[0][1]["date"] == EMPTY, events
        page.clock.fast_forward(6000)
        assert page.evaluate("() => window.__editor.isTyping()") is False
        # blur saves at once: change, then leave the editor
        type_text(page, "!")
        page.evaluate("() => document.activeElement.blur()")
        wait_ops(requests, 3, EMPTY, timeout=600)
        assert page.inner_text(text_sel(bid)) == "Hello world again!"
        clean(errors)


def t_normalize_on_blur(hz):
    """The server's normalized body (alias to name, due:fri to a date) shows once the block is left, not while typing."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, EMPTY)
        bid = start_editing_empty(page)
        type_text(page, "[ ] Call @osprey due:fri wait:[caleb nwosu]")
        wait_ops(requests, 1, EMPTY)
        assert input_value(page) == "[ ] Call @osprey due:fri wait:[caleb nwosu]", "a focused block keeps the raw text"
        page.keyboard.press("Escape")
        page.wait_for_function("(id) => window.__editor.blocks.get(id).body.includes('@Quillstream')", arg=bid)
        assert model(page)[0]["body"] == "[ ] Call @Quillstream due:2026-11-06 wait:[Caleb Nwosu]", model(page)
        chips = page.locator(f"{text_sel(bid)} .chip").all_inner_texts()
        assert chips == ["Quillstream", "Fri, Nov 6", "Waiting on Caleb Nwosu"], chips
        assert len(ops_calls(requests, EMPTY)) == 1, "applying the server body is not a new edit"
        clean(errors)


def t_enter_split(hz):
    """Enter splits; at the start it adds a block above; empty task to bullet; task continues with [ ]."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, EMPTY)
        first = start_editing_empty(page)
        type_text(page, "First line")
        page.keyboard.press("Enter")
        type_text(page, "Second part")
        for _ in range(5):
            page.keyboard.press("ArrowLeft")
        page.keyboard.press("Enter")
        assert bodies(page) == ["First line", "Second", "part"], bodies(page)   # the split trims the new block's leading space
        assert caret(page) == 0 and input_value(page) == "part"
        page.keyboard.press("Enter")       # caret at the start of a non-empty block: empty block above
        assert bodies(page) == ["First line", "Second", "", "part"], bodies(page)
        assert input_value(page) == "part" and caret(page) == 0
        page.keyboard.press("End")
        type_text(page, " [ ] no")
        page.keyboard.press("Enter")
        type_text(page, "[ ] task one")
        page.keyboard.press("Enter")
        assert input_value(page) == "[ ] " and caret(page) == 4, input_value(page)
        page.keyboard.press("Enter")       # empty task becomes a plain bullet
        assert input_value(page) == "", input_value(page)
        blocks = model(page)
        assert [b["body"] for b in blocks] == ["First line", "Second", "", "part [ ] no", "[ ] task one", ""], blocks
        assert all(b["parent"] is None and b["depth"] == 0 for b in blocks)
        positions = [b["pos"] for b in blocks]
        assert positions == sorted(positions) and len(set(positions)) == len(positions), positions
        assert blocks[0]["id"] == first
        assert flush(page) is True
        sent = [op for call in ops_calls(requests, EMPTY) for op in call["body"]["ops"]]
        last = {}
        for op in sent:
            last[op["block"]["id"]] = op["block"]
        assert [last[b["id"]]["body"] for b in blocks] == [b["body"] for b in blocks]
        assert [last[b["id"]]["position"] for b in blocks] == positions
        clean(errors)


def t_heading_child(hz):
    """Enter at the end of a heading starts a child; parents are sent before children."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, EMPTY)
        heading = start_editing_empty(page)
        type_text(page, "## @Quillstream renewal")
        page.keyboard.press("Enter")
        type_text(page, "Three quotes in")
        page.keyboard.press("Enter")
        type_text(page, "Rep confirmed")
        blocks = model(page)
        assert [(b["body"], b["depth"]) for b in blocks] == [("## @Quillstream renewal", 0), ("Three quotes in", 1), ("Rep confirmed", 1)], blocks
        assert blocks[1]["parent"] == heading and blocks[2]["parent"] == heading
        assert flush(page) is True
        call = ops_calls(requests, EMPTY)[0]
        ids = [op["block"]["id"] for op in upserts(call)]
        assert ids == [b["id"] for b in blocks], ids
        assert [op["block"]["parent_id"] for op in upserts(call)] == [None, heading, heading]
        assert upserts(call)[1]["block"]["position"] < upserts(call)[2]["block"]["position"]
        # Enter at the end of a block with visible children also starts a child (first child)
        page.click(text_sel(heading))
        page.keyboard.press("End")
        page.keyboard.press("Enter")
        type_text(page, "first child")
        blocks = model(page)
        assert [(b["body"], b["depth"]) for b in blocks][:2] == [("## @Quillstream renewal", 0), ("first child", 1)], blocks
        page.keyboard.press("Escape")
        assert editing(page) is None
        page.wait_for_selector(f"{row_sel(heading)} .chip-cat >> text=Quillstream")
        clean(errors)


def t_indent_outdent(hz):
    """Tab and Shift+Tab move a block (with its children) one level."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, EMPTY)
        start_editing_empty(page)
        for i, text in enumerate(["A", "B", "C"]):
            if i:
                page.keyboard.press("Enter")
            type_text(page, text)
        page.keyboard.press("ArrowUp")         # to B
        assert input_value(page) == "B"
        page.keyboard.press("Tab")
        a, b, c = model(page)
        assert (b["parent"], b["depth"], c["parent"]) == (a["id"], 1, None), model(page)
        page.keyboard.press("ArrowDown")       # to C
        page.keyboard.press("Tab")             # C becomes B's sibling under A
        page.keyboard.press("Tab")             # then B's child
        m = {x["body"]: x for x in model(page)}
        assert m["C"]["parent"] == m["B"]["id"] and m["C"]["depth"] == 2, model(page)
        page.keyboard.press("ArrowUp")         # to B; Shift+Tab takes C along
        page.keyboard.press("Shift+Tab")
        m = {x["body"]: x for x in model(page)}
        assert (m["B"]["parent"], m["C"]["parent"]) == (None, m["B"]["id"]), model(page)
        assert m["A"]["pos"] < m["B"]["pos"], model(page)
        assert input_value(page) == "B" and caret(page) == 1
        page.keyboard.press("ArrowUp")
        page.keyboard.press("Home")
        page.keyboard.press("Tab")             # first block: nothing to indent under
        assert model(page)[0]["parent"] is None
        assert flush(page) is True
        last = {}
        for call in ops_calls(requests, EMPTY):
            for op in upserts(call):
                last[op["block"]["id"]] = op["block"]
        assert last[m["C"]["id"]]["parent_id"] == m["B"]["id"] and last[m["B"]["id"]]["parent_id"] is None
        clean(errors)


def t_backspace(hz):
    """Backspace drops a prefix, deletes an empty block (children move up), merges into the block above."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, EMPTY)
        start_editing_empty(page)
        type_text(page, "Alpha")
        page.keyboard.press("Enter")
        type_text(page, "Beta")
        page.keyboard.press("Enter")
        type_text(page, "Gamma")
        page.keyboard.press("Tab")             # Gamma under Beta
        assert flush(page) is True
        saved = {b["body"]: b for b in model(page)}
        page.keyboard.press("Home")
        page.keyboard.press("Backspace")       # merge Gamma into Beta? no: Beta has a child, Gamma is that child
        assert bodies(page) == ["Alpha", "BetaGamma"], bodies(page)
        assert input_value(page) == "BetaGamma" and caret(page) == 4
        page.keyboard.press("End")
        page.keyboard.press("Enter")
        type_text(page, "child")
        page.keyboard.press("Tab")
        page.keyboard.press("ArrowUp")         # to BetaGamma, then empty it and delete it
        page.keyboard.press("End")
        for _ in range(9):
            page.keyboard.press("Backspace")
        assert input_value(page) == ""
        page.keyboard.press("Backspace")
        m = model(page)
        assert [(b["body"], b["parent"]) for b in m] == [("Alpha", None), ("child", None)], m
        assert input_value(page) == "Alpha" and caret(page) == 5
        assert flush(page) is True
        deletes = [op for call in ops_calls(requests, EMPTY) for op in call["body"]["ops"] if op["op"] == "delete"]
        beta = saved["Beta"]["id"]
        assert deletes and deletes[-1]["id"] == beta, deletes
        latest = None
        for call in ops_calls(requests, EMPTY):
            op = next((o for o in call["body"]["ops"] if o["op"] == "delete" and o["id"] == beta), None)
            if op:
                assert op["base"] == latest and latest, (op, latest)   # base = the last updated_at the server sent
                break
            latest = next((b["updated_at"] for b in call["response"]["blocks"] if b["id"] == beta), latest)
        gamma = saved["Gamma"]["id"]
        assert any(op["op"] == "delete" and op["id"] == gamma for op in deletes), deletes   # merged away
        # a task prefix goes first, then the block merges
        page.keyboard.press("ArrowDown")
        page.keyboard.press("Home")
        type_text(page, "[ ] ")
        page.keyboard.press("Backspace")
        assert input_value(page) == "child", input_value(page)
        page.keyboard.press("Backspace")
        assert bodies(page) == ["Alphachild"], bodies(page)
        clean(errors)


def t_alt_move(hz):
    """Alt+Up and Alt+Down move a block with its subtree among its siblings."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, EMPTY)
        start_editing_empty(page)
        type_text(page, "A")
        page.keyboard.press("Enter")
        type_text(page, "A1")
        page.keyboard.press("Tab")
        page.keyboard.press("Enter")
        page.keyboard.press("Shift+Tab")
        type_text(page, "B")
        page.keyboard.press("Enter")
        type_text(page, "C")
        assert [(b["body"], b["depth"]) for b in model(page)] == [("A", 0), ("A1", 1), ("B", 0), ("C", 0)], model(page)
        page.click(text_sel(by_body(page, "A")["id"]))
        page.keyboard.press("Alt+ArrowDown")
        assert [(b["body"], b["depth"]) for b in model(page)] == [("B", 0), ("A", 0), ("A1", 1), ("C", 0)], model(page)
        page.keyboard.press("Alt+ArrowDown")
        assert [b["body"] for b in model(page)] == ["B", "C", "A", "A1"], model(page)
        page.keyboard.press("Alt+ArrowDown")   # already last: nothing moves
        page.keyboard.press("Alt+ArrowUp")
        page.keyboard.press("Alt+ArrowUp")
        assert [(b["body"], b["depth"]) for b in model(page)] == [("A", 0), ("A1", 1), ("B", 0), ("C", 0)], model(page)
        assert input_value(page) == "A" and editing(page) == by_body(page, "A")["id"]
        assert flush(page) is True
        last = {}
        for call in ops_calls(requests, EMPTY):
            for op in upserts(call):
                last[op["block"]["id"]] = op["block"]
        top = sorted((blk for blk in last.values() if blk["parent_id"] is None), key=lambda x: x["position"])
        assert [blk["body"] for blk in top] == ["A", "B", "C"], top
        clean(errors)


# Each block's own bullet, as drawn: [body, depth, "<shape> <width>"] in document order.
BULLETS_JS = """() => window.__editor.order().map((r) => {
  const b = document.querySelector(`.ed-block[data-id="${r.id}"] > .ed-row .ed-bullet`);
  const s = b ? getComputedStyle(b) : null;
  const shape = !s ? 'none' : parseFloat(s.borderTopWidth) > 0 && s.backgroundColor === 'rgba(0, 0, 0, 0)' ? 'ring'
    : s.borderTopLeftRadius === '50%' ? 'dot' : s.borderTopLeftRadius === '1px' ? 'square' : 'other';
  return [r.body, window.__editor.ancestors(r).length, s ? `${shape} ${s.width}` : 'none'];
})"""
MARKERS = ["dot 6px", "ring 7px", "square 5px"]     # depth 0, 1, 2, then the same three again


def t_bullet_depths(hz):
    """Bullets show the depth: dot, ring, small square, then the same three again at every depth (0 to 9 here),
    and they follow the outline when a block is outdented, moved, or indented (the marker comes from the depth)."""
    def check(page, depths):
        got = page.evaluate(BULLETS_JS)
        assert [d for _b, d, _m in got] == depths, got
        assert [m for _b, _d, m in got] == [MARKERS[d % 3] for d in depths], got

    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, EMPTY)
        start_editing_empty(page)
        for i in range(10):
            if i:
                page.keyboard.press("Enter")
                page.keyboard.press("Tab")
            type_text(page, f"L{i}")
        check(page, list(range(10)))
        page.click(text_sel(by_body(page, "L4")["id"]))
        page.keyboard.press("Shift+Tab")       # L4 and everything under it move up one level
        check(page, [0, 1, 2, 3, 3, 4, 5, 6, 7, 8])
        page.keyboard.press("Alt+ArrowUp")     # L4 (with its subtree) moves above L3, now its sibling
        assert bodies(page)[3:5] == ["L4", "L5"], bodies(page)
        check(page, [0, 1, 2, 3, 4, 5, 6, 7, 8, 3])
        page.keyboard.press("Alt+ArrowDown")
        page.keyboard.press("Tab")             # back under L3: every level below moves down again
        check(page, list(range(10)))
        clean(errors)


def t_task_and_private_keys(hz):
    """Ctrl+Enter cycles the task prefix; Ctrl+Shift+P toggles private (lock in the gutter)."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, EMPTY)
        bid = start_editing_empty(page)
        type_text(page, "Send the form")
        page.keyboard.press("Control+Enter")
        assert input_value(page) == "[ ] Send the form" and caret(page) == 17
        page.keyboard.press("Control+Enter")
        assert input_value(page) == "[x] Send the form"
        page.keyboard.press("Control+Enter")
        assert input_value(page) == "[ ] Send the form"
        page.keyboard.press("Control+z")       # undo goes back through the browser's own history
        assert input_value(page) == "[x] Send the form", input_value(page)
        page.keyboard.press("Control+Enter")
        page.keyboard.press("Control+Shift+P")
        assert model(page)[0]["private"] is True
        assert page.get_attribute(f'.ed-block[data-id="{bid}"]', "class").split().count("is-private") == 1
        assert page.get_attribute(f"{row_sel(bid)} .ed-lock", "aria-pressed") == "true"
        # the lock's tooltip says where a private line goes
        assert page.get_attribute(f"{row_sel(bid)} .ed-lock", "title") == (
            "Private: kept out of vendor notes files. Still in the folder Claude reads (unless you turn that off in "
            "Settings) and in backups.")
        assert flush(page) is True
        block = upserts(ops_calls(requests, EMPTY)[-1])[-1]["block"]
        assert block["private"] is True and block["body"] == "[ ] Send the form", block
        page.keyboard.press("End")
        page.keyboard.press("Enter")           # next block starts as a task
        assert input_value(page) == "[ ] "
        page.keyboard.press("Enter")           # empty task: plain bullet
        type_text(page, "## Heading")
        page.keyboard.press("Control+Enter")
        assert input_value(page) == "[ ] Heading", input_value(page)
        assert model(page)[1]["private"] is True    # Enter in a private block keeps the next block private
        page.keyboard.press("Control+Shift+P")
        assert model(page)[1]["private"] is False
        page.click(f"{row_sel(bid)} .ed-lock")
        assert model(page)[0]["private"] is False
        clean(errors)


def t_checkbox_and_task_status(hz):
    """Check box click saves at once with the loaded base; setTaskStatus and hasBlock for the Radar."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, TODAY)
        loaded = {b["id"]: b for b in requests.last("GET", f"/api/days/{TODAY}")["response"]["blocks"]}
        page.click(f'{row_sel("t-joonho-v3")} .ed-check')
        call = wait_ops(requests, 1, timeout=1500)[0]
        assert call["body"]["ops"] == [{"op": "upsert", "base": loaded["t-joonho-v3"]["updated_at"], "block": {
            "id": "t-joonho-v3", "parent_id": "d1103-addendum", "position": 1.0, "body": "[x] Send Joon-ho v3 comments due:2026-11-06",
            "private": False, "collapsed": False, "task_ref": None, "conflict_of": None}}], call["body"]
        page.wait_for_selector('.ed-block[data-id="t-joonho-v3"].status-done')
        assert page.get_attribute(f'{row_sel("t-joonho-v3")} .ed-check', "aria-checked") == "true"
        page.wait_for_function("() => window.__events.some((e) => e[0] === 'tasks-changed')")
        saved = [e for e in page.evaluate("window.__events") if e[0] == "day-saved"]
        assert saved[-1][1]["tasksChanged"] is True and saved[-1][1]["date"] == TODAY, saved
        assert page.evaluate("() => [window.__editor.hasBlock('t-fin-counts'), window.__editor.hasBlock('nope')]") == [True, False]
        assert page.evaluate("() => window.__editor.setTaskStatus('t-fin-counts', 'dropped')") is True
        body = upserts(ops_calls(requests)[-1])[-1]["block"]["body"]
        assert body == "[-] Pull Finance counts due:2026-11-06 wait:[Bram de Vries]", body
        page.wait_for_selector('.ed-block[data-id="t-fin-counts"].status-dropped')
        page.click(f'{row_sel("t-joonho-v3")} .ed-check')     # done -> open
        wait_ops(requests, 3, timeout=1500)
        assert upserts(ops_calls(requests)[-1])[-1]["block"]["body"].startswith("[ ] Send Joon-ho")
        clean(errors)


def t_paste(hz):
    """Multi-line paste splits into blocks, keeps indentation, strips bullets, keeps the tail."""
    text = "- Alpha\n  - Beta\n    * Gamma\n\t- Delta\n- Epsilon\n1. Zeta\no Eta\n\u2022 Theta\n\n   \n- [ ] Task line due:fri\n"
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        page.context.grant_permissions(["clipboard-read", "clipboard-write"])
        mount(page, EMPTY)
        first = start_editing_empty(page)
        type_text(page, "Intro: TAIL")
        for _ in range(4):
            page.keyboard.press("ArrowLeft")
        page.evaluate("(t) => navigator.clipboard.writeText(t)", text)
        page.keyboard.press("Control+v")
        page.wait_for_function("() => window.__editor.order().length > 3", timeout=3000)
        got = [(b["body"], b["depth"]) for b in model(page)]
        assert got == [("Intro: Alpha", 0), ("Beta", 1), ("Gamma", 2), ("Delta", 2), ("Epsilon", 0), ("Zeta", 0), ("Eta", 0),
                       ("Theta", 0), ("[ ] Task line due:friTAIL", 0)], got
        assert model(page)[0]["id"] == first
        assert input_value(page) == "[ ] Task line due:friTAIL" and caret(page) == len("[ ] Task line due:fri")
        assert flush(page) is True
        ops = [op for call in ops_calls(requests, EMPTY) for op in upserts(call)]
        sent = {}
        for op in ops:
            sent[op["block"]["id"]] = op["block"]
        m = model(page)
        assert sent[m[2]["id"]]["parent_id"] == m[1]["id"] and sent[m[1]["id"]]["parent_id"] == first
        order = [op["block"]["id"] for op in ops]
        assert order.index(m[1]["id"]) < order.index(m[2]["id"]), "parents are sent before children"
        # one line pastes normally
        page.evaluate("(t) => navigator.clipboard.writeText(t)", "one line")
        page.keyboard.press("Control+v")
        assert input_value(page) == "[ ] Task line due:frione lineTAIL", input_value(page)
        clean(errors)


# ---------------------------------------------------------------------------
# Autocomplete
# ---------------------------------------------------------------------------

def ac_labels(page):
    page.wait_for_selector(".ac-pop .ac-item")
    return page.locator(".ac-pop .ac-label").all_inner_texts()


def t_autocomplete_category(hz):
    """@ lists categories (aliases too); Enter, Tab, and a click insert @Name or @[Multi word]."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, EMPTY)
        start_editing_empty(page)
        type_text(page, "@")
        assert ac_labels(page)[:4] == ["Aldertree", "Cloud suite rollout", "Driftline", "Kestrelware"], ac_labels(page)
        type_text(page, "quil")
        assert ac_labels(page)[0] == "Quillstream"
        active = page.get_attribute(".ed-input", "aria-activedescendant")
        assert active and page.get_attribute(f"#{active}", "aria-selected") == "true"
        page.keyboard.press("Enter")
        assert input_value(page) == "@Quillstream " and page.locator(".ac-pop").count() == 0
        type_text(page, "and @clo")
        assert ac_labels(page)[:2] == ["Aldertree", "Cloud suite rollout"], ac_labels(page)
        assert "alias Clover" in page.locator(".ac-pop .ac-item").first.inner_text()
        page.keyboard.press("ArrowDown")
        page.keyboard.press("Enter")
        assert input_value(page) == "@Quillstream and @[Cloud suite rollout] ", input_value(page)
        type_text(page, "@[Team")
        assert ac_labels(page)[0] == "Team check-ins"
        page.keyboard.press("Tab")
        assert input_value(page).endswith("@[Team check-ins] ")
        type_text(page, "@tal")                   # alias Talmere finds Mossgate
        assert ac_labels(page)[0] == "Mossgate"
        page.keyboard.press("Escape")
        assert page.locator(".ac-pop").count() == 0 and editing(page), "Escape closes only the list"
        type_text(page, "x @dri")
        page.click(".ac-pop .ac-item >> text=Driftline")
        value = input_value(page)
        assert value.endswith("@talx @Driftline "), value
        assert page.evaluate("document.activeElement.classList.contains('ed-input')")
        # a complete token: Enter closes the list and splits the block
        type_text(page, "@Kestrelware")
        page.wait_for_selector(".ac-pop .ac-item.active")
        page.keyboard.press("Enter")
        assert len(model(page)) == 2 and model(page)[0]["body"].endswith("@Driftline @Kestrelware"), model(page)
        page.keyboard.press("Escape")
        first = model(page)[0]["id"]
        chips = page.locator(f"{text_sel(first)} .chip-cat").all_inner_texts()
        assert chips == ["Quillstream", "Cloud suite rollout", "Team check-ins", "Driftline", "Kestrelware"], chips
        assert page.locator(f"{text_sel(first)} .chip-unresolved").all_inner_texts() == ["talx"]
        clean(errors)


def t_autocomplete_wait_and_due(hz):
    """wait: lists people (name, role, org; inactive last); due: offers quick dates and a calendar."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, EMPTY)
        start_editing_empty(page)
        type_text(page, "[ ] Send form wait:meg")
        assert ac_labels(page)[0] == "Caleb Nwosu"
        page.keyboard.press("Tab")
        assert input_value(page) == "[ ] Send form wait:[Caleb Nwosu] "
        type_text(page, "wait:sourcing")         # role match
        assert ac_labels(page)[0] == "Priya Raman", ac_labels(page)
        page.keyboard.press("Escape")
        requests.db["people"].append(dict(requests.db["people"][16], id=99, name="Caleb Old", role=None, org=None))
        page.evaluate("async () => { const s = await import('/static/js/state.js'); await s.refreshPeople(); }")
        type_text(page, " wait:caleb")
        labels = ac_labels(page)
        assert labels == ["Caleb Nwosu", "Caleb Old", "Create person caleb"], labels   # inactive people sort last
        assert "(inactive)" in page.locator(".ac-pop .ac-item").nth(1).inner_text()
        page.keyboard.press("Escape")
        page.keyboard.press("Control+a")
        page.keyboard.press("Delete")
        type_text(page, "[ ] Pay invoice due:")
        labels = ac_labels(page)
        assert labels == ["Today", "Tomorrow", "Fri", "Next Mon", "In 1 week"], labels
        assert page.inner_text(".ac-cal-title") == "November 2026"
        hints = page.locator(".ac-pop .ac-hint").all_inner_texts()
        assert hints == ["Tue, Nov 3", "Wed, Nov 4", "Fri, Nov 6", "Mon, Nov 9", "Tue, Nov 10"], hints
        type_text(page, "fri")
        assert ac_labels(page)[0] == "Fri, Nov 6"
        page.keyboard.press("Enter")
        assert input_value(page) == "[ ] Pay invoice due:2026-11-06 ", input_value(page)
        type_text(page, "due:")
        page.wait_for_selector(".ac-cal")
        page.keyboard.press("PageDown")
        assert page.inner_text(".ac-cal-title") == "December 2026"
        page.keyboard.press("PageUp")
        page.click('.ac-cal-day[data-iso="2026-11-20"]')
        assert input_value(page) == "[ ] Pay invoice due:2026-11-06 due:2026-11-20 "
        assert page.evaluate("document.activeElement.classList.contains('ed-input')")
        type_text(page, "due:")
        assert page.locator(".ac-pop .ac-item.active").count() == 0    # nothing typed yet: nothing preselected
        page.keyboard.press("ArrowDown")       # Today
        page.keyboard.press("ArrowDown")       # Tomorrow
        page.keyboard.press("Enter")
        assert input_value(page).endswith("due:2026-11-04 "), input_value(page)
        type_text(page, "due:11/16")
        assert ac_labels(page)[0] == "Mon, Nov 16"
        page.keyboard.press("Escape")
        page.keyboard.press("Escape")             # leave the block: the due chips render
        bid = model(page)[0]["id"]
        chips = page.locator(f"{text_sel(bid)} .chip-due").all_inner_texts()
        assert chips == ["Fri, Nov 6", "Fri, Nov 20", "Wed, Nov 4", "Mon, Nov 16"], chips
        clean(errors)


def t_create_topic_and_person(hz):
    """No match offers Create topic / Create person (never preselected); creating inserts the token."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, EMPTY)
        start_editing_empty(page)
        type_text(page, "Kickoff @Zebrafish")
        page.wait_for_selector(".ac-pop .ac-create")
        assert page.locator(".ac-pop .ac-item.active").count() == 0
        assert page.inner_text(".ac-pop .ac-create") == "Create topic Zebrafish"
        page.keyboard.press("ArrowDown")
        page.keyboard.press("Enter")
        requests.wait_for("POST", "/api/categories")
        requests.wait_for("GET", "/api/categories")
        page.wait_for_function("() => document.querySelector('.ed-input').value === 'Kickoff @Zebrafish '")
        assert requests.last("POST", "/api/categories")["body"] == {"name": "Zebrafish", "kind": "topic"}
        type_text(page, "wait:[Pat Smith")
        page.wait_for_selector(".ac-pop .ac-create")
        page.keyboard.press("ArrowDown")
        page.keyboard.press("Enter")
        requests.wait_for("POST", "/api/people")
        page.wait_for_function("() => document.querySelector('.ed-input').value === 'Kickoff @Zebrafish wait:[Pat Smith] '")
        assert requests.last("POST", "/api/people")["body"] == {"name": "Pat Smith"}
        type_text(page, "@Newco")
        page.wait_for_selector(".ac-pop .ac-create")
        page.keyboard.press("Enter")              # nothing chosen: Enter splits the block, no topic is created
        assert len(requests.find("POST", "/api/categories")) == 1 and len(model(page)) == 2
        page.keyboard.press("Escape")
        bid = model(page)[0]["id"]
        assert page.locator(f"{text_sel(bid)} .chip-cat").all_inner_texts() == ["Zebrafish"]
        assert page.locator(f"{text_sel(bid)} .chip-wait").all_inner_texts() == ["Waiting on Pat Smith"]
        assert page.locator(f"{text_sel(bid)} .chip-unresolved").all_inner_texts() == ["Newco"]
        clean(errors)


def set_line(page, text, caret_at):
    """Replace the text of the block being edited and put the caret at caret_at (an index, or the end of a substring)."""
    page.keyboard.press("Control+a")
    page.keyboard.insert_text(text)
    pos = caret_at if isinstance(caret_at, int) else text.index(caret_at) + len(caret_at)
    page.evaluate("(p) => document.querySelector('.ed-input').setSelectionRange(p, p)", pos)


def t_autocomplete_midline(hz):
    """A token typed in the middle of a line replaces only itself: the rest of the line stays (E1)."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, EMPTY)
        start_editing_empty(page)
        set_line(page, "Discuss with Priya tomorrow at 10", "Discuss ")
        type_text(page, "@[Claude Ent")
        ac_labels(page)
        page.keyboard.press("Enter")
        assert input_value(page) == "Discuss @[Cloud suite rollout] with Priya tomorrow at 10", input_value(page)
        set_line(page, "[ ] send revised form due:fri", "form")
        type_text(page, " wait:[Priya")
        assert ac_labels(page)[0] == "Priya Raman", ac_labels(page)
        page.keyboard.press("Tab")
        assert input_value(page) == "[ ] send revised form wait:[Priya Raman] due:fri", input_value(page)
        set_line(page, "Call about renewal and wait:[Caleb Nwosu] later", "Call ")
        type_text(page, "@[AI Plat")
        ac_labels(page)
        page.keyboard.press("Enter")
        assert input_value(page) == "Call @[AI tools intake] about renewal and wait:[Caleb Nwosu] later", input_value(page)
        # picked with the mouse
        set_line(page, "Discuss with Priya tomorrow at 10", "Discuss ")
        type_text(page, "@[Claude Ent")
        page.click(".ac-pop .ac-item >> text=Cloud suite rollout")
        assert input_value(page) == "Discuss @[Cloud suite rollout] with Priya tomorrow at 10", input_value(page)
        # Create topic in the middle of a line
        set_line(page, "Kickoff with Priya at 10", "Kickoff ")
        type_text(page, "@[Zebra Fish")
        page.wait_for_selector(".ac-pop .ac-create")
        page.keyboard.press("ArrowDown")
        page.keyboard.press("Enter")
        requests.wait_for("POST", "/api/categories")
        page.wait_for_function("() => document.querySelector('.ed-input').value === 'Kickoff @[Zebra Fish] with Priya at 10'")
        clean(errors)


def t_autocomplete_word_after_caret(hz):
    """@, wait:, or due: typed in front of a word match that word, and Tab keeps it (Em1)."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, EMPTY)
        start_editing_empty(page)
        set_line(page, "Quillstream renewal call", 0)
        type_text(page, "@")
        assert ac_labels(page)[0] == "Quillstream", ac_labels(page)
        page.keyboard.press("Tab")
        assert input_value(page) == "@Quillstream renewal call", input_value(page)
        set_line(page, "[ ] Send form to Caleb", "to ")
        type_text(page, "wait:")
        assert ac_labels(page)[0] == "Caleb Nwosu", ac_labels(page)
        page.keyboard.press("Tab")
        assert input_value(page).rstrip() == "[ ] Send form to wait:[Caleb Nwosu]", input_value(page)
        set_line(page, "[ ] Send form by fri", "by ")
        type_text(page, "due:")
        assert ac_labels(page)[0] == "Fri, Nov 6", ac_labels(page)
        page.keyboard.press("Tab")
        assert input_value(page).rstrip() == "[ ] Send form by due:2026-11-06", input_value(page)
        clean(errors)


def t_autocomplete_weak_match(hz):
    """Enter or Tab never swaps typed text for a loose match: only a strong match is preselected (E3)."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, EMPTY)
        start_editing_empty(page)
        type_text(page, "## Renewal call with @Thornbury")
        ac_labels(page)
        assert page.locator(".ac-pop .ac-item.active").count() == 0
        page.keyboard.press("Enter")
        assert len(model(page)) == 2 and model(page)[0]["body"] == "## Renewal call with @Thornbury", model(page)
        type_text(page, "Licensing question for @Graniteview")
        ac_labels(page)
        page.keyboard.press("Enter")
        assert model(page)[1]["body"] == "Licensing question for @Graniteview", model(page)
        type_text(page, "[ ] Send form due:nov16")
        ac_labels(page)
        page.keyboard.press("Enter")
        m = model(page)
        assert m[2]["body"] == "[ ] Send form due:nov16" and input_value(page) == "[ ] ", m
        # strong matches still go in with Enter
        type_text(page, "Ask @Quil")
        ac_labels(page)
        page.keyboard.press("Enter")
        assert input_value(page) == "[ ] Ask @Quillstream ", input_value(page)
        type_text(page, "due:11/16")
        ac_labels(page)
        page.keyboard.press("Enter")
        assert input_value(page) == "[ ] Ask @Quillstream due:2026-11-16 ", input_value(page)
        assert len(model(page)) == 4
        clean(errors)


RECENT_LISTS_JS = """() => Object.fromEntries(Object.keys(localStorage)
  .filter((k) => k.startsWith('daybook.recentCategories')).map((k) => [k, localStorage.getItem(k)]))"""


def t_recent_categories_per_install(hz):
    """Copies on one PC: @ lists recent vendors and topics first from a list kept per install
    (daybook.recentCategories.<install id>), since category ids belong to one database. Another copy's list on the
    same port changes nothing here and stays as it was. The one list from before install ids
    (daybook.recentCategories) is taken over once, by the first install that reads it on that port, which is the copy
    that always used it, so its recent order carries over; then it is gone, so no other copy takes it."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        page.evaluate("""() => { localStorage.setItem('daybook.recentCategories', '[3]');
            localStorage.setItem('daybook.recentCategories.other-install', '[11]'); }""")   # Driftline; Claude rollout
        mount(page, EMPTY)
        start_editing_empty(page)
        type_text(page, "@")
        assert ac_labels(page)[:3] == ["Driftline", "Aldertree", "Cloud suite rollout"], ac_labels(page)
        assert page.evaluate(RECENT_LISTS_JS) == {"daybook.recentCategories.other-install": "[11]",
                                                  "daybook.recentCategories.mock-install": "[3]"}
        type_text(page, "hyl")
        assert ac_labels(page)[0] == "Kestrelware"
        page.keyboard.press("Enter")
        assert input_value(page) == "@Kestrelware ", input_value(page)
        lists = page.evaluate(RECENT_LISTS_JS)
        assert lists == {"daybook.recentCategories.other-install": "[11]",
                         "daybook.recentCategories.mock-install": "[2,3]"}, lists
        type_text(page, "@")
        assert ac_labels(page)[:3] == ["Kestrelware", "Driftline", "Aldertree"], ac_labels(page)   # this copy's recent first
        clean(errors)


# ---------------------------------------------------------------------------
# Save queue, conflicts, server sync
# ---------------------------------------------------------------------------

SPY_JS = """() => {
  window.__held = []; window.__inflight = 0; window.__maxInflight = 0; window.__keepalive = []; window.__hold = true;
  const orig = window.fetch;
  window.fetch = async function (url, init) {
    const ops = String(url).includes('/ops');
    if (init && init.keepalive) window.__keepalive.push([String(url), init.headers]);
    if (!ops || (init && init.keepalive)) return orig.apply(this, arguments);
    window.__inflight += 1;
    window.__maxInflight = Math.max(window.__maxInflight, window.__inflight);
    try {
      const res = await orig.apply(this, arguments);
      if (window.__hold) await new Promise((r) => window.__held.push(r));
      return res;
    } finally { window.__inflight -= 1; }
  };
}"""


def t_one_request_in_flight(hz):
    """A second save waits for the first; queued changes merge and use the base from the first answer."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, TODAY)
        page.evaluate(SPY_JS)
        page.click(text_sel("d1103-addendum"))
        page.keyboard.press("End")
        type_text(page, " v2")
        wait_ops(requests, 1)
        type_text(page, " v3")
        page.keyboard.press("Control+s")
        page.click(text_sel("d1103-seats"))        # blur also asks for a save
        page.keyboard.press("End")
        type_text(page, " (Dec)")
        page.wait_for_timeout(1200)
        assert len(requests.find("POST", OPS.format(TODAY))) == 1, "a second request started while one was in flight"
        page.evaluate("() => window.__held.shift()()")
        second = wait_ops(requests, 2)[1]
        page.evaluate("() => { window.__hold = false; while (window.__held.length) window.__held.shift()(); }")
        page.wait_for_function("() => window.__inflight === 0")
        first = ops_calls(requests)[0]
        stamp = next(b["updated_at"] for b in first["response"]["blocks"] if b["id"] == "d1103-addendum")
        ups = {op["block"]["id"]: op for op in upserts(second)}
        assert ups["d1103-addendum"]["base"] == stamp, (ups["d1103-addendum"], stamp)
        assert ups["d1103-addendum"]["block"]["body"] == "AI data addendum: InfoSec wants one more pass v2 v3"
        assert ups["d1103-seats"]["block"]["body"].endswith("Dec invoice (Dec)")
        assert page.evaluate("window.__maxInflight") == 1
        assert flush(page) is True
        assert len(ops_calls(requests)) == 2, [c["body"] for c in ops_calls(requests)]
        clean(errors)


def t_keepalive_on_pagehide(hz):
    """pagehide sends unsaved changes with fetch keepalive and the X-Daybook headers."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, TODAY)
        page.evaluate(SPY_JS)
        page.evaluate("() => { window.__hold = false; }")
        page.click(text_sel("d1103-basis"))
        page.keyboard.press("End")
        type_text(page, " (unsaved)")
        page.evaluate("() => window.dispatchEvent(new PageTransitionEvent('pagehide', {persisted: false}))")
        call = wait_ops(requests, 1, timeout=1500)[0]
        assert page.evaluate("window.__keepalive.length") == 1
        headers = page.evaluate("window.__keepalive[0][1]")
        assert headers.get("X-Daybook") == "1" and headers.get("X-Daybook-Client"), headers
        assert call["headers"].get("x-daybook") == "1"
        op = upserts(call)[0]
        assert op["block"]["id"] == "d1103-basis" and op["block"]["body"] == "Basis is FTE headcount per Finance (unsaved)", op
        clean(errors)


def t_conflict_copy(hz):
    """Another window changed the block: the server keeps both, the editor shows the copy and a banner."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, TODAY)
        other = requests.db["blocks"]["d1103-basis"]
        other.update(body="Basis is FTE headcount per Finance (other window)", updated_at="2026-11-03T15:50:00.000000",
                     updated_by="other-window")
        page.click(text_sel("d1103-basis"))
        page.keyboard.press("End")
        type_text(page, " and HR")
        assert flush(page) is True
        call = ops_calls(requests)[0]
        assert len(call["response"]["conflicts"]) == 1, call["response"]
        copy_id = call["response"]["conflicts"][0]["copy_id"]
        m = {b["id"]: b for b in model(page)}
        assert m["d1103-basis"]["body"] == "Basis is FTE headcount per Finance (other window)"
        assert m[copy_id]["body"] == "Basis is FTE headcount per Finance and HR" and m[copy_id]["conflict_of"] == "d1103-basis"
        assert editing(page) == copy_id and input_value(page) == "Basis is FTE headcount per Finance and HR"
        page.wait_for_selector(f"#banners .banner.warn >> text={CONFLICT_1}")
        page.keyboard.press("Escape")
        keep = page.locator(f'{row_sel(copy_id)} .ed-conflict-dismiss')
        assert (keep.inner_text(), keep.get_attribute("aria-label")) == ("Keep both", "Keep both versions and remove this label")
        keep.click()
        page.wait_for_function("(id) => !document.querySelector(`.ed-block[data-id=\"${id}\"]`).classList.contains('is-conflict')", arg=copy_id)
        wait_ops(requests, 2, timeout=1500)
        op = next(o for o in upserts(ops_calls(requests)[-1]) if o["block"]["id"] == copy_id)
        assert op["block"]["conflict_of"] is None, op
        clean(errors)


def t_delete_refused(hz):
    """Deleting a block another window changed: the server keeps it, and the editor shows it again."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, TODAY)
        loaded = next(b for b in requests.last("GET", f"/api/days/{TODAY}")["response"]["blocks"] if b["id"] == "d1103-basis")
        requests.db["blocks"]["d1103-basis"].update(body="Basis is FTE headcount per Finance (edited elsewhere)",
                                                    updated_at="2026-11-03T15:50:00.000000", updated_by="other-window")
        page.click(text_sel("d1103-basis"))
        page.keyboard.press("Control+a")
        page.keyboard.press("Delete")
        page.keyboard.press("Backspace")
        assert "d1103-basis" not in [b["id"] for b in model(page)]
        assert flush(page) is True
        call = ops_calls(requests)[0]
        assert call["body"]["ops"] == [{"op": "delete", "id": "d1103-basis", "base": loaded["updated_at"]}], call["body"]
        assert call["response"]["kept"] == ["d1103-basis"]
        m = {b["id"]: b for b in model(page)}
        assert m["d1103-basis"]["body"] == "Basis is FTE headcount per Finance (edited elsewhere)", m.get("d1103-basis")
        page.wait_for_selector("#banners .banner.warn >> text=1 line you deleted was changed in another window, so it was kept.")
        assert page.inner_text(text_sel("d1103-basis")) == "Basis is FTE headcount per Finance (edited elsewhere)"
        clean(errors)


def t_sync_from_server(hz):
    """syncFromServer updates clean blocks, inserts new ones, removes missing ones, leaves dirty ones alone."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, TODAY)
        db = requests.db["blocks"]
        db["d1103-seats"].update(body="Seats true-up moved to the Jan invoice", updated_at="2026-11-03T15:55:00.000000")
        db["d1103-format"]["deleted_at"] = "2026-11-03T15:55:00.000000"
        db["d1103-kestrelware"]["body"] = "@Kestrelware changed elsewhere"     # same updated_at: no conflict when it saves later
        fresh = dict(db["d1103-basis"], id="remote-new", body="Added in another window", position=99.0, parent_id=None,
                     created_at="2026-11-03T15:56:00.000000", updated_at="2026-11-03T15:56:00.000000", conflict_of=None)
        db["remote-new"] = fresh
        page.click(text_sel("d1103-kestrelware"))
        page.keyboard.press("End")
        type_text(page, " (local)")
        page.evaluate("""async () => { const api = await import('/static/js/api.js');
            const d = await api.get('days/2026-11-03'); window.__editor.syncFromServer(d.blocks, {full: true}); }""")
        m = {b["id"]: b for b in model(page)}
        assert m["d1103-seats"]["body"] == "Seats true-up moved to the Jan invoice"
        assert page.inner_text(text_sel("d1103-seats")) == "Seats true-up moved to the Jan invoice"
        assert "remote-new" in m and m["remote-new"]["depth"] == 0
        assert "d1103-format" not in m and page.locator('.ed-block[data-id="d1103-format"]').count() == 0
        assert m["d1103-kestrelware"]["body"] == "@Kestrelware population basis still open (local)", m["d1103-kestrelware"]
        assert editing(page) == "d1103-kestrelware"
        clean(errors)


def t_focus_collapse(hz):
    """Collapse hides children (saved); focusBlock expands, edits, and highlights."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, TODAY)
        page.click(f'{row_sel("d1103-kestrelware")} .ed-toggle')
        assert not page.is_visible(text_sel("t-fin-counts"))
        assert page.get_attribute(f'{row_sel("d1103-kestrelware")} .ed-toggle', "aria-expanded") == "false"
        assert flush(page) is True
        op = upserts(ops_calls(requests)[-1])[0]
        assert op["block"]["id"] == "d1103-kestrelware" and op["block"]["collapsed"] is True, op
        assert page.evaluate("() => window.__editor.focusBlock('t-fin-counts', {highlight: true})") is True
        assert editing(page) == "t-fin-counts" and page.is_visible('.ed-block[data-id="t-fin-counts"]')
        assert "flash" in page.get_attribute(row_sel("t-fin-counts"), "class")
        assert page.evaluate("() => window.__editor.focusBlock('nope')") is False
        page.click(text_sel("d1103-kestrelware"))
        page.keyboard.press("Control+ArrowUp")
        assert not page.is_visible(text_sel("t-fin-counts"))
        page.keyboard.press("Control+ArrowDown")
        assert page.is_visible(text_sel("t-fin-counts"))
        clean(errors)


# ---------------------------------------------------------------------------
# Caret, keyboard navigation, template, read-only, leaving the page
# ---------------------------------------------------------------------------

POINT_JS = """([id, index]) => { const el = document.querySelector(`.ed-block[data-id="${id}"] > .ed-row .ed-text`);
  const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT); let node, left = index;
  while ((node = walker.nextNode())) { if (left < node.length) break; left -= node.length; }
  const r = document.createRange(); r.setStart(node, left); r.setEnd(node, left + 1);
  const b = r.getBoundingClientRect(); return {x: b.left + 1, y: b.top + b.height / 2}; }"""


def t_click_caret(hz):
    """Clicking rendered text puts the caret at that character in the raw text."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, TODAY)
        pt = page.evaluate(POINT_JS, ["d1103-addendum", 18])        # "ISO" in "AI data addendum: InfoSec wants ..."
        page.mouse.click(pt["x"], pt["y"])
        assert editing(page) == "d1103-addendum" and abs(caret(page) - 18) <= 1, caret(page)
        # rendered "Kestrelware population basis still open": "basis" starts at 11 rendered, 18 raw ("@Kestrelware" chip)
        pt = page.evaluate(POINT_JS, ["d1103-kestrelware", len("Kestrelware population ")])
        page.mouse.click(pt["x"], pt["y"])
        assert editing(page) == "d1103-kestrelware" and abs(caret(page) - len("@Kestrelware population ")) <= 1, caret(page)
        # a heading: the raw text has the "## " prefix
        pt = page.evaluate(POINT_JS, ["d1103-driftline", len("Driftline call ")])
        page.mouse.click(pt["x"], pt["y"])
        assert abs(caret(page) - len("## @Driftline call ")) <= 1, caret(page)
        # to the right of the text: the end
        box = page.locator(text_sel("d1103-basis")).bounding_box()
        page.mouse.click(box["x"] + box["width"] - 2, box["y"] + box["height"] / 2)
        assert editing(page) == "d1103-basis" and caret(page) == len("Basis is FTE headcount per Finance"), caret(page)
        # a drag that selects text does not start editing
        page.keyboard.press("Escape")
        a = page.evaluate(POINT_JS, ["d1103-addendum", 0])
        b = page.evaluate(POINT_JS, ["d1103-addendum", 10])
        page.mouse.move(a["x"], a["y"])
        page.mouse.down()
        page.mouse.move(b["x"], b["y"], steps=4)
        page.mouse.up()
        assert editing(page) is None and page.evaluate("String(getSelection())").startswith("AI data ad")
        clean(errors)


def t_arrows_between_blocks(hz):
    """Up and Down leave a block at its first or last line and keep the column; Left and Right at the edges."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, EMPTY)
        start_editing_empty(page)
        type_text(page, "abcdefghijklmnop")
        page.keyboard.press("Enter")
        type_text(page, "line one")
        page.keyboard.press("Shift+Enter")
        type_text(page, "line two is longer")
        page.keyboard.press("Enter")
        type_text(page, "0123456789abcdef")
        page.keyboard.press("Home")
        for _ in range(6):
            page.keyboard.press("ArrowRight")
        page.keyboard.press("ArrowUp")          # into the last line of the two-line block
        assert input_value(page) == "line one\nline two is longer", input_value(page)
        assert caret(page) > len("line one\n"), caret(page)
        page.keyboard.press("ArrowUp")          # first line of the same block
        assert input_value(page).startswith("line one") and caret(page) <= len("line one")
        page.keyboard.press("ArrowUp")          # to the first block, about the same column
        assert input_value(page) == "abcdefghijklmnop" and 4 <= caret(page) <= 8, caret(page)
        page.keyboard.press("ArrowUp")          # first block: nothing above
        assert input_value(page) == "abcdefghijklmnop"
        page.keyboard.press("ArrowDown")
        page.keyboard.press("ArrowDown")
        page.keyboard.press("ArrowDown")
        assert input_value(page) == "0123456789abcdef" and 4 <= caret(page) <= 8, caret(page)
        page.keyboard.press("Home")
        page.keyboard.press("ArrowLeft")         # start of a block: end of the one above
        assert input_value(page).endswith("is longer") and caret(page) == len("line one\nline two is longer")
        page.keyboard.press("ArrowRight")        # end of a block: start of the one below
        assert input_value(page) == "0123456789abcdef" and caret(page) == 0
        assert [b["body"] for b in model(page)] == ["abcdefghijklmnop", "line one\nline two is longer", "0123456789abcdef"]
        clean(errors)


def t_row_keyboard(hz):
    """Escape leaves a block with focus on it; arrows move between blocks; Enter or typing edits again."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, TODAY)
        page.click(text_sel("d1103-addendum"))
        page.keyboard.press("Escape")
        assert editing(page) is None
        focused = page.evaluate("document.activeElement.closest('.ed-block').dataset.id")
        assert focused == "d1103-addendum" and page.evaluate("document.activeElement.classList.contains('ed-text')")
        assert page.evaluate("document.activeElement.tabIndex") == 0
        page.keyboard.press("ArrowDown")
        assert page.evaluate("document.activeElement.closest('.ed-block').dataset.id") == "t-joonho-v3"
        page.keyboard.press("Control+Enter")     # toggle the task from the row
        page.wait_for_selector('.ed-block[data-id="t-joonho-v3"].status-done')
        page.keyboard.press("Enter")
        assert editing(page) == "t-joonho-v3" and caret(page) == len(input_value(page))
        page.keyboard.press("Escape")
        page.keyboard.press("ArrowUp")
        type_text(page, "!")                     # typing on a row starts editing at the end
        assert editing(page) == "d1103-addendum" and input_value(page).endswith("one more pass!"), input_value(page)
        page.keyboard.press("Escape")
        page.keyboard.press("Tab")               # Tab leaves the outline (no keyboard trap)
        assert not page.evaluate("document.activeElement.classList.contains('ed-input')")
        clean(errors)


def t_template_and_empty(hz):
    """An empty today shows the day template as unsaved blocks; the first edit saves them all, parents first."""
    def empty_day(req):
        return {"date": req.params["date"], "blocks": [], "counts": {"open": 0, "overdue": 0, "waiting": 0, "today": 0, "next7": 0},
                "is_today": req.params["date"] == TODAY}
    template = "## Agenda\n- Open items\n  - Follow up\n## Notes"
    with hz.open("#/today", files=STUBS, overrides={"GET /api/days/{date}": empty_day},
                 settings={"day_template": template}) as (page, errors, requests):
        mount(page, TODAY)
        got = [(b["body"], b["depth"]) for b in model(page)]
        assert got == [("## Agenda", 0), ("Open items", 1), ("Follow up", 2), ("## Notes", 0)], got
        page.wait_for_timeout(1000)
        assert not ops_calls(requests), "the template is not saved until the first edit"
        m = model(page)
        page.click(text_sel(m[2]["id"]))
        page.keyboard.press("End")
        type_text(page, " with AP")
        assert flush(page) is True
        ops = upserts(ops_calls(requests)[0])
        assert [o["block"]["body"] for o in ops] == ["## Agenda", "Open items", "Follow up with AP", "## Notes"], ops
        assert all(o["base"] is None for o in ops)
        assert [o["block"]["parent_id"] for o in ops] == [None, m[0]["id"], m[1]["id"], None]
        # another empty day (not today): only the placeholder block
        page.evaluate("location.hash = '#/edtest/2026-11-10'")
        page.wait_for_function("() => window.__editor && window.__editor.day === '2026-11-10'")
        page.wait_for_timeout(100)
        assert [(b["body"], b["depth"]) for b in model(page)] == [("", 0)]
        clean(errors)


def t_read_only(hz):
    """readOnly renders without a textarea, gutter, or live check boxes."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, TODAY, read_only=True)
        page.click(text_sel("d1103-addendum"))
        assert page.locator(".ed-input").count() == 0 and editing(page) is None
        assert page.is_disabled(f'{row_sel("t-joonho-v3")} .ed-check')
        assert page.locator(".editor.is-readonly").count() == 1
        page.keyboard.press("Control+Enter")
        page.wait_for_timeout(900)
        assert not ops_calls(requests)
        clean(errors)


def t_leave_page_flushes(hz):
    """Navigating away saves first (beforeLeave), then the editor is destroyed without errors."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, TODAY)
        page.click(text_sel("d1103-seats"))
        page.keyboard.press("End")
        type_text(page, " (confirmed)")
        page.evaluate("location.hash = '#/history'")
        page.wait_for_function("() => !document.querySelector('.editor')")
        calls = ops_calls(requests)
        assert len(calls) == 1 and upserts(calls[0])[0]["block"]["body"].endswith("Dec invoice (confirmed)"), calls
        assert page.evaluate("async () => (await import('/static/js/state.js')).state.currentEditor") is None
        page.wait_for_timeout(1000)
        assert len(ops_calls(requests)) == 1
        clean(errors)


def t_save_failure_keeps_text(hz):
    """A failed save keeps the text, shows a banner, and retries until it works."""
    state = {"fail": 2}

    def flaky(req):
        import fe_mocks
        if state["fail"]:
            state["fail"] -= 1
            return 500, {"error": "Database is locked"}
        return fe_mocks.apply_ops(req.db, req.params["date"], req.body["ops"], req.client_id)

    with hz.open("#/today", files=STUBS, overrides={"POST /api/days/{date}/ops": flaky}) as (page, errors, requests):
        mount(page, TODAY)
        page.click(text_sel("d1103-basis"))
        page.keyboard.press("End")
        type_text(page, " kept")
        assert flush(page) is False
        page.wait_for_selector("#banners .banner.error >> text=Not saved yet: Database is locked. Your text stays in this window, and the app keeps trying.")
        assert page.locator(".toast").count() == 0, "the banner replaces the generic toast"
        page.click("#banners .banner.error .btn >> text=Try again")
        page.wait_for_function("() => !document.querySelector('#banners .banner.error')", timeout=8000)
        last = ops_calls(requests)[-1]
        assert last["status"] == 200 and upserts(last)[0]["block"]["body"] == "Basis is FTE headcount per Finance kept"
        errors.http.clear()
        clean(errors)


CARET_JS = """() => { const i = document.querySelector('.ed-input'); const p = i.selectionStart; const c = i.value.charCodeAt(p - 1);
  return [i.value, p, c >= 0xD800 && c <= 0xDBFF]; }"""

PASTE_JS = """(t) => { const i = document.querySelector('.ed-input'); const dt = new DataTransfer(); dt.setData('text/plain', t);
  i.dispatchEvent(new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true})); }"""


def well_formed(text):
    try:
        text.encode("utf-8")
        return True
    except UnicodeEncodeError:
        return False


def t_surrogate_caret(hz):
    """Up and Down never stop inside an emoji; Enter and paste there never split one; saved bodies are well formed (E2)."""
    emoji = "Priya \U0001F44D\U0001F44D approved, sending PO"
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, EMPTY)
        start_editing_empty(page)
        type_text(page, "abcdefghijklmnop")
        page.keyboard.press("Enter")
        page.keyboard.insert_text(emoji)
        page.keyboard.press("Enter")
        type_text(page, "qrstuvwxyzabcdef")
        ids = [b["id"] for b in model(page)]
        bad = []
        for col in range(17):
            for src, key in ((ids[0], "ArrowDown"), (ids[2], "ArrowUp")):
                page.evaluate("([id, c]) => window.__editor.edit(id, c)", [src, col])
                page.keyboard.press(key)
                value, pos, split = page.evaluate(CARET_JS)
                assert value == emoji, (col, key, value)
                if split:
                    bad.append((col, key, pos))
        assert not bad, f"the caret stopped inside an emoji: {bad}"
        # every x on the line maps to a caret between characters, never between the halves of an emoji
        page.evaluate("(id) => window.__editor.edit(id, 'start')", ids[1])
        split = page.evaluate("""() => { const ed = window.__editor; const i = document.querySelector('.ed-input');
            const r = i.getBoundingClientRect(); const out = [];
            for (let x = r.left; x < r.left + 160; x += 0.5) {
              for (const which of ['first', 'last']) { const p = ed.caretAtX(x, which); const c = i.value.charCodeAt(p - 1);
                if (c >= 0xD800 && c <= 0xDBFF) out.push([x - r.left, which, p]); } }
            return out; }""")
        assert not split, f"caretAtX returned offsets inside an emoji: {split[:6]}"
        # Enter and a multi-line paste with the caret placed inside an emoji
        page.evaluate("(id) => window.__editor.edit(id, 'end')", ids[1])
        page.evaluate("() => document.querySelector('.ed-input').setSelectionRange(8, 8)")
        page.keyboard.press("Enter")
        type_text(page, "new line text")
        page.evaluate("(id) => window.__editor.edit(id, 'end')", ids[1])
        page.evaluate("() => document.querySelector('.ed-input').setSelectionRange(6, 6)")
        page.evaluate(PASTE_JS, "pasted one\npasted two")
        assert page.evaluate("() => window.__editor.order().every((r) => r.body.isWellFormed())"), bodies(page)
        assert flush(page) is True
        sent = [op["block"]["body"] for call in ops_calls(requests, EMPTY) for op in upserts(call)]
        assert sent and all(well_formed(b) for b in sent), [b.encode("unicode_escape") for b in sent if not well_formed(b)]
        assert any("new line text" in b for b in sent) and any("pasted two" in b for b in sent), sent
        clean(errors)


def t_one_bad_block_does_not_block_saves(hz):
    """A batch the server refuses (400) is sent again one block at a time: the other blocks still save (E2)."""
    def picky(req):
        import fe_mocks
        if any("POISON" in str((op.get("block") or {}).get("body") or "") for op in req.body["ops"]):
            return 400, {"error": "That block could not be stored"}
        return fe_mocks.apply_ops(req.db, req.params["date"], req.body["ops"], req.client_id)

    with hz.open("#/today", files=STUBS, overrides={"POST /api/days/{date}/ops": picky}) as (page, errors, requests):
        mount(page, TODAY)
        page.click(text_sel("d1103-basis"))
        page.keyboard.press("End")
        type_text(page, " POISON")
        page.click(text_sel("d1103-seats"))
        page.keyboard.press("End")
        type_text(page, " (confirmed)")
        assert flush(page) is False
        page.wait_for_selector("#banners .banner.error >> text=Not saved yet: That block could not be stored.")
        assert requests.db["blocks"]["d1103-seats"]["body"].endswith("Dec invoice (confirmed)"), requests.db["blocks"]["d1103-seats"]
        assert "POISON" not in requests.db["blocks"]["d1103-basis"]["body"]
        m = {b["id"]: b for b in model(page)}
        assert m["d1103-basis"]["dirty"] is True and m["d1103-seats"]["dirty"] is False, (m["d1103-basis"], m["d1103-seats"])
        assert m["d1103-basis"]["body"].endswith(" POISON"), m["d1103-basis"]
        errors.http.clear()
        clean(errors)


BEFOREUNLOAD_JS = """() => { const e = new Event('beforeunload', {cancelable: true}); window.dispatchEvent(e); return e.defaultPrevented; }"""

KEEPALIVE_SPY_JS = """() => {
  window.__held = []; window.__inflight = 0; window.__keepaliveBytes = []; window.__hold = true;
  const orig = window.fetch;
  window.fetch = async function (url, init) {
    const ops = String(url).includes('/ops');
    if (init && init.keepalive) window.__keepaliveBytes.push(new TextEncoder().encode(String(init.body || '')).length);
    if (!ops || (init && init.keepalive)) return orig.apply(this, arguments);
    window.__inflight += 1;
    try {
      const res = await orig.apply(this, arguments);
      if (window.__hold) await new Promise((r) => window.__held.push(r));
      return res;
    } finally { window.__inflight -= 1; }
  };
}"""


def t_unload_warns_when_unsaved(hz):
    """Closing or reloading the window asks first while text is unsaved and the last save failed (E4)."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, TODAY)
        assert page.evaluate(BEFOREUNLOAD_JS) is False
        page.click(text_sel("d1103-basis"))
        page.keyboard.press("End")
        type_text(page, " saved normally")
        assert page.evaluate(BEFOREUNLOAD_JS) is False, "a normal unsaved edit goes out with the pagehide keepalive"
        assert flush(page) is True
        page.route("**/api/days/*/ops", lambda route: route.abort())          # the server is gone
        type_text(page, " typed while the app was down")
        assert flush(page) is False
        assert page.evaluate("() => window.__editor.offline") is True
        assert page.evaluate(BEFOREUNLOAD_JS) is True
        page.unroute("**/api/days/*/ops")
        assert flush(page) is True
        assert page.evaluate(BEFOREUNLOAD_JS) is False
        assert all("ops" in e or "Failed to fetch" in e for e in errors), list(errors)


def t_large_batch_on_close(hz):
    """A batch too big for a keepalive request (counted in UTF-8 bytes) saves at once, is never sent as one oversized
    keepalive, and makes closing the window ask first (E8, Em2)."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, TODAY)
        page.evaluate(KEEPALIVE_SPY_JS)
        page.click(text_sel("d1103-basis"))
        page.keyboard.press("End")
        page.keyboard.insert_text(" " + "\u2019" * 25000)      # 25,000 characters, 75,000 bytes
        page.wait_for_function("() => window.__inflight === 1", timeout=600)   # sent at once, not after 800 ms idle
        type_text(page, "Z")
        assert page.evaluate(BEFOREUNLOAD_JS) is True
        page.evaluate("() => window.dispatchEvent(new PageTransitionEvent('pagehide', {persisted: false}))")
        sizes = page.evaluate("() => window.__keepaliveBytes")
        assert all(n <= 65536 for n in sizes), sizes
        page.evaluate("() => { window.__hold = false; while (window.__held.length) window.__held.shift()(); }")
        assert flush(page) is True
        assert requests.db["blocks"]["d1103-basis"]["body"].endswith("\u2019Z")
        assert page.evaluate(BEFOREUNLOAD_JS) is False
        clean(errors)


def t_quit_keeps_unsaved_notes(hz):
    """Quit while the server refuses to save: the app asks first and keeps running unless told to quit."""
    refuse = {"POST /api/days/{date}/ops": lambda req: (500, {"error": SERVER_ERROR})}
    with hz.open("#/today", files=STUBS, overrides=refuse) as (page, errors, requests):
        mount(page, TODAY)
        page.click(text_sel("d1103-basis"))
        page.keyboard.press("End")
        type_text(page, " not saved")
        page.click(".nav-foot .icon-btn[aria-label='More']")
        page.click(".menu-item >> text=Quit SAM Daybook")
        page.wait_for_selector(".modal >> text=Some notes are not saved yet")
        assert not requests.find("POST", "/api/quit")
        assert page.locator(".modal .modal-actions .btn").all_inner_texts() == ["Keep running", "Try saving again", "Quit anyway"]
        page.click(".modal .btn >> text=Keep running")
        page.wait_for_selector(".modal", state="detached")
        assert page.locator(".shell-screen").count() == 0 and not requests.find("POST", "/api/quit")
        assert "not saved" in (input_value(page) or "") + page.inner_text(text_sel("d1103-basis"))
        page.click(".nav-foot .icon-btn[aria-label='More']")
        page.click(".menu-item >> text=Quit SAM Daybook")
        page.click(".modal .btn >> text=Quit anyway")
        requests.wait_for("POST", "/api/quit")
        page.wait_for_selector(".shell-screen >> text=SAM Daybook has stopped.")
        errors.http.clear()
        clean(errors)


def t_closed_editor_retry_keeps_newer_text(hz):
    """A closed editor still retrying an old save never overwrites newer text typed after coming back: the old text
    lands as a conflicting copy (E5). Real day view; the first three saves get 500."""
    fails = {"n": 3}

    def flaky(req):
        import fe_mocks
        if fails["n"]:
            fails["n"] -= 1
            return 500, {"error": SERVER_ERROR}
        return fe_mocks.apply_ops(req.db, req.params["date"], req.body["ops"], req.body.get("client_id") or req.client_id)

    with hz.open("#/today", overrides={"POST /api/days/{date}/ops": flaky}) as (page, errors, requests):
        page.wait_for_selector('.editor .ed-block[data-id="d1103-basis"]')
        page.click(text_sel("d1103-basis"))
        page.keyboard.press("End")
        type_text(page, " (draft)")
        wait_ops(requests, 1)                                     # the idle save fails
        page.keyboard.press("Alt+ArrowLeft")                      # allowed: the server answers, it only refuses
        page.wait_for_selector(".day-title >> text=Mon, Nov 2, 2026")
        wait_ops(requests, 3)                                     # the leave flush and the closed editor's save fail
        page.keyboard.press("Alt+ArrowRight")
        page.wait_for_selector(".day-title >> text=Tue, Nov 3, 2026")
        page.wait_for_selector('.editor .ed-block[data-id="d1103-basis"]')
        assert "(draft)" not in page.inner_text(text_sel("d1103-basis"))
        page.click(text_sel("d1103-basis"))
        page.keyboard.press("Control+a")
        type_text(page, "Basis approved by Priya")
        page.keyboard.press("Escape")
        wait_ops(requests, 4)
        assert requests.db["blocks"]["d1103-basis"]["body"] == "Basis approved by Priya"
        page.clock.fast_forward(15000)                            # the closed editor retries its old save
        wait_ops(requests, 5)
        page.wait_for_timeout(300)
        stored = requests.db["blocks"]["d1103-basis"]
        assert stored["body"] == "Basis approved by Priya", stored
        copies = [b["body"] for b in requests.db["blocks"].values() if b.get("conflict_of") == "d1103-basis" and not b.get("deleted_at")]
        assert any("(draft)" in b for b in copies), copies
        errors.http.clear()
        clean(errors)


RELEASE_JS = "() => { window.__hold = false; while (window.__held.length) window.__held.shift()(); }"


def t_remove_new_block_during_first_save(hz):
    """A new block deleted or merged away while its first save is in flight stays gone (E6)."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, TODAY)
        page.evaluate(SPY_JS)                                     # answers are held until released
        page.click(text_sel("d1103-basis"))
        page.keyboard.press("End")
        page.keyboard.press("Enter")
        type_text(page, "typo line to delete")
        new_id = editing(page)
        page.wait_for_function("() => window.__inflight === 1", timeout=3000)      # the first save is out
        page.keyboard.press("Control+a")
        page.keyboard.press("Backspace")
        page.keyboard.press("Backspace")                          # the empty block is deleted
        assert new_id not in [b["id"] for b in model(page)]
        page.evaluate(RELEASE_JS)
        assert flush(page) is True
        assert new_id not in [b["id"] for b in model(page)], model(page)
        stored = requests.db["blocks"].get(new_id)
        assert stored is None or stored.get("deleted_at"), stored
        # merge: a new block joined into the one above while its first save is out
        page.evaluate("() => { window.__hold = true; }")
        page.click(text_sel("d1103-seats"))
        page.keyboard.press("End")
        type_text(page, " Kickoff notes")
        page.keyboard.press("Enter")
        type_text(page, "and budget")
        before = page.evaluate("() => window.__held.length")
        page.wait_for_function("(n) => window.__held.length > n", arg=before, timeout=3000)
        page.keyboard.press("Home")
        page.keyboard.press("Backspace")
        page.evaluate(RELEASE_JS)
        assert flush(page) is True
        page.wait_for_timeout(200)
        local = [b["body"] for b in model(page) if "and budget" in b["body"]]
        assert local == ["Seats true-up for @[Cloud suite rollout] lands on the Dec invoice Kickoff notesand budget"], local
        server = [b["body"] for b in requests.db["blocks"].values()
                  if b["day"] == TODAY and not b.get("deleted_at") and "and budget" in b["body"]]
        assert len(server) == 1, server
        clean(errors)


# A paste the editor does not take over is pasted by the browser: emulate that default for synthetic events.
PASTE_NATIVE_JS = """(t) => { const i = document.querySelector('.ed-input'); const dt = new DataTransfer(); dt.setData('text/plain', t);
  const e = new ClipboardEvent('paste', {clipboardData: dt, bubbles: true, cancelable: true});
  if (i.dispatchEvent(e)) document.execCommand('insertText', false, t); }"""


def t_paste_outlook_bullets(hz):
    """Outlook and Word bullets (a marker, then non-breaking spaces or a tab; the section sign at level three) are
    stripped, and a line that is only a bullet becomes an empty block (E7, F6)."""
    nb = "\xa0"
    text = "\xb7" + nb * 7 + "Item A\n" + nb * 4 + "o" + nb * 3 + "Level two\n\t\t\xa7\tLevel three\n"
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, EMPTY)
        start_editing_empty(page)
        page.evaluate(PASTE_JS, text)
        got = [(b["body"], b["depth"]) for b in model(page)]
        assert got == [("Item A", 0), ("Level two", 1), ("Level three", 2)], got
        split = page.evaluate("async (t) => (await import('/static/js/editor.js')).splitOutline(t)", "## Top\n- \n## Calls\n-\no\n1.")
        assert split == [{"depth": 0, "text": "## Top"}, {"depth": 1, "text": ""}, {"depth": 0, "text": "## Calls"},
                         {"depth": 1, "text": ""}, {"depth": 1, "text": "o"}, {"depth": 1, "text": ""}], split
        clean(errors)


def t_paste_single_line_and_before_prefix(hz):
    """One line copied with its line break (an Excel cell) pastes as one line (Em3); lines pasted in front of a task's
    [ ] prefix go above as their own blocks and leave the task as it was (Em4)."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, EMPTY)
        start_editing_empty(page)
        set_line(page, "PO  approved by Procurement", 3)
        page.evaluate(PASTE_NATIVE_JS, "PO-0012345\r\n")
        type_text(page, "x")
        assert input_value(page) == "PO PO-0012345x approved by Procurement", repr(input_value(page))
        assert len(model(page)) == 1
        set_line(page, "Tracker PO for Quillstream: ", "Quillstream: ")
        page.evaluate(PASTE_NATIVE_JS, "PO-0012345\r\n")
        assert input_value(page) == "Tracker PO for Quillstream: PO-0012345", repr(input_value(page))
        set_line(page, "[ ] Call the rep about the quote due:2026-11-20", 0)
        task = editing(page)
        page.evaluate(PASTE_JS, "Pasted line one\r\nPasted line two")
        got = [b["body"] for b in model(page)]
        assert got == ["Pasted line one", "Pasted line two", "[ ] Call the rep about the quote due:2026-11-20"], got
        assert editing(page) == task and caret(page) == 0
        assert flush(page) is True
        last = {}
        for call in ops_calls(requests, EMPTY):
            for op in upserts(call):
                last[op["block"]["id"]] = op["block"]["body"]
        assert last[task] == "[ ] Call the rep about the quote due:2026-11-20", last
        clean(errors)


def t_paste_task_list_after_a_task_has_one_marker(hz):
    """Enter after a task starts the next line with "[ ] " (so does Ctrl+Enter on an empty line). A task list pasted
    there, whose text starts with "[ ] " or "- [ ] ", keeps one marker, the pasted one: one line or several, from the
    browser's own paste or with a line break at the end. Every other paste is as before: plain text joins the "[ ] ",
    and text pasted into a line that has more than the marker goes in as it is."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, EMPTY)
        start_editing_empty(page)
        type_text(page, "[ ] Send the order form")
        page.keyboard.press("Enter")
        assert input_value(page) == "[ ] " and caret(page) == 4, input_value(page)
        page.evaluate(PASTE_JS, "[ ] Ask for the quote due:2026-11-09\n- [ ] Call the rep\n")
        assert bodies(page) == ["[ ] Send the order form", "[ ] Ask for the quote due:2026-11-09", "[ ] Call the rep"], bodies(page)
        assert input_value(page) == "[ ] Call the rep" and caret(page) == len("[ ] Call the rep"), input_value(page)
        # one line: the browser pastes it, or the editor drops its line break (Enter on a finished due: token
        # closes the date list and starts the next line)
        for pasted, line in (("- [ ] Call the rep", "[ ] Call the rep"),
                             ("[ ] Ask for the quote due:2026-11-09\r\n", "[ ] Ask for the quote due:2026-11-09")):
            page.keyboard.press("End")
            page.keyboard.press("Enter")
            assert input_value(page) == "[ ] ", input_value(page)
            page.evaluate(PASTE_NATIVE_JS, pasted)
            assert input_value(page) == line, (pasted, input_value(page))
        # Ctrl+Enter on an empty line makes the same "[ ] "
        page.keyboard.press("End")
        page.keyboard.press("Enter")
        page.keyboard.press("Enter")                       # an empty task becomes an empty line
        assert input_value(page) == "", input_value(page)
        page.keyboard.press("Control+Enter")
        assert input_value(page) == "[ ] ", input_value(page)
        page.evaluate(PASTE_NATIVE_JS, "- [ ] Check the PO\n")
        assert input_value(page) == "[ ] Check the PO", input_value(page)
        # other pastes as before: plain text after the marker (one line or several), a task into a line with text
        page.keyboard.press("Enter")
        page.evaluate(PASTE_NATIVE_JS, "Call the rep")
        assert input_value(page) == "[ ] Call the rep", input_value(page)
        page.keyboard.press("Enter")
        page.evaluate(PASTE_JS, "Ask the rep\n- [ ] Send the PO")
        assert input_value(page) == "[ ] Send the PO" and "[ ] Ask the rep" in bodies(page), bodies(page)
        page.keyboard.press("Enter")
        set_line(page, "[ ] Follow up ", "Follow up ")
        page.evaluate(PASTE_NATIVE_JS, "[ ] with the rep")
        assert input_value(page) == "[ ] Follow up [ ] with the rep", input_value(page)
        page.keyboard.press("Enter")
        set_line(page, "Notes: ", "Notes: ")
        page.evaluate(PASTE_NATIVE_JS, "- [ ] Call the rep")
        assert input_value(page) == "Notes: - [ ] Call the rep", input_value(page)
        assert flush(page) is True
        sent = {}
        for call in ops_calls(requests, EMPTY):
            for op in upserts(call):
                sent[op["block"]["id"]] = op["block"]["body"]
        want = ["[ ] Send the order form", "[ ] Ask for the quote due:2026-11-09", "[ ] Call the rep", "[ ] Call the rep",
                "[ ] Ask for the quote due:2026-11-09", "[ ] Check the PO", "[ ] Call the rep", "[ ] Ask the rep",
                "[ ] Send the PO", "[ ] Follow up [ ] with the rep", "Notes: - [ ] Call the rep"]
        assert [sent.get(b["id"]) for b in model(page)] == want, [sent.get(b["id"]) for b in model(page)]
        assert not [body for body in sent.values() if "[ ] [ ]" in body or body.startswith("[ ] - [ ]")], sent
        clean(errors)


def t_paste_task_with_another_bullet_has_one_marker(hz):
    """The same for a task list whose first line starts with another Markdown bullet or with spaces ("* [ ] ",
    "+ [ ] ", "  - [ ] "): pasted on a line that is only "[ ] ", one line or several, the line keeps one marker, the
    pasted one. Other pastes are as before: a first line with a bullet but no task marker joins the "[ ] ", and a
    task pasted into a line with text goes in as it is."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, EMPTY)
        start_editing_empty(page)
        type_text(page, "[ ] Send the order form")
        for pasted, line in (("* [ ] Call the rep", "[ ] Call the rep"), ("+ [ ] Ask for the quote\n", "[ ] Ask for the quote"),
                             ("  - [ ] Check the PO", "[ ] Check the PO")):
            page.keyboard.press("End")
            page.keyboard.press("Enter")
            assert input_value(page) == "[ ] " and caret(page) == 4, input_value(page)
            page.evaluate(PASTE_NATIVE_JS, pasted)
            assert input_value(page) == line, (pasted, input_value(page))
        page.keyboard.press("End")
        page.keyboard.press("Enter")
        page.evaluate(PASTE_JS, "  * [ ] Book the call\n  * [ ] Send the invite\n")
        assert input_value(page) == "[ ] Send the invite" and caret(page) == len("[ ] Send the invite"), input_value(page)
        # other pastes as before
        page.keyboard.press("Enter")
        page.evaluate(PASTE_JS, "* Ask the rep\n* [ ] Send the PO")
        assert input_value(page) == "[ ] Send the PO" and "[ ] Ask the rep" in bodies(page), bodies(page)
        page.keyboard.press("Enter")
        set_line(page, "Notes: ", "Notes: ")
        page.evaluate(PASTE_NATIVE_JS, "* [ ] Call the rep")
        assert input_value(page) == "Notes: * [ ] Call the rep", input_value(page)
        assert flush(page) is True
        sent = {}
        for call in ops_calls(requests, EMPTY):
            for op in upserts(call):
                sent[op["block"]["id"]] = op["block"]["body"]
        want = ["[ ] Send the order form", "[ ] Call the rep", "[ ] Ask for the quote", "[ ] Check the PO",
                "[ ] Book the call", "[ ] Send the invite", "[ ] Ask the rep", "[ ] Send the PO",
                "Notes: * [ ] Call the rep"]
        assert [sent.get(b["id"]) for b in model(page)] == want, [sent.get(b["id"]) for b in model(page)]
        assert [b["depth"] for b in model(page)] == [0] * len(want), model(page)
        clean(errors)


def t_template_kept_when_first_entry_comes_from_server(hz):
    """Today's template stays and is saved ahead of a first entry added from the radar or Coming up (F2); a closed
    editor's own save (keepTemplate: false) still replaces it, and a lone placeholder always goes."""
    def empty_day(req):
        return {"date": req.params["date"], "blocks": [], "counts": {"open": 0, "overdue": 0, "waiting": 0, "today": 0, "next7": 0},
                "is_today": req.params["date"] == TODAY}
    template = "## Agenda@@- Open items@@  - Follow up@@## Notes".replace("@@", "\n")
    quick = {"id": "srv-quick", "day": TODAY, "parent_id": None, "position": 1, "body": "[ ] Quick task",
             "updated_at": "2026-11-03T15:43:00.000000", "private": False, "collapsed": False, "task_ref": None, "conflict_of": None}
    with hz.open("#/today", files=STUBS, overrides={"GET /api/days/{date}": empty_day},
                 settings={"day_template": template}) as (page, errors, requests):
        mount(page, TODAY)
        assert [b["body"] for b in model(page)] == ["## Agenda", "Open items", "Follow up", "## Notes"]
        page.evaluate("(b) => window.__editor.syncFromServer([b], {full: true})", quick)
        got = [(b["body"], b["depth"]) for b in model(page)]
        assert got == [("## Agenda", 0), ("Open items", 1), ("Follow up", 2), ("## Notes", 0), ("[ ] Quick task", 0)], got
        assert flush(page) is True
        calls = ops_calls(requests)
        assert len(calls) == 1, [c["body"] for c in calls]
        assert [o["block"]["body"] for o in upserts(calls[0])] == ["## Agenda", "Open items", "Follow up", "## Notes"], calls[0]["body"]
        tops = sorted((o["block"] for o in upserts(calls[0]) if o["block"]["parent_id"] is None), key=lambda b: b["position"])
        assert all(b["position"] < 1 for b in tops), tops                 # ahead of the appended block
        clean(errors)
    with hz.open("#/today", files=STUBS, overrides={"GET /api/days/{date}": empty_day},
                 settings={"day_template": template}) as (page, errors, requests):
        mount(page, TODAY)
        page.evaluate("(b) => window.__editor.syncFromServer([b], {full: true, keepTemplate: false})", quick)
        assert [b["body"] for b in model(page)] == ["[ ] Quick task"], model(page)
        clean(errors)
    with hz.open("#/today", files=STUBS, overrides={"GET /api/days/{date}": empty_day}) as (page, errors, requests):
        mount(page, TODAY)
        assert [b["body"] for b in model(page)] == [""]
        page.evaluate("(b) => window.__editor.syncFromServer([b], {full: true})", quick)
        assert [b["body"] for b in model(page)] == ["[ ] Quick task"], model(page)
        page.wait_for_timeout(1000)
        assert not ops_calls(requests), "a lone placeholder is never saved"
        clean(errors)


CONTRAST_ONE_JS = r"""(sel) => {
  const el = document.querySelector(sel); if (!el) return null;
  const parse = (c) => { const m = /rgba?\(([^)]+)\)/.exec(c || ''); const p = m[1].split(',').map(parseFloat);
    return {r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1}; };
  const blend = (f, b) => ({r: f.r * f.a + b.r * (1 - f.a), g: f.g * f.a + b.g * (1 - f.a), b: f.b * f.a + b.b * (1 - f.a), a: 1});
  const lum = ({r, g, b}) => { const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b); };
  const chain = []; for (let e = el; e; e = e.parentElement) chain.push(e);
  let bg = parse(getComputedStyle(document.documentElement).backgroundColor); if (bg.a < 1) bg = {r: 255, g: 255, b: 255, a: 1};
  for (const e of chain.reverse()) { const c = parse(getComputedStyle(e).backgroundColor); if (c.a > 0) bg = blend(c, bg); }
  const fg = blend(parse(getComputedStyle(el).color), bg);
  const a = lum(fg), b = lum(bg); return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05); }"""


def t_autocomplete_hint_contrast(hz):
    """The hint on the highlighted suggestion (Vendor, a role, a date) stays AA in both themes (H5)."""
    for theme in ("light", "dark"):
        with hz.open("#/today", theme, files=STUBS) as (page, errors, requests):
            mount(page, EMPTY)
            start_editing_empty(page)
            type_text(page, "@qu")
            page.wait_for_selector(".ac-item.active .ac-hint")
            page.wait_for_timeout(200)
            ratio = page.evaluate(CONTRAST_ONE_JS, ".ac-item.active .ac-hint")
            assert ratio >= 4.5, (theme, ratio)
            clean(errors)


ID_CHIP_JS = """(scope) => [...document.querySelectorAll(scope + ' .chip-id')].filter((x) => x.textContent === 'RITM0012345')
    .map((x) => [x.tagName, x.getAttribute('href'), x.getAttribute('title')])"""


def t_id_chip_without_a_servicenow_address_copies(hz):
    """A new install has no ServiceNow address, so a ServiceNow number is an ID chip that copies on
    click and links nowhere, in a day's note and on a record page; once an address is saved, the note's chip opens a
    search there. The mocks hold an address, so t_render_inline is the view with one."""
    copy_chip = [["BUTTON", None, "Copy RITM0012345"]]
    with hz.open("#/today", settings={"servicenow_base_url": ""}) as (page, errors, requests):
        page.context.grant_permissions(["clipboard-read", "clipboard-write"])
        page.wait_for_selector(".day-editor .chip-id >> text=RITM0012345")
        assert page.evaluate(ID_CHIP_JS, ".day-editor") == copy_chip, page.evaluate(ID_CHIP_JS, ".day-editor")
        page.evaluate("""async () => { const t = await import('/static/js/tokens.js');
            const host = document.createElement('div'); host.id = 'ri'; document.body.append(host);
            host.append(t.renderInline('See RITM0012345 today')); }""")
        assert page.evaluate(ID_CHIP_JS, "#ri") == copy_chip
        page.click("#ri .chip-id >> text=RITM0012345")
        page.wait_for_selector(".toast >> text=Copied RITM0012345")
        assert page.evaluate("navigator.clipboard.readText()") == "RITM0012345"
        page.evaluate("""async () => { const s = await import('/static/js/state.js');
            await s.saveSetting('servicenow_base_url', 'https://acme.service-now.com'); }""")
        link = "https://acme.service-now.com/now/nav/ui/search?q=RITM0012345"
        page.wait_for_function("""(href) => [...document.querySelectorAll('.day-editor a.chip-id')]
            .some((x) => x.textContent === 'RITM0012345' && x.getAttribute('href') === href)""", arg=link)
        clean(errors)
    with hz.open("#/category/5", settings={"servicenow_base_url": ""}) as (page, errors, requests):
        page.wait_for_selector("#main .chip-id >> text=RITM0012345")
        assert page.evaluate(ID_CHIP_JS, "#main") == copy_chip, page.evaluate(ID_CHIP_JS, "#main")
        clean(errors)


def t_screenshots(hz):
    """Reference screenshots (light and dark) with the autocomplete open."""
    for theme in ("light", "dark"):
        with hz.open("#/today", theme, files=STUBS) as (page, errors, requests):
            mount(page, TODAY)
            page.click(text_sel("d1103-aldertree"))
            page.keyboard.press("End")
            type_text(page, " @cl")
            page.wait_for_selector(".ac-pop .ac-item")
            page.wait_for_timeout(250)
            page.screenshot(path=str(SHOTS / f"editor_{theme}.png"))
            page.keyboard.press("Escape")
            type_text(page, " due:")
            page.wait_for_selector(".ac-cal")
            page.wait_for_timeout(250)
            page.screenshot(path=str(SHOTS / f"editor_due_{theme}.png"))
            clean(errors)


def t_day_view_integration(hz):
    """With the real day view and Radar (fe-day): check boxes agree both ways; Update adds a linked block and focuses it."""
    if not (ROOT / "web" / "js" / "views" / "day.js").exists() or not (ROOT / "web" / "js" / "radar.js").exists():
        print("  skipped: views/day.js or radar.js is not built")
        return
    with hz.open("#/today") as (page, errors, requests):
        page.wait_for_selector('.editor .ed-block[data-id="t-joonho-v3"]')
        page.wait_for_selector('#radar .radar-row[data-id="t-joonho-v3"]')
        page.click('#radar .radar-row[data-id="t-joonho-v3"] .radar-check')
        page.wait_for_selector('.ed-block[data-id="t-joonho-v3"].status-done')
        call = wait_ops(requests, 1, timeout=3000)[0]
        assert upserts(call)[0]["block"]["body"] == "[x] Send Joon-ho v3 comments due:2026-11-06", call["body"]
        assert not requests.find("POST", "/api/tasks/t-joonho-v3/status"), "the Radar should go through the editor"
        page.wait_for_selector('#radar .radar-row[data-id="t-joonho-v3"]', state="detached", timeout=3000)
        page.click(f'{row_sel("t-fin-counts")} .ed-check')                       # note -> Radar
        page.wait_for_selector('#radar .radar-row[data-id="t-fin-counts"]', state="detached", timeout=3000)
        page.evaluate("""async () => { const r = await import('/static/js/radar.js');
            window.__upd = await r.addUpdate({id: 't-quillstream-form', day: '2026-10-28'}); }""")
        new_id = page.evaluate("window.__upd.id")
        page.wait_for_selector(f'.ed-block[data-id="{new_id}"].is-editing', timeout=3000)
        assert page.inner_text(f'{row_sel(new_id)} .ed-ref') == "re: Send revised order form to the rep"
        assert page.evaluate("document.activeElement.classList.contains('ed-input')")
        type_text(page, "Rep confirmed the term")
        page.keyboard.press("Escape")
        page.wait_for_function("(id) => document.querySelector(`.ed-block[data-id='${id}'] .ed-text`).textContent === 'Rep confirmed the term'", arg=new_id)
        last = upserts(ops_calls(requests)[-1])[-1]["block"]
        assert last["id"] == new_id and last["task_ref"] == "t-quillstream-form" and last["body"] == "Rep confirmed the term", last
        clean(errors)


# ---------------------------------------------------------------------------
# Privacy from the server (C1, C2)
# ---------------------------------------------------------------------------

REC_JS = """(id) => { const r = window.__editor.blocks.get(id);
  return r ? {private: r.private, parent: r.parent_id, dirty: r.dirty, body: r.body} : null; }"""


def t_private_kept_while_editing(hz):
    """C2: another window made a block private; this window still shows it as not private and moves it while editing
    it. The outdated save cannot lower privacy, so the server answers private: the editor takes that for the focused
    block too (lock shown, caret and text kept), and its next save, with a fresh base, sends private."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, TODAY)
        requests.db["blocks"]["d1103-basis"].update(private=True, updated_at="2026-11-03T15:50:00.000000",
                                                     updated_by="other-window")
        page.click(text_sel("d1103-basis"))
        page.keyboard.press("End")
        page.keyboard.press("Alt+ArrowDown")          # a move: the text is the same, so no conflicting copy
        first = wait_ops(requests, 1)[0]
        assert upserts(first)[0]["block"]["private"] is False, first["body"]
        answer = first["response"]["blocks"][0]
        assert answer["private"] is True and not first["response"]["conflicts"], first["response"]
        page.wait_for_function("() => window.__editor.blocks.get('d1103-basis').private === true", timeout=3000)
        assert editing(page) == "d1103-basis" and input_value(page) == "Basis is FTE headcount per Finance"
        assert caret(page) == len("Basis is FTE headcount per Finance"), caret(page)
        assert "is-private" in page.get_attribute('.ed-block[data-id="d1103-basis"]', "class").split()
        assert page.get_attribute(f"{row_sel('d1103-basis')} .ed-lock", "aria-pressed") == "true"
        type_text(page, " and HR")
        second = wait_ops(requests, 2)[1]
        op = upserts(second)[0]
        assert op["base"] == answer["updated_at"], (op, answer)
        assert op["block"]["private"] is True and op["block"]["body"] == "Basis is FTE headcount per Finance and HR", op
        stored = requests.db["blocks"]["d1103-basis"]
        assert stored["private"] is True and stored["body"] == "Basis is FTE headcount per Finance and HR", stored
        clean(errors)


def t_block_under_deleted_parent(hz):
    """C2: a block typed under a parent another window deleted: the server puts it at the top level and keeps it
    private (the parent was private). The editor takes both for the block being edited, even with more text typed
    while the save was out: the caret and every typed character stay, and the next save sends the new place."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, TODAY)
        page.evaluate(SPY_JS)                                   # answers wait until released
        page.click(text_sel("d1103-private-note"))
        page.keyboard.press("End")
        page.keyboard.press("Enter")
        new_id = editing(page)
        assert page.evaluate(REC_JS, new_id)["parent"] == "d1103-private"
        # meanwhile another window deletes the private parent (its children go to the top level, still private)
        db = requests.db["blocks"]
        db["d1103-private"].update(deleted_at="2026-11-03T15:50:00.000000", updated_at="2026-11-03T15:50:00.000000",
                                   updated_by="other-window")
        for kid in ("d1103-private-note", "t-training-budget"):
            db[kid].update(parent_id=None, private=True, updated_at="2026-11-03T15:50:01.000000", updated_by="other-window")
        type_text(page, "Ask about the team offsite")
        page.wait_for_function("() => window.__inflight === 1", timeout=3000)   # the save is out, its answer held
        type_text(page, " in March")
        page.evaluate(RELEASE_JS)
        page.wait_for_function("(id) => window.__editor.blocks.get(id).parent_id === null", arg=new_id, timeout=3000)
        rec = page.evaluate(REC_JS, new_id)
        assert rec == {"private": True, "parent": None, "dirty": True, "body": "Ask about the team offsite in March"}, rec
        assert editing(page) == new_id and input_value(page) == "Ask about the team offsite in March", input_value(page)
        assert caret(page) == len("Ask about the team offsite in March"), caret(page)
        assert page.evaluate("(id) => !!document.querySelector(`.ed-root > .ed-block[data-id='${id}']`)", new_id)
        assert "is-private" in page.get_attribute(f'.ed-block[data-id="{new_id}"]', "class").split()
        assert flush(page) is True
        op = next(o for o in upserts(ops_calls(requests)[-1]) if o["block"]["id"] == new_id)
        assert op["block"]["parent_id"] is None and op["block"]["private"] is True, op
        assert op["block"]["body"] == "Ask about the team offsite in March", op
        stored = db[new_id]
        assert stored["private"] is True and stored["parent_id"] is None and stored["body"].endswith("in March"), stored
        # the same with nothing typed while the save is out: the answer settles the block, and the edit goes on
        page.evaluate("() => { window.__hold = false; }")
        page.click(text_sel("d1103-private-note"))      # still under the deleted parent on this screen
        page.keyboard.press("End")
        page.keyboard.press("Enter")
        second = editing(page)
        type_text(page, "Book the room")
        page.wait_for_function("(id) => window.__editor.blocks.get(id).parent_id === null && !window.__editor.blocks.get(id).dirty",
                               arg=second, timeout=3000)
        assert page.evaluate(REC_JS, second)["private"] is True
        assert editing(page) == second and input_value(page) == "Book the room" and caret(page) == len("Book the room")
        type_text(page, " for Friday")
        assert flush(page) is True
        op = next(o for o in upserts(ops_calls(requests)[-1]) if o["block"]["id"] == second)
        assert op["block"]["parent_id"] is None and op["block"]["private"] is True, op
        assert db[second]["body"] == "Book the room for Friday" and db[second]["private"] is True, db[second]
        clean(errors)


def t_delete_private_parent(hz):
    """C1: deleting an empty private block moves its children up with their own private flag at once, so they never
    show or go out as public, not even before the server answers."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount(page, TODAY)
        page.evaluate(SPY_JS)
        page.click(text_sel("d1103-private"))
        page.keyboard.press("Control+a")
        page.keyboard.press("Backspace")              # the text goes
        page.keyboard.press("Backspace")              # then the block: its children move up
        m = {b["id"]: b for b in model(page)}
        assert "d1103-private" not in m
        for kid in ("d1103-private-note", "t-training-budget"):
            assert m[kid]["parent"] is None and m[kid]["private"] is True, m[kid]
            assert "is-private" in page.get_attribute(f'.ed-block[data-id="{kid}"]', "class").split()
        call = wait_ops(requests, 1)[0]               # its answer is held: what was sent is the local state
        ups = {o["block"]["id"]: o["block"] for o in upserts(call)}
        assert ups["d1103-private-note"]["private"] is True and ups["t-training-budget"]["private"] is True, ups
        assert any(o["op"] == "delete" and o["id"] == "d1103-private" for o in call["body"]["ops"]), call["body"]
        page.evaluate(RELEASE_JS)
        assert flush(page) is True
        for kid in ("d1103-private-note", "t-training-budget"):
            stored = requests.db["blocks"][kid]
            assert stored["private"] is True and stored["parent_id"] is None, stored
        clean(errors)


# ---------------------------------------------------------------------------
# Crash journal (E4 step 2): real day view, several windows of one browser
# ---------------------------------------------------------------------------

JOURNALS_JS = """() => Object.keys(localStorage).filter((k) => k.startsWith('daybook.journal.')).sort()
  .map((k) => Object.assign({key: k}, JSON.parse(localStorage.getItem(k))))"""
OWNER_JS = "async () => (await import('/static/js/journal.js')).OWNER"
EDITOR_FLUSH_JS = "async () => (await import('/static/js/state.js')).state.currentEditor.flush()"
OP = """(id, body) => ({op: 'upsert', base: null, block: {id, parent_id: null, position: 50, body, private: false,
  collapsed: false, task_ref: null, conflict_of: null}})"""


def journals(page):
    return page.evaluate(JOURNALS_JS)


def from_window(requests, owner, answered=True):
    """Ops requests sent as editors of the window owner: its own saves, or another window replaying its journal."""
    return [r for r in requests.find("POST", "/api/days/*/ops")
            if str((r["body"] or {}).get("client_id") or "").startswith(owner + ":")
            and (r["status"] is not None or not answered)]


def wait_until(page, fn, timeout=5000, what="a condition"):
    deadline = time.monotonic() + timeout / 1000
    while True:
        value = fn()
        if value:
            return value
        if time.monotonic() > deadline:
            raise TimeoutError(f"waited {timeout} ms for {what}")
        page.wait_for_timeout(50)


def note_ready(page):
    page.wait_for_function("() => { const e = document.querySelector('.day-editor.editor');"
                           " return !!e && e.innerText.includes('call with Procurement'); }", timeout=8000)


def edit_end(page, bid):
    """Edit a block of the real day view with the caret at the end (a click on its first character)."""
    page.locator(text_sel(bid)).click(position={"x": 4, "y": 8})
    page.wait_for_function("(id) => window.document.activeElement && document.activeElement.classList.contains('ed-input')"
                           " && document.activeElement.closest('.ed-block').dataset.id === id", arg=bid)
    page.keyboard.press("End")


def shown(page, bid):
    return page.evaluate("(id) => { const t = document.querySelector(`.ed-block[data-id='${id}'] > .ed-row .ed-text`);"
                         " return t ? t.innerText : null; }", bid)


def conflict_copies(requests, of):
    return sorted(k for k, b in requests.db["blocks"].items() if b.get("conflict_of") == of and not b.get("deleted_at"))


def t_journal_crash_replay(hz):
    """E4: a window killed right after typing (inside the 800 ms idle window: no save, no pagehide, no keepalive)
    loses nothing. Its journal (the ops with their bases, in localStorage) is replayed by the next window once the
    dead window's heartbeat is 30 s old, through the normal ops route as the editor that wrote it: the text lands,
    a block another window changed meanwhile gets a conflicting copy (never a silent overwrite), and the journal
    is gone."""
    with hz.open("#/today") as (a, errors, requests):
        note_ready(a)
        loaded = {b["id"]: b for b in requests.last("GET", f"/api/days/{TODAY}")["response"]["blocks"]}
        edit_end(a, "d1103-basis")
        type_text(a, " and the HR count")
        a.keyboard.press("Enter")
        type_text(a, "Follow up with HR on Friday")
        assert not ops_calls(requests), "saved before 800 ms of idle"
        owner = a.evaluate(OWNER_JS)
        js = journals(a)
        assert len(js) == 1 and js[0]["day"] == TODAY and js[0]["owner"] == owner and js[0]["profile"] == "acceptance", js
        ops = {op["block"]["id"]: op for op in js[0]["ops"]}
        assert ops["d1103-basis"]["base"] == loaded["d1103-basis"]["updated_at"], ops["d1103-basis"]
        assert ops["d1103-basis"]["block"]["body"] == "Basis is FTE headcount per Finance and the HR count"
        new_id = next(i for i in ops if i not in loaded)
        assert ops[new_id]["base"] is None and ops[new_id]["block"]["body"] == "Follow up with HR on Friday", ops[new_id]
        copies = conflict_copies(requests, "d1103-basis")
        crash(a)
        b = open_window(a)
        requests.page = b
        note_ready(b)
        b.wait_for_timeout(300)
        assert not from_window(requests, owner, answered=False), "a window whose heartbeat is fresh is not replayed"
        assert "and the HR count" not in shown(b, "d1103-basis")
        step_clock(b, 35000)
        call = wait_until(b, lambda: from_window(requests, owner), what="the replay")[0]
        assert call["status"] == 200 and call["body"]["ops"] == js[0]["ops"], call
        assert not call["headers"]["x-daybook-client"].startswith(owner.split(":")[0]), call["headers"]   # the new window sent it
        stored = requests.db["blocks"]
        assert stored["d1103-basis"]["body"] == "Basis is FTE headcount per Finance and the HR count", stored["d1103-basis"]
        assert stored[new_id]["body"] == "Follow up with HR on Friday" and stored[new_id]["parent_id"] == "d1103-kestrelware"
        assert conflict_copies(requests, "d1103-basis") == copies, "a replay of text nobody else changed makes no copy"
        b.wait_for_function("(id) => { const t = document.querySelector(`.ed-block[data-id='${id}'] .ed-text`);"
                            " return !!t && t.innerText.includes('and the HR count'); }", arg="d1103-basis")
        b.wait_for_selector(f'.ed-block[data-id="{new_id}"]')
        wait_until(b, lambda: journals(b) == [], what="the journal to go")
        # Round two: this window dies too, after another window changed the block it was typing in.
        b_owner = b.evaluate(OWNER_JS)
        edit_end(b, "d1103-seats")
        type_text(b, " (draft from B)")
        crash(b)
        stored["d1103-seats"].update(body="Seats true-up moved to January", updated_at="2026-11-03T16:10:00.000000",
                                     updated_by="other-window")
        c = open_window(b)
        requests.page = c
        note_ready(c)
        step_clock(c, 35000)
        call = wait_until(c, lambda: from_window(requests, b_owner), what="the second replay")[0]
        assert call["status"] == 200 and len(call["response"]["conflicts"]) == 1, call["response"]
        assert stored["d1103-seats"]["body"] == "Seats true-up moved to January", "a replay never writes over newer text"
        copy = stored[call["response"]["conflicts"][0]["copy_id"]]
        assert copy["conflict_of"] == "d1103-seats" and copy["body"].endswith("lands on the Dec invoice (draft from B)"), copy
        c.wait_for_selector(f"#banners .banner.warn >> text={CONFLICT_1}")
        wait_until(c, lambda: journals(c) == [], what="the second journal to go")
        clean(errors)


def t_journal_live_windows(hz):
    """E4: two open windows never replay each other's journals, however long their saves fail (both keep their
    heartbeats fresh); each window's own journal empties once its own save is confirmed."""
    with hz.open("#/today") as (a, errors, requests):
        note_ready(a)
        sent = {"a": [], "b": []}

        def offline(tag):
            def handler(route):
                sent[tag].append(route.request.post_data_json)
                route.abort()
            return handler
        a.route("**/api/days/*/ops", offline("a"))
        b = open_window(a)
        note_ready(b)
        b.route("**/api/days/*/ops", offline("b"))
        owners = {"a": a.evaluate(OWNER_JS), "b": b.evaluate(OWNER_JS)}
        for p, bid, text in ((a, "d1103-basis", " typed in A"), (b, "d1103-seats", " typed in B")):
            edit_end(p, bid)
            type_text(p, text)
            p.keyboard.press("Escape")
            p.wait_for_selector(f".banner.error >> text={OFFLINE_BANNER}")
        assert sorted(j["owner"] for j in journals(a)) == sorted(owners.values())
        step_clock(a, 60000)
        for tag in ("a", "b"):
            bodies_ = [x for x in sent[tag] if x]
            assert bodies_, tag
            strays = [x["client_id"] for x in bodies_ if not str(x.get("client_id")).startswith(owners[tag] + ":")]
            assert not strays, f"window {tag} sent another window's journal: {strays}"
        assert sorted(j["owner"] for j in journals(a)) == sorted(owners.values()), "a live window's journal was dropped"
        a.unroute("**/api/days/*/ops")
        b.unroute("**/api/days/*/ops")
        assert a.evaluate(EDITOR_FLUSH_JS) is True and b.evaluate(EDITOR_FLUSH_JS) is True
        wait_until(a, lambda: journals(a) == [], what="both journals to empty")
        assert requests.db["blocks"]["d1103-basis"]["body"].endswith(" typed in A")
        assert requests.db["blocks"]["d1103-seats"]["body"].endswith(" typed in B")
        assert all("/ops" in e or "Failed to fetch" in e for e in errors), list(errors)   # the aborted saves


def t_journal_replay_is_idempotent(hz):
    """E4: replaying ops the server already applied (the window died before it read the answers) makes no conflicting
    copy: a block it has as journaled is not written again (an identical body never conflicts), and a block whose
    earlier text it has gets the newer journaled text, because the replay goes as the editor that wrote both."""
    lost = {"window": None}

    def answer_lost(req):
        import fe_mocks
        res = fe_mocks.apply_ops(req.db, req.params["date"], req.body["ops"], req.body.get("client_id") or req.client_id)
        if req.client_id == lost["window"]:
            return 503, {"error": "The answer was lost"}
        return res

    with hz.open("#/today", overrides={"POST /api/days/{date}/ops": answer_lost}) as (a, errors, requests):
        note_ready(a)
        lost["window"] = a.evaluate("async () => (await import('/static/js/api.js')).clientId")
        owner = a.evaluate(OWNER_JS)
        for n, bid in enumerate(("d1103-basis", "d1103-seats"), start=1):
            edit_end(a, bid)
            type_text(a, " applied once")
            a.keyboard.press("Escape")                 # saved at once; the server applies it, the answer is lost
            wait_until(a, lambda n=n: len(from_window(requests, owner)) >= n, what="the save")
        assert all(r["status"] == 503 for r in from_window(requests, owner))
        stored = requests.db["blocks"]
        assert stored["d1103-basis"]["body"] == "Basis is FTE headcount per Finance applied once"
        stamp = stored["d1103-basis"]["updated_at"]
        copies = conflict_copies(requests, "d1103-basis") + conflict_copies(requests, "d1103-seats")
        edit_end(a, "d1103-seats")
        type_text(a, " and more")                      # newer than what the server has; no save yet
        js = journals(a)
        assert len(js) == 1 and {op["block"]["id"] for op in js[0]["ops"]} == {"d1103-basis", "d1103-seats"}, js
        crash(a)
        b = open_window(a)
        requests.page = b
        note_ready(b)
        before = len(from_window(requests, owner, answered=False))
        step_clock(b, 35000)
        call = wait_until(b, lambda: from_window(requests, owner)[before:], what="the replay")[0]
        assert call["status"] == 200 and not call["response"]["conflicts"], call["response"]
        assert stored["d1103-basis"]["updated_at"] == stamp, "the server already had it: nothing is written again"
        assert stored["d1103-seats"]["body"].endswith("Dec invoice applied once and more"), stored["d1103-seats"]
        assert conflict_copies(requests, "d1103-basis") + conflict_copies(requests, "d1103-seats") == copies
        wait_until(b, lambda: journals(b) == [], what="the journal to go")
        assert b.locator("#banners .banner").count() == 0
        errors.http.clear()                            # the lost answers
        clean(errors)


def t_journal_scope_and_failure(hz):
    """E4: the journal holds unsaved ops only until the server confirms them; a journal of another profile is never
    replayed here; a replay that fails keeps the journal and shows the save banner, and Try again saves it."""
    fail = {"on": False}

    def flaky(req):
        import fe_mocks
        if fail["on"]:
            return 500, {"error": "Database is locked"}
        return fe_mocks.apply_ops(req.db, req.params["date"], req.body["ops"], req.body.get("client_id") or req.client_id)

    with hz.open("#/today", overrides={"POST /api/days/{date}/ops": flaky}) as (page, errors, requests):
        note_ready(page)
        edit_end(page, "d1103-seats")
        type_text(page, " (confirmed)")
        js = journals(page)
        assert len(js) == 1 and js[0]["ops"][0]["block"]["body"].endswith("(confirmed)"), js
        wait_ops(requests, 1)
        wait_until(page, lambda: journals(page) == [], what="the journal to empty after the confirmed save")
        page.evaluate("""([day, op]) => { const mk = eval(op);
            const put = (owner, profile, id, body, at) => localStorage.setItem('daybook.journal.' + owner + ':1',
              JSON.stringify({v: 1, profile, owner, client: owner + ':1', day, at, ops: [mk(id, body)]}));
            put('gone-real:p1', 'real', 'x-real-1', 'From the real profile', 1);
            put('gone-here:p2', 'acceptance', 'x-here-1', 'Kept from a window that closed', 2); }""", [TODAY, OP])
        fail["on"] = True
        page.evaluate("async () => (await import('/static/js/journal.js')).replayOrphans({force: true})")
        page.wait_for_selector("#banners .banner.error >> text=Notes from a window that closed are not saved yet: Database is locked. "
                               "They are safe in Edge on this PC, and the app keeps trying.")
        assert [j["owner"] for j in journals(page)] == ["gone-here:p2", "gone-real:p1"], journals(page)
        fail["on"] = False
        page.click("#banners .banner.error .btn >> text=Try again")
        page.wait_for_selector("#banners .banner.error", state="detached")
        assert [j["owner"] for j in journals(page)] == ["gone-real:p1"], "the other profile's journal stays"
        assert requests.db["blocks"]["x-here-1"]["body"] == "Kept from a window that closed"
        assert "x-real-1" not in requests.db["blocks"]
        assert not [r for r in requests.find("POST", "/api/days/*/ops") if (r["body"] or {}).get("client_id") == "gone-real:p1:1"]
        page.wait_for_selector('.ed-block[data-id="x-here-1"]')        # the day on screen shows it (refetch)
        errors.http.clear()
        clean(errors)


HIDE_JS = """(hidden) => { Object.defineProperty(document, 'hidden', {value: hidden, configurable: true});
  document.dispatchEvent(new Event('visibilitychange'));
  return import('/static/js/journal.js').then((j) => localStorage.getItem('daybook.hb.' + j.OWNER)); }"""


def t_journal_hidden_window(hz):
    """E4: a hidden window (minimized: browsers may wake its timers only once a minute) says so in its heartbeat, and
    its journal is not replayed until that heartbeat is 5 minutes old; a visible window's is after 30 s."""
    with hz.open("#/today") as (page, errors, requests):
        note_ready(page)
        assert page.evaluate(HIDE_JS, True).endswith("h"), "hiding marks the heartbeat"
        assert not page.evaluate(HIDE_JS, False).endswith("h")
        page.evaluate("""([day, op]) => { const mk = eval(op);
            for (const [owner, id] of [['hidden-win:p4', 'x-hidden-1'], ['shown-win:p5', 'x-shown-1']])
              localStorage.setItem('daybook.journal.' + owner + ':1', JSON.stringify({v: 1, profile: 'acceptance', owner,
                client: owner + ':1', day, at: 3, ops: [mk(id, 'From ' + owner)]})); }""", [TODAY, OP])
        beats = """([hidden, shown]) => { const now = Date.now();
            localStorage.setItem('daybook.hb.hidden-win:p4', String(now - hidden) + 'h');
            localStorage.setItem('daybook.hb.shown-win:p5', String(now - shown)); }"""
        replay = "async () => (await import('/static/js/journal.js')).replayOrphans({force: true})"
        page.evaluate(beats, [20000, 20000])
        page.evaluate(replay)
        assert "x-hidden-1" not in requests.db["blocks"] and "x-shown-1" not in requests.db["blocks"]
        page.evaluate(beats, [100000, 40000])          # over 30 s: only the visible window counts as gone
        page.evaluate(replay)
        assert "x-shown-1" in requests.db["blocks"] and "x-hidden-1" not in requests.db["blocks"]
        page.evaluate(beats, [310000, 40000])          # over 5 minutes: the hidden one is gone too
        page.evaluate(replay)
        assert requests.db["blocks"]["x-hidden-1"]["body"] == "From hidden-win:p4"
        assert journals(page) == []
        clean(errors)


def t_journal_after_close_offline(hz):
    """E4: a window closed while the server could not be reached (its pagehide keepalive fails too) leaves its
    journal and takes its heartbeat away; the next window saves the journal at launch, before its note loads, so
    the note opens with the text in it."""
    with hz.open("#/today") as (a, errors, requests):
        note_ready(a)
        a.route("**/api/days/*/ops", lambda route: route.abort())
        edit_end(a, "d1103-seats")
        type_text(a, " typed while away")
        a.keyboard.press("Escape")
        a.wait_for_selector(f".banner.error >> text={OFFLINE_BANNER}")
        owner = a.evaluate(OWNER_JS)
        a.close()                                      # pagehide: the keepalive is aborted too
        b = open_window(a)
        requests.page = b
        note_ready(b)
        assert "typed while away" in shown(b, "d1103-seats"), shown(b, "d1103-seats")
        call = from_window(requests, owner)[0]
        assert call["status"] == 200
        days = [i for i, r in enumerate(requests) if r["method"] == "GET" and r["path"] == f"/api/days/{TODAY}"]
        assert requests.index(call) < days[-1], "the note loaded before the journal was saved"
        assert journals(b) == []
        assert all("/ops" in e or "Failed to fetch" in e for e in errors), list(errors)


def t_journal_replays_only_its_own_install(hz):
    """Copies on one PC: two copies of the app can use the same port at different times, and so share Edge's
    localStorage. A journal names the install (the database) its window wrote for, and a window replays only its own
    install's journals: another copy's is never sent here and stays as it was, for that copy. A journal from before
    install ids names only its profile, and is replayed when the profile matches."""
    with hz.open("#/today") as (page, errors, requests):
        note_ready(page)
        edit_end(page, "d1103-seats")
        type_text(page, " (mine)")
        js = journals(page)
        assert len(js) == 1 and js[0]["install"] == "mock-install" and js[0]["profile"] == "acceptance", js
        wait_ops(requests, 1)
        wait_until(page, lambda: journals(page) == [], what="the journal to empty after the confirmed save")
        page.evaluate("""([day, op]) => { const mk = eval(op);
            const put = (owner, fields, id, body, at) => localStorage.setItem('daybook.journal.' + owner + ':1',
              JSON.stringify(Object.assign({v: 1, profile: 'acceptance', owner, client: owner + ':1', day, at,
                ops: [mk(id, body)]}, fields)));
            put('gone-mine:p1', {install: 'mock-install'}, 'x-mine-1', 'From a window of this copy', 1);
            put('gone-copy:p2', {install: 'other-install'}, 'x-copy-1', 'From a window of another copy', 2);
            put('gone-old:p3', {}, 'x-old-1', 'From a window before install ids', 3);
            put('gone-old-real:p4', {profile: 'real'}, 'x-old-real-1', 'From the real profile before install ids', 4);
          }""", [TODAY, OP])
        copy_js = "() => localStorage.getItem('daybook.journal.gone-copy:p2:1')"
        kept = page.evaluate(copy_js)
        page.evaluate("async () => (await import('/static/js/journal.js')).replayOrphans({force: true})")
        stored = requests.db["blocks"]
        assert stored["x-mine-1"]["body"] == "From a window of this copy"
        assert stored["x-old-1"]["body"] == "From a window before install ids"
        assert "x-copy-1" not in stored and "x-old-real-1" not in stored
        assert [j["owner"] for j in journals(page)] == ["gone-copy:p2", "gone-old-real:p4"], journals(page)
        assert page.evaluate(copy_js) == kept, "another copy's journal is left as it was"
        sent = {(r["body"] or {}).get("client_id") for r in requests.find("POST", "/api/days/*/ops")}
        assert not sent & {"gone-copy:p2:1", "gone-old-real:p4:1"}, sent
        page.wait_for_selector('.ed-block[data-id="x-mine-1"]')        # the day on screen shows them (refetch)
        page.wait_for_selector('.ed-block[data-id="x-old-1"]')
        clean(errors)


# app.OTHER_COPY: what a server for another copy of the app answers a window that is not its own (421)
OTHER_COPY_TEXT = ("This window belongs to another copy of SAM Daybook. Close it, then start SAM Daybook from its "
                   "desktop icon.")
OTHER_COPY_SEL = f".shell-screen[role=alert] >> text={OTHER_COPY_TEXT}"


def t_window_of_another_copy_stops(hz):
    """Copies on one PC: this window's own server stopped (Quit in another window) and another copy of the app now
    serves on the same port. Every request after bootstrap names the window's install (X-Daybook-Install), so the
    other copy refuses the window's saves (421) and stores nothing. The window stops with one sentence, sends
    nothing more, and its crash journal keeps the text for its own copy."""
    with hz.open("#/today") as (page, errors, requests):
        note_ready(page)
        before = requests.db["blocks"]["d1103-seats"]["body"]
        assert "x-daybook-install" not in requests.find("GET", "/api/bootstrap")[0]["headers"]
        assert {r["headers"].get("x-daybook-install") for r in requests.find("GET", "/api/days/*")} == {"mock-install"}
        requests.db["install_id"] = "other-install"                    # another copy answers here now
        edit_end(page, "d1103-seats")
        type_text(page, " typed after the switch")
        page.keyboard.press("Escape")                                  # saves at once
        page.wait_for_selector(OTHER_COPY_SEL)
        refused = requests.find("POST", "/api/days/*/ops")
        assert refused and all(r["status"] == 421 and r["headers"].get("x-daybook-install") == "mock-install"
                               for r in refused), refused
        assert requests.db["blocks"]["d1103-seats"]["body"] == before
        js = journals(page)
        assert len(js) == 1 and js[0]["install"] == "mock-install", js
        assert any(" typed after the switch" in str(op.get("block", {}).get("body")) for op in js[0]["ops"]), js
        count = len(requests)
        page.wait_for_timeout(2500)                                    # no retries, no journal checks, no polls
        assert len(requests) == count, [(r["method"], r["path"]) for r in list(requests)[count:]]
        assert page.title() == "SAM Daybook (acceptance, stopped)"
        errors.http.clear()                                            # the refused saves
        clean(errors)


def t_journal_never_replays_into_another_copy(hz):
    """A window that is still open replays the journals of this install's windows that are gone. When another copy of
    the app took the port meanwhile, that copy refuses the replay: nothing is stored there, the journal stays as it
    was for this copy, and the window stops with the same sentence."""
    with hz.open("#/today") as (page, errors, requests):
        note_ready(page)
        requests.db["install_id"] = "other-install"
        page.evaluate("""([day, op]) => { const mk = eval(op); localStorage.setItem('daybook.journal.gone-mine:p1:1',
            JSON.stringify({v: 1, profile: 'acceptance', install: 'mock-install', owner: 'gone-mine:p1',
              client: 'gone-mine:p1:1', day, at: 1, ops: [mk('x-mine-1', 'From a window of this copy')]})); }""",
                      [TODAY, OP])
        kept = page.evaluate("() => localStorage.getItem('daybook.journal.gone-mine:p1:1')")
        page.evaluate("() => { import('/static/js/journal.js').then((j) => j.replayOrphans({force: true})); }")
        page.wait_for_selector(OTHER_COPY_SEL)
        assert "x-mine-1" not in requests.db["blocks"]
        replays = from_window(requests, "gone-mine:p1")
        assert replays and all(r["status"] == 421 for r in replays), replays
        assert page.evaluate("() => localStorage.getItem('daybook.journal.gone-mine:p1:1')") == kept
        errors.http.clear()
        clean(errors)


# ---------------------------------------------------------------------------
# Make a task with subtasks: Ctrl+Enter, or a click on the marker, on a plain bullet with plain bullets under it
# ---------------------------------------------------------------------------

SUB_DAY = "2026-11-12"          # no blocks in the mocks: these checks put their own outline there
# the plain bullets that become tasks when "sp" is made a task, in document order ("sp" itself first)
SUB_MADE = ["sp", "sp-ask", "sp-ask-cmp", "sp-cap", "sp-done-note", "sp-fold", "sp-fold-kid", "sp-priv"]


def sub_outline():
    from fe_mocks import B
    return [
        B("Plan the @Quillstream counter due:2026-11-20", "sp", [
            B("Ask Caleb for the 3-year quote wait:[Caleb Nwosu]", "sp-ask", [
                B("Compare with the @Kestrelware terms", "sp-ask-cmp"),
            ]),
            B("## Pricing", "sp-head", [B("Check the 3% cap due:2026-11-18", "sp-cap")]),
            B("[x] Pulled last year's invoice", "sp-done", [B("Total was $54,600", "sp-done-note")]),
            B("Caleb confirmed annual invoicing", "sp-upd", task_ref="t-quillstream-form"),
            B("", "sp-empty"),
            B("Folded notes", "sp-fold", [B("Hidden line under a folded block", "sp-fold-kid")], collapsed=True),
            B("Budget ceiling is 60k", "sp-priv", private=True),
        ]),
        B("Call the rep tomorrow", "sp-solo"),
        B("Only a task under me", "sp-tasks", [B("[ ] An open task", "sp-tasks-t")]),
    ]


def seed_day(requests, day, nodes):
    """Put an outline of fe_mocks.B nodes into the mock data for day (stored as written by another window)."""
    blocks = requests.db["blocks"]
    n = [0]

    def walk(items, parent):
        for pos, node in enumerate(items, start=1):
            n[0] += 1
            stamp = f"{day}T09:{n[0]:02d}:00.000000"
            blocks[node["id"]] = {
                "id": node["id"], "day": day, "parent_id": parent, "position": float(pos), "body": node["body"],
                "private": bool(node.get("private")), "task_ref": node.get("task_ref"),
                "collapsed": bool(node.get("collapsed")), "conflict_of": None, "created_at": stamp,
                "updated_at": stamp, "updated_by": "other-window", "deleted_at": None, "_task": {}}
            walk(node["children"], node["id"])
    walk(nodes, None)


def mount_sub(page, requests, read_only=False):
    seed_day(requests, SUB_DAY, sub_outline())
    mount(page, SUB_DAY, read_only)
    return {b["id"]: b for b in model(page)}


def records(page):
    return {b["id"]: b for b in model(page)}


def make_sel(bid):
    return f"{row_sel(bid)} > .ed-marker .ed-make"


def click_text(page, bid):
    """Edit a block with a click on its first character (the middle may be a chip)."""
    page.click(text_sel(bid), position={"x": 4, "y": 8})
    page.wait_for_function("(id) => window.__editor.editingId === id", arg=bid)


def check_made(page, before, made):
    """Every block in made is "[ ] " plus its old text; every other block is as it was; nothing moved."""
    after = records(page)
    assert list(after) == list(before), (list(after), list(before))         # same ids, same order
    for bid, old in before.items():
        want = "[ ] " + old["body"] if bid in made else old["body"]
        assert after[bid]["body"] == want, (bid, after[bid]["body"], want)
        for key in ("parent", "pos", "private", "collapsed", "depth"):
            assert after[bid][key] == old[key], (bid, key, old, after[bid])


def check_one_save(call, before, made, loaded):
    """The save that made the tasks: one upsert per changed block, in document order, nothing else changed."""
    ops = call["body"]["ops"]
    assert [o["op"] for o in ops] == ["upsert"] * len(made), ops
    assert [o["block"]["id"] for o in ops] == made, [o["block"]["id"] for o in ops]
    for o in ops:
        old, blk = before[o["block"]["id"]], o["block"]
        assert blk["body"] == "[ ] " + old["body"], blk
        assert (blk["parent_id"], blk["position"], blk["private"], blk["collapsed"], blk["task_ref"]) == (
            old["parent"], old["pos"], old["private"], old["collapsed"], None), (blk, old)
        assert o["base"] == loaded[blk["id"]], (o, loaded[blk["id"]])


def loaded_stamps(requests, day=SUB_DAY):
    return {b["id"]: b["updated_at"] for b in requests.last("GET", f"/api/days/{day}")["response"]["blocks"]}


MARKER_JS = """(id) => { const m = document.querySelector(`.ed-block[data-id="${id}"] > .ed-row > .ed-marker`);
  const make = m.querySelector('.ed-make'), box = m.querySelector('.ed-make-box'), dot = m.querySelector('.ed-bullet');
  const r = box.getBoundingClientRect();
  return {box: getComputedStyle(box).display, dot: getComputedStyle(dot).display, cursor: getComputedStyle(make).cursor,
          border: getComputedStyle(box).borderTopStyle, w: Math.round(r.width), h: Math.round(r.height)}; }"""


def t_subtasks_ctrl_enter(hz):
    """Ctrl+Enter while editing a plain bullet with plain bullets under it: it and each of them (any depth, folded,
    under a heading or a task) become open tasks with the same text, in one save; ids, order, nesting, privacy and
    tokens stay; headings, tasks, updates and empty blocks stay; the caret keeps its place. A toast counts the
    subtasks, and its Undo puts every body back in one save."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        before = mount_sub(page, requests)
        loaded = loaded_stamps(requests)
        click_text(page, "sp")
        page.evaluate("() => document.querySelector('.ed-input').setSelectionRange(9, 9)")   # "Plan the |@Quillstream"
        page.keyboard.press("Control+Enter")
        check_made(page, before, SUB_MADE)
        assert editing(page) == "sp" and input_value(page) == "[ ] Plan the @Quillstream counter due:2026-11-20"
        assert caret(page) == 13, caret(page)
        assert not page.is_visible(text_sel("sp-fold-kid"))                     # made a task inside its folded parent
        call = wait_ops(requests, 1, SUB_DAY)[0]
        check_one_save(call, before, SUB_MADE, loaded)
        toast = page.locator(".toast", has_text="Made a task with 7 subtasks.")
        toast.wait_for(timeout=2000)
        page.wait_for_timeout(1200)
        assert len(ops_calls(requests, SUB_DAY)) == 1, [c["body"] for c in ops_calls(requests, SUB_DAY)]
        stored = requests.db["blocks"]
        assert all(stored[b]["body"].startswith("[ ] ") for b in SUB_MADE)
        assert stored["sp-priv"]["private"] is True and stored["sp-fold"]["collapsed"] is True
        assert stored["sp-head"]["body"] == "## Pricing" and stored["sp-upd"]["task_ref"] == "t-quillstream-form"
        page.wait_for_function("(window.__events || []).some(e => e[0] === 'tasks-changed')")
        # Undo: every changed block gets its text back, in one save
        toast.locator(".toast-action", has_text="Undo").click()
        undo = wait_ops(requests, 2, SUB_DAY)[1]
        assert [o["block"]["id"] for o in undo["body"]["ops"]] == SUB_MADE, undo["body"]
        assert [o["block"]["body"] for o in undo["body"]["ops"]] == [before[b]["body"] for b in SUB_MADE]
        page.wait_for_timeout(1200)
        assert len(ops_calls(requests, SUB_DAY)) == 2
        assert {b: r["body"] for b, r in records(page).items()} == {b: r["body"] for b, r in before.items()}
        assert all(stored[b]["body"] == before[b]["body"] for b in SUB_MADE)
        assert page.locator(".toast", has_text="Made a task").count() == 0
        clean(errors)


def t_subtasks_row_and_single(hz):
    """On a focused row (not editing) Ctrl+Enter converts the same way and leaves the focus on the row. A plain bullet
    with no plain bullets under it, a task, and a heading keep the one-block behavior: their children stay, no toast."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        before = mount_sub(page, requests)
        click_text(page, "sp-solo")
        page.keyboard.press("Escape")                       # the row has focus, nothing is edited
        page.keyboard.press("Control+Enter")
        assert records(page)["sp-solo"]["body"] == "[ ] Call the rep tomorrow"
        page.keyboard.press("ArrowDown")                    # a bullet with only a task under it
        page.keyboard.press("Control+Enter")
        got = records(page)
        assert got["sp-tasks"]["body"] == "[ ] Only a task under me" and got["sp-tasks-t"]["body"] == "[ ] An open task"
        click_text(page, "sp-head")                         # a heading with a bullet under it: as before, one block
        page.keyboard.press("Control+Enter")
        assert input_value(page) == "[ ] Pricing" and records(page)["sp-cap"]["body"] == "Check the 3% cap due:2026-11-18"
        page.keyboard.press("Control+Enter")                # a task with a bullet under it: cycles, one block
        assert input_value(page) == "[x] Pricing" and records(page)["sp-cap"]["body"] == "Check the 3% cap due:2026-11-18"
        click_text(page, "sp-done")
        page.keyboard.press("Control+Enter")
        assert input_value(page) == "[ ] Pulled last year's invoice"
        assert records(page)["sp-done-note"]["body"] == "Total was $54,600"
        page.keyboard.press("Escape")
        assert flush(page) is True
        page.wait_for_timeout(300)
        assert page.locator(".toast", has_text="Made a task").count() == 0
        # the whole tree from a focused row: bullets under the heading (now a done task) and the task convert too
        saves = len(ops_calls(requests, SUB_DAY))
        now = records(page)
        click_text(page, "sp")
        page.keyboard.press("Escape")
        page.keyboard.press("Control+Enter")
        check_made(page, now, SUB_MADE)
        assert editing(page) is None
        assert page.evaluate("document.activeElement.closest('.ed-block').dataset.id") == "sp"
        assert page.evaluate("document.activeElement.classList.contains('ed-text')")
        page.wait_for_selector(".toast >> text=Made a task with 7 subtasks.")
        call = wait_ops(requests, saves + 1, SUB_DAY)[saves]
        assert [o["block"]["id"] for o in call["body"]["ops"]] == SUB_MADE, call["body"]
        page.wait_for_timeout(1200)
        assert len(ops_calls(requests, SUB_DAY)) == saves + 1
        assert before["sp-solo"]["body"] == "Call the rep tomorrow"
        clean(errors)


def t_subtasks_marker(hz):
    """A plain bullet's marker is a named button out of the Tab order; with the pointer on the row it shows as an
    empty check box with a pointer cursor and a tooltip counting the subtasks. A click does what Ctrl+Enter does,
    never starts editing that row, and leaves the block being edited (text and caret) alone. Headings, tasks, updates,
    empty blocks, and read-only editors have no such button; a double click makes an open task, not a done one."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        before = mount_sub(page, requests)
        loaded = loaded_stamps(requests)
        for bid, label in (("sp", "Make task with 7 subtasks (Ctrl+Enter)"), ("sp-fold", "Make task with 1 subtask (Ctrl+Enter)"),
                           ("sp-ask", "Make task with 1 subtask (Ctrl+Enter)"), ("sp-solo", "Make task (Ctrl+Enter)"),
                           ("sp-ask-cmp", "Make task (Ctrl+Enter)"), ("sp-tasks", "Make task (Ctrl+Enter)")):
            assert page.get_attribute(make_sel(bid), "title") == label, (bid, page.get_attribute(make_sel(bid), "title"))
            assert page.get_attribute(make_sel(bid), "aria-label") == label, bid
            assert page.get_attribute(make_sel(bid), "tabindex") == "-1", bid
        for bid in ("sp-head", "sp-done", "sp-upd", "sp-empty", "sp-tasks-t"):
            assert page.locator(f"{row_sel(bid)} .ed-make").count() == 0, bid
            assert page.locator(f"{row_sel(bid)} > .ed-marker > :is(.ed-bullet, .ed-check)").count() == 1, bid
        page.mouse.move(1, 1)
        look = page.evaluate(MARKER_JS, "sp-solo")
        assert (look["box"], look["dot"]) == ("none", "block"), look
        page.hover(text_sel("sp-solo"))
        look = page.evaluate(MARKER_JS, "sp-solo")
        assert (look["box"], look["dot"], look["cursor"], look["border"], look["w"], look["h"]) == (
            "block", "none", "pointer", "solid", 16, 16), look
        # click while another block is being edited: that block keeps its text and caret, and this row is not edited
        click_text(page, "sp-tasks")
        page.evaluate("() => document.querySelector('.ed-input').setSelectionRange(5, 5)")
        page.click(make_sel("sp"))
        check_made(page, before, SUB_MADE)
        assert editing(page) == "sp-tasks" and input_value(page) == "Only a task under me" and caret(page) == 5
        assert page.evaluate("document.activeElement.classList.contains('ed-input')")
        call = wait_ops(requests, 1, SUB_DAY)[0]
        check_one_save(call, before, SUB_MADE, loaded)
        page.wait_for_selector(".toast >> text=Made a task with 7 subtasks.")
        assert page.locator(make_sel("sp")).count() == 0 and page.locator(f"{row_sel('sp')} .ed-check").count() == 1
        assert page.get_attribute(make_sel("sp-solo"), "title") == "Make task (Ctrl+Enter)"
        # a click on the marker of the block being edited: one block, and the caret keeps its place in the text
        page.click(make_sel("sp-tasks"))
        assert input_value(page) == "[ ] Only a task under me" and caret(page) == 9 and editing(page) == "sp-tasks"
        assert records(page)["sp-tasks-t"]["body"] == "[ ] An open task"
        page.click(".toast .toast-close")
        assert flush(page) is True
        # nothing edited: a double click on a marker makes one open task (the second click does not check it off),
        # does not start editing the row, and shows no toast
        page.dblclick(make_sel("sp-solo"))
        assert records(page)["sp-solo"]["body"] == "[ ] Call the rep tomorrow", records(page)["sp-solo"]
        assert editing(page) is None
        page.wait_for_timeout(300)
        assert page.locator(".toast", has_text="Made a task").count() == 0
        page.click(f"{row_sel('sp-solo')} .ed-check")       # a later click checks it off as usual
        assert records(page)["sp-solo"]["body"] == "[x] Call the rep tomorrow"
        assert flush(page) is True
        clean(errors)
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount_sub(page, requests, read_only=True)
        assert page.locator(".ed-make").count() == 0 and page.locator(".ed-bullet").count() > 5
        page.click(f"{row_sel('sp')} > .ed-marker")
        page.wait_for_timeout(300)
        assert not ops_calls(requests, SUB_DAY) and records(page)["sp"]["body"] == "Plan the @Quillstream counter due:2026-11-20"
        clean(errors)


def t_subtasks_undo_keeps_typing(hz):
    """Undo after a subtask was edited: that block keeps the new text without the task prefix, the others get their
    old text back; blocks deleted since are skipped. The counts on the markers above follow the changes."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        before = mount_sub(page, requests)
        page.click(make_sel("sp-ask"))                      # 1 subtask: "sp-ask-cmp"
        page.wait_for_selector(".toast >> text=Made a task with 1 subtask.")
        assert page.get_attribute(make_sel("sp"), "title") == "Make task with 5 subtasks (Ctrl+Enter)"
        click_text(page, "sp-ask-cmp")
        page.keyboard.press("End")
        type_text(page, " first")
        assert input_value(page) == "[ ] Compare with the @Kestrelware terms first"
        page.click(".toast .toast-action >> text=Undo")
        got = records(page)
        assert got["sp-ask"]["body"] == before["sp-ask"]["body"], got["sp-ask"]
        assert got["sp-ask-cmp"]["body"] == "Compare with the @Kestrelware terms first", got["sp-ask-cmp"]
        assert page.get_attribute(make_sel("sp"), "title") == "Make task with 7 subtasks (Ctrl+Enter)"
        assert flush(page) is True
        stored = requests.db["blocks"]
        assert stored["sp-ask"]["body"] == before["sp-ask"]["body"]
        assert stored["sp-ask-cmp"]["body"] == "Compare with the @Kestrelware terms first"
        # emptying a bullet takes it out of the count above it; typing in it puts it back
        click_text(page, "sp-fold")
        page.keyboard.press("Control+a")
        page.keyboard.press("Backspace")
        assert page.get_attribute(make_sel("sp"), "title") == "Make task with 6 subtasks (Ctrl+Enter)"
        type_text(page, "Folded again")
        assert page.get_attribute(make_sel("sp"), "title") == "Make task with 7 subtasks (Ctrl+Enter)"
        clean(errors)


def t_subtasks_undo_and_conflicts(hz):
    """Undo after a conflict. Another window changed a subtask (it closed that task) before this window's conversion
    reached the server: the server keeps the other window's text and puts the converted text in a conflicting copy,
    and Undo leaves the other window's text alone and puts the copy back instead. When the conversion had reached the
    server and a later save conflicts (typing here while another window edits the same subtask), the typed text is in
    the copy: Undo takes the task prefix off the other window's text and off the copy."""
    cap = "Check the 3% cap due:2026-11-18"
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        before = mount_sub(page, requests)
        requests.db["blocks"]["sp-cap"].update(body=f"[x] {cap}", updated_at=f"{SUB_DAY}T11:00:00.000000",
                                               updated_by="other-window")      # closed in another window
        page.click(make_sel("sp"))
        call = wait_ops(requests, 1, SUB_DAY)[0]
        conflicts = call["response"]["conflicts"]
        assert [c["id"] for c in conflicts] == ["sp-cap"], conflicts
        copy_id = conflicts[0]["copy_id"]
        page.wait_for_selector(".toast >> text=Made a task with 7 subtasks.")
        page.wait_for_selector("#banners .banner.warn >> text=Another SAM Daybook window changed 1 line.")
        got = records(page)
        assert got["sp-cap"]["body"] == f"[x] {cap}" and got[copy_id]["body"] == f"[ ] {cap}", (got["sp-cap"], got[copy_id])
        page.click(".toast .toast-action >> text=Undo")
        undo = wait_ops(requests, 2, SUB_DAY)[1]
        sent = {o["block"]["id"]: o["block"]["body"] for o in upserts(undo)}
        assert "sp-cap" not in sent, sent                        # the other window's text is not touched
        assert sent.get(copy_id) == cap, sent                    # the copy of the converted text is put back
        assert flush(page) is True
        stored = requests.db["blocks"]
        assert stored["sp-cap"]["body"] == f"[x] {cap}", stored["sp-cap"]
        assert stored[copy_id]["body"] == cap and stored[copy_id]["conflict_of"] == "sp-cap", stored[copy_id]
        for bid in SUB_MADE:
            if bid != "sp-cap":
                assert stored[bid]["body"] == before[bid]["body"], (bid, stored[bid]["body"])
        assert len(ops_calls(requests, SUB_DAY)) == 2
        clean(errors)
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        before = mount_sub(page, requests)
        page.click(make_sel("sp-fold"))                         # "Folded notes" and the line folded under it
        page.wait_for_selector(".toast >> text=Made a task with 1 subtask.")
        wait_ops(requests, 1, SUB_DAY)
        assert requests.db["blocks"]["sp-fold"]["body"] == "[ ] Folded notes"
        requests.db["blocks"]["sp-fold"].update(body="[ ] Folded notes from window two",
                                                updated_at=f"{SUB_DAY}T11:30:00.000000", updated_by="other-window")
        click_text(page, "sp-fold")
        page.keyboard.press("End")
        type_text(page, " typed here")
        assert flush(page) is True
        conflicts = ops_calls(requests, SUB_DAY)[-1]["response"]["conflicts"]
        assert [c["id"] for c in conflicts] == ["sp-fold"], conflicts
        copy_id = conflicts[0]["copy_id"]
        page.keyboard.press("Escape")
        page.click(".toast .toast-action >> text=Undo")
        assert flush(page) is True
        stored = requests.db["blocks"]
        assert stored["sp-fold"]["body"] == "Folded notes from window two", stored["sp-fold"]
        assert stored[copy_id]["body"] == "Folded notes typed here", stored[copy_id]
        assert stored["sp-fold-kid"]["body"] == before["sp-fold-kid"]["body"], stored["sp-fold-kid"]
        clean(errors)


COUNT_WALKS_JS = """(fn) => { const ed = window.__editor; const walk = ed.plainBelow; let n = 0;
  ed.plainBelow = function (rec) { n += 1; return walk.call(this, rec); };
  try { if (fn === 'make') ed.makeTaskAt('ch-60', null); else ed.undoTasks(ed.undo); } finally { ed.plainBelow = walk; }
  return n; }"""


def t_subtasks_deep_outline(hz):
    """A deep outline: making a task of a bullet with 60 plain bullets above it and 60 under it, and its Undo, count
    the subtasks under each marker about once per block, not once per block for every bullet above it (a 400-deep
    chain kept the window busy for 3 seconds on Undo). Every marker still shows the right count afterwards."""
    from fe_mocks import B
    chain = None
    for i in reversed(range(121)):
        chain = B(f"Chain line {i}", f"ch-{i}", [chain] if chain else [])
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        seed_day(requests, SUB_DAY, [chain])
        mount(page, SUB_DAY)
        walks = page.evaluate(COUNT_WALKS_JS, "make")
        page.wait_for_selector(".toast >> text=Made a task with 60 subtasks.")
        assert walks < 4 * 121, walks
        got = records(page)
        assert all(got[f"ch-{i}"]["body"] == (f"[ ] Chain line {i}" if i >= 60 else f"Chain line {i}") for i in range(121))
        assert page.get_attribute(make_sel("ch-0"), "title") == "Make task with 59 subtasks (Ctrl+Enter)"
        assert page.get_attribute(make_sel("ch-59"), "title") == "Make task (Ctrl+Enter)"
        walks = page.evaluate(COUNT_WALKS_JS, "undo")
        assert walks < 4 * 121, walks
        assert all(r["body"] == f"Chain line {r['id'][3:]}" for r in records(page).values())
        assert page.get_attribute(make_sel("ch-0"), "title") == "Make task with 120 subtasks (Ctrl+Enter)"
        assert page.get_attribute(make_sel("ch-60"), "title") == "Make task with 60 subtasks (Ctrl+Enter)"
        assert flush(page) is True
        assert len(ops_calls(requests, SUB_DAY)) == 2
        clean(errors)


def t_subtasks_marker_focus(hz):
    """A screen reader can put the focus on a marker button (it is out of the Tab order, not out of reach) and press
    it: the button turns into a check box, and the focus goes to that block's row instead of being lost."""
    with hz.open("#/today", files=STUBS) as (page, errors, requests):
        mount_sub(page, requests)
        for bid in ("sp-solo", "sp"):
            page.focus(make_sel(bid))
            page.keyboard.press("Enter")
            page.wait_for_function("(id) => window.__editor.blocks.get(id).body.startsWith('[ ] ')", arg=bid)
            where = page.evaluate("() => [document.activeElement.classList.contains('ed-text'),"
                                  " document.activeElement.closest('.ed-block')?.dataset.id || null]")
            assert where == [True, bid], (bid, where)
            assert editing(page) is None
        page.wait_for_selector(".toast >> text=Made a task with 7 subtasks.")
        assert records(page)["sp-ask"]["body"].startswith("[ ] ")
        assert flush(page) is True
        clean(errors)


# ---------------------------------------------------------------------------
# Save status and the connection (HEU-04, A11Y-10, HEU-05, FE-F7, FE-F13): real day view
# ---------------------------------------------------------------------------

STATUS = ".day-header .day-save-status"
STATUS_JS = """(s) => { const e = document.querySelector(s);
  return e && !e.hidden ? e.innerText.replace(/\\s+/g, ' ').trim() : ''; }"""


def status_text(page):
    return page.evaluate(STATUS_JS, STATUS)


def wait_status(page, want, timeout=5000):
    page.wait_for_function(f"(s) => ({STATUS_JS})(s) === {want!r}", arg=STATUS, timeout=timeout)


def t_save_status_shows_saved_time(hz):
    """HEU-04: the day header says how the note's saving stands: nothing before the first change, Saving while a
    change is on its way, then Saved and the time of the save (the mocks' clock reads 3:42 PM); Not saved with Try
    again after a failed save, until a save works."""
    fail = {"on": False}

    def flaky(req):
        import fe_mocks
        if fail["on"]:
            return 500, {"error": "Database is locked"}
        return fe_mocks.apply_ops(req.db, req.params["date"], req.body["ops"], req.body.get("client_id") or req.client_id)

    with hz.open("#/today", overrides={"POST /api/days/{date}/ops": flaky}) as (page, errors, requests):
        note_ready(page)
        assert status_text(page) == "", status_text(page)
        page.evaluate(SPY_JS)                                     # the answers wait until released
        edit_end(page, "d1103-basis")
        type_text(page, " checked")
        assert status_text(page) == "Saving", status_text(page)
        page.keyboard.press("Escape")                             # saves at once; the answer is held
        page.wait_for_function("() => window.__inflight === 1")
        assert status_text(page) == "Saving", status_text(page)
        page.evaluate(RELEASE_JS)
        wait_status(page, "Saved 3:42 PM")
        assert requests.db["blocks"]["d1103-basis"]["body"].endswith(" checked")
        assert page.get_attribute(STATUS, "role") is None, "every save would be read out while typing"
        fail["on"] = True
        edit_end(page, "d1103-seats")
        type_text(page, " (Dec)")
        page.keyboard.press("Escape")
        wait_status(page, "Not saved Try again")
        assert page.locator("#banners .banner.error").count() == 1
        before = len(ops_calls(requests))
        page.click(f"{STATUS} button >> text=Try again")         # still failing: one more try, still Not saved
        wait_until(page, lambda: len(ops_calls(requests)) > before, what="the try")
        assert status_text(page) == "Not saved Try again", status_text(page)
        fail["on"] = False
        page.evaluate("(s) => { const b = document.querySelector(s + ' button'); if (b) b.click(); }", STATUS)
        wait_status(page, "Saved 3:42 PM", timeout=8000)
        assert requests.db["blocks"]["d1103-seats"]["body"].endswith(" (Dec)")
        page.wait_for_selector("#banners .banner.error", state="detached")
        errors.http.clear()                                       # the failed saves
        clean(errors)


HEADER_JS = """() => { const r = (s) => document.querySelector(s).getBoundingClientRect();
  return {header: Math.round(r('.day-header').height), note: Math.round(r('.day-editor').top - r('.day-header').top),
          oneLine: r('.day-fy').top < r('.day-title').bottom}; }"""


def t_first_save_keeps_the_day_header_height(hz):
    """The first Saved adds no line to the day header, which would move the note down under the typing: where the
    date, the quarter and the status do not all fit on one line (a window about 1150 to 1250 px wide), the quarter
    and the status's place are under the date before the first change. "Saved 10:44 AM" is the longest status. At
    1280 and 1440 px all of it stays on one line, as before."""
    from datetime import datetime
    for width, hour, minute in ((1100, 15, 42), (1150, 15, 42), (1180, 15, 42), (1200, 10, 44), (1230, 15, 42),
                                (1280, 10, 44), (1440, 15, 42)):
        with hz.open("#/today", width=width, height=800, now=datetime(2026, 11, 3, hour, minute)) as (page, errors, requests):
            note_ready(page)
            page.wait_for_timeout(200)
            before = page.evaluate(HEADER_JS)
            edit_end(page, "d1103-basis")
            type_text(page, " checked")
            page.keyboard.press("Escape")
            page.wait_for_function(f"(s) => ({STATUS_JS})(s).startsWith('Saved ')", arg=STATUS, timeout=5000)
            page.wait_for_timeout(200)
            after = page.evaluate(HEADER_JS)
            assert after == before, (width, status_text(page), before, after)
            assert after["oneLine"] or width < 1250, (width, after)
            clean(errors)


BANNER_BOX_JS ="""() => { const b = document.querySelector('#banners .banner.error').getBoundingClientRect();
  const i = document.activeElement.getBoundingClientRect();
  return {top: b.top, bottom: b.bottom, inputTop: i.top, editing: document.activeElement.classList.contains('ed-input'),
          scrolled: document.getElementById('main').scrollTop}; }"""


def t_save_banner_stays_in_view(hz):
    """A11Y-10: at 1440 x 600, with 12 lines typed at the end of the note (the main column scrolled down), a failed
    save's banner stays in view at the top of the main column, and the row the keyboard moves up to is never under it."""
    refuse = {"POST /api/days/{date}/ops": lambda req: (500, {"error": "Database is locked"})}
    with hz.open("#/today", width=1440, height=600, overrides=refuse) as (page, errors, requests):
        note_ready(page)
        last = page.evaluate("() => Array.from(document.querySelectorAll('.day-editor .ed-block')).pop().dataset.id")
        edit_end(page, last)
        for n in range(1, 13):
            page.keyboard.press("Enter")
            type_text(page, f"Line {n} of the call notes")
        page.wait_for_selector("#banners .banner.error >> text=Not saved yet: Database is locked. Your text stays in this window, and the app keeps trying.")
        box = page.evaluate(BANNER_BOX_JS)
        assert box["scrolled"] > 0, box
        assert box["top"] >= 0 and box["bottom"] <= 600, box
        for _ in range(16):
            page.keyboard.press("ArrowUp")
            box = page.evaluate(BANNER_BOX_JS)
            assert box["editing"] and box["inputTop"] >= box["bottom"] - 1, box
        assert box["top"] >= 0 and box["bottom"] <= 600, box
        errors.http.clear()
        clean(errors)


def t_connection_restored_retries_within_3s(hz):
    """FE-F7: while the server cannot be reached the text stays in the window and the editor tries every 5 s at most;
    a quiet ping every 2 s notices the server coming back, and the text is saved within 3 s (after three failed
    tries the editor used to wait 10 s more, and up to a minute later on)."""
    with hz.open("#/today") as (page, errors, requests):
        note_ready(page)
        away = []

        def gone(route):
            away.append(route.request.url)
            route.abort()
        page.route("**/api/**", gone)                             # every request fails, the ping too
        edit_end(page, "d1103-basis")
        type_text(page, " typed while away")
        page.keyboard.press("Escape")                             # saves at once: the save fails
        page.wait_for_selector(f"#banners .banner.error >> text={OFFLINE_BANNER}")
        assert page.evaluate("async () => (await import('/static/js/api.js')).connection.up") is False
        tries = lambda: len([u for u in away if u.endswith(f"/api/days/{TODAY}/ops")])   # noqa: E731
        deadline = time.monotonic() + 15
        while tries() < 3:                                        # 0 s, 2 s, 7 s: the third try
            assert time.monotonic() < deadline, f"{tries()} tries"
            step_clock(page, 500, step=500)
        assert any(u.endswith("/api/ping") for u in away), "no ping while away"
        page.unroute("**/api/**")
        started = time.monotonic()
        wait_until(page, lambda: requests.db["blocks"]["d1103-basis"]["body"].endswith(" typed while away"),
                   timeout=12000, what="the save")
        took = time.monotonic() - started
        assert took <= 3, f"saved {took:.1f} s after the server came back"
        page.wait_for_selector("#banners .banner.error", state="detached", timeout=2000)
        assert page.evaluate("async () => (await import('/static/js/api.js')).connection.up") is True
        assert all("/api/" in e or "Failed to fetch" in e for e in errors), list(errors)   # the aborted requests


def t_refusals_stop_after_3_and_name_the_day(hz):
    """FE-F13: a refusal (400 to 499) is the server's answer to the text, so after the same one 3 times in a row the
    automatic tries stop (Try again still sends, the header keeps Not saved). Left for another day, the editor keeps the
    text and its banner names its day, with Show to go back to it."""
    refuse = {"POST /api/days/{date}/ops": lambda req: (422, {"error": "Block body is too long"})}
    with hz.open("#/today", overrides=refuse) as (page, errors, requests):
        note_ready(page)
        edit_end(page, "d1103-basis")
        type_text(page, " refused")
        page.keyboard.press("Escape")                             # saves at once: refused
        wait_ops(requests, 1)
        step_clock(page, 120000)                                  # two minutes: tries 2 s and 5 s later, then none
        assert len(ops_calls(requests)) == 3, len(ops_calls(requests))
        text = page.inner_text("#banners .banner.error .banner-text")
        assert text == ("Not saved yet: Block body is too long. Your text stays in this window. Click Try again to send "
                        "it again."), text
        assert status_text(page) == "Not saved Try again", status_text(page)
        page.keyboard.press("Alt+ArrowLeft")                      # allowed: the server answers, it only refuses
        page.wait_for_selector(".day-title >> text=Mon, Nov 2, 2026")
        page.wait_for_selector("#banners .banner.error >> text=Notes for Nov 3, 2026 not saved yet: Block body is too long. "
                               "They stay in this window. Click Try again to send them again.")
        assert page.locator("#banners .banner").count() == 1, page.inner_text("#banners")
        sent = len(ops_calls(requests))
        step_clock(page, 120000)
        assert len(ops_calls(requests)) == sent, "a closed editor kept trying after 3 refusals"
        page.click("#banners .banner.error .btn >> text=Show")
        page.wait_for_selector(".day-title >> text=Tue, Nov 3, 2026")
        wait_status(page, "Not saved Try again")                  # the closed editor still holds the text
        page.click("#banners .banner.error .btn >> text=Try again")
        wait_until(page, lambda: len(ops_calls(requests)) == sent + 1, what="the try")
        page.wait_for_timeout(300)
        assert len(ops_calls(requests)) == sent + 1
        assert "refused" not in requests.db["blocks"]["d1103-basis"]["body"]
        errors.http.clear()                                       # the refusals
        clean(errors)


BANNER_ACTIONS_JS = "() => Array.from(document.querySelectorAll('#banners .banner.error .btn'), (b) => b.textContent)"


def t_closed_editor_banner_copies_its_unsaved_text(hz):
    """A closed editor refused 3 times keeps its text, but no screen shows it. Its
    banner offers Copy the text, which puts its unsaved lines on the clipboard as they read in the note: in outline
    order, each as typed (a task keeps its [ ]), two spaces of indent per level below the least indented of them, a
    line break inside a line indented the same; a toast says so. The open editor's banner keeps Try again only."""
    refuse = {"POST /api/days/{date}/ops": lambda req: (422, {"error": "Block body is too long"})}
    with hz.open("#/today", overrides=refuse) as (page, errors, requests):
        page.context.grant_permissions(["clipboard-read", "clipboard-write"])
        note_ready(page)
        edit_end(page, "d1103-basis")
        type_text(page, " refused")
        page.keyboard.press("Enter")
        page.keyboard.press("Tab")                                # a new line indented under it
        type_text(page, "[ ] Call the rep about the basis")
        page.keyboard.press("Shift+Enter")                        # a line break inside that line
        type_text(page, "and the counts")
        page.keyboard.press("Escape")                             # saves at once: refused
        wait_ops(requests, 1)
        step_clock(page, 120000)                                  # two minutes: tries 2 s and 5 s later, then none
        page.wait_for_selector("#banners .banner.error >> text=Click Try again to send it again.")
        assert page.evaluate(BANNER_ACTIONS_JS) == ["Try again"], page.evaluate(BANNER_ACTIONS_JS)
        page.keyboard.press("Alt+ArrowLeft")                      # the editor closes with its text unsaved
        page.wait_for_selector(".day-title >> text=Mon, Nov 2, 2026")
        page.wait_for_selector("#banners .banner.error >> text=Notes for Nov 3, 2026 not saved yet: Block body is too long. "
                               "They stay in this window. Click Try again to send them again.")
        assert page.evaluate(BANNER_ACTIONS_JS) == ["Try again", "Show", "Copy the text"], page.evaluate(BANNER_ACTIONS_JS)
        page.click("#banners .banner.error .btn >> text=Copy the text")
        page.wait_for_selector(".toast.success >> text=Copied 2 unsaved lines.")
        copied = page.evaluate("navigator.clipboard.readText()").replace("\r\n", "\n")    # Edge on Windows writes CRLF
        assert copied == ("Basis is FTE headcount per Finance refused\n  [ ] Call the rep about the basis\n  and the counts"), \
            repr(copied)
        assert page.locator("#banners .banner.error").count() == 1   # the text stays in the window, unsaved
        errors.http.clear()                                       # the refusals
        clean(errors)


REFUSE_CLIPBOARD_JS = """() => {
  navigator.clipboard.writeText = () => Promise.reject(new DOMException('Write permission denied.', 'NotAllowedError'));
  document.execCommand = () => false;
}"""


def t_closed_editor_banner_says_when_the_clipboard_refuses(hz):
    """When the clipboard refuses (on Windows, another program can hold it), Copy the text
    says so in an error toast, and the banner and its unsaved text stay. Headless Edge never refuses, so both ways
    util.copyText tries are made to fail: the clipboard API rejects and the older copy command returns false."""
    refuse = {"POST /api/days/{date}/ops": lambda req: (422, {"error": "Block body is too long"})}
    with hz.open("#/today", overrides=refuse) as (page, errors, requests):
        note_ready(page)
        edit_end(page, "d1103-basis")
        type_text(page, " refused")
        page.keyboard.press("Escape")                             # saves at once: refused
        wait_ops(requests, 1)
        step_clock(page, 120000)                                  # two minutes: tries 2 s and 5 s later, then none
        page.keyboard.press("Alt+ArrowLeft")                      # the editor closes with its text unsaved
        page.wait_for_selector(".day-title >> text=Mon, Nov 2, 2026")
        page.wait_for_selector("#banners .banner.error >> text=Notes for Nov 3, 2026 not saved yet")
        assert page.evaluate(BANNER_ACTIONS_JS) == ["Try again", "Show", "Copy the text"], page.evaluate(BANNER_ACTIONS_JS)
        page.evaluate(REFUSE_CLIPBOARD_JS)
        page.click("#banners .banner.error .btn >> text=Copy the text")
        try:
            page.wait_for_selector(".toast.error .toast-text", timeout=3000)
        except Exception:
            raise AssertionError(f"no error toast; toasts: {page.locator('.toast').all_inner_texts()}") from None
        toasts = page.locator(".toast .toast-text").all_inner_texts()
        assert toasts == ["Could not copy the unsaved lines. They stay in this window."], toasts
        assert page.locator(".toast.error").count() == 1
        assert page.evaluate(BANNER_ACTIONS_JS) == ["Try again", "Show", "Copy the text"], page.evaluate(BANNER_ACTIONS_JS)
        page.wait_for_selector("#banners .banner.error >> text=Notes for Nov 3, 2026 not saved yet")
        assert "refused" not in requests.db["blocks"]["d1103-basis"]["body"]
        errors.http.clear()                                       # the refusals
        clean(errors)


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

TESTS = [
    t_tokens_parity, t_render_inline, t_typing_and_save, t_normalize_on_blur, t_enter_split, t_heading_child, t_indent_outdent, t_backspace,
    t_alt_move, t_bullet_depths, t_task_and_private_keys, t_checkbox_and_task_status, t_paste, t_autocomplete_category,
    t_autocomplete_wait_and_due, t_create_topic_and_person, t_autocomplete_midline, t_autocomplete_word_after_caret,
    t_autocomplete_weak_match, t_recent_categories_per_install, t_one_request_in_flight, t_keepalive_on_pagehide,
    t_conflict_copy, t_delete_refused, t_sync_from_server, t_focus_collapse, t_click_caret, t_arrows_between_blocks, t_row_keyboard,
    t_template_and_empty, t_read_only, t_leave_page_flushes, t_save_failure_keeps_text, t_day_view_integration,
    t_surrogate_caret, t_one_bad_block_does_not_block_saves, t_unload_warns_when_unsaved, t_large_batch_on_close,
    t_quit_keeps_unsaved_notes, t_closed_editor_retry_keeps_newer_text,
    t_remove_new_block_during_first_save, t_paste_outlook_bullets, t_paste_single_line_and_before_prefix,
    t_paste_task_list_after_a_task_has_one_marker, t_paste_task_with_another_bullet_has_one_marker,
    t_template_kept_when_first_entry_comes_from_server, t_autocomplete_hint_contrast,
    t_private_kept_while_editing, t_block_under_deleted_parent, t_delete_private_parent,
    t_journal_crash_replay, t_journal_live_windows, t_journal_replay_is_idempotent, t_journal_scope_and_failure,
    t_journal_hidden_window, t_journal_after_close_offline, t_journal_replays_only_its_own_install,
    t_window_of_another_copy_stops, t_journal_never_replays_into_another_copy,
    t_subtasks_ctrl_enter, t_subtasks_row_and_single, t_subtasks_marker, t_subtasks_undo_keeps_typing,
    t_subtasks_undo_and_conflicts, t_subtasks_marker_focus, t_subtasks_deep_outline,
    t_save_status_shows_saved_time, t_first_save_keeps_the_day_header_height, t_save_banner_stays_in_view,
    t_connection_restored_retries_within_3s,
    t_refusals_stop_after_3_and_name_the_day, t_closed_editor_banner_copies_its_unsaved_text,
    t_closed_editor_banner_says_when_the_clipboard_refuses,
    t_id_chip_without_a_servicenow_address_copies, t_screenshots,
]


def main(argv) -> int:
    headed = "--headed" in argv
    words = [a for a in argv if not a.startswith("--")]
    chosen = [t for t in TESTS if not words or any(w in t.__name__ for w in words)]
    SHOTS.mkdir(parents=True, exist_ok=True)
    failed = 0
    with Harness(headless=not headed) as hz:
        for t in chosen:
            started = time.monotonic()
            try:
                t(hz)
                print(f"PASS  {t.__name__}  ({time.monotonic() - started:.1f} s)")
            except Exception:
                failed += 1
                print(f"FAIL  {t.__name__}")
                traceback.print_exc()
    print(f"{len(chosen) - failed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
