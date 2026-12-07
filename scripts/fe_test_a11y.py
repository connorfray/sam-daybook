"""WCAG 2.2 AA regression checks on the mock harness (no server; headless Edge; the real modules).

Ports of the accessibility review's probes: the focus walk (2.4.11 focus not obscured), target size (2.5.8, 24 by
24 px with its spacing and inline exceptions), forced colors (1.4.11 in a Windows contrast theme), label in name
(2.5.3), plus the skip link (2.4.1), field descriptions (1.3.1, 3.3.1), the overdue cue (1.4.1) and the sidebar
button's state (4.1.2). The checks of the design choices: reflow at 320, 546 and 720 px with the icon sidebar
(1.4.10), the selected tab's cue and the field edges (1.4.11), the live region for toasts and page names (4.1.3),
focus on the page heading after a sidebar link (2.4.3), and Ctrl+Z for a toast's Undo (2.1.1, 2.2.1). Also
the Copy the text button on a closed editor's save banner, the Look row of Settings and one check for
each look of looks.css (look_paper and so on): the selected tab, field edges, targets, text contrast, the note's type,
the layout at 1440x900 and 1280x800, forced colors and the 320 px reflow, day and night; it also has the check
boxes a look draws itself, names kept out of capitals, and rows of buttons that break as Classic's do. Run from the
project root:

    .venv\\Scripts\\python.exe scripts\\fe_test_a11y.py                every check
    .venv\\Scripts\\python.exe scripts\\fe_test_a11y.py focus targets  checks whose names contain these words
    .venv\\Scripts\\python.exe scripts\\fe_test_a11y.py look_vivid     one look's checks

Each check opens fresh sessions and fails on any console error, page error, unmocked call, or blocked request.
"""
from __future__ import annotations

import argparse
import json
import struct
import sys
import time
import traceback
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fe_mocks  # noqa: E402
from fe_harness import Harness, step_clock  # noqa: E402

# The review's twelve views
ROUTES = [
    ("today", "#/today"),
    ("day-past", "#/day/2026-10-28"),
    ("task", "#/task/t-quillstream-form"),
    ("history", "#/history"),
    ("library", "#/library/vendors"),
    ("topics", "#/library/topics"),
    ("record", "#/category/1"),
    ("people", "#/people"),
    ("person", "#/person/1"),
    ("recap", "#/recap"),
    ("search", "#/search?q=quillstream"),
    ("settings", "#/settings"),
]


def clean(errors):
    assert not list(errors), "\n".join(errors)


def settle(page, ms=400):
    page.wait_for_timeout(ms)


def wait_hash(page, value, timeout=4000):
    page.wait_for_function("h => location.hash === h", arg=value, timeout=timeout)


# ---------------------------------------------------------------------------
# The focused element: where it is and what covers it
# ---------------------------------------------------------------------------

# Five sample points (the center and the corners, 2 px in) of the focused element; a point is covered when the topmost
# element there is neither the focused element, inside it, nor one of its ancestors.
FOCUS_JS = r"""() => {
  const a = document.activeElement;
  if (!a || a === document.body || a.id === '__a11y_start') return {none: true};
  const desc = (e) => { if (!e) return null; let s = e.tagName.toLowerCase(); if (e.id) s += '#' + e.id;
    if (typeof e.className === 'string' && e.className.trim()) s += '.' + e.className.trim().split(/\s+/).slice(0, 3).join('.');
    return s; };
  const name = (a.getAttribute('aria-label') || (a.labels && a.labels[0] && a.labels[0].textContent) || a.getAttribute('title')
    || a.innerText || a.value || '').replace(/\s+/g, ' ').trim().slice(0, 60);
  const r = a.getBoundingClientRect();
  const vw = document.documentElement.clientWidth, vh = document.documentElement.clientHeight;
  const pts = [[(r.left + r.right) / 2, (r.top + r.bottom) / 2], [r.left + 2, r.top + 2], [r.right - 2, r.top + 2],
               [r.left + 2, r.bottom - 2], [r.right - 2, r.bottom - 2]];
  let inView = 0, covered = 0; const coverers = new Set();
  for (const [x, y] of pts) {
    if (x < 0 || y < 0 || x >= vw || y >= vh) continue;
    inView += 1;
    const top = document.elementFromPoint(x, y);
    if (top && !(a.contains(top) || top.contains(a))) {
      covered += 1;
      coverers.add(desc(top.closest('.set-jump, .banners, .hist-cal, .toast, .popover, .modal-backdrop, .radar, .palette-backdrop, nav') || top));
    }
  }
  return {el: desc(a), name, rect: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)],
          inViewPts: inView, coveredPts: covered, coverers: Array.from(coverers),
          region: a.closest('#nav') ? 'nav' : a.closest('#radar') ? 'radar' : a.closest('#overlays') ? 'overlays'
            : a.closest('#main') ? 'main' : a.closest('.radar-rail') ? 'rail' : 'other'};
}"""

# A focusable span first in the body: Tab from it reaches the page's first Tab stop
START_JS = """() => { let s = document.getElementById('__a11y_start');
  if (!s) { s = document.createElement('span'); s.id = '__a11y_start'; s.tabIndex = -1; document.body.prepend(s); }
  s.focus(); return document.activeElement === s; }"""


def focus_info(page):
    return page.evaluate(FOCUS_JS)


def hidden(stop):
    """True when every sample point of the focused element that is on screen is under other content."""
    return bool(stop.get("inViewPts")) and stop.get("coveredPts", 0) >= stop["inViewPts"]


def walk(page, key, limit, until=None, pause=0):
    """Press key up to limit times; the focus info after each press. until(info) ends the walk early."""
    stops = []
    for _ in range(limit):
        page.keyboard.press(key)
        if pause:
            page.wait_for_timeout(pause)
        info = focus_info(page)
        stops.append(info)
        if until and until(info):
            break
    return stops


def covered_list(stops):
    return [(n, s["el"], s["name"], s["coverers"]) for n, s in enumerate(stops, 1) if hidden(s)]


# ---------------------------------------------------------------------------
# Accessibility tree (the browser's own computation, through CDP)
# ---------------------------------------------------------------------------

def ax(page, selector):
    """{role, name, description, props} of the first element matching selector, as Edge exposes it."""
    cdp = page.context.new_cdp_session(page)
    try:
        cdp.send("Accessibility.enable")
        found = cdp.send("Runtime.evaluate", {"expression": f"document.querySelector({json.dumps(selector)})"})["result"]
        assert found.get("objectId"), f"no element matches {selector}"
        nodes = cdp.send("Accessibility.getPartialAXTree", {"objectId": found["objectId"], "fetchRelatives": False})["nodes"]
    finally:
        cdp.detach()
    node = nodes[0] if nodes else {}
    value = lambda key: ((node.get(key) or {}).get("value") or "")     # noqa: E731
    props = {p["name"]: (p.get("value") or {}).get("value") for p in node.get("properties", [])}
    return {"role": value("role"), "name": value("name").strip(), "description": value("description").strip(), "props": props}


# ---------------------------------------------------------------------------
# Screenshots as pixels (forced colors: does a state change what is drawn)
# ---------------------------------------------------------------------------

