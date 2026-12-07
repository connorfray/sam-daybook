"""Front-end harness for SAM Daybook: headless Edge through Playwright plus a mock API. No server.

Every request from the page is intercepted:
    /                 web/index.html
    /static/<path>    web/<path>  (a missing file answers 404 and is listed as "missing", not as an error)
    /api/<path>       mock handlers from scripts/fe_mocks.py, then every scripts/fe_mocks_*.py in name
                      order (a later file's handler replaces an earlier one with the same key)
    anything else     blocked and reported as an error (the app must make no external requests)
Writes without the X-Daybook: 1 header get 403, like the real server, and count as errors.
The page clock is pinned to the mocks' "now" (Tue Nov 3, 2026, 3:42 PM) and then runs normally.

Recorded per session:
    errors     console errors, uncaught page errors, unmocked API calls, mock handler crashes,
               blocked external requests, failed requests. errors.warnings, errors.missing (static
               files not built yet), and errors.http (API answers with status >= 400) hold the rest.
    requests   every API call: {"method", "path", "query", "body", "headers", "status", "response"}

CLI (from the project root):
    .venv\\Scripts\\python.exe scripts\\fe_harness.py check today
    .venv\\Scripts\\python.exe scripts\\fe_harness.py check "#/day/2026-10-28"
    .venv\\Scripts\\python.exe scripts\\fe_harness.py check all
    .venv\\Scripts\\python.exe scripts\\fe_harness.py shot today scripts\\shots\\today.png --dark --width 1440 --height 900
    .venv\\Scripts\\python.exe scripts\\fe_harness.py check all --strict --look all
    .venv\\Scripts\\python.exe scripts\\fe_harness.py shot today scripts\\shots\\today_vivid.png --look vivid --dark
  Routes may be written "today", "/today", or "#/today" (quote anything starting with #).
  check prints console errors and a short text summary; the exit code is 1 when there are errors.
  Add --strict to also fail on missing static files, --headed to watch the browser.
  --look NAME opens the page as that look (setting look: classic, paper, vivid, editorial, blueprint, pixel); with
  check, --look all runs the routes once in each of the six. A page that is not drawn as the look asked for is
  an error.

Scripted tests:
    import sys; sys.path.insert(0, r"<this repo>\\scripts")
    from fe_harness import open_app

    with open_app("#/today", theme="dark") as (page, errors, requests):
        page.keyboard.press("Control+k")
        page.keyboard.type("vali")
        page.keyboard.press("Enter")
        requests.wait_for("GET", "/api/categories/1/record")
        saves = requests.find("POST", "/api/days/*/ops")       # * matches within the path
        assert not errors, errors

    open_app(route="#/today", theme=None, *, width=1440, height=900, now=MOCK_NOW, overrides=None,
             settings=None, files=None, headless=True, wait=True, browser=None)
        theme     None leaves the system color scheme light; "dark" or "light" emulates prefers-color-scheme
        overrides {"POST /api/days/{date}/ops": handler} for this session only
        settings  dict merged into the mock settings before load (for example {"theme": "dark"})
        files     {"/static/js/radar.js": "export function mountRadar(el) {}"} serves stub text instead of
                  the file on disk (test against a module someone else has not written yet)
        now       datetime for the page clock, or None for the real clock
        browser   reuse a Playwright Browser (see Harness below) instead of launching one
    requests.find(method, path) / last(...) / bodies(...) / wait_for(method, path, count=1, timeout=5000)
    requests.db is the session's mock data (a dict you can read or change between steps).

    Several windows of one browser (crash journal checks):
    open_window(page, route)  another page in the same context: the same mock data, localStorage, and page clock,
                              its own sessionStorage (window id); set requests.page to it before requests.wait_for
                              once the first page is closed
    crash(page)               kill the page's renderer (chrome://crash): no pagehide, no unload, no keepalive
    step_clock(page, ms)      move every window's page clock on in 1 s steps, so heartbeats stay in step
"""
from __future__ import annotations

import argparse
import fnmatch
import importlib.util
import json
import mimetypes
import re
import sys
import time
import traceback
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import parse_qsl, unquote, urlsplit

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
SCRIPTS = ROOT / "scripts"
SHOTS = SCRIPTS / "shots"
ORIGIN = "http://127.0.0.1:47391"   # never listened on: every request is answered by the harness

for _p in (str(SCRIPTS), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import fe_mocks  # noqa: E402
from fe_mocks import MOCK_NOW, MockError, MockRequest, Reply  # noqa: E402

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
}

ALL_ROUTES = [
    "#/today",
    "#/day/2026-10-28",
    "#/task/t-quillstream-form",
    "#/history",
    "#/library/vendors",
    "#/library/topics",
    "#/category/1",
    "#/people",
    "#/person/1",
    "#/recap",
    "#/search?q=quillstream",
    "#/settings",
    "#/no-such-page",
]


# ---------------------------------------------------------------------------
# Mock loading and matching
# ---------------------------------------------------------------------------

