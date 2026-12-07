"""Final visual pass for SAM Daybook: every route, light and dark, at 1440x900 and 1280x800 (mock API).

Run from the project root:
    .venv\\Scripts\\python.exe scripts\\fe_final_shots.py                 every route, both themes, both sizes
    .venv\\Scripts\\python.exe scripts\\fe_final_shots.py settings recap   routes whose names contain these words
    .venv\\Scripts\\python.exe scripts\\fe_final_shots.py --scroll         also shots further down long pages

Screenshots go to scripts\\shots\\final\\<route>_<theme>_<width>x<height>.png. For each shot the page is
checked for console errors (any harness error fails the run) and for layout problems:
    overflow   a column (nav, main, radar) scrolls sideways, or an element sticks out of the window
    overlap    two controls or chips cover each other (hidden, transparent, and clipped elements are skipped)
    clipped    text cut off by a parent that hides overflow, without an ellipsis
    contrast   text below WCAG AA (4.5:1, or 3:1 for large text) in the nav, main column, radar, or overlays
The exit code is 1 when there are errors or layout problems.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fe_harness import SHOTS, Harness  # noqa: E402

FINAL = SHOTS / "final"

ROUTES = [
    ("today", "#/today"),
    ("past_day", "#/day/2026-10-28"),
    ("task", "#/task/t-quillstream-form"),
    ("history", "#/history"),
    ("library_vendors", "#/library/vendors"),
    ("library_topics", "#/library/topics"),
    ("record", "#/category/1"),
    ("record_paused", "#/category/2"),
    ("people", "#/people"),
    ("person", "#/person/10"),
    ("recap", "#/recap"),
    ("search", "#/search?q=po"),
    ("settings", "#/settings"),
]

SIZES = [(1440, 900), (1280, 800)]

LAYOUT_JS = r"""() => {
  const out = [];
  const vw = document.documentElement.clientWidth;
  const visible = (el) => {
    const s = getComputedStyle(el);
    if (s.display === 'none' || s.visibility === 'hidden' || Number(s.opacity) === 0) return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const name = (el) => {
    const cls = typeof el.className === 'string' && el.className.trim() ? '.' + el.className.trim().split(/\s+/).slice(0, 2).join('.') : '';
    const text = (el.getAttribute('aria-label') || el.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 40);
    return `${el.tagName.toLowerCase()}${cls}${text ? ' "' + text + '"' : ''}`;
  };
  // 1. columns that scroll sideways
  for (const id of ['nav', 'main', 'radar']) {
    const el = document.getElementById(id);
    if (el && visible(el) && el.scrollWidth > el.clientWidth + 1) out.push(`overflow: #${id} scrolls sideways (${el.scrollWidth} > ${el.clientWidth})`);
  }
  // 1b. tables and toolbars wider than the page's content box (tables in a scrolling wrapper are fine)
  for (const pg of document.querySelectorAll('.page')) {
    if (!visible(pg)) continue;
    const pr = pg.getBoundingClientRect();
    const right = pr.right - parseFloat(getComputedStyle(pg).paddingRight);
    for (const el of pg.querySelectorAll('table, .toolbar, .page-header')) {
      if (!visible(el) || el.closest('.set-table-wrap')) continue;
      const er = el.getBoundingClientRect();
      if (er.right > right + 1) out.push(`overflow: ${name(el)} runs past the page edge by ${Math.round(er.right - right)} px`);
    }
  }
  // 2. hidden or faded ancestors (hover-only toolbars) and clipping ancestors
  const faded = (el) => {
    for (let a = el; a && a !== document.body; a = a.parentElement) {
      const s = getComputedStyle(a);
      if (Number(s.opacity) === 0 || s.visibility === 'hidden') return true;
    }
    return false;
  };
  const clipRect = (el) => {
    let r = { left: -1e9, right: 1e9, top: -1e9, bottom: 1e9 };
    for (let a = el.parentElement; a && a !== document.body; a = a.parentElement) {
      const s = getComputedStyle(a);
      if (/(hidden|auto|scroll|clip)/.test(s.overflowX + s.overflowY)) {
        const b = a.getBoundingClientRect();
        r = { left: Math.max(r.left, b.left), right: Math.min(r.right, b.right), top: Math.max(r.top, b.top), bottom: Math.min(r.bottom, b.bottom) };
      }
    }
    return r;
  };
  const root = document.getElementById('app') || document.body;
  const ctrls = Array.from(root.querySelectorAll('button, a[href], input:not([type=hidden]), select, textarea, .chip, .badge, .dot, .kbd'))
    .filter((el) => visible(el) && !faded(el) && !el.closest('.sr-only'));
  const rects = [];
  for (const el of ctrls) {
    const c = clipRect(el);
    // Inline elements that wrap (a long link) have one box per line: compare those, not the bounding box.
    const boxes = [];
    for (const r of el.getClientRects()) {
      const vis = { left: Math.max(r.left, c.left), right: Math.min(r.right, c.right), top: Math.max(r.top, c.top), bottom: Math.min(r.bottom, c.bottom) };
      if (vis.right - vis.left >= 2 && vis.bottom - vis.top >= 2) boxes.push(vis);   // else scrolled out of its column
      if (r.right > vw + 1 && !el.closest('.set-table-wrap, .popover')) out.push(`overflow: ${name(el)} sticks out of the window (right ${Math.round(r.right)} > ${vw})`);
    }
    if (boxes.length) rects.push([el, boxes]);
  }
  // 3. controls that cover each other (not nested in one another; content scrolling under a sticky bar is fine)
  const pinned = (el) => {
    for (let a = el; a && a !== document.body; a = a.parentElement) {
      const p = getComputedStyle(a).position;
      if (p === 'sticky' || p === 'fixed') return a;
    }
    return null;
  };
  for (let i = 0; i < rects.length; i += 1) {
    const [a, la] = rects[i];
    for (let j = i + 1; j < rects.length; j += 1) {
      const [b, lb] = rects[j];
      if (a.contains(b) || b.contains(a)) continue;
      if (pinned(a) !== pinned(b)) continue;
      let worst = null;
      for (const ra of la) {
        for (const rb of lb) {
          const w = Math.min(ra.right, rb.right) - Math.max(ra.left, rb.left);
          const hgt = Math.min(ra.bottom, rb.bottom) - Math.max(ra.top, rb.top);
          if (w > 2 && hgt > 2 && (!worst || w * hgt > worst[0] * worst[1])) worst = [w, hgt];
        }
      }
      if (worst) out.push(`overlap: ${name(a)} and ${name(b)} (${Math.round(worst[0])}x${Math.round(worst[1])} px)`);
    }
  }
  // 4. text clipped without an ellipsis (leaf elements with their own text)
  for (const el of root.querySelectorAll('*')) {
    if (!visible(el) || faded(el) || el.closest('.sr-only, svg, textarea, input, select')) continue;
    const own = Array.from(el.childNodes).some((n) => n.nodeType === 3 && n.textContent.trim());
    if (!own) continue;
    const s = getComputedStyle(el);
    if (s.textOverflow === 'ellipsis' || s.overflowX === 'visible') continue;
    if (el.scrollWidth > el.clientWidth + 1 && /(hidden|clip)/.test(s.overflowX)) out.push(`clipped: ${name(el)} (${el.scrollWidth} > ${el.clientWidth})`);
  }
  return out;
}"""


# WCAG AA text contrast (4.5:1, 3:1 for large text) over the nav, main column, radar, and overlays.
# Text in hidden or disabled controls is skipped; colors are blended through every translucent layer.
CONTRAST_JS = r"""() => {
  const parse = (c) => { const m = /rgba?\(([^)]+)\)/.exec(c || ''); if (!m) return null;
    const p = m[1].split(',').map(s => parseFloat(s)); return {r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1}; };
  const lum = ({r, g, b}) => { const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b); };
  const blend = (fg, bg) => ({ r: fg.r * fg.a + bg.r * (1 - fg.a), g: fg.g * fg.a + bg.g * (1 - fg.a), b: fg.b * fg.a + bg.b * (1 - fg.a), a: 1 });
  const bgOf = (el) => { const chain = []; for (let e = el; e; e = e.parentElement) chain.push(e);
    let bg = parse(getComputedStyle(document.documentElement).backgroundColor) || {r: 255, g: 255, b: 255, a: 1};
    if (bg.a < 1) bg = {r: 255, g: 255, b: 255, a: 1};
    for (const e of chain.reverse()) { const c = parse(getComputedStyle(e).backgroundColor); if (c && c.a > 0) bg = blend(c, bg); }
    return bg; };
  const out = []; const seen = new Set();
  for (const id of ['nav', 'main', 'radar', 'overlays']) {
    const root = document.getElementById(id);
    if (!root) continue;
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    while (walker.nextNode()) {
      const tn = walker.currentNode; if (!tn.textContent.trim()) continue;
      const el = tn.parentElement; if (!el || seen.has(el)) continue; seen.add(el);
      if (el.closest('[aria-disabled="true"], :disabled, option, select, .sr-only')) continue;
      const r = el.getBoundingClientRect(); if (!r.width || !r.height) continue;
      const cs = getComputedStyle(el); if (cs.visibility === 'hidden') continue;
      let op = 1; for (let e = el; e; e = e.parentElement) op *= parseFloat(getComputedStyle(e).opacity);
      if (op === 0) continue;
      const bg = bgOf(el); let fg = parse(cs.color); fg = {...fg, a: fg.a * op};
      const fgc = blend(fg, bg); const L1 = lum(fgc), L2 = lum(bg);
      const ratio = (Math.max(L1, L2) + 0.05) / (Math.min(L1, L2) + 0.05);
      const size = parseFloat(cs.fontSize); const bold = parseInt(cs.fontWeight, 10) >= 700;
      const need = size >= 24 || (bold && size >= 18.66) ? 3 : 4.5;
      if (ratio < need) out.push(`contrast ${ratio.toFixed(2)}: "${tn.textContent.trim().slice(0, 30)}" .${String(el.className).replace(/\s+/g, '.')} ${cs.color} on rgb(${bg.r | 0},${bg.g | 0},${bg.b | 0})`);
    }
  }
  return out;
}"""


def settle(page) -> None:
    """Park the pointer in the bottom-left corner (no hover states) and let entry animations finish."""
    page.mouse.move(2, page.viewport_size["height"] - 2)
    page.wait_for_timeout(450)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Final screenshots and layout checks (mock API)")
    parser.add_argument("only", nargs="*", help="route names containing these words")
    parser.add_argument("--scroll", action="store_true", help="also shots further down pages that scroll")
    parser.add_argument("--theme", choices=("light", "dark"), help="only this theme")
    parser.add_argument("--width", type=int, help="only this window width (1440 or 1280)")
    parser.add_argument("--headed", action="store_true")
    args = parser.parse_args(argv)
    FINAL.mkdir(parents=True, exist_ok=True)
    routes = [r for r in ROUTES if not args.only or any(o in r[0] for o in args.only)]
    themes = [args.theme] if args.theme else ["light", "dark"]
    sizes = [s for s in SIZES if not args.width or s[0] == args.width]
    problems = 0
    with Harness(headless=not args.headed) as hz:
        for theme in themes:
            for width, height in sizes:
                for name, route in routes:
                    with hz.open(route, theme, width=width, height=height) as (page, errors, requests):
                        settle(page)
                        layout = page.evaluate(LAYOUT_JS) + page.evaluate(CONTRAST_JS)
                        out = FINAL / f"{name}_{theme}_{width}x{height}.png"
                        page.screenshot(path=str(out))
                        extra = []
                        if args.scroll:
                            total = page.evaluate("document.getElementById('main').scrollHeight")
                            step = height - 120
                            y, n = step, 2
                            while y < total and n <= 6:
                                page.evaluate(f"document.getElementById('main').scrollTop = {y}")
                                page.wait_for_timeout(150)
                                layout += [f"(scrolled {y}) {x}" for x in page.evaluate(LAYOUT_JS) + page.evaluate(CONTRAST_JS)]
                                shot = FINAL / "scrolled" / f"{name}_{theme}_{width}x{height}_{n}.png"
                                shot.parent.mkdir(parents=True, exist_ok=True)
                                page.screenshot(path=str(shot))
                                extra.append(shot.name)
                                y += step
                                n += 1
                        bad = list(errors)
                        status = "ok" if not bad and not layout else "PROBLEMS"
                        print(f"{status:8} {name:16} {theme:5} {width}x{height}  {out.name}" + (f"  (+{len(extra)} scrolled)" if extra else ""))
                        for line in bad:
                            print(f"         error: {line}")
                        for line in sorted(set(layout)):
                            print(f"         {line}")
                        problems += len(bad) + len(set(layout))
    print(f"{problems} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