def png_pixels(data):
    """(width, height, rows of RGB(A) bytes) of an 8-bit, non-interlaced PNG, as Playwright writes them."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "not a PNG"
    pos, idat, head = 8, b"", None
    while pos < len(data):
        size, kind = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + size]
        pos += 12 + size
        if kind == b"IHDR":
            head = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            idat += body
        elif kind == b"IEND":
            break
    width, height, depth, ctype, _, _, interlace = head
    assert depth == 8 and ctype in (2, 6) and not interlace, head
    bpp = 4 if ctype == 6 else 3
    raw = zlib.decompress(idat)
    stride = width * bpp
    rows, prev, i = [], bytearray(stride), 0
    for _ in range(height):
        kind, line = raw[i], bytearray(raw[i + 1:i + 1 + stride])
        i += 1 + stride
        for x in range(stride):
            left = line[x - bpp] if x >= bpp else 0
            up = prev[x]
            corner = prev[x - bpp] if x >= bpp else 0
            if kind == 1:
                line[x] = (line[x] + left) & 255
            elif kind == 2:
                line[x] = (line[x] + up) & 255
            elif kind == 3:
                line[x] = (line[x] + ((left + up) >> 1)) & 255
            elif kind == 4:
                p = left + up - corner
                pa, pb, pc = abs(p - left), abs(p - up), abs(p - corner)
                line[x] = (line[x] + (left if pa <= pb and pa <= pc else up if pb <= pc else corner)) & 255
        rows.append(bytes(line))
        prev = line
    return width, height, rows


def colors(img):
    """The distinct colors of an image (one color: nothing is drawn there)."""
    _, _, rows = img
    return {row[x:x + 3] for row in rows for x in range(0, len(row), len(row) // img[0])}


def snap(page, locator):
    """Pixels of an element, with the pointer and the keyboard focus elsewhere (no hover or focus ring in the way)."""
    page.mouse.move(1, 1)
    locator.evaluate("(el) => el.scrollIntoView({block: 'center'})")
    page.wait_for_timeout(250)
    return png_pixels(locator.screenshot(animations="disabled"))


def blur(page):
    page.evaluate("() => { const a = document.activeElement; if (a && a !== document.body) a.blur(); }")


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------

def settings_walk(page):
    """Shift+Tab from Port up through the whole Settings page (until focus reaches the nav)."""
    page.wait_for_selector("#main .set-planned-table tbody tr", timeout=5000)
    settle(page, 300)
    page.focus("#set-port")
    return walk(page, "Shift+Tab", 400, until=lambda s: s.get("region") == "nav")


JUMP_JS = """() => ({window: document.scrollingElement.scrollTop, page: document.scrollingElement.scrollHeight - innerHeight,
  bar: document.querySelector('.set-jump').getBoundingClientRect().bottom,
  heading: document.getElementById('set-feed-title').getBoundingClientRect().top})"""


def t_focus_not_obscured_settings(hz):
    """Shift+Tab from Port to the top of Settings: no stop is entirely under the sticky jump bar (or the banners
    above it), at 1440 x 900 (one row of jump buttons), 1280 x 800 (two rows) and 720 x 450 (the radar a rail), and
    with a banner showing. The review counted 9 and 29 hidden stops at the two sizes it measured. A jump button lands
    its section just below the bar, and only the column scrolls, never the window."""
    problems = []
    for width, height in ((1440, 900), (1280, 800), (720, 450)):
        with hz.open("#/settings", width=width, height=height) as (page, errors, requests):
            stops = settings_walk(page)
            assert stops and stops[-1]["region"] == "nav", (width, len(stops), stops[-1])
            problems += [(width, height, *c) for c in covered_list(stops)]
            page.click(".set-jump button >> text=Renewal dates")
            settle(page, 200)
            got = page.evaluate(JUMP_JS)
            assert got["window"] == 0 and got["page"] <= 0, (width, got)
            assert 8 <= got["heading"] - got["bar"] <= 32, (width, got)
            clean(errors)
    with hz.open("#/settings", width=1440, height=900) as (page, errors, requests):
        page.wait_for_selector("#main .set-section")
        page.evaluate("""async () => { const ui = await import('/static/js/ui.js');
            ui.banner('a11y-check', {kind: 'warn', text: 'Could not save your notes for Nov 2, 2026: Database is locked. '
              + 'They are kept in this window; trying again.'}); }""")
        page.wait_for_selector("#banners .banner")
        stops = settings_walk(page)
        problems += [("banner", *c) for c in covered_list(stops)]
        clean(errors)
    assert not problems, f"{len(problems)} stops hidden: {problems[:10]}"


def popover_walk(page, opener, pop, key):
    """Open the popover from opener with the keyboard, then press key until focus is on an element outside it and its
    opener: [(open, region, hidden)] per stop, and whether the opener says it is collapsed again."""
    page.focus(opener)
    page.keyboard.press("Enter")
    page.wait_for_selector(pop)
    settle(page, 150)
    assert page.evaluate("(p) => !!document.activeElement.closest(p)", pop), f"focus did not go into {pop}"
    seen = []
    for _ in range(12):
        page.keyboard.press(key)
        settle(page, 60)
        info = focus_info(page)
        state = page.evaluate("""([p, o]) => { const a = document.activeElement;
            const real = a && a !== document.body && a.id !== '__a11y_start';
            return {open: !!document.querySelector(p), mine: !!(real && (a.closest(p) || a.closest(o))), real}; }""", [pop, opener])
        seen.append({**state, "el": info.get("el"), "hidden": hidden(info)})
        if state["real"] and not state["mine"]:
            break
    return seen, page.get_attribute(opener, "aria-expanded")


def t_popover_closes_when_focus_leaves(hz):
    """The sync popover and the date picker close as soon as Tab or Shift+Tab takes focus to anything outside them and
    their button; while one is open, no focus stop outside it is hidden under it."""
    cases = [(".nav-sync", ".sync-pop"), ("button[aria-label='Go to a date']", ".datepicker")]
    for opener, pop in cases:
        for key in ("Tab", "Shift+Tab"):
            with hz.open("#/today") as (page, errors, requests):
                page.wait_for_selector(opener)
                seen, expanded = popover_walk(page, opener, pop, key)
                last = seen[-1]
                assert last["real"] and not last["mine"], (opener, key, seen)
                assert not last["open"], f"{pop} stayed open after {key} took focus to {last['el']}: {seen}"
                assert expanded == "false", (opener, key, expanded)
                assert not any(s["hidden"] for s in seen), (opener, key, seen)
                clean(errors)


def t_popovers_close_on_route_change(hz):
    """A popover or menu belongs to the page under it: Alt+Right from the date picker's grid and Alt+Left from the More
    menu change the day (the grid leaves keys with Alt, Ctrl or Meta to the app) and close them. Plain arrows still
    move in the grid, and Alt+Right in the History calendar changes the day too."""
    with hz.open("#/today") as (page, errors, requests):
        page.focus("button[aria-label='Go to a date']")
        page.keyboard.press("Enter")
        page.wait_for_selector(".datepicker .dp-day:focus")
        page.keyboard.press("ArrowRight")
        assert page.evaluate("document.activeElement.dataset.iso") == "2026-11-04"
        assert page.evaluate("location.hash") == "#/day/2026-11-03"
        page.keyboard.press("Alt+ArrowRight")
        wait_hash(page, "#/day/2026-11-04")
        page.wait_for_selector(".day-title")
        settle(page, 200)
        assert page.locator(".datepicker").count() == 0, "the date picker stayed open on the next day"
        assert page.evaluate("async () => (await import('/static/js/ui.js')).overlayCount()") == 0
        page.focus(".nav-foot .icon-btn[aria-label='More']")
        page.keyboard.press("Enter")
        page.wait_for_selector(".menu .menu-item:focus")
        page.keyboard.press("Alt+ArrowLeft")
        wait_hash(page, "#/day/2026-11-03")
        settle(page, 300)
        assert page.locator(".menu").count() == 0, "the More menu stayed open on the day before"
        assert page.evaluate("async () => (await import('/static/js/ui.js')).overlayCount()") == 0
        clean(errors)
    with hz.open("#/history") as (page, errors, requests):
        page.wait_for_selector(".hist-cell.has-notes")
        page.focus(".hist-cell[tabindex='0']")
        page.keyboard.press("Alt+ArrowRight")
        wait_hash(page, "#/day/2026-11-04")
        clean(errors)


RADAR_OPEN_JS = "document.getElementById('app').classList.contains('radar-open')"


def t_narrow_radar_closes_when_focus_leaves(hz):
    """1000 x 700: the radar slides over the note and over its own rail. Shift+Tab out of it (into the note), or Tab past
    its last control (to the rail's Show radar button), closes it, so no focus stop has all five sample points under
    it; focus stays where the key sent it. The review found the rail button entirely under the open radar."""
    with hz.open("#/today", width=1000, height=700) as (page, errors, requests):
        page.wait_for_selector(".ed-text")
        for key in ("Shift+Tab", "Tab"):
            page.keyboard.press("Control+j")
            page.wait_for_function(RADAR_OPEN_JS)
            settle(page, 250)
            stops = walk(page, key, 40, until=lambda s: s.get("region") not in ("radar", "overlays", None), pause=220)
            out = stops[-1]
            assert out.get("region") not in ("radar", "overlays", None), (key, [s.get("el") for s in stops])
            assert not page.evaluate(RADAR_OPEN_JS), f"the radar stayed open with focus on {out['el']}"
            if key == "Shift+Tab":
                assert len(stops) == 1 and out["region"] == "main", stops
            else:
                assert out["region"] == "rail", out
            stops += walk(page, key, 4, pause=220)      # and the stops after it closed
            assert not covered_list(stops), (key, covered_list(stops))
        clean(errors)


STATE_CHECKS = ("switch on and off", "selected tab", "pressed button", "palette option", "selected date", "History dot")


def t_forced_colors_states_differ(hz, look=None):
    """In forced colors (a Windows contrast theme) fills, tints and shadows are gone, so each state needs a cue that
    survives: a switch on looks unlike one off (and off still shows its edge), a selected tab and a pressed button
    unlike themselves unselected, the palette's active option and the date picker's selected day unlike themselves
    otherwise, and a History day with notes keeps its dot. Light and dark. look: the same in a look of looks.css
   ."""
    failed = []
    for theme in ("light", "dark"):
        with hz.open("#/settings", theme, settings=as_look(look)) as (page, errors, requests):
            page.wait_for_selector("#main .set-planned-table tbody tr")
            page.emulate_media(forced_colors="active")
            on = snap(page, page.locator("#main input.pg-switch:checked:not(:disabled)").first)
            off = snap(page, page.locator("#main input.pg-switch:not(:checked):not(:disabled)").first)
            if on[2] == off[2]:
                failed.append(f"{theme}: {STATE_CHECKS[0]} look the same")
            if len(colors(off)) < 2:
                failed.append(f"{theme}: a switch that is off draws nothing")
            button = page.locator(".set-seg[aria-label='Sync mode'] button[data-value='off']")
            before = snap(page, button)
            button.click()
            requests.wait_for("POST", "/api/sync/mode")
            page.wait_for_selector(".set-seg[aria-label='Sync mode'] button[data-value='off'][aria-pressed='true']")
            blur(page)
            if snap(page, button)[2] == before[2]:
                failed.append(f"{theme}: {STATE_CHECKS[2]} looks the same")
            clean(errors)
        with hz.open("#/today", theme, settings=as_look(look)) as (page, errors, requests):
            page.wait_for_selector(".radar-tabs .tab")
            page.emulate_media(forced_colors="active")
            tab = page.locator(".radar-tabs .tab[data-mode='category']")
            before = snap(page, tab)
            tab.click()
            page.wait_for_selector(".radar-tabs .tab[data-mode='category'][aria-selected='true']")
            blur(page)
            if snap(page, tab)[2] == before[2]:
                failed.append(f"{theme}: {STATE_CHECKS[1]} looks the same")
            page.mouse.move(1, 1)
            page.keyboard.press("Control+k")
            page.keyboard.type("val")
            page.wait_for_selector(".palette-item.active")
            settle(page, 200)
            first = page.locator(".palette-item").first
            active = png_pixels(first.screenshot(animations="disabled"))
            page.keyboard.press("ArrowDown")
            page.wait_for_function("!document.querySelector('.palette-item').classList.contains('active')")
            settle(page, 150)
            if png_pixels(first.screenshot(animations="disabled"))[2] == active[2]:
                failed.append(f"{theme}: {STATE_CHECKS[3]} looks the same")
            page.keyboard.press("Escape")
            cell = page.locator(".dp-day[data-iso='2026-11-16']")
            shots = []
            for value in ("2026-11-16", "2026-11-18"):
                page.evaluate("""async (value) => { const ui = await import('/static/js/ui.js');
                    let b = document.getElementById('a11y-dp-anchor');
                    if (!b) { b = document.createElement('button'); b.id = 'a11y-dp-anchor'; b.textContent = 'Pick';
                      Object.assign(b.style, {position: 'fixed', left: '300px', top: '160px', zIndex: 1}); document.body.append(b); }
                    b.focus(); ui.datePicker(b, {value}); }""", value)
                page.wait_for_selector(".datepicker .dp-day:focus")
                page.keyboard.press("ArrowRight")            # focus leaves the day compared
                settle(page, 150)
                page.mouse.move(1, 1)
                shots.append(png_pixels(cell.screenshot(animations="disabled")))
                page.keyboard.press("Escape")
            if shots[0][2] == shots[1][2]:
                failed.append(f"{theme}: {STATE_CHECKS[4]} looks the same")
            clean(errors)
        with hz.open("#/history", theme, settings=as_look(look)) as (page, errors, requests):
            page.wait_for_selector(".hist-cell.has-notes")
            page.emulate_media(forced_colors="active")
            with_notes = snap(page, page.locator(".hist-cell.has-notes:not(.is-today) .hist-dot").first)
            without = snap(page, page.locator(".hist-cell:not(.has-notes):not(.is-blank):not(.is-today) .hist-dot").first)
            if with_notes[2] == without[2]:
                failed.append(f"{theme}: {STATE_CHECKS[5]} is gone")
            clean(errors)
    assert not failed, (look, failed) if look else failed


TARGETS_JS = r"""() => {
  const SEL = 'a[href], button, input:not([type=hidden]), select, textarea, summary, [role=button], [role=checkbox], [role=switch], [role=tab], [role=menuitem], [role=option], [role=gridcell], [tabindex]:not([tabindex="-1"]), .ed-text';
  const desc = (e) => { let s = e.tagName.toLowerCase(); if (e.id) s += '#' + e.id;
    if (typeof e.className === 'string' && e.className.trim()) s += '.' + e.className.trim().split(/\s+/).slice(0, 3).join('.'); return s; };
  const name = (e) => (e.getAttribute('aria-label') || e.getAttribute('title') || e.innerText || e.value || '').replace(/\s+/g, ' ').trim().slice(0, 50);
  const all = Array.from(document.querySelectorAll(SEL)).filter((e) => {
    if (e.closest('[hidden], [inert]')) return false;
    const cs = getComputedStyle(e); if (cs.display === 'none' || cs.visibility === 'hidden' || cs.pointerEvents === 'none') return false;
    const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0;
  });
  /* a target inside another target (an icon in a button, a chip link in a focusable row) counts once: containers that
     hold another target drop out, except text rows whose own area is the target */
  const targets = all.filter((e) => !all.some((o) => o !== e && e.contains(o) && !e.matches('.ed-text, .radar-row, .hist-cell')));
  const rects = targets.map((e) => e.getBoundingClientRect());
  const fails = [];
  targets.forEach((e, i) => {
    const r = rects[i]; if (r.width >= 24 && r.height >= 24) return;
    /* inline exception: a link or chip inside running text (its parent has text of its own) */
    const cs = getComputedStyle(e);
    const parentText = Array.from(e.parentElement ? e.parentElement.childNodes : []).some((n) => n.nodeType === 3 && n.textContent.trim());
    if (/^inline/.test(cs.display) && parentText) return;
    /* spacing exception: a 24 px circle on its center meets no other target, nor another small target's circle */
    const cx = (r.left + r.right) / 2, cy = (r.top + r.bottom) / 2;
    const hits = [];
    targets.forEach((o, j) => {
      if (j === i || o.contains(e) || e.contains(o)) return;
      const q = rects[j];
      const dx = Math.max(q.left - cx, 0, cx - q.right), dy = Math.max(q.top - cy, 0, cy - q.bottom);
      if (Math.hypot(dx, dy) < 12) { hits.push(desc(o)); return; }
      if (q.width < 24 || q.height < 24) {
        if (Math.hypot((q.left + q.right) / 2 - cx, (q.top + q.bottom) / 2 - cy) < 24) hits.push('circle of ' + desc(o));
      }
    });
    if (hits.length) fails.push([desc(e), name(e), +r.width.toFixed(1), +r.height.toFixed(1), hits.slice(0, 2)]);
  });
  return fails;
}"""


def t_targets_24px(hz):
    """Every pointer target on the twelve views is 24 by 24 px, or has room around it, or sits in running text
    (2.5.8). The review counted 14 failures, all the editor's lock and collapse pair (20 px, 2 px apart)."""
    fails = []
    for key, route in ROUTES:
        with hz.open(route) as (page, errors, requests):
            settle(page, 500)
            fails += [(key, *f) for f in page.evaluate(TARGETS_JS)]
            clean(errors)
    assert not fails, f"{len(fails)} small targets: {fails[:8]}"


def t_skip_link_is_first_and_lands_in_main(hz):
    """The first Tab stop of every page is Skip to page, shown while it has focus; Enter moves focus into the page
    (the hash, which is the route, stays), so the next Tab is the page's first control, not the nav."""
    for route, hash_after in (("#/today", "#/day/2026-11-03"), ("#/settings", "#/settings")):
        with hz.open(route) as (page, errors, requests):
            settle(page, 300)
            first = page.evaluate("() => { const e = document.body.firstElementChild; return [e.tagName, e.className, e.textContent]; }")
            assert first == ["A", "skip-link", "Skip to page"], first
            assert page.evaluate(START_JS)
            page.keyboard.press("Tab")
            info = focus_info(page)
            assert info.get("el") == "a.skip-link" and info["name"] == "Skip to page", info
            assert info["inViewPts"] == 5 and info["coveredPts"] == 0, info
            page.keyboard.press("Enter")
            settle(page, 100)
            assert page.evaluate("location.hash") == hash_after
            assert page.evaluate("document.activeElement.id") == "main", page.evaluate("document.activeElement.outerHTML.slice(0, 80)")
            page.keyboard.press("Tab")
            assert focus_info(page).get("region") == "main", focus_info(page)
            clean(errors)


PATH_KEYS = ("mirror_root", "vendors_root", "tracker_path", "matrix_path", "people_seed_path")


def t_settings_fields_describe_their_help(hz):
    """Settings, Paths: each path field's accessible description is the help under its label, and Your name's follows
    its text (and the field offers the saved name). The switch for private lines under the folder Claude reads is a
    switch named by its label, described by its help, and on. A field the error line is about says so: aria-invalid,
    and the error joins its description; a good value clears both."""
    with hz.open("#/settings") as (page, errors, requests):
        page.wait_for_selector("#set-port")
        for key in (*PATH_KEYS, "user_name"):
            help_text = page.evaluate("(k) => document.getElementById('set-' + k).closest('.set-row').querySelector('.set-help').textContent", key)
            got = ax(page, f"#set-{key}")
            assert got["description"] == help_text, (key, got, help_text)
            assert "invalid" not in got["props"] or got["props"]["invalid"] == "false", (key, got)
        help_text = page.evaluate("() => document.getElementById('set-claude_include_private').closest('.set-row').querySelector('.set-help').textContent")
        got = ax(page, "#set-claude_include_private")
        assert (got["role"], got["name"], got["description"]) == ("switch", "Private lines for Claude", help_text), got
        assert help_text.startswith("On: ") and " Off: " in help_text and got["props"].get("checked") == "true", got
        assert page.get_attribute("#set-user_name", "autocomplete") == "name"
        page.fill("#set-user_name", "Pat Lee")
        assert ax(page, "#set-user_name")["description"] == 'Goes in the files the app writes, as in "from Pat Lee\'s daily notes".'
        page.fill("#set-port", "80")
        page.press("#set-port", "Enter")
        page.wait_for_selector("#set-app .pg-error >> text=Use a port from 1024 to 65535.")
        assert page.get_attribute("#set-port", "aria-invalid") == "true"
        got = ax(page, "#set-port")
        assert got["description"].startswith("Change this only if SAM Daybook says the port is in use."), got
        assert got["description"].endswith("Use a port from 1024 to 65535."), got
        page.fill("#set-port", "8767")
        page.press("#set-port", "Enter")
        requests.wait_for("PATCH", "/api/settings", count=1)
        page.wait_for_selector("#set-app .pg-error", state="hidden")
        assert page.get_attribute("#set-port", "aria-invalid") is None
        assert not ax(page, "#set-port")["description"].endswith("65535."), ax(page, "#set-port")
        clean(errors)


FISCAL_HELP = "Sets the fiscal year and quarter shown on each day, like FY27 Q2."
ORGANIZATION_HELP = "Your own colleagues show under this name on People. Leave it empty to show Internal."


def t_settings_fiscal_year_and_organization_rows(hz):
    """Settings' fiscal year and organization rows have what every row has: the month select and the Organization field
    are named by their labels and described by their help; the field the error line is about says so (aria-invalid,
    and the error joins its description), and a good value clears both."""
    with hz.open("#/settings") as (page, errors, requests):
        page.wait_for_selector("#set-fiscal_year_start_month")
        for key, role, name, help_text in (("fiscal_year_start_month", "combobox", "Fiscal year starts in", FISCAL_HELP),
                                           ("organization_name", "textbox", "Organization", ORGANIZATION_HELP)):
            got = ax(page, f"#set-{key}")
            assert (got["role"], got["name"], got["description"]) == (role, name, help_text), (key, got)
            shown = page.evaluate("(k) => document.getElementById('set-' + k).closest('.set-row').querySelector('.set-help').textContent", key)
            assert shown == help_text, (key, shown)
        assert ax(page, "#set-fiscal_year_start_month")["props"].get("expanded") in (None, False, "false")
        page.fill("#set-organization_name", "Vendor")
        page.press("#set-organization_name", "Enter")
        # the server's sentence, word for word and with no period
        from daybook.app import ORGANIZATION_IS_A_SIDE
        page.wait_for_selector(f'#set-look .pg-error >> text="{ORGANIZATION_IS_A_SIDE}"')
        assert page.get_attribute("#set-organization_name", "aria-invalid") == "true"
        got = ax(page, "#set-organization_name")
        assert got["description"] == f"{ORGANIZATION_HELP} {ORGANIZATION_IS_A_SIDE}", got
        page.fill("#set-organization_name", "Acme Health")
        page.press("#set-organization_name", "Enter")
        assert requests.wait_for("PATCH", "/api/settings", count=1)[0]["body"] == {"organization_name": "Acme Health"}
        page.wait_for_selector("#set-look .pg-error", state="hidden")
        assert page.get_attribute("#set-organization_name", "aria-invalid") is None
        assert ax(page, "#set-organization_name")["description"] == ORGANIZATION_HELP
        clean(errors)


# the Look row of Settings, Appearance and notes
LOOK_HELP = "Colors and type for the whole app. Each look has a light and a dark version; Theme picks which."
AFTER_LOOK_JS = """() => { const a = document.activeElement;
  return [a.textContent, !!a.closest(".set-seg[aria-label='Theme']")]; }"""


def t_settings_look_row(hz):
    """Settings' Look row has what every row has: the list is a combobox named by its label, Look, and described by
    its help, which is on screen under the label. It is in view when it has focus, an arrow key picks the next look,
    and the next Tab stop is Theme."""
    with hz.open("#/settings") as (page, errors, requests):
        page.wait_for_selector("#set-look-select")
        got = ax(page, "#set-look-select")
        assert (got["role"], got["name"], got["description"]) == ("combobox", "Look", LOOK_HELP), got
        assert got["props"].get("expanded") in (None, False, "false"), got
        shown = page.evaluate("() => document.getElementById('set-look-select').closest('.set-row').querySelector('.set-help').textContent")
        assert shown == LOOK_HELP, shown
        assert page.locator("label[for='set-look-select']").inner_text() == "Look"
        page.focus("#set-look-select")
        info = focus_info(page)
        assert info["inViewPts"] == 5 and info["coveredPts"] == 0, info
        page.keyboard.press("ArrowDown")
        assert requests.wait_for("PATCH", "/api/settings", count=1)[0]["body"] == {"look": "paper"}
        page.wait_for_function("document.documentElement.dataset.look === 'paper'")
        page.keyboard.press("Tab")
        after = page.evaluate(AFTER_LOOK_JS)
        assert after[1], after                                                 # the next stop is a Theme button
        clean(errors)


NAME_JS = r"""() => {
  const norm = (s) => (s || '').toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();
  const out = [];
  for (const e of document.querySelectorAll('#app button[aria-label], #app a[aria-label], #app [role=button][aria-label], #app [role=tab][aria-label]')) {
    const vis = (e.innerText || '').replace(/\s+/g, ' ').trim();
    if (!vis || !e.getClientRects().length) continue;
    const name = e.getAttribute('aria-label');
    if (!norm(name).includes(norm(vis))) out.push([e.tagName.toLowerCase() + '.' + String(e.className).split(' ')[0], vis.slice(0, 40), name.slice(0, 70)]);
  }
  return out;
}"""


def t_label_in_name(hz):
    """A control's accessible name contains the words it shows (2.5.3), so speech users can say what they see. The
    review found 4 on the twelve views: the task page's Jump to day links and Search's From and To buttons."""
    found = []
    for key, route in ROUTES:
        with hz.open(route) as (page, errors, requests):
            settle(page, 500)
            found += [(key, *x) for x in page.evaluate(NAME_JS)]
            clean(errors)
    assert not found, found


OVERDUE_JS = """(sel) => Array.from(document.querySelectorAll(sel)).map((c) => {
  const svg = c.querySelector('svg'); const r = svg ? svg.getBoundingClientRect() : null;
  return {text: c.innerText.trim(), overdue: c.classList.contains('overdue'), icon: svg ? svg.getAttribute('role') : null,
          label: svg ? svg.getAttribute('aria-label') : null, drawn: !!r && r.width > 0 && r.height > 0}; })"""


def t_overdue_chip_has_a_text_cue(hz):
    """An overdue due chip is more than red (1.4.1): it shows an icon, which screen readers read as "Overdue" before the
    date. Due chips that are not overdue have no icon. In the Radar, a note (Oct 28: due Oct 30 is overdue, Nov 9 is
    not) and the task page."""
    with hz.open("#/day/2026-10-28") as (page, errors, requests):
        page.wait_for_selector(".radar-row .chip-due.overdue")
        page.wait_for_selector(".ed-text .chip-due")
        for where in (".radar-row .chip-due", ".ed-text .chip-due"):
            chips = page.evaluate(OVERDUE_JS, where)
            late = [c for c in chips if c["overdue"]]
            assert late and len(late) < len(chips), (where, chips)
            for c in late:
                assert c["icon"] == "img" and c["label"] == "Overdue" and c["drawn"], (where, c)
            assert all(c["icon"] is None for c in chips if not c["overdue"]), (where, chips)
        row = page.locator(".radar-row[data-id='t-driftline-rider']")
        assert row.locator(".chip-due").inner_text() == "Thu, Oct 29"
        assert 'img "Overdue"' in row.locator(".chip-due").aria_snapshot(), row.locator(".chip-due").aria_snapshot()
        clean(errors)
    with hz.open("#/task/t-quillstream-form") as (page, errors, requests):
        page.wait_for_selector(".task-fields .chip-due")
        chips = page.evaluate(OVERDUE_JS, ".task-fields .chip-due")
        assert chips and chips[0]["overdue"] and chips[0]["label"] == "Overdue" and chips[0]["drawn"], chips
        clean(errors)


COLLAPSED_JS = "document.getElementById('app').classList.contains('nav-collapsed')"


def sidebar_state(page):
    """(shown collapsed, the button's name, its pressed state) of the sidebar."""
    got = ax(page, ".nav-collapse")
    return page.evaluate(COLLAPSED_JS), got["name"], got["props"].get("pressed")


def t_sidebar_button_state_is_consistent(hz):
    """The sidebar button keeps one name, Collapse sidebar, and aria-pressed says whether the sidebar is collapsed, so a
    screen reader never hears "Expand sidebar, pressed"; no tooltip says otherwise. The same after a reload, and at
    every width: under 760 px the sidebar is icons by itself (pressed), the button still opens and closes it, and none
    of that is saved; a wider window shows the saved choice again."""
    with hz.open("#/today") as (page, errors, requests):
        expanded = ax(page, ".nav-collapse")
        assert (expanded["name"], expanded["props"].get("pressed")) == ("Collapse sidebar", "false"), expanded
        assert expanded["description"] in ("", "Collapse sidebar"), expanded
        page.click(".nav-collapse")
        page.wait_for_function("document.getElementById('app').classList.contains('nav-collapsed')")
        collapsed = ax(page, ".nav-collapse")
        assert (collapsed["name"], collapsed["props"].get("pressed")) == ("Collapse sidebar", "true"), collapsed
        assert collapsed["description"] in ("", "Collapse sidebar"), collapsed
        page.click(".nav-collapse")
        page.wait_for_function("!document.getElementById('app').classList.contains('nav-collapsed')")
        assert ax(page, ".nav-collapse")["props"].get("pressed") == "false"
        clean(errors)
    with hz.open("#/today", settings={"nav_collapsed": True}) as (page, errors, requests):
        got = ax(page, ".nav-collapse")
        assert (got["name"], got["props"].get("pressed")) == ("Collapse sidebar", "true"), got
        clean(errors)
    for saved in (False, True):
        with hz.open("#/today", width=700, height=600, settings={"nav_collapsed": saved}) as (page, errors, requests):
            assert sidebar_state(page) == (True, "Collapse sidebar", "true"), (saved, sidebar_state(page))
            page.click(".nav-collapse")                                    # open by hand while narrow
            page.wait_for_function(f"!{COLLAPSED_JS}")
            assert sidebar_state(page) == (False, "Collapse sidebar", "false"), sidebar_state(page)
            page.click(".nav-foot .icon-btn[aria-label='More']")
            page.click(".menu-item >> text=Collapse sidebar")              # the More menu item does the same
            page.wait_for_function(COLLAPSED_JS)
            assert sidebar_state(page) == (True, "Collapse sidebar", "true"), sidebar_state(page)
            page.set_viewport_size({"width": 1440, "height": 900})       # wide again: the saved choice
            page.wait_for_function(COLLAPSED_JS if saved else f"!{COLLAPSED_JS}")
            assert sidebar_state(page) == (saved, "Collapse sidebar", "true" if saved else "false"), sidebar_state(page)
            page.set_viewport_size({"width": 700, "height": 600})
            page.wait_for_function(COLLAPSED_JS)
            assert sidebar_state(page)[2] == "true"
            settle(page, 200)
            assert not requests.find("PATCH", "/api/settings"), requests.bodies("PATCH", "/api/settings")
            clean(errors)


# ---------------------------------------------------------------------------
# Reflow, selected tabs, field edges, the live region, the page heading, Ctrl+Z
# ---------------------------------------------------------------------------

# Controls and text in the center column that run past its edge (cut off: the column does not scroll sideways),
# unless they sit in a box that scrolls sideways itself (a wide table). The review's reflow probe.
REFLOW_JS = r"""() => {
  const de = document.documentElement;
  const main = document.getElementById('main'), nav = document.getElementById('nav');
  const mr = main.getBoundingClientRect();
  const edge = mr.left + main.clientWidth;
  const visible = (e) => { const r = e.getBoundingClientRect(); if (!r.width || !r.height) return false;
    const cs = getComputedStyle(e); return cs.visibility !== 'hidden' && cs.display !== 'none'; };
  const desc = (e) => { let s = e.tagName.toLowerCase();
    if (typeof e.className === 'string' && e.className.trim()) s += '.' + e.className.trim().split(/\s+/).slice(0, 2).join('.');
    return s; };
  const cut = [];
  for (const e of main.querySelectorAll('button, a[href], input, select, textarea, h1, h2, p, td, th, .chip, .ed-text, .coming-row, .badge')) {
    if (!visible(e)) continue;
    let scrolls = false;
    for (let p = e.parentElement; p && p !== main; p = p.parentElement) {
      const o = getComputedStyle(p).overflowX; if (o === 'auto' || o === 'scroll') { scrolls = true; break; }
    }
    if (scrolls) continue;
    const r = e.getBoundingClientRect();
    if (r.right > edge + 1 || r.left < mr.left - 1) {
      cut.push([desc(e), (e.getAttribute('aria-label') || e.innerText || e.value || '').replace(/\s+/g, ' ').trim().slice(0, 30),
                Math.round(r.left), Math.round(r.right), Math.round(edge)]);
    }
  }
  return {docScrollX: de.scrollWidth - de.clientWidth, nav: Math.round(nav.getBoundingClientRect().width),
          main: Math.round(main.clientWidth), cut,
          collapsed: document.getElementById('app').classList.contains('nav-collapsed')};
}"""

# Text that runs into other text or a control in the center column (a nowrap date over the counts beside it, a title
# under the buttons beside it): the line boxes of each piece of text, clipped where an ancestor clips them, against
# each other and against the controls. Hidden text (display none, a closed details, screen readers only) is left out.
OVERLAP_JS = r"""() => {
  const main = document.getElementById('main'), mr = main.getBoundingClientRect();
  const box = (r) => ({l: r.left, t: r.top, r: r.right, b: r.bottom});
  const cut = (a, b) => ({l: Math.max(a.l, b.l), t: Math.max(a.t, b.t), r: Math.min(a.r, b.r), b: Math.min(a.b, b.b)});
  const area = (a) => (a.r > a.l && a.b > a.t) ? (a.r - a.l) * (a.b - a.t) : 0;
  const shown = (el) => { if (!el.checkVisibility({visibilityProperty: true})) return false;
    for (let p = el; p && p !== main; p = p.parentElement) if (p.classList.contains('sr-only')) return false;
    return true; };
  const clipOf = (el) => { let c = {l: mr.left, t: -1e9, r: mr.left + main.clientWidth, b: 1e9};
    for (let p = el; p && p !== main; p = p.parentElement) { const cs = getComputedStyle(p);
      if (cs.overflowX !== 'visible' || cs.overflowY !== 'visible') c = cut(c, box(p.getBoundingClientRect())); }
    return c; };
  const desc = (e) => { let s = e.tagName.toLowerCase();
    if (typeof e.className === 'string' && e.className.trim()) s += '.' + e.className.trim().split(/\s+/).slice(0, 2).join('.');
    return s; };
  const items = [];
  const walker = document.createTreeWalker(main, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const t = walker.currentNode, el = t.parentElement;
    if (!t.textContent.trim() || !el || !shown(el)) continue;
    const range = document.createRange(); range.selectNodeContents(t);
    const clip = clipOf(el);
    for (const q of range.getClientRects()) { const r = cut(box(q), clip); if (area(r) > 4) items.push({el, r, text: t.textContent.trim().slice(0, 24)}); }
  }
  for (const c of main.querySelectorAll('button, input, select, textarea')) {
    if (!shown(c)) continue;
    const r = cut(box(c.getBoundingClientRect()), clipOf(c.parentElement || c));
    if (area(r) > 4) items.push({el: c, r, control: true, text: (c.getAttribute('aria-label') || c.innerText || '').trim().slice(0, 24)});
  }
  const out = [];
  for (let i = 0; i < items.length; i += 1) for (let j = i + 1; j < items.length; j += 1) {
    const a = items[i], b = items[j];
    if (a.el === b.el || a.el.contains(b.el) || b.el.contains(a.el) || (a.control && b.control)) continue;
    const o = cut(a.r, b.r);
    if (o.r - o.l > 2 && o.b - o.t > 2) out.push([desc(a.el), a.text, desc(b.el), b.text]);
  }
  return out;
}"""

REFLOW_SIZES = ((320, 256), (546, 307), (720, 450))


def t_reflow_320_546_720(hz):
    """1.4.10: at 320 CSS px wide (a 1280 px window at 400 percent), 546 (a laptop at 125 percent scale and 200
    percent zoom) and 720 (a 1440 px window at 200 percent) every control and line of text on the twelve views fits the
    center column or scrolls inside its own table: nothing is cut off, no text runs into other text or a control, and
    the window never scrolls sideways. Under 760 px the sidebar shows icons only, without saving nav_collapsed. The
    review found #main 50 px wide at 320."""
    cut, overlaps = [], []
    for width, height in REFLOW_SIZES:
        for key, route in ROUTES:
            with hz.open(route, width=width, height=height) as (page, errors, requests):
                settle(page, 500)
                got = page.evaluate(REFLOW_JS)
                assert got["collapsed"] and got["nav"] == 56, (width, key, got["nav"], got["main"])
                assert got["docScrollX"] == 0, (width, key, got["docScrollX"])
                assert not requests.find("PATCH", "/api/settings"), (width, key, requests.bodies("PATCH", "/api/settings"))
                cut += [(width, key, *c) for c in got["cut"]]
                overlaps += [(width, key, *o) for o in page.evaluate(OVERLAP_JS)]
                clean(errors)
    assert not cut, f"{len(cut)} cut off: {cut[:10]}"
    assert not overlaps, f"{len(overlaps)} overlaps: {overlaps[:10]}"


# Colors as the page draws them: a computed color blended over what is behind it, and WCAG contrast ratios
COLOR_JS = r"""
  const parse = (c) => { let m = /rgba?\(([^)]+)\)/.exec(c || '');
    if (m) { const p = m[1].split(/[\s,\/]+/).filter(Boolean).map(parseFloat); return {r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1}; }
    m = /color\(srgb\s+([^)]+)\)/.exec(c || ''); if (!m) return null;
    const q = m[1].split(/[\s\/]+/).filter(Boolean).map((s) => s === 'none' ? 0 : parseFloat(s));
    return {r: q[0] * 255, g: q[1] * 255, b: q[2] * 255, a: q.length > 3 ? q[3] : 1}; };
  const lum = ({r, g, b}) => { const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b); };
  const blend = (fg, bg) => ({r: fg.r * fg.a + bg.r * (1 - fg.a), g: fg.g * fg.a + bg.g * (1 - fg.a), b: fg.b * fg.a + bg.b * (1 - fg.a), a: 1});
  const bgOf = (el) => { const chain = []; for (let e = el; e; e = e.parentElement) chain.push(e);
    let bg = {r: 255, g: 255, b: 255, a: 1};
    for (const e of chain.reverse()) { const c = parse(getComputedStyle(e).backgroundColor); if (c && c.a > 0) bg = blend(c, bg); }
    return bg; };
  const ratio = (a, b) => { const x = lum(a), y = lum(b); return +((Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05)).toFixed(2); };
  const hex = (c) => '#' + [c.r, c.g, c.b].map((v) => Math.round(v).toString(16).padStart(2, '0')).join('');
"""

# The selected tab of a group and one that is not: the bar under the selected one (its ::after), measured against the
# group's track and the tab's own fill, and the weight of both labels
TAB_CUE_JS = "(sel) => {" + COLOR_JS + r"""
  const tabs = Array.from(document.querySelectorAll(sel)).filter((t) => t.getClientRects().length);
  const on = tabs.find((t) => t.classList.contains('active') || t.getAttribute('aria-selected') === 'true');
  const off = tabs.find((t) => t !== on);
  if (!on || !off) return {missing: sel, tabs: tabs.length};
  const bar = getComputedStyle(on, '::after'), offBar = getComputedStyle(off, '::after');
  const drawn = (s) => s.content !== 'none' && s.content !== 'normal' && s.display !== 'none' && parseFloat(s.height) > 0;
  const track = bgOf(on.parentElement), fill = bgOf(on), color = parse(bar.backgroundColor);
  const shown = color ? blend(color, fill) : null;
  return {sel, drawn: drawn(bar), offDrawn: drawn(offBar), height: parseFloat(bar.height), width: parseFloat(bar.width),
          color: shown ? hex(shown) : null, rgb: shown ? [Math.round(shown.r), Math.round(shown.g), Math.round(shown.b)] : null,
          vsTrack: shown ? ratio(shown, track) : 0, vsFill: shown ? ratio(shown, fill) : 0, track: hex(track), fill: hex(fill),
          weight: +getComputedStyle(on).fontWeight, offWeight: +getComputedStyle(off).fontWeight};
}"""

# route, the tab group (selected tab and an unselected one), wait for
TAB_GROUPS = [
    ("#/today", ".radar-tabs .tab", ".radar-tabs .tab"),
    ("#/day/2026-10-28", ".radar-asof .tab", ".radar-asof:not([hidden]) .tab"),
    ("#/library/vendors", "#main .page-header .tabs .tab", ".lib-row"),
    ("#/settings", ".set-seg[aria-label='Theme'] .tab", ".set-seg .tab.active"),
    ("#/settings", ".set-seg[aria-label='Sync mode'] .tab", ".set-seg .tab.active"),
]


def count_rgb(img, rgb):
    """Pixels of exactly this color in an image from png_pixels."""
    width, _, rows = img
    bpp = len(rows[0]) // width
    want = bytes(rgb)
    return sum(1 for row in rows for x in range(0, len(row), bpp) if row[x:x + 3] == want)


def t_selected_tab_3_to_1(hz, look=None):
    """1.4.11: the selected tab of every tab group (the Radar's grouping and its Now or As of, the Library's Vendors
    and Topics, Settings' Theme and Sync mode) shows a 2 px bar in the accent color under its label, at least 3:1
    against the group's track and against the tab itself, and a weight-600 label; tabs that are not selected have
    neither. The review measured the selected tab's fill at 1.1:1 (light) and 1.17:1 (dark) against the track. look:
    the same in a look of looks.css."""
    failed = []
    for theme in ("light", "dark"):
        for route, sel, ready in TAB_GROUPS:
            with hz.open(route, theme, settings=as_look(look)) as (page, errors, requests):
                page.wait_for_selector(ready)
                settle(page, 300)
                page.mouse.move(1, 1)
                got = page.evaluate(TAB_CUE_JS, sel)
                assert "missing" not in got, (theme, got)
                if not (got["drawn"] and got["height"] >= 2 and got["width"] >= 8 and got["vsTrack"] >= 3 and got["vsFill"] >= 3):
                    failed.append((theme, "bar", got))
                if got["offDrawn"] or got["weight"] < 600 or got["offWeight"] >= 600:
                    failed.append((theme, "only the selected tab", got))
                if got["drawn"] and got["rgb"]:
                    on, off = page.locator(f"{sel}.active").first, page.locator(f"{sel}:not(.active)").first
                    drawn_on, drawn_off = count_rgb(snap(page, on), got["rgb"]), count_rgb(snap(page, off), got["rgb"])
                    if drawn_on < 2 * (got["width"] - 4) or drawn_off:
                        failed.append((theme, sel, "pixels", drawn_on, drawn_off, got["width"]))
                clean(errors)
    assert not failed, (look, failed) if look else failed


# Every text field and select in the center column and the Radar: the edge it draws, at least 3:1 against what is
# around it and against its own fill. The note composer on a record page draws its edge on its box. The cells of the
# Settings categories table (Name, Kind, Aliases) are fields like the others and are measured at rest too.
EDGES_JS = "() => {" + COLOR_JS + r"""
  const skip = new Set(['checkbox', 'radio', 'hidden', 'range', 'color', 'file', 'button', 'submit', 'reset', 'image']);
  const desc = (e) => { let s = e.tagName.toLowerCase();
    if (typeof e.className === 'string' && e.className.trim()) s += '.' + e.className.trim().split(/\s+/).slice(0, 2).join('.');
    return s; };
  const fields = Array.from(document.querySelectorAll(
      '#main input, #main select, #main textarea, #radar input, #radar select, #radar textarea'))
    .filter((e) => !skip.has(e.type) && !e.disabled && !e.classList.contains('ed-input')
      && e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden');
  const out = [];
  for (const field of fields) {
    const box = field.closest('.rec-composer') || field;
    const outside = bgOf(box.parentElement), inside = bgOf(box), cs = getComputedStyle(box);
    let worst = null;
    for (const side of ['Top', 'Right', 'Bottom', 'Left']) {
      const w = parseFloat(cs['border' + side + 'Width']), c = parse(cs['border' + side + 'Color']);
      const style = cs['border' + side + 'Style'];
      const edge = w >= 1 && c && c.a > 0 && style !== 'none' ? blend(c, outside) : null;
      const r = edge ? Math.min(ratio(edge, outside), ratio(edge, inside)) : 0;
      if (!worst || r < worst.ratio) worst = {side, ratio: r, edge: edge ? hex(edge) : 'none', width: w};
    }
    out.push({el: desc(box), name: field.getAttribute('aria-label') || field.id || field.placeholder || '',
              ratio: worst.ratio, edge: worst.edge, side: worst.side, outside: hex(outside), inside: hex(inside)});
  }
  return out;
}"""


def t_field_edges_3_to_1(hz):
    """1.4.11: every text field and select on the twelve views (center column and Radar) has an edge of at least 3:1
    against the page around it and its own fill, in both themes (the --control-edge token), at rest: no hover, no
    focus. That includes every Name, Kind and Aliases cell of Settings, Categories, which showed an edge only on hover
    until they took the field edge too. A review measured the
    fields' edge at 1.23:1 (light) and 1.41:1 (dark), and the Radar's Add a task field at 1.18:1."""
    failed, seen = [], 0
    for theme in ("light", "dark"):
        for key, route in ROUTES:
            with hz.open(route, theme) as (page, errors, requests):
                settle(page, 500)
                blur(page)
                page.mouse.move(1, 1)
                settle(page, 200)
                got = page.evaluate(EDGES_JS)
                seen += len(got)
                failed += [(theme, key, f) for f in got if f["ratio"] < 3]
                if key == "settings":                       # every categories cell was measured, inputs and selects
                    cells = [f for f in got if f["el"].endswith(".set-cell")]
                    total = page.locator("#main .set-cats .set-cell").count()
                    tags = {f["el"].split(".")[0] for f in cells}
                    assert total >= 3 and len(cells) == total and tags == {"input", "select"}, (theme, total, cells[:3])
                clean(errors)
    assert seen >= 40, seen
    assert not failed, f"{len(failed)} field edges under 3:1: {failed[:8]}"


# Every change of the live region's text, in order (a MutationObserver on the region)
LIVE_LOG_JS = """() => { const r = document.getElementById('announcer'); window.__said = [];
  if (r) new MutationObserver(() => window.__said.push(r.textContent)).observe(r, {childList: true, characterData: true, subtree: true}); }"""


def said(page):
    return page.evaluate("window.__said")


def t_live_region_gets_toasts_and_page_names(hz):
    """4.1.3: one polite live region, #announcer, is in the page from the start (a region that appears with its text
    is often not read), visually hidden. A toast puts its text there, cleared first and set a frame later, so the same
    words twice are read twice; the toast itself is no second live region. An error toast stays an alert of its own.
    A change of page puts the new page's heading there: Alt+Right on a day, the palette to a vendor. The review found
    no live region at load."""
    index = (Path(__file__).resolve().parent.parent / "web" / "index.html").read_text(encoding="utf-8")
    assert 'id="announcer"' in index, "#announcer is not in index.html"
    with hz.open("#/today") as (page, errors, requests):
        region = page.evaluate("""() => { const r = document.getElementById('announcer'); if (!r) return null;
            const box = r.getBoundingClientRect();
            return {live: r.getAttribute('aria-live'), atomic: r.getAttribute('aria-atomic'), text: r.textContent,
                    hidden: r.classList.contains('sr-only') && box.width <= 1 && box.height <= 1, inApp: !!r.closest('#app')}; }""")
        assert region == {"live": "polite", "atomic": "true", "text": "", "hidden": True, "inApp": False}, region
        page.evaluate(LIVE_LOG_JS)
        for n in (1, 2):
            page.evaluate("async () => (await import('/static/js/ui.js')).toast('Saved.', {kind: 'success'})")
            page.wait_for_function("(n) => window.__said.filter((t) => t === 'Saved.').length === n", arg=n)
            settle(page, 100)
        assert said(page)[-3:] == ["Saved.", "", "Saved."], said(page)        # cleared, then set: read twice
        assert page.evaluate("Array.from(document.querySelectorAll('.toast'), (t) => t.getAttribute('role'))") == [None, None]
        before = said(page)
        page.evaluate("async () => (await import('/static/js/ui.js')).toast('Could not save.', {kind: 'error'})")
        page.wait_for_selector(".toast.error[role=alert]")
        settle(page, 200)
        assert said(page) == before, said(page)                               # an alert of its own, not read twice
        page.keyboard.press("Alt+ArrowRight")
        wait_hash(page, "#/day/2026-11-04")
        page.wait_for_function("document.getElementById('announcer').textContent === 'Wed, Nov 4, 2026'")
        page.keyboard.press("Control+k")
        page.keyboard.type("vali")
        page.wait_for_selector(".palette-item.active")
        page.keyboard.press("Enter")
        wait_hash(page, "#/category/1")
        page.wait_for_function("document.getElementById('announcer').textContent === 'Quillstream'")
        assert said(page)[-4:] == ["", "Wed, Nov 4, 2026", "", "Quillstream"], said(page)
        clean(errors)


SPOKEN_UNDO = "Task marked done. Undo button in Notifications, or press Ctrl+Z."
SPOKEN_OPEN = "Added Lowmoor. Open button in Notifications."
TOAST_JS = """async ([text, kind, label]) => { (await import('/static/js/ui.js')).toast(text,
  {kind, actions: [{label, onClick: () => {}}]}); }"""
TOAST_ROLES_JS = "() => Array.from(document.querySelectorAll('.toast'), (t) => [t.getAttribute('role'), t.getAttribute('aria-live')])"


def t_toast_actions_are_spoken(hz):
    """4.1.3: a toast's button sits far from the keyboard, so the live region says it is there: the toast's text, then
    its button and where it is (the Notifications region), and for Undo that Ctrl+Z does it too. The toast shows its
    text alone and is no live region itself, so each is read once. An error toast stays an alert of its own, as it
    was. The review found the buttons were no longer read."""
    with hz.open("#/today") as (page, errors, requests):
        page.wait_for_selector(".radar-row .radar-text")
        page.evaluate(LIVE_LOG_JS)
        page.locator(".radar-row .radar-text").first.focus()
        page.keyboard.press(" ")                                              # the Radar's Space: done, with Undo
        page.wait_for_selector(".toast >> text=Task marked done.")
        settle(page, 300)                                                     # the region is set a frame later
        assert [s for s in said(page) if s] == [SPOKEN_UNDO], said(page)
        assert page.locator(".toast .toast-text").all_inner_texts() == ["Task marked done."]
        assert page.locator(".toast .toast-action").all_inner_texts() == ["Undo"]
        page.evaluate(TOAST_JS, ["Added Lowmoor.", "success", "Open"])
        settle(page, 300)
        assert [s for s in said(page) if s] == [SPOKEN_UNDO, SPOKEN_OPEN], said(page)
        assert page.evaluate(TOAST_ROLES_JS) == [[None, None], [None, None]], page.evaluate(TOAST_ROLES_JS)
        before = said(page)
        page.evaluate(TOAST_JS, ["Could not save.", "error", "Try again"])
        page.wait_for_selector(".toast.error[role=alert]")
        settle(page, 200)
        assert said(page) == before, said(page)                               # read by its own alert role only
        assert page.locator(".toast.error .toast-text").inner_text() == "Could not save."
        clean(errors)


COPY_BUTTON = "#banners .banner.error .banner-actions .btn:nth-of-type(3)"
BANNER_BUTTONS_JS = "() => Array.from(document.querySelectorAll('#banners .banner.error .btn'), (b) => b.textContent)"


def t_closed_editor_banner_copy_action(hz):
    """Copy the text, on the banner of an editor whose day closed with text the server refused, is a
    button named by its words (4.1.2, 2.5.3), 24 by 24 px or more like the banner's other actions (2.5.8), the next Tab
    stop after Show and fully in view when it has focus (2.4.11). Enter copies the unsaved line, and the toast's words
    reach the live region (4.1.3)."""
    refuse = {"POST /api/days/{date}/ops": lambda req: (422, {"error": "Block body is too long"})}
    with hz.open("#/today", overrides=refuse) as (page, errors, requests):
        page.context.grant_permissions(["clipboard-read", "clipboard-write"])
        line = page.locator(".day-editor .ed-block[data-id='d1103-basis'] > .ed-row .ed-text")
        line.wait_for()
        line.click(position={"x": 4, "y": 8})
        page.wait_for_function("document.activeElement.classList.contains('ed-input')")
        page.keyboard.press("End")
        page.keyboard.type(" refused", delay=5)
        page.keyboard.press("Escape")                                         # saves at once: refused
        requests.wait_for("POST", "/api/days/2026-11-03/ops")
        step_clock(page, 120000)              # the tries 2 s and 5 s later, then none: the banner is no longer redrawn
        page.wait_for_selector("#banners .banner.error >> text=Click Try again to send it again.")
        page.keyboard.press("Alt+ArrowLeft")                                  # the day closes with its text unsaved
        wait_hash(page, "#/day/2026-11-02")
        page.wait_for_selector("#banners .banner.error >> text=Click Try again to send them again.")
        settle(page, 500)                                                     # the try at closing is answered
        page.wait_for_selector(f"{COPY_BUTTON} >> text=Copy the text")
        assert page.evaluate(BANNER_BUTTONS_JS) == ["Try again", "Show", "Copy the text"], page.evaluate(BANNER_BUTTONS_JS)
        got = ax(page, COPY_BUTTON)
        assert (got["role"], got["name"]) == ("button", "Copy the text"), got
        settle(page, 300)
        small = [f for f in page.evaluate(TARGETS_JS) if f[0].startswith("button.btn")]
        assert not small, small
        page.focus("#banners .banner.error .banner-actions .btn:nth-of-type(2)")   # Show
        page.keyboard.press("Tab")
        info = focus_info(page)
        assert (info.get("el"), info.get("name")) == ("button.btn.small", "Copy the text"), info
        assert info["inViewPts"] == 5 and info["coveredPts"] == 0, info
        page.evaluate(LIVE_LOG_JS)
        page.keyboard.press("Enter")
        page.wait_for_selector(".toast.success >> text=Copied 1 unsaved line.")
        settle(page, 300)                                                     # the region is set a frame later
        assert "Copied 1 unsaved line." in said(page), said(page)
        assert page.evaluate("navigator.clipboard.readText()") == "Basis is FTE headcount per Finance refused"
        errors.http.clear()                                                   # the refusals
        clean(errors)


HEADING_JS ="""() => { const a = document.activeElement;
  return {tag: a.tagName, text: a.innerText.replace(/\\s+/g, ' ').trim(), tabindex: a.getAttribute('tabindex'),
          inMain: !!a.closest('#main')}; }"""


def t_nav_enter_focuses_the_page_heading(hz):
    """2.4.3: Enter on a sidebar link opens the page and moves focus to its heading (the h1, focusable from script
    only), so the next Tab is the page's first control, not the rest of the sidebar, and the heading takes no Tab stop. A screen reader reads the focused heading, so
    the live region does not say it again; a redraw of the page header keeps the focus on the heading. A page that
    places focus itself keeps that (a day puts typing in its note, SPEC 13), and the live region says the page; focus
    that is not in the sidebar stays in the page (Alt+Right). The icon sidebar under 760 px does the same."""
    with hz.open("#/today") as (page, errors, requests):
        page.evaluate(LIVE_LOG_JS)
        page.focus(".nav-item[data-nav='library']")
        page.keyboard.press("Enter")
        wait_hash(page, "#/library/vendors")
        page.wait_for_function("document.activeElement.tagName === 'H1'", timeout=4000)
        assert page.evaluate(HEADING_JS) == {"tag": "H1", "text": "Library", "tabindex": "-1", "inMain": True}
        assert "Library" not in said(page), said(page)
        page.keyboard.press("Tab")
        first = focus_info(page)
        assert first.get("region") == "main", first
        page.keyboard.press("Shift+Tab")
        assert focus_info(page).get("region") == "nav", focus_info(page)      # the heading is no Tab stop
        page.focus(".nav-cat[data-category-id='1']")                           # a pinned vendor: its page loads first
        page.keyboard.press("Enter")
        wait_hash(page, "#/category/1")
        page.wait_for_function("document.activeElement.tagName === 'H1'", timeout=4000)
        assert page.evaluate(HEADING_JS)["text"] == "Quillstream"
        page.evaluate("() => { window.__oldTitle = document.activeElement; }")
        page.evaluate("async () => (await import('/static/js/state.js')).emit('tasks-changed')")   # the header redraws
        page.wait_for_function("!window.__oldTitle.isConnected", timeout=4000)
        settle(page, 100)
        assert page.evaluate(HEADING_JS) == {"tag": "H1", "text": "Quillstream", "tabindex": "-1", "inMain": True}
        page.focus(".nav-item[data-nav='today']")
        page.keyboard.press("Enter")
        wait_hash(page, "#/day/2026-11-03")
        page.wait_for_function("document.getElementById('announcer').textContent === 'Tue, Nov 3, 2026'", timeout=4000)
        got = page.evaluate(HEADING_JS)
        assert got["tag"] != "H1" and got["inMain"] and focus_info(page)["el"].startswith("div.ed-text"), got
        page.keyboard.press("Alt+ArrowRight")                                 # focus in the page: not moved to the h1
        wait_hash(page, "#/day/2026-11-04")
        page.wait_for_function("document.getElementById('announcer').textContent === 'Wed, Nov 4, 2026'", timeout=4000)
        got = page.evaluate(HEADING_JS)
        assert got["tag"] != "H1" and got["inMain"], got
        clean(errors)
    with hz.open("#/today", width=700, height=500) as (page, errors, requests):
        page.focus(".nav-item[data-nav='people']")
        page.keyboard.press("Enter")
        wait_hash(page, "#/people")
        page.wait_for_function("document.activeElement.tagName === 'H1'", timeout=4000)
        assert page.evaluate(HEADING_JS)["text"] == "People"
        clean(errors)


UNDO_IDS = ("d1103-kestrelware", "d1103-basis", "d1103-basis-copy")       # a bullet and the two plain bullets under it
BODIES_JS = """async (ids) => { const s = await import('/static/js/state.js');
  return ids.map((id) => s.state.currentEditor.blocks.get(id).body); }"""
TOAST_SEL = ".toast >> text=Made a task with 2 subtasks."


def row_text(bid):
    return f'.ed-block[data-id="{bid}"] > .ed-row .ed-text'


def ops_saved(requests):
    return [r for r in requests.find("POST", "/api/days/2026-11-03/ops") if r["status"] is not None]


def t_ctrl_z_runs_the_latest_undo(hz):
    """2.1.1 and 2.2.1: a toast's Undo is far from the keyboard, so Ctrl+Z outside a text
    field runs the newest toast's Undo, and a toast with Undo started from the keyboard stays 20 s (8 s from the
    pointer). Ctrl+Enter on a bullet with bullets under it makes them tasks; Ctrl+Z on that line puts every body back
    in one save and the toast goes. In a text field Ctrl+Z is the field's own undo, and with no toast it does nothing.
    Help lists the key."""
    from daybook import help_text
    with hz.open("#/today") as (page, errors, requests):
        page.wait_for_selector(row_text(UNDO_IDS[0]))
        before = page.evaluate(BODIES_JS, list(UNDO_IDS))
        page.focus(row_text(UNDO_IDS[0]))                                      # the line has focus, nothing is edited
        page.keyboard.press("Control+Enter")
        page.wait_for_selector(TOAST_SEL)
        assert page.evaluate(BODIES_JS, list(UNDO_IDS)) == ["[ ] " + b for b in before]
        requests.wait_for("POST", "/api/days/2026-11-03/ops", count=1)
        page.clock.fast_forward(19000)                                         # started from the keyboard: 20 s
        settle(page, 100)
        assert page.locator(TOAST_SEL).count() == 1, "the keyboard's Undo toast went before 20 s"
        page.focus(".radar-add-input")                                         # a text field: its own undo
        page.keyboard.press("Control+z")
        settle(page, 300)
        assert page.locator(TOAST_SEL).count() == 1 and len(ops_saved(requests)) == 1
        page.focus(row_text(UNDO_IDS[0]))
        page.keyboard.press("Control+z")
        page.wait_for_selector(TOAST_SEL, state="detached")
        assert page.evaluate(BODIES_JS, list(UNDO_IDS)) == before
        undo = requests.wait_for("POST", "/api/days/2026-11-03/ops", count=2)[1]
        assert {o["block"]["id"]: o["block"]["body"] for o in undo["body"]["ops"]} == dict(zip(UNDO_IDS, before)), undo["body"]
        page.keyboard.press("Control+z")                                       # no toast with Undo: nothing happens
        settle(page, 400)
        assert page.evaluate(BODIES_JS, list(UNDO_IDS)) == before and len(ops_saved(requests)) == 2
        page.focus(row_text(UNDO_IDS[0]))
        page.keyboard.press("Control+Enter")                                   # again; then the toast times out
        page.wait_for_selector(TOAST_SEL)
        page.clock.fast_forward(20500)
        page.wait_for_selector(TOAST_SEL, state="detached")
        page.focus(row_text(UNDO_IDS[0]))
        page.keyboard.press("Control+z")
        settle(page, 300)
        assert page.evaluate(BODIES_JS, list(UNDO_IDS)) == ["[ ] " + b for b in before]
        clean(errors)
    with hz.open("#/today") as (page, errors, requests):                     # from the pointer: 8 s, as before
        page.wait_for_selector(row_text(UNDO_IDS[0]))
        page.click(f'.ed-block[data-id="{UNDO_IDS[0]}"] > .ed-row > .ed-marker .ed-make')
        page.wait_for_selector(TOAST_SEL)
        page.clock.fast_forward(8500)
        page.wait_for_selector(TOAST_SEL, state="detached")
        clean(errors)
    assert [keys for keys, _ in help_text.APP_KEY_ROWS].count("Ctrl+Z") == 1, help_text.APP_KEY_ROWS


# ---------------------------------------------------------------------------
# every look keeps the same promises, day and night
# ---------------------------------------------------------------------------

# The setting's looks after Classic (app.SETTING_CHOICES["look"], through the mocks), so a new look gets its check
NEW_LOOKS = tuple(fe_mocks.LOOKS[1:])


def as_look(look):
    """open()'s settings for a look of looks.css; None is the app as it is (Classic)."""
    return {"look": look} if look else None


# Text as the page draws it, in the nav, the center column, the Radar and the overlays: its color over what is behind
# it, at 4.5:1 (3:1 for large text). Disabled controls, the words kept for screen readers and a select's own list are
# left out.
TEXT_JS = "() => {" + COLOR_JS + r"""
  const out = [], seen = new Set();
  for (const id of ['nav', 'main', 'radar', 'overlays']) {
    const root = document.getElementById(id);
    if (!root) continue;
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    while (walker.nextNode()) {
      const node = walker.currentNode, el = node.parentElement;
      if (!node.textContent.trim() || !el || seen.has(el)) continue;
      seen.add(el);
      if (el.closest('[aria-disabled="true"], :disabled, option, select, .sr-only, [hidden]')) continue;
      const box = el.getBoundingClientRect();
      if (!box.width || !box.height) continue;
      const cs = getComputedStyle(el);
      if (cs.visibility === 'hidden') continue;
      let opacity = 1;
      for (let e = el; e; e = e.parentElement) opacity *= parseFloat(getComputedStyle(e).opacity);
      if (opacity === 0) continue;
      const color = parse(cs.color), bg = bgOf(el);
      if (!color) { out.push([0, 'a color the check cannot read: ' + cs.color, id, '', '']); continue; }
      const drawn = blend({r: color.r, g: color.g, b: color.b, a: color.a * opacity}, bg);
      const size = parseFloat(cs.fontSize), bold = parseInt(cs.fontWeight, 10) >= 700;
      const need = size >= 24 || (bold && size >= 18.66) ? 3 : 4.5, got = ratio(drawn, bg);
      if (got < need) {
        out.push([got, node.textContent.trim().slice(0, 30), id + ' .' + String(el.className).trim().split(/\s+/).slice(0, 2).join('.'),
                  hex(drawn), hex(bg)]);
      }
    }
  }
  return out;
}"""

# What scrolls sideways: the nav or the Radar (never), and a box in the center column that may (a wide table's
# wrapper), which at these window sizes must not need to
SIDES_JS = """() => { const out = [];
  for (const id of ['nav', 'radar']) { const e = document.getElementById(id);
    if (e.scrollWidth - e.clientWidth > 0) out.push([id, e.scrollWidth - e.clientWidth]); }
  for (const e of document.querySelectorAll('#main *')) { const o = getComputedStyle(e).overflowX;
    if ((o === 'auto' || o === 'scroll') && e.scrollWidth - e.clientWidth > 1) {
      out.push([String(e.className || e.tagName).split(/\\s+/).slice(0, 2).join('.'), e.scrollWidth - e.clientWidth]); } }
  return out; }"""

# The note's own type on a page: the font, size and line height of each line of a day, a record or a task
NOTE_TYPE_JS = """() => Array.from(document.querySelectorAll('#main .ed-text, #main .pg-line-text, #main .entry-body'))
  .slice(0, 60).map((e) => { const cs = getComputedStyle(e); return [cs.fontFamily, cs.fontSize, cs.lineHeight].join(' | '); })"""
NOTE_VIEWS = ("today", "day-past", "task", "record", "person")
WIDE_SIZES = ((1440, 900), (1280, 800))

# A look may draw its own check boxes (Blueprint and Pixel do) and set text in capitals.
# Every check box that is not a switch: whether the look draws it (appearance none), its place (how far down it sits
# in the part that holds it, and its size; not how far in, since a look may pad a table's cells differently, as
# Blueprint and Pixel do in Settings, Categories), and what is wrong with a drawn one: a corner that is not square,
# an empty box whose edge is under 3:1
# against the page around it or its own fill, a ticked or mixed box whose fill is under 3:1 against the page or
# whose mark is under 3:1 on the fill, a ticked box with no mark, a mark on an empty box. A box that cannot be
# changed is left out of the ratios, as disabled controls are everywhere.
CHECK_BOXES_JS = "() => {" + COLOR_JS + r"""
  const out = [];
  for (const box of document.querySelectorAll('input[type="checkbox"]:not(.pg-switch)')) {
    if (!box.getClientRects().length || getComputedStyle(box).visibility === 'hidden') continue;
    const cs = getComputedStyle(box), r = box.getBoundingClientRect(), p = box.parentElement.getBoundingClientRect();
    const item = {el: (box.className || box.id || 'input') + (box.closest('#radar') ? ' in the Radar' : ''),
                  drawn: cs.appearance === 'none', problems: [],
                  place: [r.top - p.top, r.width, r.height].map((v) => +v.toFixed(1))};
    if (item.drawn) {
      const outside = bgOf(box.parentElement);
      const paint = (c, under) => { const q = parse(c); return q && q.a > 0 ? blend(q, under) : under; };
      const fill = paint(cs.backgroundColor, outside), edge = paint(cs.borderTopColor, outside);
      const on = box.checked || box.indeterminate;
      const mark = getComputedStyle(box, '::before');
      const marked = mark.content !== 'none' && mark.content !== 'normal';
      if (parseFloat(cs.borderTopLeftRadius) || parseFloat(cs.borderTopWidth) < 1) {
        item.problems.push('corner ' + cs.borderTopLeftRadius + ', edge ' + cs.borderTopWidth);
      }
      if (on !== marked) item.problems.push(on ? 'ticked with no mark' : 'a mark on an empty box');
      if (!box.disabled && !on && Math.min(ratio(edge, outside), ratio(edge, fill)) < 3) {
        item.problems.push('edge ' + hex(edge) + ' on ' + hex(outside) + ' and ' + hex(fill));
      }
      if (!box.disabled && on && ratio(fill, outside) < 3) item.problems.push('fill ' + hex(fill) + ' on ' + hex(outside));
      if (!box.disabled && on && marked) {
        const ink = paint(box.indeterminate ? mark.borderBottomColor : mark.borderRightColor, fill);
        if (ratio(ink, fill) < 3) item.problems.push('mark ' + hex(ink) + ' on ' + hex(fill));
      }
    }
    out.push(item);
  }
  return out;
}"""

# Text set in capitals (text-transform) that holds one of the names given, whole: a name someone typed keeps its case.
# The label of a list of fields (dt) is left out: a renewal row's Details name the tracker's columns there, and one
# ("Buyer") starts with a word that is also a topic's name; those labels are capitals as built.
NAMES_IN_CAPITALS_JS = r"""(names) => { const out = [];
  const esc = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const tests = names.map((n) => [n, new RegExp('(^|[^A-Za-z0-9])' + esc(n) + '([^A-Za-z0-9]|$)')]);
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) { const node = walker.currentNode, el = node.parentElement;
    if (!node.textContent.trim() || !el || !el.getClientRects().length || el.closest('dt')) continue;
    if (getComputedStyle(el).textTransform === 'none') continue;
    for (const [n, re] of tests) {
      if (re.test(node.textContent)) out.push([n, node.textContent.trim().slice(0, 40), String(el.className).split(/\s+/).slice(0, 2).join('.')]);
    }
  }
  return out; }"""

# Each part that holds two or more buttons with words (.btn): how many rows its buttons and what stands beside them
# take (a row of Search's filters is two date buttons, a list and a tick box)
BUTTON_ROWS_JS = r"""() => { const out = [];
  for (const box of document.querySelectorAll('#nav *, #main *, #radar *')) {
    const buttons = Array.from(box.children).filter((k) => k.matches('.btn') && k.getClientRects().length);
    if (buttons.length < 2) continue;
    const kids = Array.from(box.children).filter((k) => !['absolute', 'fixed'].includes(getComputedStyle(k).position))
      .map((k) => k.getBoundingClientRect()).filter((r) => r.width > 0 && r.height > 0).sort((a, b) => a.top - b.top);
    let rows = 1, bottom = kids[0].bottom;
    for (const k of kids) { if (k.top >= bottom - 2) rows += 1; bottom = Math.max(bottom, k.bottom); }
    out.push([String(box.className).split(/\s+/).slice(0, 2).join('.'), buttons.length, rows]);
  }
  return out; }"""

_classic_view = {}


def layout_problems(page):
    """What does not fit: a control or a line of text cut off at the center column's edge, text that runs into other
    text or a control (the reflow probes), a window that scrolls sideways, or a nav or Radar that does."""
    got = page.evaluate(REFLOW_JS)
    found = [("cut off", *c) for c in got["cut"]] + [("overlap", *o) for o in page.evaluate(OVERLAP_JS)]
    if got["docScrollX"]:
        found.append(("the window scrolls sideways", got["docScrollX"]))
    return found + [("scrolls sideways", side, extra) for side, extra in page.evaluate(SIDES_JS)]


def at_wide_sizes(page):
    """The page at each of WIDE_SIZES in turn, the Radar open: yields the width."""
    for width, height in WIDE_SIZES:
        if (width, height) != WIDE_SIZES[0]:
            page.set_viewport_size({"width": width, "height": height})
            settle(page, 250)
        assert page.is_visible("#radar"), width
        yield width


def classic_view(hz, key, route):
    """A view in Classic, measured once a run: the note's type, the place of each check box (how far down it sits in
    the part that holds it, and its size), and the rows its buttons take at 1440x900 and 1280x800. Every look leaves
    the first two as they are and breaks no row of buttons that Classic does not break."""
    if key not in _classic_view:
        with hz.open(route) as (page, errors, requests):
            settle(page, 500)
            blur(page)
            page.mouse.move(1, 1)
            settle(page, 200)
            got = {"note": page.evaluate(NOTE_TYPE_JS), "boxes": [b["place"] for b in page.evaluate(CHECK_BOXES_JS)]}
            got["rows"] = {width: page.evaluate(BUTTON_ROWS_JS) for width in at_wide_sizes(page)}
            clean(errors)
        _classic_view[key] = got
    return _classic_view[key]


def look_views(hz, look):
    """The twelve views as a look, in both themes, at rest (no hover, no focus): every field edge at 3:1 (as
    t_field_edges_3_to_1), every target 24 by 24 px (as t_targets_24px), every line of text at 4.5:1 as drawn, the
    note in the type Classic gives it, and nothing cut off, overlapping or scrolling sideways at 1440x900 and at
    1280x800 with the Radar open. A check box the look draws itself is square with an edge, a
    fill and a mark of 3:1 or more and sits where Classic's does; no vendor's, topic's or person's name is set in
    capitals; and no row of buttons takes more rows than in Classic at either size."""
    edges, targets, text, layout, type_changes, seen = [], [], [], [], [], 0
    boxes, moved, names, rows = [], [], [], []
    for theme in ("light", "dark"):
        for key, route in ROUTES:
            classic = classic_view(hz, key, route)
            with hz.open(route, theme, settings=as_look(look)) as (page, errors, requests):
                settle(page, 500)
                blur(page)
                page.mouse.move(1, 1)
                settle(page, 200)
                assert page.evaluate("[document.documentElement.dataset.look, document.documentElement.dataset.theme]") == [look, theme]
                got = page.evaluate(EDGES_JS)
                seen += len(got)
                edges += [(theme, key, f) for f in got if f["ratio"] < 3]
                targets += [(theme, key, *f) for f in page.evaluate(TARGETS_JS)]
                text += [(theme, key, *t) for t in page.evaluate(TEXT_JS)]
                if key in NOTE_VIEWS and page.evaluate(NOTE_TYPE_JS) != classic["note"]:
                    type_changes.append((theme, key))
                found = page.evaluate(CHECK_BOXES_JS)
                boxes += [(theme, key, b["el"], b["problems"]) for b in found if b["problems"]]
                places = [b["place"] for b in found]
                if places != classic["boxes"]:
                    moved.append((theme, key, next(((b["el"], b["place"], c) for b, c in zip(found, classic["boxes"])
                                                    if b["place"] != c), (len(places), len(classic["boxes"])))))
                typed = [c["name"] for c in requests.db["categories"]] + [p["name"] for p in requests.db["people"]]
                names += [(theme, key, *n) for n in page.evaluate(NAMES_IN_CAPITALS_JS, typed)]
                for width in at_wide_sizes(page):
                    layout += [(theme, key, width, *p) for p in layout_problems(page)]
                    mine, theirs = page.evaluate(BUTTON_ROWS_JS), classic["rows"][width]
                    if [m[:2] for m in mine] != [t[:2] for t in theirs]:
                        rows.append((theme, key, width, "the rows of buttons differ", len(mine), len(theirs)))
                    rows += [(theme, key, width, m[0], f"{m[2]} rows, {t[2]} in Classic") for m, t in zip(mine, theirs) if m[2] > t[2]]
                clean(errors)
    assert seen >= 40, seen
    assert not edges, f"{look}: {len(edges)} field edges under 3:1: {edges[:6]}"
    assert not targets, f"{look}: {len(targets)} small targets: {targets[:6]}"
    assert not text, f"{look}: {len(text)} lines of text under their ratio: {text[:8]}"
    assert not type_changes, f"{look}: the note's type changed on {type_changes}"
    assert not layout, f"{look}: {len(layout)} layout problems: {layout[:8]}"
    assert not boxes, f"{look}: {len(boxes)} check boxes drawn wrong: {boxes[:6]}"
    assert not moved, f"{look}: check boxes are not where Classic has them on {len(moved)} views: {moved[:4]}"
    assert not names, f"{look}: {len(names)} names set in capitals: {names[:6]}"
    assert not rows, f"{look}: {len(rows)} rows of buttons break where Classic's do not: {rows[:6]}"


# A switch that is on, in a Windows contrast theme: the fill the page gives it (app.css: the system's Highlight)
FORCED_SWITCH_JS = """() => getComputedStyle(document.querySelector('#main input.pg-switch:checked:not(:disabled)')).backgroundColor"""
_classic_forced_switch = {}


def forced_switch(hz, look, theme):
    with hz.open("#/settings", theme, settings=as_look(look)) as (page, errors, requests):
        page.wait_for_selector("#main input.pg-switch:checked:not(:disabled)")
        page.emulate_media(forced_colors="active")
        settle(page, 200)
        got = page.evaluate(FORCED_SWITCH_JS)
        clean(errors)
    return got


# Check boxes in a Windows contrast theme, in five states: empty, ticked, mixed, and empty and ticked when they cannot
# be changed. The browser draws them itself there, in every look as in Classic: their pixels.
FORCED_BOXES_JS = """() => { const b = Array.from(document.querySelectorAll('#radar .radar-row .radar-check')).slice(0, 5);
  b[1].checked = true; b[2].indeterminate = true; b[3].disabled = true; b[4].checked = true; b[4].disabled = true;
  return b.map((box) => getComputedStyle(box).appearance); }"""
_classic_forced_boxes = {}


def forced_check_boxes(hz, look, theme):
    with hz.open("#/today", theme, settings=as_look(look)) as (page, errors, requests):
        page.wait_for_selector("#radar .radar-row .radar-check")
        page.emulate_media(forced_colors="active")
        settle(page, 200)
        drawn_by = page.evaluate(FORCED_BOXES_JS)
        assert drawn_by == ["auto"] * 5, (look, theme, drawn_by)
        boxes = page.locator("#radar .radar-row .radar-check")
        shots = [snap(page, boxes.nth(n))[2] for n in range(5)]
        clean(errors)
    return shots


def look_forced_colors(hz, look):
    """A Windows contrast theme is in charge in every look: no wash or grid stays behind the nav, the page or the
    Radar, and the shadows and rings are gone, so the system's colors and edges show as in Classic. A switch that is
    on keeps the system's Highlight, as in Classic: a look's own fill for it (Blueprint's and Pixel's accent) is a
    rule light enough for app.css's forced-colors rule to win (looks.css writes it with :where()). A check box is the
    browser's own, pixel for pixel as in Classic, also in the looks that draw theirs (Blueprint and Pixel)."""
    with hz.open("#/today", settings=as_look(look)) as (page, errors, requests):
        page.wait_for_selector(".radar-group")
        page.emulate_media(forced_colors="active")
        settle(page, 200)
        got = page.evaluate("""() => ['#nav', '#main', '#radar', '.radar-top'].map((s) => getComputedStyle(document.querySelector(s)).backgroundImage)""")
        assert got == ["none"] * 4, (look, got)
        clean(errors)
    for theme in ("light", "dark"):
        if theme not in _classic_forced_switch:
            _classic_forced_switch[theme] = forced_switch(hz, None, theme)
        got = forced_switch(hz, look, theme)
        assert got == _classic_forced_switch[theme], \
            f"{look} {theme}: a switch that is on is {got} in a contrast theme, not Classic's {_classic_forced_switch[theme]}"
        if theme not in _classic_forced_boxes:
            _classic_forced_boxes[theme] = forced_check_boxes(hz, None, theme)
        boxes = forced_check_boxes(hz, look, theme)
        differ = [n for n in range(5) if boxes[n] != _classic_forced_boxes[theme][n]]
        assert not differ, f"{look} {theme}: in a contrast theme check boxes {differ} of 5 are not drawn as in Classic"


def look_reflow_320(hz, look):
    """1.4.10 in a look: Today and Settings at 320 CSS px fit the center column as they do in Classic (the icon
    sidebar, nothing cut off, no overlap, no sideways scroll)."""
    for key, route in (("today", "#/today"), ("settings", "#/settings")):
        with hz.open(route, width=320, height=256, settings=as_look(look)) as (page, errors, requests):
            settle(page, 500)
            got = page.evaluate(REFLOW_JS)
            assert got["collapsed"] and got["nav"] == 56 and got["docScrollX"] == 0, (look, key, got["nav"], got["docScrollX"])
            overlaps = page.evaluate(OVERLAP_JS)
            assert not got["cut"] and not overlaps, (look, key, got["cut"][:6], overlaps[:6])
            clean(errors)


def look_check(look):
    def check(hz):
        t_selected_tab_3_to_1(hz, look)
        look_views(hz, look)
        t_forced_colors_states_differ(hz, look)
        look_forced_colors(hz, look)
        look_reflow_320(hz, look)
    check.__name__ = f"t_look_{look}"
    check.__doc__ = (f"The look {look}, day and night: the selected tab's bar and every field edge at 3:1, targets at 24 px, "
                     "text at 4.5:1 as drawn, the note's type as in Classic, the layout at 1440x900 and 1280x800 (no row of "
                     "buttons broken that Classic keeps whole), check boxes the look draws itself, no name in capitals, "
                     "forced colors, and Today and Settings at 320 px.")
    return check


LOOK_CHECKS = [look_check(look) for look in NEW_LOOKS]


CHECKS = [t_focus_not_obscured_settings, t_popover_closes_when_focus_leaves, t_popovers_close_on_route_change,
          t_narrow_radar_closes_when_focus_leaves, t_forced_colors_states_differ, t_targets_24px,
          t_skip_link_is_first_and_lands_in_main, t_settings_fields_describe_their_help,
          t_settings_fiscal_year_and_organization_rows, t_settings_look_row, t_label_in_name,
          t_overdue_chip_has_a_text_cue, t_sidebar_button_state_is_consistent, t_reflow_320_546_720,
          t_selected_tab_3_to_1, t_field_edges_3_to_1, t_live_region_gets_toasts_and_page_names,
          t_nav_enter_focuses_the_page_heading, t_ctrl_z_runs_the_latest_undo, t_toast_actions_are_spoken,
          t_closed_editor_banner_copy_action, *LOOK_CHECKS]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="WCAG 2.2 AA checks against the mock API")
    parser.add_argument("only", nargs="*", help="run checks whose names contain these words")
    parser.add_argument("--headed", action="store_true")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)
    chosen = [c for c in CHECKS if not args.only or any(o in c.__name__ for o in args.only)]
    failures = 0
    with Harness(headless=not args.headed) as hz:
        for check in chosen:
            started = time.monotonic()
            try:
                check(hz)
                print(f"PASS  {check.__name__[2:]:36} {time.monotonic() - started:5.1f} s")
            except Exception as exc:  # report and keep going
                failures += 1
                print(f"FAIL  {check.__name__[2:]:36} {exc!r}"[:2000])
                if args.verbose:
                    traceback.print_exc()
    print(f"{len(chosen) - failures} passed, {failures} failed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