def load_mocks():
    """Handlers and seed functions from fe_mocks.py and every fe_mocks_*.py (name order)."""
    handlers: Dict[str, Callable] = dict(fe_mocks.HANDLERS)
    seeds: List[Callable] = [fe_mocks.seed]
    for path in sorted(SCRIPTS.glob("fe_mocks_*.py")):
        spec = importlib.util.spec_from_file_location(path.stem, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[path.stem] = module
        spec.loader.exec_module(module)
        extra = getattr(module, "HANDLERS", {}) or {}
        for key, fn in extra.items():
            handlers.pop(_norm_key(key), None)
            handlers[_norm_key(key)] = fn
        if callable(getattr(module, "seed", None)):
            seeds.append(module.seed)
    return handlers, seeds


def _norm_key(key: str) -> str:
    method, _, pattern = key.strip().partition(" ")
    return f"{method.upper()} {pattern.strip()}"


class MockRouter:
    def __init__(self, handlers: Dict[str, Callable]):
        self.entries = []
        for order, (key, fn) in enumerate(handlers.items()):
            method, pattern = _norm_key(key).split(" ", 1)
            parts = [p for p in pattern.strip("/").split("/")]
            literal = sum(1 for p in parts if not (p.startswith("{") and p.endswith("}")))
            self.entries.append((method, parts, literal, order, fn, key))

    def match(self, method: str, path: str):
        segs = [s for s in path.strip("/").split("/")]
        best = None
        for meth, parts, literal, order, fn, key in self.entries:
            if meth != method or len(parts) != len(segs):
                continue
            params = {}
            ok = True
            for part, seg in zip(parts, segs):
                if part.startswith("{") and part.endswith("}"):
                    params[part[1:-1]] = unquote(seg)
                elif part != seg:
                    ok = False
                    break
            if ok and (best is None or (literal, order) > (best[0], best[1])):
                best = (literal, order, fn, params, key)
        return best


# ---------------------------------------------------------------------------
# Session records
# ---------------------------------------------------------------------------

class ErrorList(list):
    """Errors (strings). Extra lists: warnings, missing (static files), http (API status >= 400)."""

    def __init__(self):
        super().__init__()
        self.warnings: List[str] = []
        self.missing: List[str] = []
        self.http: List[str] = []


class RequestLog(list):
    """API requests in order. Each entry: method, path, query, body, headers, status, response."""

    def __init__(self):
        super().__init__()
        self.page = None
        self.db: Dict[str, Any] = {}
        self.session: Optional["Session"] = None

    def find(self, method: Optional[str] = None, path: Optional[str] = None) -> List[Dict[str, Any]]:
        out = []
        for r in self:
            if method and r["method"] != method.upper():
                continue
            if path and not (r["path"] == path or ("*" in path and fnmatch.fnmatchcase(r["path"], path))):
                continue
            out.append(r)
        return out

    def last(self, method: Optional[str] = None, path: Optional[str] = None) -> Optional[Dict[str, Any]]:
        found = self.find(method, path)
        return found[-1] if found else None

    def bodies(self, method: Optional[str] = None, path: Optional[str] = None) -> List[Any]:
        return [r["body"] for r in self.find(method, path)]

    def wait_for(self, method: Optional[str] = None, path: Optional[str] = None, count: int = 1,
                 timeout: int = 5000) -> List[Dict[str, Any]]:
        """Let the page run until count matching requests have been answered (or raise TimeoutError)."""
        deadline = time.monotonic() + timeout / 1000
        while True:
            found = [r for r in self.find(method, path) if r["status"] is not None]
            if len(found) >= count:
                return found
            if time.monotonic() > deadline:
                raise TimeoutError(f"waited {timeout} ms for {count} x {method or '*'} {path or '*'}; saw {len(found)}")
            self.page.wait_for_timeout(50)


class Session:
    def __init__(self, overrides=None, settings=None, files=None):
        self.files = {k if k.startswith("/") else "/" + k: v for k, v in (files or {}).items()}
        handlers, seeds = load_mocks()
        for key, fn in (overrides or {}).items():
            handlers.pop(_norm_key(key), None)
            handlers[_norm_key(key)] = fn
        self.router = MockRouter(handlers)
        self.db = fe_mocks.build_db()
        for fn in seeds:
            fn(self.db)
        if settings:
            self.db["settings"].update(settings)
        self.errors = ErrorList()
        self.requests = RequestLog()
        self.requests.db = self.db
        self.requests.session = self
        self.static: List[tuple] = []
        self._missing_urls = set()
        self._http_error_urls = set()
        self._aborted_urls = set()

    # -- routing --------------------------------------------------------------
    def on_route(self, route, request):
        url = request.url
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin != ORIGIN:
            self.errors.append(f"external request blocked: {request.method} {url}")
            self._aborted_urls.add(url)
            route.abort("blockedbyclient")
            return
        path = unquote(parts.path)
        if path.startswith("/api/"):
            self._api(route, request, parts)
            return
        if path in self.files:
            data = self.files[path]
            ctype = CONTENT_TYPES.get(Path(path).suffix.lower(), "text/plain")
            self.static.append((path, 200))
            route.fulfill(status=200, body=data.encode("utf-8") if isinstance(data, str) else data,
                          headers={"Content-Type": ctype, "Cache-Control": "no-cache"})
            return
        if path in ("/", "/index.html"):
            file = WEB / "index.html"
        elif path.startswith("/static/"):
            file = (WEB / path[len("/static/"):]).resolve()
            if WEB.resolve() not in file.parents:
                file = None
        else:
            file = None
        if file is None or not file.is_file():
            self._missing_urls.add(url)
            self.errors.missing.append(path)
            self.static.append((path, 404))
            route.fulfill(status=404, body="Not found", headers={"Content-Type": "text/plain"})
            return
        ctype = CONTENT_TYPES.get(file.suffix.lower()) or mimetypes.guess_type(file.name)[0] or "application/octet-stream"
        self.static.append((path, 200))
        route.fulfill(status=200, body=file.read_bytes(), headers={"Content-Type": ctype, "Cache-Control": "no-cache"})

    def _api(self, route, request, parts):
        method = request.method.upper()
        path = unquote(parts.path)
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
        raw = request.post_data
        body: Any = None
        if raw:
            try:
                body = json.loads(raw)
            except ValueError:
                body = raw
        headers = {k.lower(): v for k, v in request.headers.items()}
        entry = {"method": method, "path": path, "query": query, "body": body, "headers": headers,
                 "status": None, "response": None}
        self.requests.append(entry)
        status, payload, text, extra = 200, None, None, {}
        if method not in ("GET", "HEAD") and headers.get("x-daybook") != "1":
            status, payload = 403, {"error": "Writes need the X-Daybook header"}
            self.errors.append(f"write without X-Daybook header: {method} {path}")
        elif headers.get("x-daybook-install") and headers["x-daybook-install"] != self.db.get("install_id"):
            # app.SecurityMiddleware: a window of another copy of the app (a check sets db["install_id"] to another)
            status, payload = fe_mocks.OTHER_COPY_STATUS, {"error": fe_mocks.OTHER_COPY}
        else:
            found = self.router.match(method, path)
            if found is None:
                status, payload = 404, {"error": f"No mock for {method} {path}"}
                self.errors.append(f"unmocked API call: {method} {path}")
            else:
                _lit, _order, fn, params, _key = found
                req = MockRequest(method, path, params, query, body, headers, self.db)
                try:
                    result = fn(req)
                    if isinstance(result, Reply):
                        status, payload, text, extra = result.status, result.json, result.text, result.headers
                    elif isinstance(result, tuple) and len(result) == 2 and isinstance(result[0], int):
                        status, payload = result
                    else:
                        payload = result
                except MockError as exc:
                    status, payload = exc.status, {"error": exc.message}
                except Exception as exc:  # a broken mock must be loud
                    traceback.print_exc()
                    status, payload = 500, {"error": "Mock handler failed"}
                    self.errors.append(f"mock handler failed: {method} {path}: {exc!r}")
        entry["status"] = status
        entry["response"] = payload if text is None else text
        if status >= 400:
            self._http_error_urls.add(request.url)
            self.errors.http.append(f"{status} {method} {path}: {payload}")
        if text is not None:
            route.fulfill(status=status, body=text, headers={"Content-Type": "text/plain", **extra})
        else:
            route.fulfill(status=status, body=json.dumps(payload),
                          headers={"Content-Type": "application/json", "Cache-Control": "no-store", **extra})

    # -- page events ------------------------------------------------------------
    def on_console(self, msg):
        kind = msg.type
        text = msg.text
        loc = msg.location or {}
        where = loc.get("url") or ""
        if kind == "error":
            if text.startswith("Failed to load resource"):
                if where in self._missing_urls or where in self._http_error_urls or where in self._aborted_urls:
                    return   # already listed under missing, http, or errors
            line = loc.get("lineNumber")
            self.errors.append(f"console error: {text}" + (f" ({where}:{line})" if where else ""))
        elif kind == "warning":
            self.errors.warnings.append(text)

    def on_page_error(self, err):
        stack = getattr(err, "stack", None) or ""
        self.errors.append(f"page error: {err}" + (f"\n{stack}" if stack and str(err) not in stack[:200] else ""))

    def on_request_failed(self, request):
        if request.url in self._aborted_urls or request.url in self._missing_urls:
            return   # blocked on purpose, or a 404 for a file that is not built yet (listed under missing)
        failure = request.failure or ""
        if "ERR_ABORTED" in str(failure) and request.resource_type in ("fetch", "xhr"):
            self.errors.warnings.append(f"request aborted: {request.method} {request.url}")
            return
        self.errors.append(f"request failed: {request.method} {request.url} {failure}")


def normalize_route(route: str) -> str:
    r = (route or "").strip()
    if not r:
        return "#/today"
    if r.startswith("#"):
        return r if r.startswith("#/") else "#/" + r[1:]
    return "#/" + r.lstrip("/")


def wait_ready(page, errors, timeout=8000):
    try:
        page.wait_for_function("document.documentElement.dataset.booted !== undefined", timeout=timeout)
    except Exception:
        errors.append(f"app did not finish booting within {timeout} ms")
    try:
        page.wait_for_load_state("networkidle", timeout=timeout)
    except Exception:
        errors.warnings.append("network did not go idle")
    page.wait_for_timeout(120)


def open_window(page, route: str = "#/today", wait: bool = True):
    """Another window of the same browser as page: the same mock server, localStorage, and page clock, its own
    sessionStorage (so its own window id). Its console errors and failed requests go to the same session."""
    session = page.harness
    other = page.context.new_page()
    other.on("console", session.on_console)
    other.on("pageerror", session.on_page_error)
    other.on("requestfailed", session.on_request_failed)
    other.harness = session
    other.goto(f"{ORIGIN}/{normalize_route(route)}", wait_until="domcontentloaded")
    if wait:
        wait_ready(other, session.errors)
    return other


def crash(page) -> None:
    """Kill a window's renderer the way a crash does: no pagehide, no unload, no keepalive flush. The crashed
    page is closed (the page clock cannot move while a crashed page is open). chrome://crash is used because
    CDP Page.crash takes the Playwright driver connection down with it."""
    session = getattr(page, "harness", None)
    try:
        page.goto("chrome://crash", timeout=5000)
    except Exception:
        pass                                  # the navigation never finishes: the renderer is gone
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            page.evaluate("1")
        except Exception:
            break                             # crashed: evaluations fail from now on
        time.sleep(0.05)
    else:
        raise RuntimeError("the page did not crash")
    try:
        page.close()
    except Exception:
        pass
    if session is not None:                   # the crash navigation itself is not an app error
        session.errors[:] = [e for e in session.errors if "chrome://crash" not in e]


def step_clock(page, ms: int, step: int = 1000) -> None:
    """Advance the page clock of every window in the context in small steps, so windows stay in step (their
    heartbeats in localStorage are seen by the others as they would be in real time)."""
    left = int(ms)
    while left > 0:
        n = min(step, left)
        page.clock.fast_forward(n)
        left -= n
        page.wait_for_timeout(10)


class Harness:
    """One Playwright browser for several sessions: with Harness() as hz: with hz.open("#/today") as (...):"""

    def __init__(self, headless=True):
        self.headless = headless
        self._pw = None
        self.browser = None

    def __enter__(self):
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        self.browser = self._pw.chromium.launch(channel="msedge", headless=self.headless)
        return self

    def __exit__(self, *exc):
        try:
            if self.browser:
                self.browser.close()
        finally:
            if self._pw:
                self._pw.stop()

    def open(self, route="#/today", theme=None, **kw):
        return open_app(route, theme, browser=self.browser, **kw)


@contextmanager
def open_app(route: str = "#/today", theme: Optional[str] = None, *, width: int = 1440, height: int = 900,
             now=MOCK_NOW, overrides: Optional[Dict[str, Callable]] = None, settings: Optional[Dict[str, Any]] = None,
             files: Optional[Dict[str, Any]] = None, headless: bool = True, wait: bool = True, browser=None):
    """Open the app at a hash route; yields (page, errors, requests). See the module docstring."""
    pw = None
    own_browser = browser is None
    if own_browser:
        from playwright.sync_api import sync_playwright
        pw = sync_playwright().start()
        browser = pw.chromium.launch(channel="msedge", headless=headless)
    context = None
    try:
        session = Session(overrides=overrides, settings=settings, files=files)
        context = browser.new_context(
            viewport={"width": width, "height": height},
            color_scheme=theme if theme in ("dark", "light") else "light",
            device_scale_factor=1,
            locale="en-US",
        )
        if now is not None:
            context.clock.install(time=now)
        context.route("**/*", session.on_route)
        page = context.new_page()
        page.on("console", session.on_console)
        page.on("pageerror", session.on_page_error)
        page.on("requestfailed", session.on_request_failed)
        session.requests.page = page
        page.harness = session
        page.goto(f"{ORIGIN}/{normalize_route(route)}", wait_until="domcontentloaded")
        if wait:
            wait_ready(page, session.errors)
        yield page, session.errors, session.requests
    finally:
        if context is not None:
            try:
                context.close()
            except Exception:
                pass
        if own_browser:
            try:
                browser.close()
            finally:
                if pw:
                    pw.stop()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

SUMMARY_JS = """() => {
  const text = (sel, n) => {
    const el = document.querySelector(sel);
    return el ? el.innerText.replace(/\\s+/g, ' ').trim().slice(0, n) : null;
  };
  return {
    hash: location.hash,
    title: document.title,
    theme: document.documentElement.dataset.theme || null,
    look: document.documentElement.dataset.look || 'classic',
    booted: document.documentElement.dataset.booted || null,
    nav: text('#nav', 400),
    main: text('#main', 600),
    radar: text('#radar', 300),
    overlays: text('#overlays', 200),
  };
}"""


def look_settings(look):
    """open_app's settings for --look: none for Classic, the app with no look chosen."""
    return {"look": look} if look and look != "classic" else None


def summarize(page, errors, requests, strict=False, look=None) -> int:
    info = page.evaluate(SUMMARY_JS)
    print(f"Route:   {info['hash']}   title: {info['title']}   theme: {info['theme']}   look: {info['look']}   "
          f"booted: {info['booted']}")
    if info["look"] != (look or "classic"):
        errors.append(f"the page is drawn as {info['look']}, not {look or 'classic'}")
    for key in ("nav", "main", "radar", "overlays"):
        if info[key]:
            print(f"{key.capitalize() + ':':8} {info[key]}")
    calls = ", ".join(f"{r['method']} {r['path']} {r['status']}" for r in requests)
    print(f"API:     {calls or 'none'}")
    if errors.missing:
        print(f"Missing (not built yet): {', '.join(sorted(set(errors.missing)))}")
    if errors.http:
        print("HTTP errors from mocks:")
        for line in errors.http:
            print(f"  {line}")
    if errors.warnings:
        print("Warnings:")
        for line in errors.warnings:
            print(f"  {line}")
    failed = list(errors) + ([f"missing file: {m}" for m in sorted(set(errors.missing))] if strict else [])
    if failed:
        print(f"ERRORS ({len(failed)}):")
        for line in failed:
            print(f"  {line}")
        return 1
    print("Errors:  none")
    return 0


def cmd_check(args) -> int:
    routes = ALL_ROUTES if args.route == "all" else [args.route]
    looks = list(fe_mocks.LOOKS) if args.look == "all" else [args.look]
    status = 0
    with Harness(headless=not args.headed) as hz:
        for look in looks:
            for r in routes:
                if len(routes) > 1 or len(looks) > 1:
                    print("=" * 100)
                with hz.open(r, args.theme, width=args.width, height=args.height,
                             settings=look_settings(look)) as (page, errors, requests):
                    status |= summarize(page, errors, requests, strict=args.strict, look=look)
    return status


def cmd_shot(args) -> int:
    out = Path(args.out)
    if not out.is_absolute():
        out = Path.cwd() / out
    out.parent.mkdir(parents=True, exist_ok=True)
    theme = "dark" if args.dark else args.theme
    with open_app(args.route, theme, width=args.width, height=args.height, headless=not args.headed,
                  settings=look_settings(args.look)) as (page, errors, requests):
        page.screenshot(path=str(out))
        print(f"Saved {out}")
        return summarize(page, errors, requests, strict=args.strict, look=args.look)


# ---------------------------------------------------------------------------
# Shell self-test (fe-shell modules: nav, palette, ui overlays, router, keys, theme, look, fmt)
# ---------------------------------------------------------------------------

def _import(page, module, expr):
    """Evaluate expr with m bound to /static/js/<module>."""
    return page.evaluate(f"async () => {{ const m = await import('/static/js/{module}'); return ({expr}); }}")


def _hash(page):
    return page.evaluate("location.hash")


def _wait_hash(page, value, timeout=3000):
    page.wait_for_function("h => location.hash === h", arg=value, timeout=timeout)


def _shot(page, name):
    """Screenshot into scripts/shots after entry animations settle."""
    page.wait_for_timeout(300)
    page.screenshot(path=str(SHOTS / name))


def _clean(errors):
    assert not list(errors), "\n".join(errors)


def t_fmt_parity(hz):
    from daybook import dates
    cases = ["2026-11-03", "2026-01-01", "2026-12-31", "2027-02-28", "2024-02-29", "2026-07-01", "2026-06-30",
             "2026-11-03T15:42:00.123456", "2026-11-03T00:05:00", "2026-11-03T12:00:00", "2026-11-03T23:59:59",
             "2026-11-03 09:07", "bad", "", None, "2026-02-30", "1999-12-31"]
    # the fiscal year's first month: none given and a value that is not 1 to 12 count as January, as
    # dates.fy_start_month does; 7 and 10 are two others
    months = [None, 1, 7, 10, 12, 0, 13, "7"]
    with hz.open("#/today") as (page, errors, requests):
        got = page.evaluate("""async ([cases, months]) => { const u = await import('/static/js/util.js');
            return cases.map(c => [u.fmt.date(c), u.fmt.monthDay(c), u.fmt.dateShort(c), u.fmt.weekdayDate(c),
                                    u.fmt.time(c), u.fmt.dateTime(c),
                                    ...months.map((m) => (m === null ? u.fmt.fyQuarter(c) : u.fmt.fyQuarter(c, m)))]); }""",
                            [cases, months])
        for c, js in zip(cases, got):
            ok_date = dates.parse_iso(c) is not None
            py = [dates.fmt_date(c), dates.fmt_month_day(c), dates.fmt_date_short(c), dates.fmt_weekday_date(c),
                  dates.fmt_time(c), dates.fmt_datetime(c)]
            py += [dates.fy_quarter(c, m) if ok_date else "" for m in months]
            assert js == py, f"{c!r}: js {js} != py {py}"
        quarters = page.evaluate("""async () => { const u = await import('/static/js/util.js');
            return [u.fmt.fyQuarter('2026-11-03', 7), u.fmt.fyQuarter('2026-11-03', 1), u.fmt.fyQuarter('2026-11-03')]; }""")
        assert quarters == ["FY27 Q2", "FY26 Q4", "FY26 Q4"], quarters
        math = page.evaluate("""async () => { const u = await import('/static/js/util.js');
            return [u.addDays('2026-11-03', -7), u.addDays('2026-12-31', 1), u.addDays('2026-03-07', 2),
                    u.daysBetween('2026-10-28', '2026-11-03'), u.daysBetween('2026-11-03', '2026-03-01'),
                    u.weekStart('2026-11-03'), u.weekStart('2026-11-08'), u.weekStart('2026-11-09')]; }""")
        assert math == ["2026-10-27", "2027-01-01", "2026-03-09", 6, -247, "2026-11-02", "2026-11-02", "2026-11-09"], math
        _clean(errors)


def t_state_and_api(hz):
    with hz.open("#/today") as (page, errors, requests):
        got = page.evaluate("""async () => { const s = await import('/static/js/state.js');
            const id = (c) => c ? c.id : null;
            return [id(s.resolveCategory('quillstream')), id(s.resolveCategory('Osprey')), id(s.resolveCategory("Quillstream's")),
                    id(s.resolveCategory('CLAUDE  enterprise rollout')), id(s.resolveCategory('Nope')),
                    s.resolveCategoryToken("Quillstream's").suffix, s.catById('3').name, id(s.resolvePerson('Priya Raman')),
                    s.personById(10).name, s.state.today, 'fyQuarter' in s.state,
                    s.state.settings.fiscal_year_start_month, s.state.profile]; }""")
        # the day header counts its quarter from the setting (views/day.js), so the state keeps no quarter of its own
        #; the bootstrap still answers fy_quarter
        assert got == [1, 1, 1, 11, None, "'s", "Driftline", 1, "Caleb Nwosu", "2026-11-03", False, 7, "acceptance"], got
        url = _import(page, "api.js", "m.apiUrl('library', {kind: 'vendor', include_hidden: false, q: '', x: null, e: [1, 2]})")
        assert url == "/api/library?kind=vendor&include_hidden=0&e=1&e=2", url
        status = page.evaluate("""async () => { const api = await import('/static/js/api.js');
            await api.post('/api/feed/refresh', {});
            try { await api.get('/api/categories/999/record'); } catch (e) { return [e.name, e.status, e.message]; } }""")
        assert status == ["ApiError", 404, "Category not found"], status
        post = requests.last("POST", "/api/feed/refresh")
        assert post["headers"].get("x-daybook") == "1", post["headers"]
        assert re.fullmatch(r"[0-9a-f-]{36}", post["headers"].get("x-daybook-client", "")), post["headers"]
        assert "application/json" in post["headers"].get("content-type", ""), post["headers"]
        assert errors.http and "404 GET /api/categories/999/record" in errors.http[-1], errors.http
        _clean(errors)


def t_failed_write_toast(hz):
    over = {"POST /api/feed/refresh": lambda req: (500, {"error": "Feed refresh failed"})}
    with hz.open("#/today", overrides=over) as (page, errors, requests):
        res = page.evaluate("""async () => { const api = await import('/static/js/api.js');
            try { await api.post('/api/feed/refresh', {}); return 'no error'; } catch (e) { return [e.name, e.status]; } }""")
        assert res == ["ApiError", 500], res
        page.wait_for_selector(".toast.error >> text=Feed refresh failed", timeout=2000)
        page.click(".toast.error .toast-close")
        assert page.locator(".toast").count() == 0
        _clean(errors)


def t_nav_collapse(hz):
    with hz.open("#/today") as (page, errors, requests):
        assert page.get_attribute(".nav-item[data-nav='today']", "aria-current") == "page"
        page.click(".nav-collapse")
        page.wait_for_timeout(250)
        width = page.evaluate("document.getElementById('nav').getBoundingClientRect().width")
        assert abs(width - 56) < 1, width
        assert requests.last("PATCH", "/api/settings")["body"] == {"nav_collapsed": True}
        assert not page.is_visible(".nav-item[data-nav='history'] .nav-label")
        assert page.get_attribute(".nav-item[data-nav='history']", "aria-label") == "History"
        assert page.get_attribute(".nav-collapse", "aria-label") == "Collapse sidebar"     # one name; the state is pressed
        assert page.get_attribute(".nav-collapse", "aria-pressed") == "true"
        _shot(page, "nav_collapsed.png")
        page.click(".nav-item[data-nav='history']")
        _wait_hash(page, "#/history")
        page.wait_for_selector(".nav-item[data-nav='history'][aria-current='page']", timeout=3000)
        page.click(".nav-collapse")
        page.wait_for_timeout(250)
        assert abs(page.evaluate("document.getElementById('nav').getBoundingClientRect().width") - 220) < 1
        assert requests.last("PATCH", "/api/settings")["body"] == {"nav_collapsed": False}
        page.click(".nav-cat >> text=Quillstream")
        _wait_hash(page, "#/category/1")
        page.wait_for_selector(".nav-cat[data-category-id='1'][aria-current='page']", timeout=3000)
        assert page.get_attribute(".nav-item[data-nav='library']", "aria-current") is None
        _clean(errors)
    with hz.open("#/today", settings={"nav_collapsed": True}) as (page, errors, requests):
        assert abs(page.evaluate("document.getElementById('nav').getBoundingClientRect().width") - 56) < 1
        _clean(errors)


def t_palette(hz):
    with hz.open("#/today") as (page, errors, requests):
        page.keyboard.press("Control+k")
        page.wait_for_selector(".palette-input")
        assert page.evaluate("document.activeElement.classList.contains('palette-input')")
        empty_labels = page.locator(".palette-item-label").all_inner_texts()
        assert empty_labels[:3] == ["Today", "Recap", "Settings"], empty_labels
        page.keyboard.type("vali")
        page.wait_for_timeout(200)
        labels = page.locator(".palette-item-label").all_inner_texts()
        assert labels[0] == "Quillstream", labels
        page.keyboard.press("Enter")
        _wait_hash(page, "#/category/1")
        assert page.locator(".palette").count() == 0
        page.keyboard.press("Control+k")
        page.keyboard.type("talmere")
        page.wait_for_timeout(200)
        first = page.locator(".palette-item").first.inner_text()
        assert "Mossgate" in first and "alias Talmere" in first, first
        _shot(page, "palette.png")
        page.keyboard.press("Escape")
        assert page.locator(".palette").count() == 0
        page.keyboard.press("Control+k")
        page.keyboard.type("oct 28")
        requests.wait_for("GET", "/api/dates/parse")
        page.wait_for_selector(".palette-item-label >> text=Go to Wed, Oct 28, 2026")
        assert page.locator(".palette-item-label").first.inner_text() == "Go to Wed, Oct 28, 2026"
        assert page.locator(".palette-item.active .palette-item-label").inner_text() == "Go to Wed, Oct 28, 2026"
        page.keyboard.press("Enter")
        _wait_hash(page, "#/day/2026-10-28")
        page.keyboard.press("Control+k")
        page.keyboard.type("yesterday")
        page.keyboard.press("Enter")          # before the lookup answers: Enter waits for it
        _wait_hash(page, "#/day/2026-11-02")
        page.keyboard.press("Control+k")
        page.keyboard.type("caleb")
        page.wait_for_timeout(200)
        assert page.locator(".palette-item-label").first.inner_text() == "Caleb Nwosu"
        page.keyboard.press("ArrowDown")
        page.keyboard.press("ArrowUp")
        page.keyboard.press("Enter")
        _wait_hash(page, "#/person/10")
        page.keyboard.press("Control+k")
        page.keyboard.type("PO-1234")
        page.wait_for_timeout(250)
        labels = page.locator(".palette-item-label").all_inner_texts()
        idx = labels.index('Search for "PO-1234"')
        for _ in range(idx - labels.index(labels[0])):
            page.keyboard.press("ArrowDown")
        page.keyboard.press("Enter")
        _wait_hash(page, "#/search?q=PO-1234")
        page.keyboard.press("Control+k")
        page.keyboard.press("Control+k")
        assert page.locator(".palette").count() == 0
        _clean(errors)


def t_theme(hz):
    with hz.open("#/today") as (page, errors, requests):
        assert page.evaluate("document.documentElement.dataset.theme") == "light"
        page.emulate_media(color_scheme="dark")
        page.wait_for_function("document.documentElement.dataset.theme === 'dark'", timeout=2000)
        bg = page.evaluate("getComputedStyle(document.querySelector('.main')).backgroundColor")
        assert bg == "rgb(30, 41, 59)", bg
        _import(page, "state.js", "m.saveSetting('theme', 'light')")
        page.wait_for_function("document.documentElement.dataset.theme === 'light'", timeout=2000)
        assert requests.last("PATCH", "/api/settings")["body"] == {"theme": "light"}
        _import(page, "state.js", "m.saveSetting('theme', 'system')")
        page.wait_for_function("document.documentElement.dataset.theme === 'dark'", timeout=2000)
        _clean(errors)
    with hz.open("#/today", settings={"theme": "dark"}) as (page, errors, requests):
        assert page.evaluate("document.documentElement.dataset.theme") == "dark"
        assert page.evaluate("getComputedStyle(document.body).color") == "rgb(226, 232, 240)"
        _clean(errors)


LOOK_JS = "document.documentElement.getAttribute('data-look')"
BODY_COLORS_JS = "[getComputedStyle(document.body).backgroundColor, getComputedStyle(document.body).color]"
CLASSIC_BODY = {"light": ["rgb(248, 250, 252)", "rgb(15, 23, 42)"], "dark": ["rgb(15, 23, 42)", "rgb(226, 232, 240)"]}
LOOK_CACHED_JS = "localStorage.getItem('daybook.look')"
THEME_AND_LOOK_JS = "[document.documentElement.dataset.theme || null, document.documentElement.dataset.look || null]"


def look_colors(look, theme):
    """[--bg, --text] of a look as web/css/looks.css has them for a theme, in the browser's words (rgb(r, g, b))."""
    text = (WEB / "css" / "looks.css").read_text(encoding="utf-8")
    selector = f'[data-look="{look}"]' + ('[data-theme="dark"]' if theme == "dark" else "") + " {"
    block = text[text.index("\n" + selector):]
    block = block[:block.index("}")]
    out = []
    for name in ("bg", "text"):
        value = re.search(rf"--{name}: #([0-9A-Fa-f]{{6}});", block).group(1)
        out.append("rgb(%d, %d, %d)" % tuple(int(value[i:i + 2], 16) for i in (0, 2, 4)))
    return out


def hold_bootstrap(page):
    """Hold every bootstrap request of page from now on; route.fallback() on a held one lets it go on to the mocks."""
    held = []
    page.route("**/api/bootstrap", lambda route: held.append(route))
    return held


def reload_until_bootstrap(page, held):
    """Reload, and stop where main.js has run and asked for the bootstrap, which has not answered."""
    page.reload(wait_until="domcontentloaded")
    deadline = time.monotonic() + 5
    while not held:
        assert time.monotonic() < deadline, "the page did not ask for the bootstrap"
        page.wait_for_timeout(20)
    assert page.evaluate("document.documentElement.dataset.booted") is None, "the page booted with its bootstrap held"


def let_boot(page, held, errors):
    deadline = time.monotonic() + 5
    while not held:                                   # main.js may only now be asking for the bootstrap
        assert time.monotonic() < deadline, "the page did not ask for the bootstrap"
        page.wait_for_timeout(20)
    held.pop().fallback()
    wait_ready(page, errors)


def reload_until_main_js(page):
    """Reload with main.js held: the page is parsed and its style sheets are in, but no module has run. Returns a
    function that lets main.js go on to the harness, so the page boots. The route stays on the page and holds only
    this one request (taking a route off while its request is on the way lets the browser answer it instead)."""
    held = []
    page.route("**/static/js/main.js", lambda route: held.append(route) if not held else route.fallback())
    page.reload(wait_until="commit")
    deadline = time.monotonic() + 5
    while not held:
        assert time.monotonic() < deadline, "the page did not ask for main.js"
        page.wait_for_timeout(20)
    page.wait_for_function("document.body && Array.from(document.styleSheets).length >= 5", timeout=5000)
    assert page.evaluate("document.documentElement.dataset.booted") is None and len(held) == 1
    return held[0].fallback


def t_look(hz):
    """Setting look: data-look on <html> for one of the five looks of looks.css, and no attribute for
    Classic, which stays the page as it was. The page follows the setting at once (no restart) and caches it like the
    theme, so the next load has the look before the bootstrap answers. A refused save puts the saved look back. A look
    this window does not know, cached or from the server, is Classic, and a cached look never comes without a theme:
    look.js gives it one, and main.js does when look.js did not run.
    Each look draws its own ground and ink from looks.css, day and night; Classic and an unknown look keep app.css's.
    The cached look is on the page before main.js runs (js/look.js, a plain script in <head>), so the window's first
    paint already has it; with no look cached that script does nothing, and Classic starts as it always did."""
    def no_pixel(req):
        if (req.body or {}).get("look") == "pixel":
            raise MockError(400, fe_mocks.LOOK_ERROR)
        return fe_mocks.h_settings_patch(req)

    with hz.open("#/today", overrides={"PATCH /api/settings": no_pixel}) as (page, errors, requests):
        assert requests.last("GET", "/api/bootstrap")["response"]["settings"]["look"] == "classic"
        assert page.evaluate(LOOK_JS) is None and page.evaluate(LOOK_CACHED_JS) is None       # Classic: no attribute
        assert page.evaluate(BODY_COLORS_JS) == CLASSIC_BODY["light"]
        _import(page, "state.js", "m.saveSetting('look', 'vivid')")
        page.wait_for_function("document.documentElement.dataset.look === 'vivid'", timeout=2000)
        assert requests.last("PATCH", "/api/settings")["body"] == {"look": "vivid"}
        assert page.evaluate(LOOK_CACHED_JS) == "vivid"
        assert page.evaluate(THEME_AND_LOOK_JS) == ["light", "vivid"]                         # Theme is its own setting
        assert page.evaluate(BODY_COLORS_JS) == look_colors("vivid", "light")                 # drawn at once
        # the next load: the cached look is on the page while the bootstrap is still out
        held = hold_bootstrap(page)
        reload_until_bootstrap(page, held)
        assert page.evaluate(THEME_AND_LOOK_JS) == ["light", "vivid"], "no cached look before the bootstrap answers"
        assert page.evaluate(BODY_COLORS_JS) == look_colors("vivid", "light")
        let_boot(page, held, errors)
        assert page.evaluate(LOOK_JS) == "vivid"
        # before main.js itself: the first paint comes while the modules still load, and it has the look
        let_main_js_run = reload_until_main_js(page)
        assert page.evaluate(THEME_AND_LOOK_JS) == ["light", "vivid"], "no cached look before main.js runs"
        assert page.evaluate(BODY_COLORS_JS) == look_colors("vivid", "light")
        let_main_js_run()
        let_boot(page, held, errors)
        assert page.evaluate(LOOK_JS) == "vivid"
        # a refused save: the saved look comes back, on the page and in the cache
        assert _import(page, "state.js", "m.saveSetting('look', 'pixel')") is None
        page.wait_for_function("document.documentElement.dataset.look === 'vivid'", timeout=2000)
        assert page.evaluate(LOOK_CACHED_JS) == "vivid"
        assert _import(page, "state.js", "m.state.settings.look") == "vivid"
        assert [line.split(" ", 1)[0] for line in errors.http] == ["400"], errors.http
        page.click(".toast.error .toast-close")
        # a cached look this window does not know (another copy's on this port): Classic until the bootstrap answers
        page.evaluate("localStorage.setItem('daybook.look', 'neon')")
        reload_until_bootstrap(page, held)
        assert page.evaluate(LOOK_JS) is None
        let_boot(page, held, errors)
        assert page.evaluate(LOOK_JS) == "vivid" and page.evaluate(LOOK_CACHED_JS) == "vivid"
        # a cached look with no cached theme takes the system's theme, never a look without one
        page.evaluate("localStorage.removeItem('daybook.theme')")
        page.emulate_media(color_scheme="dark")
        reload_until_bootstrap(page, held)
        assert page.evaluate(THEME_AND_LOOK_JS) == ["dark", "vivid"]
        let_boot(page, held, errors)
        assert page.evaluate(THEME_AND_LOOK_JS) == ["dark", "vivid"]
        # the same when look.js did not run (served empty here): main.js itself gives the cached look its theme
        page.evaluate("localStorage.removeItem('daybook.theme')")
        page.route("**/static/js/look.js", lambda route: route.fulfill(status=200, content_type="text/javascript", body=""))
        let_main_js_run = reload_until_main_js(page)
        assert page.evaluate(THEME_AND_LOOK_JS) == [None, None], "look.js ran, so this does not check main.js"
        let_main_js_run()
        deadline = time.monotonic() + 5
        while not held:                                   # main.js has run and asked for the bootstrap
            assert time.monotonic() < deadline, "the page did not ask for the bootstrap"
            page.wait_for_timeout(20)
        assert page.evaluate(THEME_AND_LOOK_JS) == ["dark", "vivid"], "main.js gave a cached look no theme"
        let_boot(page, held, errors)
        page.unroute("**/static/js/look.js")
        page.unroute("**/api/bootstrap")
        # Classic again: the attribute and the cached look go
        _import(page, "state.js", "m.saveSetting('look', 'classic')")
        page.wait_for_function("!document.documentElement.hasAttribute('data-look')", timeout=2000)
        assert page.evaluate(LOOK_CACHED_JS) is None
        assert requests.last("PATCH", "/api/settings")["body"] == {"look": "classic"}
        assert page.evaluate(BODY_COLORS_JS) == CLASSIC_BODY["dark"]                          # the system is dark here
        let_main_js_run = reload_until_main_js(page)           # Classic starts as it did: nothing before main.js
        assert page.evaluate(THEME_AND_LOOK_JS) == [None, None]
        let_main_js_run()
        wait_ready(page, errors)
        assert page.evaluate(THEME_AND_LOOK_JS) == ["dark", None]
        _clean(errors)
    for look in fe_mocks.LOOKS[1:]:                                # each of the five, from the setting, day and night
        for theme in ("light", "dark"):
            with hz.open("#/today", theme, settings={"look": look}) as (page, errors, requests):
                assert page.evaluate(THEME_AND_LOOK_JS) == [theme, look]
                assert page.evaluate(LOOK_CACHED_JS) == look
                assert page.evaluate(BODY_COLORS_JS) == look_colors(look, theme), (look, theme)
                assert page.evaluate(BODY_COLORS_JS) != CLASSIC_BODY[theme], (look, theme)
                _clean(errors)
    with hz.open("#/today", settings={"look": "neon"}) as (page, errors, requests):      # a newer server's look
        assert page.evaluate(LOOK_JS) is None and page.evaluate(LOOK_CACHED_JS) is None
        assert page.evaluate(BODY_COLORS_JS) == CLASSIC_BODY["light"]
        _clean(errors)


FONT = '"Segoe UI Variable", "Segoe UI", system-ui, sans-serif'
MONO = '"Cascadia Mono", Consolas, monospace'
# What a look's shape and type come to on the page (the component gallery, the nav and the Radar; day theme)
SHAPE_JS = """() => {
  const cs = (sel, prop) => { const el = document.querySelector(sel); return el ? getComputedStyle(el)[prop] : 'no ' + sel; };
  const type = (sel) => [cs(sel, 'fontFamily'), cs(sel, 'fontSize'), cs(sel, 'textTransform'), cs(sel, 'letterSpacing')];
  return {
    corners: [cs('#main .btn:not(.small)', 'borderTopLeftRadius'), cs('#main .btn.small', 'borderTopLeftRadius'),
              cs('#main .input', 'borderTopLeftRadius'), cs('#main .chip', 'borderTopLeftRadius'),
              cs('#main .badge', 'borderTopLeftRadius'), cs('#radar .radar-group', 'borderTopLeftRadius')],
    dot: cs('#main .dot', 'borderTopLeftRadius'),
    title: type('#main .page-title'), brand: type('#nav .nav-brand'),
    label: type('#main .section-title'), th: type('#main .table th'), navLabel: type('#nav .nav-group-title'),
    words: type('#main .btn:not(.small)'), smallWords: type('#main .btn.small'),
    cardHead: type('#radar .radar-group:not(.is-category) .radar-group-title'),
    check: cs('#main input[type="checkbox"]', 'appearance'),
    card: cs('#radar .radar-group', 'boxShadow'),
    cardTop: cs('#radar .radar-group', 'borderTopColor') === cs('#radar .radar-group', 'borderLeftColor') ? 'as its sides' : cs('#radar .radar-group', 'borderTopColor'),
    ink: getComputedStyle(document.body).color,
    button: cs('#main .btn:not(.small):not(.primary):not(.ghost)', 'boxShadow'), field: cs('#main .input', 'boxShadow'),
    fade: cs('#main .btn', 'transitionDuration').split(',')[0].trim(),
    images: [cs('#nav', 'backgroundImage'), cs('#main', 'backgroundImage'), cs('#radar', 'backgroundImage')]
      .map((v) => v === 'none' ? 'none' : v.includes('radial-gradient') ? 'wash' : v.includes('linear-gradient') ? 'grid' : v),
  }; }"""
# Today: the note's own type, and the day's header (its title, a date, with the height of its line, and its quarter)
NOTE_TYPE_JS = """() => { const cs = (sel) => getComputedStyle(document.querySelector(sel));
  const note = (sel) => [cs(sel).fontFamily, cs(sel).fontSize, cs(sel).lineHeight, cs(sel).letterSpacing, cs(sel).textTransform];
  const type = (sel) => [cs(sel).fontFamily, cs(sel).fontSize, cs(sel).textTransform, cs(sel).letterSpacing];
  return {line: note('#main .ed-block:not(.kind-heading) > .ed-row .ed-text'),
          heading: note('#main .ed-block.kind-heading > .ed-row .ed-text'),
          day: type('.day-title'), quarter: type('.day-fy'),
          dayLine: document.querySelector('.day-title').getBoundingClientRect().height}; }"""
# A record's page: its name and a renewal row's title (names someone typed), the composer's Add button, and the
# rings of the composer, of the field inside it and of Add
RECORD_JS = """() => { const cs = (sel, prop) => getComputedStyle(document.querySelector(sel))[prop];
  const type = (sel) => [cs(sel, 'fontFamily'), cs(sel, 'fontSize'), cs(sel, 'textTransform'), cs(sel, 'letterSpacing')];
  return {name: type('#main .rec-title'), row: type('#main .rec-feed-title'), add: type('.rec-composer .btn'),
          rings: ['.rec-composer', '.rec-composer .rec-composer-input', '.rec-composer .btn'].map((sel) => cs(sel, 'boxShadow'))}; }"""
PLAIN_LABEL = [FONT, "13px", "none", "normal"]
PLAIN_TITLE = [FONT, "24px", "none", "-0.24px"]
CLASSIC_SHAPE = {"corners": ["8px", "6px", "8px", "6px", "999px", "8px"], "dot": "50%", "title": PLAIN_TITLE,
                 "brand": [FONT, "15px", "none", "normal"],
                 "label": PLAIN_LABEL, "th": PLAIN_LABEL, "navLabel": [FONT, "12px", "none", "normal"],
                 "words": [FONT, "14px", "none", "normal"], "smallWords": PLAIN_LABEL, "cardHead": PLAIN_LABEL,
                 "check": "auto", "card": "none",
                 "cardTop": "as its sides", "button": "none", "field": "none", "fade": "0.14s",
                 "images": ["none", "none", "none"],
                 # Today's header and a record's page
                 "day": PLAIN_TITLE, "quarter": PLAIN_LABEL, "name": PLAIN_TITLE, "row": [FONT, "14px", "none", "normal"],
                 "add": [FONT, "14px", "none", "normal"]}
MONO_LABEL = [MONO, "11.5px", "uppercase", "0.69px"]
MONO_TITLE = [MONO, "22px", "uppercase", "0.88px"]          # a heading in capitals: nine tenths of 24 px, 0.04em
# Blueprint and Pixel. Headings in monospace, in
# capitals where the words are the app's own or a date (title, brand, day) and in their own case where they are a
# name someone typed (name, row: a record's name and a renewal row's title); buttons with words (words, smallWords,
# add), the card heads the app names (cardHead) and a day's quarter in the small-label type; check boxes of their own
SQUARE = {"corners": ["0px"] * 6, "label": MONO_LABEL, "th": MONO_LABEL, "navLabel": [MONO, "12px", "uppercase", "0.72px"],
          "title": MONO_TITLE, "brand": [MONO, "14px", "uppercase", "0.56px"], "day": MONO_TITLE,
          "name": [MONO, "24px", "none", "-0.24px"], "row": [MONO, "14px", "none", "normal"],
          "words": MONO_LABEL, "smallWords": MONO_LABEL, "add": MONO_LABEL, "cardHead": MONO_LABEL, "quarter": MONO_LABEL,
          "check": "none"}
LOOK_SHAPES = {
    "classic": {},
    "paper": {},                                                  # colors only
    "vivid": {"corners": ["12px", "8px", "12px", "8px", "999px", "12px"], "images": ["wash", "wash", "wash"]},
    "editorial": {"corners": ["2px"] * 6, "label": [FONT, "13px", "none", "0.52px"], "th": [FONT, "13px", "none", "0.52px"],
                  "navLabel": [FONT, "12px", "none", "0.48px"]},
    "blueprint": {**SQUARE, "images": ["grid", "none", "grid"]},
    "pixel": {**SQUARE, "fade": "0s"},
}

# The checks below read a look's own colors on the page: a token as the browser draws it (rgb(r, g, b))
TOKEN_JS = """(name) => { const probe = document.createElement('i'); probe.style.color = 'var(--' + name + ')';
  document.body.append(probe); const color = getComputedStyle(probe).color; probe.remove(); return color; }"""
TYPE_OF_JS = """(sel) => { const el = document.querySelector(sel); if (!el) return 'no ' + sel; const cs = getComputedStyle(el);
  return [cs.fontFamily, cs.fontSize, cs.textTransform, cs.letterSpacing]; }"""
# A Save button that cannot be pressed yet (Settings, the first group: aria-disabled until a field changes)
SAVE_OFF = "#set-paths .set-group-actions .btn.primary[aria-disabled='true']"
SAVE_OFF_JS = """(sel) => { const cs = getComputedStyle(document.querySelector(sel));
  return {opacity: cs.opacity, ground: cs.backgroundColor, words: cs.color, edge: cs.borderTopColor, shadow: cs.boxShadow}; }"""
# By task: the ground of a task row with no card (the mocks' tasks have none listed under them, so every row is one),
# and what is behind the panel
BY_TASK_JS = """() => ({
  row: getComputedStyle(document.querySelector('.radar-outline > .radar-node:not(:has(> .radar-sub))')).backgroundColor,
  panel: getComputedStyle(document.getElementById('radar')).backgroundImage.includes('linear-gradient') ? 'grid' : 'plain'})"""
NO_GROUND = "rgba(0, 0, 0, 0)"


def type_of(page, selector):
    return page.evaluate(TYPE_OF_JS, selector)


def square_look_checks(hz, look):
    """Blueprint and Pixel. A name someone typed keeps its case wherever a heading or a button holds
    one: a person's page, a task's title, a recap group, a category's card on the Radar (as built), the Remap and
    Overwrite dialogs, Link a row to, and Clear with a person's name; the app's own words beside them are capitals.
    At night a Save that cannot be pressed is quiet at full strength (by day it is faded, as built), and in Pixel it
    stands on no hard shadow in either theme. In Blueprint a By task row with no card has the page's plain ground,
    with the grid still behind the panel."""
    def own_case(size, spacing="normal"):
        return [MONO, size, "none", spacing]

    def capitals(size, spacing):
        return [MONO, size, "uppercase", spacing]

    with hz.open("#/person/1", settings={"look": look}) as (page, errors, requests):
        page.wait_for_selector(".per-header .page-title")
        assert type_of(page, ".per-header .page-title") == own_case("24px", "-0.24px"), type_of(page, ".per-header .page-title")
        _clean(errors)
    with hz.open("#/task/t-quillstream-form", settings={"look": look}) as (page, errors, requests):
        page.wait_for_selector(".task-title")
        assert type_of(page, ".task-title") == own_case("22px"), type_of(page, ".task-title")
        assert type_of(page, ".task-actions .btn") == [MONO, "11.5px", "uppercase", "normal"]    # a long row: no spacing
        page.click(".task-actions button >> text=Waiting on")
        page.wait_for_selector(".people-pop .popover-foot .btn")
        assert page.evaluate("document.querySelector('.people-pop .popover-foot .btn').textContent") == "Clear Caleb Nwosu"
        assert type_of(page, ".people-pop .popover-foot .btn") == [MONO, "11.5px", "none", "0.69px"]
        assert type_of(page, ".people-pop .popover-title") == capitals("13px", "0.52px")          # Waiting on
        _clean(errors)
    with hz.open("#/recap", settings={"look": look}) as (page, errors, requests):
        page.wait_for_selector(".recap-group-name")
        assert type_of(page, ".recap-group-name") == own_case("14px"), type_of(page, ".recap-group-name")
        assert type_of(page, "#main .page-title") == MONO_TITLE and type_of(page, ".recap-date") == MONO_LABEL
        _clean(errors)
    with hz.open("#/category/1", settings={"look": look, "radar_mode": "category"}) as (page, errors, requests):
        page.wait_for_selector(".radar-group.is-category .radar-group-link")
        assert type_of(page, ".radar-group.is-category .radar-group-title") == PLAIN_LABEL       # a category's name: as built
        page.click("[data-fk='link-row']")
        page.wait_for_selector(".rec-link-pop .popover-title")
        assert page.evaluate("document.querySelector('.rec-link-pop .popover-title').textContent") == "Link a row to Quillstream"
        assert type_of(page, ".rec-link-pop .popover-title") == own_case("14px")
        page.keyboard.press("Escape")
        page.click("[data-fk='more']")
        page.click(".menu-item >> text=Remap folder")
        page.wait_for_selector(".modal #remap-path")
        assert page.evaluate("document.querySelector('.modal-title').textContent") == "Remap Quillstream"
        assert type_of(page, ".modal-title") == own_case("16px"), type_of(page, ".modal-title")
        assert type_of(page, ".modal-actions .btn.primary") == MONO_LABEL                         # its button: Remap
        _clean(errors)
    with hz.open("#/category/2", settings={"look": look}) as (page, errors, requests):
        page.locator(".rec-banner button", has_text="Overwrite with app version").click()
        page.wait_for_selector(".modal.modal-confirm .modal-title")
        assert page.evaluate("document.querySelector('.modal-title').textContent").startswith("Overwrite ")
        assert type_of(page, ".modal-title") == own_case("16px"), type_of(page, ".modal-title")
        _clean(errors)
    with hz.open("#/people", settings={"look": look}) as (page, errors, requests):
        page.click("button:has-text('Add person')")
        page.wait_for_selector(".modal .modal-actions .btn")
        assert type_of(page, ".modal-title") == capitals("14px", "0.56px"), type_of(page, ".modal-title")   # Add person
        _clean(errors)
    for theme in ("light", "dark"):
        with hz.open("#/settings", theme, settings={"look": look}) as (page, errors, requests):
            page.wait_for_selector(SAVE_OFF)
            page.mouse.move(1, 1)
            got = page.evaluate(SAVE_OFF_JS, SAVE_OFF)
            if theme == "dark":
                want = [page.evaluate(TOKEN_JS, name) for name in ("surface-2", "muted", "border")]
                assert [got["opacity"], got["ground"], got["words"], got["edge"]] == ["1", *want], (look, got, want)
            else:
                assert got["opacity"] == "0.5" and got["ground"] == page.evaluate(TOKEN_JS, "accent-strong"), (look, got)
            if look == "pixel":
                assert "0px 0px 0px 1px" in got["shadow"] and "2px 2px" not in got["shadow"], got["shadow"]
            else:
                assert got["shadow"] == "none", got["shadow"]
            _clean(errors)
    with hz.open("#/today", settings={"look": look, "radar_mode": "task"}) as (page, errors, requests):
        page.wait_for_selector(".radar-outline > .radar-node .radar-row")
        got = page.evaluate(BY_TASK_JS)
        want = ({"row": page.evaluate(TOKEN_JS, "bg"), "panel": "grid"} if look == "blueprint"
                else {"row": NO_GROUND, "panel": "plain"})
        assert got == want, (look, got, want)
        _clean(errors)


def t_look_shapes(hz):
    """Each look's shape and type on the page: Classic and Paper as the app was; Vivid 12 px corners, 8 px
    for small parts, a soft shadow under cards and its wash behind the nav, the page and the Radar; Editorial serif
    headings, 2 px corners, an ink rule on top of each card and letter-spaced small labels; Blueprint and Pixel square
    corners with round dots, Blueprint with its grid on the nav and the Radar only, Pixel with rings and hard shadows
    and no transitions. Blueprint and Pixel also set headings, buttons and small
    labels in monospace, in capitals where the words are the app's own or a date, while a name someone typed keeps
    its case (LOOK_SHAPES: title, brand and day; name and row; words, smallWords and add), and draw their own check
    boxes; a heading in capitals keeps the line it had, so a day's title is as tall in every look. In every look the
    note keeps its font, 15 px and its line height. Pixel's ring goes around a record's note composer once: the field
    inside it has no edge of its own, and Add stands on no hard shadow there."""
    classic_heading = None
    for look in fe_mocks.LOOKS:
        want = {**CLASSIC_SHAPE, **LOOK_SHAPES[look]}
        settings = {"look": look} if look != "classic" else None
        with hz.open("#/today", settings=settings, height=1100) as (page, errors, requests):
            note = page.evaluate(NOTE_TYPE_JS)
            assert note["line"] == [FONT, "15px", "23.25px", "normal", "none"], (look, note)
            classic_heading = classic_heading or note["heading"]          # a heading line in a note is note text too
            assert note["heading"] == classic_heading and note["heading"][0] == FONT, (look, note)
            assert note["dayLine"] == 30, (look, note["dayLine"])         # 24 px at 1.25, also in capitals at 22 px
            page.evaluate(GALLERY_JS)
            page.wait_for_selector("#main >> text=Component gallery")
            page.mouse.move(1, 1)
            got = page.evaluate(SHAPE_JS)
            got.update(day=note["day"], quarter=note["quarter"])
            ink = got.pop("ink")
            _clean(errors)
        with hz.open("#/category/1", settings=settings) as (page, errors, requests):
            page.wait_for_selector(".rec-composer .rec-composer-input")
            page.wait_for_selector(".rec-feed-title")
            page.mouse.move(1, 1)
            record = page.evaluate(RECORD_JS)
            rings = record.pop("rings")
            got.update(record)
            _clean(errors)
        if look == "editorial":
            serif = got["title"][0]
            assert serif.startswith('"Iowan Old Style"') and serif.endswith("serif"), serif
            assert got["cardTop"] == ink, (got["cardTop"], ink)
            for key in ("title", "brand", "day", "name", "row"):          # its headings: the serif, nothing else changed
                assert got[key][0] == serif, (key, got[key])
                got[key] = [FONT, *got[key][1:]]
            got["cardTop"] = "as its sides"
        if look == "vivid":
            assert got["card"] != "none" and "inset" not in got["card"], got["card"]
            got["card"] = "none"
        if look == "pixel":
            assert "3px 3px 0px 1px" in got["card"] and "0px 0px 0px 1px" in got["card"], got["card"]
            assert "2px 2px 0px 1px" in got["button"] and "0px 0px 0px 1px" in got["field"], (got["button"], got["field"])
            got.update(card="none", button="none", field="none")
            # one ring around the composer, none on the field inside it, and Add with its edge but no hard shadow
            assert "0px 0px 0px 1px" in rings[0] and rings[1] == "none", rings
            assert "0px 0px 0px 1px" in rings[2] and "2px 2px" not in rings[2], rings
        else:
            assert rings == ["none"] * 3, (look, rings)
        assert got == want, (look, {k: (got[k], want[k]) for k in want if got[k] != want[k]})
        if want["title"] == MONO_TITLE:
            square_look_checks(hz, look)


def t_overlays(hz):
    with hz.open("#/today") as (page, errors, requests):
        page.evaluate("""async () => { const ui = await import('/static/js/ui.js');
            const b = document.createElement('button'); b.id = 'pop-anchor'; b.textContent = 'Anchor';
            Object.assign(b.style, {position: 'fixed', right: '4px', bottom: '6px', zIndex: 1}); document.body.append(b);
            b.focus(); window.__pop = ui.popover(b, 'Hello from a popover'); }""")
        pop = page.locator(".popover >> text=Hello from a popover")
        pop.wait_for()
        box = page.locator(".popover").bounding_box()
        anchor = page.locator("#pop-anchor").bounding_box()
        assert box["x"] >= 8 and box["x"] + box["width"] <= 1440 - 8, box
        assert box["y"] + box["height"] <= anchor["y"], (box, anchor)    # flipped above: no room below
        page.keyboard.press("Escape")
        assert page.locator(".popover").count() == 0
        assert page.evaluate("document.activeElement.id") == "pop-anchor"
        page.evaluate("""async () => { const ui = await import('/static/js/ui.js'); const b = document.getElementById('pop-anchor');
            Object.assign(b.style, {right: 'auto', bottom: 'auto', left: '300px', top: '200px'});
            b.onclick = () => ui.popover(b, 'Below'); }""")
        page.click("#pop-anchor")
        box = page.locator(".popover").bounding_box()
        anchor = page.locator("#pop-anchor").bounding_box()
        assert abs(box["x"] - anchor["x"]) < 1 and box["y"] >= anchor["y"] + anchor["height"], (box, anchor)
        page.click("#pop-anchor")   # same anchor: toggles closed
        assert page.locator(".popover").count() == 0
        # toasts
        page.evaluate("""async () => { const ui = await import('/static/js/ui.js'); window.__acted = false;
            ui.toast('Copied as plain text', {kind: 'success'});
            ui.toast('Task dropped', {actions: [{label: 'Undo', onClick: () => { window.__acted = true; }}]}); }""")
        page.wait_for_selector(".toast >> text=Copied as plain text")
        _shot(page, "toasts.png")
        page.click(".toast-action >> text=Undo")
        assert page.evaluate("window.__acted") is True
        # banner
        page.evaluate("""async () => { const ui = await import('/static/js/ui.js');
            ui.banner('conflict', {kind: 'warn', text: 'Another window changed 2 blocks. Your text is kept as a conflicting copy.',
                                   actions: [{label: 'Show me', onClick: () => { window.__banner = 1; }}]}); }""")
        page.wait_for_selector("#banners .banner.warn")
        page.click("#banners .banner .btn >> text=Show me")
        assert page.evaluate("window.__banner") == 1
        _import(page, "ui.js", "m.clearBanner('conflict')")
        assert page.locator("#banners .banner").count() == 0
        # menu with keyboard
        more = page.locator(".nav-foot .icon-btn[aria-label='More']")
        more.click()
        page.wait_for_selector(".menu .menu-item")
        assert page.evaluate("document.activeElement.textContent").startswith("Command palette")
        page.keyboard.press("ArrowDown")
        assert page.evaluate("document.activeElement.textContent") == "Help and shortcuts"
        page.keyboard.press("Escape")
        assert page.locator(".menu").count() == 0
        assert page.evaluate("document.activeElement.getAttribute('aria-label')") == "More"
        # modal from the menu, Tab trap, Escape returns focus
        more.click()
        page.click(".menu-item >> text=Help and shortcuts")
        page.wait_for_selector(".modal[role=dialog] >> text=Help and shortcuts")
        _shot(page, "modal_shortcuts.png")
        for _ in range(3):
            page.keyboard.press("Tab")
            assert page.evaluate("!!document.activeElement.closest('.modal')")
        page.keyboard.press("Escape")
        assert page.locator(".modal").count() == 0
        assert page.evaluate("document.activeElement.getAttribute('aria-label')") == "More"
        # Escape closes only the topmost overlay
        page.evaluate("""async () => { const ui = await import('/static/js/ui.js');
            const inner = document.createElement('button'); inner.id = 'inner'; inner.textContent = 'Open menu';
            ui.popover(document.getElementById('pop-anchor'), inner);
            ui.menu(inner, [{label: 'One'}, {label: 'Two'}]); }""")
        assert page.locator(".popover").count() == 2
        page.keyboard.press("Escape")
        assert page.locator(".popover").count() == 1 and page.locator(".menu").count() == 0
        assert page.evaluate("document.activeElement.id") == "inner"
        page.keyboard.press("Escape")
        assert page.locator(".popover").count() == 0
        # confirm
        res = page.evaluate("""async () => { const ui = await import('/static/js/ui.js');
            const p = ui.confirm('Drop this task?', {okLabel: 'Drop', danger: true});
            setTimeout(() => document.querySelector('.modal .btn.danger').click(), 50); return await p; }""")
        assert res is True
        res = page.evaluate("""async () => { const ui = await import('/static/js/ui.js');
            const p = ui.confirm('Drop this task?');
            setTimeout(() => document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true})), 50);
            return await p; }""")
        assert res is False
        # date picker
        page.evaluate("""async () => { const ui = await import('/static/js/ui.js');
            ui.datePicker(document.getElementById('pop-anchor'), {value: '2026-11-16', allowClear: true,
                onPick: (iso) => { window.__picked = iso; }}); }""")
        page.wait_for_selector(".datepicker")
        assert page.evaluate("document.activeElement.getAttribute('aria-label')") == "Mon, Nov 16, 2026"
        _shot(page, "datepicker.png")
        page.keyboard.press("ArrowRight")
        page.keyboard.press("ArrowDown")
        page.keyboard.press("PageDown")
        assert page.evaluate("document.activeElement.getAttribute('aria-label')") == "Thu, Dec 24, 2026"
        page.keyboard.press("Enter")
        assert page.evaluate("window.__picked") == "2026-12-24"
        assert page.locator(".datepicker").count() == 0
        assert page.evaluate("document.activeElement.id") == "pop-anchor"
        _clean(errors)


def t_sync_popover(hz):
    with hz.open("#/today", theme="dark") as (page, errors, requests):
        assert page.inner_text(".nav-sync") == "2 errors, 3 paused"
        page.click(".nav-sync")
        page.wait_for_selector(".sync-pop .sync-event")
        requests.wait_for("GET", "/api/sync/status", count=2)
        page.wait_for_timeout(100)
        rows = page.locator(".sync-event")
        assert rows.count() == 20, rows.count()
        first = rows.first.inner_text()
        assert "3:31 PM" in first and "Quillstream" in first and "Written" in first, first
        _shot(page, "sync_popover_dark.png")
        page.keyboard.press("Escape")
        assert page.locator(".sync-pop").count() == 0
        assert page.evaluate("document.activeElement.classList.contains('nav-sync')")
        _clean(errors)
    page_labels = []
    for mode, vendors, expected in [
        ("dry_run", [{"status": "planned"}], "Dry run"),
        ("live", [{"status": "ok"}], "Sync live"),
        ("off", [{"status": "ok"}], "Sync off"),
        ("live", [{"status": "paused_edited"}, {"status": "paused_exists"}], "2 paused"),
        ("live", [{"status": "pending"}], "Syncing"),
    ]:
        def seeded(db, mode=mode, vendors=vendors):
            db["sync"]["mode"] = mode
            db["sync"]["vendors"] = [dict(category_id=i + 1, name=f"V{i}", path=None, detail=None,
                                          last_written_at=None, last_error=None, **v) for i, v in enumerate(vendors)]
        with hz.open("#/today", overrides={"GET /api/sync/status": lambda req, s=seeded: (s(req.db), fe_mocks.sync_status(req.db))[1]}) as (page, errors, requests):
            requests.wait_for("GET", "/api/sync/status")
            page.wait_for_timeout(80)
            page_labels.append(page.inner_text(".nav-sync"))
            assert page_labels[-1] == expected, (mode, vendors, page_labels[-1])
            if expected == "Dry run":
                assert page.get_attribute(".nav-sync", "title") == DRY_RUN_TITLE, page.get_attribute(".nav-sync", "title")
            _clean(errors)


def t_sync_line_hidden_without_vendors(hz):
    """No Vendors folder (sources.vendors not_set_up): the nav has no sync line, so a new install never reads Dry run;
    the More button stays. A saved folder brings the line back (the settings answer's sources), and a cleared one
    takes it away again."""
    def new_install(req):
        req.db["sync"].update(mode="dry_run", vendors=[], events=[])      # what the server answers without vendors
        return fe_mocks.h_bootstrap(req)

    over = {"GET /api/bootstrap": new_install}
    with hz.open("#/today", settings={"vendors_root": ""}, overrides=over) as (page, errors, requests):
        assert requests.last("GET", "/api/bootstrap")["response"]["sources"]["vendors"]["state"] == "not_set_up"
        requests.wait_for("GET", "/api/sync/status")
        page.wait_for_timeout(80)
        assert page.locator("#nav .nav-sync:visible").count() == 0
        nav = page.inner_text("#nav")
        assert "Dry run" not in nav and "Sync" not in nav, nav
        assert page.is_visible("#nav .nav-foot-row button[aria-label='More']")
        _import(page, "state.js", r"m.saveSetting('vendors_root', 'C:\\Vendors')")
        page.wait_for_selector("#nav .nav-sync", state="visible", timeout=2000)
        assert page.inner_text("#nav .nav-sync") == "Dry run"
        _import(page, "state.js", "m.saveSetting('vendors_root', '')")
        page.wait_for_selector("#nav .nav-sync", state="hidden", timeout=2000)
        assert page.is_visible("#nav .nav-foot-row button[aria-label='More']")
        _clean(errors)


def t_nav_shows_not_running(hz):
    """A request that cannot reach the server (here the nav's sync poll, every 30 s) puts "Not running" in the nav in
    place of the sync line. A quiet ping every 2 s looks for the server; the first answer clears it and the sync line
    comes back."""
    with hz.open("#/today") as (page, errors, requests):
        requests.wait_for("GET", "/api/sync/status")
        assert page.locator("#nav .nav-conn:visible").count() == 0
        away = []

        def gone(route):
            away.append(route.request.url)
            route.abort()
        page.route("**/api/sync/status", gone)
        page.route("**/api/ping", gone)
        page.clock.fast_forward(30000)                         # the sync poll fails
        page.wait_for_selector("#nav .nav-conn[role=status] >> text=Not running", timeout=3000)
        assert page.locator("#nav .nav-sync:visible").count() == 0, "the sync line stays while the server is away"
        assert _import(page, "api.js", "m.connection.up") is False
        deadline = time.monotonic() + 10
        while sum(u.endswith("/api/ping") for u in away) < 2:  # two pings 2 s apart, both fail
            assert time.monotonic() < deadline, away
            step_clock(page, 500, step=500)
        assert page.is_visible("#nav .nav-conn")
        page.unroute("**/api/sync/status")
        page.unroute("**/api/ping")
        page.wait_for_selector("#nav .nav-conn", state="hidden", timeout=4000)
        assert requests.last("GET", "/api/ping")["status"] == 200
        assert _import(page, "api.js", "m.connection.up") is True
        page.wait_for_selector("#nav .nav-sync:visible", timeout=2000)
        assert page.inner_text("#nav .nav-sync") == "2 errors, 3 paused"
        assert all("/api/sync/status" in e or "/api/ping" in e for e in errors), list(errors)   # the aborted ones


def t_keys(hz):
    with hz.open("#/today") as (page, errors, requests):
        assert _hash(page) == "#/day/2026-11-03"
        page.keyboard.press("Alt+ArrowLeft")
        _wait_hash(page, "#/day/2026-11-02")
        page.keyboard.press("Alt+ArrowLeft")
        _wait_hash(page, "#/day/2026-11-01")
        page.keyboard.press("Alt+ArrowRight")
        _wait_hash(page, "#/day/2026-11-02")
        page.wait_for_selector(".nav-item[data-nav='history'][aria-current='page']", timeout=3000)
        page.keyboard.press("Alt+Home")
        _wait_hash(page, "#/day/2026-11-03")
        page.wait_for_selector(".nav-item[data-nav='today'][aria-current='page']", timeout=3000)
        page.keyboard.press("Alt+ArrowLeft")      # two quick presses: both count
        page.keyboard.press("Alt+ArrowLeft")
        _wait_hash(page, "#/day/2026-11-01")
        page.keyboard.press("Alt+Home")
        _wait_hash(page, "#/day/2026-11-03")
        page.keyboard.press("Control+f")
        _wait_hash(page, "#/search")
        page.keyboard.press("Control+j")
        page.wait_for_function("document.getElementById('app').classList.contains('radar-collapsed')")
        assert requests.last("PATCH", "/api/settings")["body"] == {"radar_collapsed": True}
        assert not page.is_visible("#radar") and page.is_visible(".radar-rail")
        _shot(page, "radar_collapsed.png")
        page.click(".radar-rail .icon-btn")
        page.wait_for_function("!document.getElementById('app').classList.contains('radar-collapsed')")
        assert requests.last("PATCH", "/api/settings")["body"] == {"radar_collapsed": False}
        _import(page, "state.js", "m.toggleRadar(false)")
        page.wait_for_function("document.getElementById('app').classList.contains('radar-collapsed')")
        _clean(errors)
    with hz.open("#/today", settings={"radar_collapsed": True}) as (page, errors, requests):
        assert not page.is_visible("#radar") and page.is_visible(".radar-rail")
        _clean(errors)


# The sidebar items marked as the current page (aria-current), by data-nav or pinned category id
NAV_CURRENT = ("Array.from(document.querySelectorAll('#nav .nav-item[aria-current]'))"
               ".map(a => a.dataset.nav || 'pinned ' + a.dataset.categoryId)")


def t_nav_future_day_highlights_nothing(hz):
    """History holds the days before today, so a day after today marks no sidebar item: neither Today nor History is
    the current page there. Today and the days before it keep theirs, and when midnight makes the shown day today,
    Today takes the mark."""
    def shows(page, hash_, title, marked):
        _wait_hash(page, hash_)
        page.wait_for_selector(f".day-title >> text={title}", timeout=3000)
        try:
            page.wait_for_function(f"(want) => JSON.stringify({NAV_CURRENT}) === JSON.stringify(want)", arg=marked,
                                   timeout=3000)
        except Exception:
            pass                                                # the assert below names what is marked
        page.wait_for_timeout(150)
        got = page.evaluate(f"() => {NAV_CURRENT}")
        assert got == marked, f"{title}: the sidebar marks {got}, not {marked}"

    with hz.open("#/day/2026-11-04") as (page, errors, requests):
        shows(page, "#/day/2026-11-04", "Wed, Nov 4, 2026", [])     # today is Tue, Nov 3
        page.keyboard.press("Alt+ArrowLeft")
        shows(page, "#/day/2026-11-03", "Tue, Nov 3, 2026", ["today"])
        page.keyboard.press("Alt+ArrowLeft")
        shows(page, "#/day/2026-11-02", "Mon, Nov 2, 2026", ["history"])
        for _ in range(3):
            page.keyboard.press("Alt+ArrowRight")
        shows(page, "#/day/2026-11-05", "Thu, Nov 5, 2026", [])
        page.keyboard.press("Alt+ArrowLeft")
        shows(page, "#/day/2026-11-04", "Wed, Nov 4, 2026", [])
        page.clock.fast_forward("17:00:00")                    # Wed, Nov 4, 8:42 AM: the shown day is today now
        deadline = time.monotonic() + 3
        while _import(page, "state.js", "m.state.today") != "2026-11-04":
            assert time.monotonic() < deadline, "the midnight check did not run"
            page.wait_for_timeout(50)
        shows(page, "#/day/2026-11-04", "Wed, Nov 4, 2026", ["today"])
        _clean(errors)


def t_narrow(hz):
    with hz.open("#/today", width=1050, height=800) as (page, errors, requests):
        right = page.evaluate("document.getElementById('radar').getBoundingClientRect().left")
        assert right >= 1050 - 1 or not page.is_visible("#radar"), right
        assert page.is_visible(".radar-rail")
        page.keyboard.press("Control+j")
        page.wait_for_timeout(300)
        box = page.locator("#radar").bounding_box()
        assert box and box["x"] + box["width"] <= 1050 + 1 and box["x"] < 1050, box
        assert not requests.find("PATCH", "/api/settings")
        _shot(page, "narrow_radar_open.png")
        page.keyboard.press("Escape")
        page.wait_for_function("!document.getElementById('app').classList.contains('radar-open')")
        _clean(errors)


# A view module that is never built: every page now exists, so the missing file placeholder is
# checked on a test route whose module answers 404. It names the file in the app folder.
UNBUILT_MODULE = "/static/js/views/selftest-unbuilt.js"
UNBUILT_TEXT = ("A file is missing from the SAM Daybook folder (web\\js\\views\\selftest-unbuilt.js). "
                "Run Set up SAM Daybook again.")
# The nav sync line's title in Dry run
DRY_RUN_TITLE = "Vendor notes files: Dry run. Nothing is written until you turn on live sync in Settings."


def t_router(hz):
    with hz.open("#/today") as (page, errors, requests):
        page.evaluate("""async () => { const r = await import('/static/js/router.js'); window.__log = [];
            r.route('/selftest', async () => ({ mount(el, params, query) {
                el.append(Object.assign(document.createElement('p'), {textContent: 'selftest view ' + (query.x || '')}));
                window.__log.push('mount');
                return { beforeLeave: () => new Promise((res) => setTimeout(() => { window.__log.push('beforeLeave'); res(); }, 300)),
                         unmount: () => window.__log.push('unmount') }; } }), 'selftest');
            r.route('/blocker', async () => ({ mount(el) { el.textContent = 'blocker view';
                return { beforeLeave: async () => false }; } }), 'blocker');
            r.route('/broken', async () => ({ mount() { throw new Error('selftest mount failure'); } }), 'broken');
            r.route('/unbuilt', () => import(UNBUILT_MODULE), 'unbuilt');
            location.hash = '#/selftest?x=1'; }""".replace("UNBUILT_MODULE", repr(UNBUILT_MODULE)))
        page.wait_for_selector("#main >> text=selftest view 1")
        assert _import(page, "router.js", "m.current()") == {"name": "selftest", "params": {}, "query": {"x": "1"}}
        page.evaluate("location.hash = '#/unbuilt'")
        page.wait_for_timeout(120)
        assert page.evaluate("window.__log") == ["mount"]
        assert "selftest view" in page.inner_text("#main")      # old view stays until beforeLeave resolves
        page.wait_for_selector("#main >> text=A file is missing from the SAM Daybook folder")
        assert page.inner_text("#main .view-placeholder") == UNBUILT_TEXT, page.inner_text("#main .view-placeholder")
        assert page.evaluate("window.__log") == ["mount", "beforeLeave", "unmount"]
        assert page.locator("#main .view").count() == 1
        page.evaluate("location.hash = '#/blocker'")
        page.wait_for_selector("#main >> text=blocker view")
        page.evaluate("location.hash = '#/recap'")
        page.wait_for_timeout(200)
        assert _hash(page) == "#/blocker" and "blocker view" in page.inner_text("#main")
        assert not list(errors)
    with hz.open("#/library") as (page, errors, requests):
        assert _hash(page) == "#/library/vendors", _hash(page)
        assert _import(page, "router.js", "m.current().params") == {"tab": "vendors"}
        page.evaluate("""async () => { const r = await import('/static/js/router.js');
            r.route('/broken', async () => ({ mount() { throw new Error('selftest mount failure'); } }), 'broken');
            location.hash = '#/broken'; }""")
        page.wait_for_selector("#main >> text=This page could not load.")
        assert any("selftest mount failure" in e for e in errors), list(errors)
        errors.clear()
        page.evaluate("location.hash = ''")
        _wait_hash(page, "#/day/2026-11-03")
        _clean(errors)


def t_midnight(hz):
    with hz.open("#/today") as (page, errors, requests):
        page.evaluate("""async () => { const s = await import('/static/js/state.js'); window.__changed = [];
            s.on('today-changed', (d) => window.__changed.push(d)); }""")
        page.clock.fast_forward("08:20:00")
        page.wait_for_function("location.hash === '#/day/2026-11-04'", timeout=3000)
        assert page.evaluate("window.__changed") == [{"today": "2026-11-04", "previous": "2026-11-03"}]
        assert _import(page, "state.js", "m.state.today") == "2026-11-04"
        page.evaluate("""async () => { const s = await import('/static/js/state.js');
            s.state.currentEditor = { isTyping: () => true, flushKeepalive() {} }; }""")
        page.clock.set_system_time(datetime(2026, 11, 5, 0, 1, 0))
        page.evaluate("window.dispatchEvent(new Event('focus'))")
        page.wait_for_timeout(100)
        assert _import(page, "state.js", "m.state.today") == "2026-11-04"   # typing: wait
        _clean(errors)


def t_pagehide_flush(hz):
    with hz.open("#/today") as (page, errors, requests):
        page.evaluate("""async () => { const s = await import('/static/js/state.js'); const api = await import('/static/js/api.js');
            s.state.currentEditor = { flushKeepalive() { api.postKeepalive('/api/days/2026-11-03/ops', {ops: []}); },
                                      isTyping: () => false };
            window.dispatchEvent(new PageTransitionEvent('pagehide', {persisted: false})); }""")
        found = requests.wait_for("POST", "/api/days/2026-11-03/ops")
        assert found[0]["headers"].get("x-daybook") == "1" and found[0]["body"] == {"ops": []}, found[0]
        _clean(errors)


def t_help_dialog_lists_typing_and_radar_keys(hz):
    """More, Help and shortcuts: the dialog shows GET /api/help, the rows of daybook/help_text.py that HOW_TO_USE.md in
    the folder Claude reads shows too: what to type, the keys in a note, anywhere and on the Radar, then the
    without-Claude line and how Claude reads the notes. Light and dark; the long help scrolls inside the dialog, from the
    keyboard too, and Escape gives focus back to More."""
    from daybook import help_text
    sections = {"typing": help_text.TYPING_ROWS, "note_keys": help_text.NOTE_KEY_ROWS,
                "app_keys": help_text.APP_KEY_ROWS, "radar_keys": help_text.RADAR_KEY_ROWS}
    for theme in ("light", "dark"):
        with hz.open("#/today", theme=theme) as (page, errors, requests):
            assert page.evaluate("document.documentElement.dataset.theme") == theme
            page.click(".nav-foot .icon-btn[aria-label='More']")
            page.click(".menu-item >> text=Help and shortcuts", timeout=3000)
            dialog = page.locator(".modal[role=dialog]")
            dialog.locator(".help-section[data-help='claude']").wait_for(timeout=3000)
            assert requests.find("GET", "/api/help")
            assert dialog.locator(".modal-title").inner_text() == "Help and shortcuts"
            text = dialog.inner_text()
            for want in ("due:", "wait:", help_text.WITHOUT_CLAUDE, *help_text.CLAUDE_LINES):
                assert want in text, want
            for key, rows in sections.items():                      # every row of help_text, none added
                assert dialog.locator(f".help-section[data-help='{key}'] tbody tr").count() == len(rows), key
            radar = dialog.locator(".help-section[data-help='radar_keys']")
            assert radar.locator("table").get_attribute("aria-labelledby") == radar.locator("h3").get_attribute("id")
            caps = radar.locator(".kbd").all_inner_texts()
            assert "Space" in caps and "U" in caps, caps
            typing = dialog.locator(".help-section[data-help='typing'] code").all_inner_texts()
            assert "due:fri" in typing and "wait:[Pat Lee]" in typing, typing    # backticks become code, not text
            assert "`" not in text
            box = dialog.bounding_box()
            assert box["y"] >= 0 and box["y"] + box["height"] <= 900, box       # it fits; the help scrolls inside
            close = dialog.locator(".modal-actions .btn")
            assert page.evaluate("document.activeElement.textContent") == "Close"
            cbox = close.bounding_box()
            assert cbox["y"] + cbox["height"] <= box["y"] + box["height"], (cbox, box)   # Close stays in view
            page.keyboard.press("PageDown")
            page.wait_for_function("document.querySelector('.modal').scrollTop > 0", timeout=2000)
            _shot(page, f"help_{theme}.png")
            page.keyboard.press("Escape")
            assert page.locator(".modal").count() == 0
            assert page.evaluate("document.activeElement.getAttribute('aria-label')") == "More"
            _clean(errors)


def t_quit(hz):
    with hz.open("#/today") as (page, errors, requests):
        page.evaluate("""async () => { const s = await import('/static/js/state.js');
            window.__flushed = 0; s.state.currentEditor = { flush: async () => { window.__flushed += 1; }, isTyping: () => false }; }""")
        page.click(".nav-foot .icon-btn[aria-label='More']")
        page.click(".menu-item >> text=Quit SAM Daybook")
        requests.wait_for("POST", "/api/quit")
        page.wait_for_selector(".shell-screen >> text=SAM Daybook has stopped. You can close this window.")
        assert page.evaluate("window.__flushed") == 1
        assert page.locator("#app").count() == 0
        assert page.title() == "SAM Daybook (acceptance, stopped)", page.title()     # the mocks' profile
        _shot(page, "stopped.png")
        before = len(requests)
        page.keyboard.press("Control+k")
        page.evaluate("async () => { const api = await import('/static/js/api.js'); api.get('/api/bootstrap'); }")
        page.wait_for_timeout(300)
        assert len(requests) == before, [r["path"] for r in requests[before:]]
        _clean(errors)
    # The stopped window keeps saying which profile it was: "SAM Daybook (stopped)" only for the real one, so a
    # script that looks for "SAM Daybook (acceptance)" or the real "SAM Daybook" never takes the wrong window.
    for profile, title in (("real", "SAM Daybook (stopped)"), ("e2e", "SAM Daybook (e2e, stopped)")):
        def boot(req, profile=profile):
            return dict(fe_mocks.h_bootstrap(req), profile=profile)
        with hz.open("#/today", overrides={"GET /api/bootstrap": boot}) as (page, errors, requests):
            page.click(".nav-foot .icon-btn[aria-label='More']")
            page.click(".menu-item >> text=Quit SAM Daybook")
            requests.wait_for("POST", "/api/quit")
            page.wait_for_selector(".shell-screen")
            assert page.title() == title, (profile, page.title())
            _clean(errors)


def t_text_rules(hz):
    with hz.open("#/today") as (page, errors, requests):
        page.click(".nav-foot .icon-btn[aria-label='More']")
        page.click(".menu-item >> text=Help and shortcuts")
        page.wait_for_selector(".modal .help-section[data-help='claude']")     # the help text is checked too
        page.keyboard.press("Control+k")
        bad = page.evaluate("""() => { const em = String.fromCharCode(0x2014), en = String.fromCharCode(0x2013);
            const text = document.body.innerText + ' ' + Array.from(document.querySelectorAll('[aria-label],[title],[placeholder]'))
                .map(e => [e.getAttribute('aria-label'), e.getAttribute('title'), e.getAttribute('placeholder')].join(' ')).join(' ');
            return text.includes(em) || new RegExp('\\\\s' + en + '\\\\s').test(text) || text.includes('!'); }""")
        assert bad is False
        unlabeled = page.evaluate("""() => Array.from(document.querySelectorAll('button, a[href]'))
            .filter(b => !(b.getAttribute('aria-label') || b.textContent.trim())).map(b => b.outerHTML.slice(0, 80))""")
        assert unlabeled == [], unlabeled
        _clean(errors)


def t_harness_rules(hz):
    with hz.open("#/today") as (page, errors, requests):
        page.evaluate("""async () => {
            await fetch('/api/nothing-here').catch(() => {});
            await fetch('/api/quit', {method: 'POST'}).catch(() => {});
            await fetch('https://example.com/telemetry').catch(() => {}); }""")
        page.wait_for_timeout(150)
        joined = "\n".join(errors)
        assert "unmocked API call: GET /api/nothing-here" in joined, joined
        assert "write without X-Daybook header: POST /api/quit" in joined, joined
        assert "external request blocked: GET https://example.com/telemetry" in joined, joined


STUB_RADAR = """
import { get } from './api.js';
import { on } from './state.js';
export async function mountRadar(el) {
  const draw = async () => { const r = await get('/api/radar'); el.textContent = `Radar ${r.counts.open} open ${r.counts.overdue} late`; };
  on('tasks-changed', draw);
  await draw();
}
"""

STUB_DAY = """
import { state } from '../state.js';
export async function mount(el, params) {
  const editor = { flush: async () => { window.__flushes = (window.__flushes || 0) + 1; },
                   flushKeepalive() {}, isTyping: () => false };
  state.currentDay = params.date;
  state.currentEditor = editor;
  el.textContent = 'Day view ' + params.date;
  return { beforeLeave: () => editor.flush(), unmount() { window.__unmounts = (window.__unmounts || 0) + 1; } };
}
"""


def t_stub_modules(hz):
    files = {"/static/js/radar.js": STUB_RADAR, "/static/js/views/day.js": STUB_DAY}
    with hz.open("#/today", files=files) as (page, errors, requests):
        page.wait_for_selector("#radar >> text=Radar 15 open 3 late")
        page.wait_for_selector("#main >> text=Day view 2026-11-03")
        assert _import(page, "state.js", "m.state.currentDay") == "2026-11-03"
        page.keyboard.press("Alt+ArrowLeft")
        page.wait_for_selector("#main >> text=Day view 2026-11-02")
        assert page.evaluate("[window.__flushes, window.__unmounts]") == [1, 1]
        assert _import(page, "state.js", "m.state.currentDay") == "2026-11-02"
        page.evaluate("""async () => { const r = await import('/static/js/router.js');
            r.route('/unbuilt', () => import(UNBUILT_MODULE), 'unbuilt');
            location.hash = '#/unbuilt'; }""".replace("UNBUILT_MODULE", repr(UNBUILT_MODULE)))
        page.wait_for_selector("#main >> text=A file is missing from the SAM Daybook folder")
        assert page.inner_text("#main .view-placeholder") == UNBUILT_TEXT, page.inner_text("#main .view-placeholder")
        assert page.evaluate("[window.__flushes, window.__unmounts]") == [2, 2]
        assert _import(page, "state.js", "[m.state.currentDay, m.state.currentEditor]") == [None, None]
        assert not errors.missing or "/static/js/radar.js" not in errors.missing
        _clean(errors)
    broken = {"/static/js/radar.js": "export function mountRadar(el) { throw new Error('radar stub failure'); }"}
    with hz.open("#/today", files=broken) as (page, errors, requests):
        page.wait_for_selector("#radar >> text=Radar could not load.")
        assert any("radar stub failure" in e for e in errors), list(errors)
    syntax = {"/static/js/views/day.js": "export function mount( {"}
    with hz.open("#/today", files=syntax) as (page, errors, requests):
        page.wait_for_selector("#main >> text=This page could not load.")
        assert any("failed to load" in e for e in errors), list(errors)


GALLERY_JS = """async () => {
  const r = await import('/static/js/router.js');
  const ui = await import('/static/js/ui.js');
  const { h } = await import('/static/js/util.js');
  const s = await import('/static/js/state.js');
  r.route('/gallery', async () => ({ mount(el) {
    const cats = s.state.categories.slice(0, 10);
    const row = (...kids) => h('div', {class: 'toolbar'}, ...kids);
    el.append(h('div', {class: 'page'},
      h('div', {class: 'page-header'}, h('div', {}, h('h1', {class: 'page-title', text: 'Component gallery'}),
        h('div', {class: 'page-subtitle', text: 'Shared classes from app.css'})),
        h('div', {class: 'tabs', role: 'tablist'}, h('button', {class: 'tab active', role: 'tab', 'aria-selected': 'true', text: 'Vendors'}),
          h('button', {class: 'tab', role: 'tab', text: 'Topics'}))),
      h('section', {class: 'section'}, h('h2', {class: 'section-title', text: 'Category chips'}),
        row(...cats.map((c, i) => ui.catChip({...c, color: i})), ui.catChip('Unknown tag'))),
      h('section', {class: 'section'}, h('h2', {class: 'section-title', text: 'Chips'}),
        row(ui.dueChip('2026-10-30'), ui.dueChip('2026-11-04'), ui.dueChip('2026-11-16'), ui.dueChip('2026-10-30', {status: 'done'}),
            ui.waitChip('Priya Raman'), ui.chip('RITM0012345', {kind: 'id'}), ui.chip('Muted', {kind: 'muted'}),
            ui.chip('Private', {kind: 'private', icon: 'lock'}))),
      h('section', {class: 'section'}, h('h2', {class: 'section-title', text: 'Status'}),
        row(...['ok', 'pending', 'planned', 'paused_edited', 'error', 'folder_missing', 'off', 'none'].map((st) =>
              h('span', {class: 'meta', style: {display: 'inline-flex', alignItems: 'center', gap: '6px'}}, ui.dot(st), ui.syncLabel(st)))),
        row(h('span', {class: 'badge', text: '14'}), h('span', {class: 'badge accent', text: '3'}), h('span', {class: 'badge danger', text: '3 late'}),
            h('span', {class: 'badge warn', text: '2'}), ui.kbd('Ctrl+K'))),
      h('section', {class: 'section'}, h('h2', {class: 'section-title', text: 'Buttons and inputs'}),
        row(h('button', {class: 'btn primary', text: 'Turn on live sync'}), h('button', {class: 'btn', text: 'Open folder'}),
            h('button', {class: 'btn ghost', text: 'Cancel'}), h('button', {class: 'btn danger', text: 'Stop syncing'}),
            h('button', {class: 'btn small', text: 'Make task'}), ui.iconButton('more-horizontal', 'More')),
        row(h('input', {class: 'input', placeholder: 'Search notes', 'aria-label': 'Search notes'}),
            h('select', {class: 'select', 'aria-label': 'Sort'}, h('option', {text: 'Last activity'}), h('option', {text: 'Name'})),
            h('label', {class: 'meta', style: {display: 'inline-flex', gap: '6px', alignItems: 'center'}}, h('input', {type: 'checkbox', checked: true}), 'Open tasks only'))),
      h('section', {class: 'section'}, h('h2', {class: 'section-title', text: 'Banners'}),
        h('div', {class: 'banner info'}, ui.icon('info', {cls: 'banner-icon'}), h('div', {class: 'banner-text', text: 'Viewing Oct 28, 2026. Edits save to that day.'})),
        h('div', {class: 'banner warn', style: {marginTop: '8px'}}, ui.icon('triangle-alert', {cls: 'banner-icon'}),
          h('div', {class: 'banner-text', text: 'Kestrelware is paused: edited outside the app.'}),
          h('div', {class: 'banner-actions'}, h('button', {class: 'btn small', text: 'Open file'}), h('button', {class: 'btn small primary', text: 'Overwrite with app version'}))),
        h('div', {class: 'banner error', style: {marginTop: '8px'}}, ui.icon('circle-alert', {cls: 'banner-icon'}), h('div', {class: 'banner-text', text: 'Mossgate notes file is locked. Retrying in 10 minutes.'}))),
      h('section', {class: 'section'}, h('h2', {class: 'section-title', text: 'List and table'}),
        h('ul', {class: 'list'}, ...['Quillstream', 'Kestrelware'].map((n, i) => h('li', {}, h('a', {class: 'list-row', href: '#/category/' + (i + 1)},
          ui.catChip(s.resolveCategory(n)), h('span', {class: 'spacer'}), h('span', {class: 'meta', text: '2 open'}), ui.dot(i ? 'paused_edited' : 'ok'))))),
        h('table', {class: 'table', style: {marginTop: '8px'}}, h('thead', {}, h('tr', {}, h('th', {text: 'Name'}), h('th', {text: 'Next date'}), h('th', {class: 'num', text: 'Open'}))),
          h('tbody', {}, h('tr', {}, h('td', {text: 'Quillstream'}), h('td', {text: 'Quote expiry Nov 8'}), h('td', {class: 'num', text: '2'})),
            h('tr', {}, h('td', {text: 'Kestrelware'}), h('td', {text: 'PO cut Nov 15'}), h('td', {class: 'num', text: '3'}))))),
      h('p', {class: 'empty', text: 'No open tasks. Add one with [ ] in any note.'})));
    return {};
  }}), 'gallery');
  location.hash = '#/gallery';
}"""


def t_gallery(hz):
    for theme in ("light", "dark"):
        with hz.open("#/today", theme=theme, height=1100) as (page, errors, requests):
            page.evaluate(GALLERY_JS)
            page.wait_for_selector("#main >> text=Component gallery")
            _shot(page, f"components_{theme}.png")
            _clean(errors)


SELFTESTS = [t_fmt_parity, t_state_and_api, t_failed_write_toast, t_nav_collapse, t_palette, t_theme, t_look,
             t_look_shapes, t_overlays,
             t_sync_popover, t_sync_line_hidden_without_vendors, t_nav_shows_not_running, t_keys,
             t_nav_future_day_highlights_nothing, t_narrow, t_router,
             t_stub_modules, t_midnight,
             t_pagehide_flush, t_help_dialog_lists_typing_and_radar_keys, t_quit, t_text_rules, t_harness_rules,
             t_gallery]


def cmd_selftest(args) -> int:
    SHOTS.mkdir(parents=True, exist_ok=True)
    chosen = [t for t in SELFTESTS if not args.only or any(o in t.__name__ for o in args.only)]
    failures = 0
    with Harness(headless=not args.headed) as hz:
        for test in chosen:
            started = time.monotonic()
            try:
                test(hz)
                print(f"PASS  {test.__name__[2:]:20} {time.monotonic() - started:5.1f} s")
            except Exception as exc:  # report and keep going
                failures += 1
                print(f"FAIL  {test.__name__[2:]:20} {exc!r}")
                if args.verbose:
                    traceback.print_exc()
    print(f"{len(chosen) - failures} passed, {failures} failed")
    return 1 if failures else 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="SAM Daybook front-end harness (mock API, headless Edge).")
    sub = parser.add_subparsers(dest="cmd", required=True)
    st = sub.add_parser("selftest", help="run the shell checks (nav, palette, overlays, router, keys, theme)")
    st.add_argument("only", nargs="*", help="run tests whose names contain these words")
    st.add_argument("--headed", action="store_true")
    st.add_argument("--verbose", action="store_true")
    for name in ("check", "shot"):
        p = sub.add_parser(name)
        p.add_argument("route", help='hash route such as today, "#/day/2026-10-28", or all (check only)')
        if name == "shot":
            p.add_argument("out", help="PNG path")
            p.add_argument("--dark", action="store_true", help="emulate a dark system theme")
        p.add_argument("--theme", choices=("light", "dark"), default=None)
        p.add_argument("--look", choices=tuple(fe_mocks.LOOKS) + (("all",) if name == "check" else ()), default=None,
                       help="open the page as this look (Settings, Appearance and notes)"
                            + ("; all: each of the six in turn" if name == "check" else ""))
        p.add_argument("--width", type=int, default=1440)
        p.add_argument("--height", type=int, default=900)
        p.add_argument("--strict", action="store_true", help="also fail on missing static files")
        p.add_argument("--headed", action="store_true", help="show the browser window")
    args = parser.parse_args(argv)
    if args.cmd == "selftest":
        return cmd_selftest(args)
    return cmd_check(args) if args.cmd == "check" else cmd_shot(args)


if __name__ == "__main__":
    sys.exit(main())
