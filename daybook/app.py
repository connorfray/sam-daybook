"""HTTP API and static files (SPEC sections 4 and 7, CONTRACTS section 12).

create_app(ctx) builds the FastAPI app that the launcher serves on 127.0.0.1.

- Security (SecurityMiddleware): a request must be addressed to this app (Host),
  come from its own page (Origin, Sec-Fetch-Site), and every write must carry
  X-Daybook: 1. OPTIONS is refused and no response ever carries a CORS header,
  so other web pages can neither read from the app nor post to it. A window that
  names another database's install id (X-Daybook-Install) is refused with 421:
  its own server stopped, and another copy of the app now serves on its port.
- Errors: ValueError 400, LookupError 404, PermissionError 403, NameTaken 409,
  all as {"error": message}. A full, read-only or missing disk (storage_failure) is a
  503 that names the data folder and the cause; any other database error is a bug: 500.
- Handlers are thin: they read the request, call one module function, and return
  its dict. Writes pass the window id (X-Daybook-Client) to the store as client_id.
- Background work started by a request (rescan, feed refresh, mirror files) runs
  on ctx.jobs when the launcher made one, else right away (tests).
- web/ is served at /static and web/index.html at /, with Cache-Control: no-cache. The page
  served at / carries the window title of the profile (page_title): "SAM Daybook" for the
  real profile, "SAM Daybook (acceptance)" and so on for every other one.
"""
from __future__ import annotations

import errno
import html
import json
import logging
import mimetypes
import os
import re
import socket
import sqlite3
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from fastapi import BackgroundTasks, Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import (APP_NAME, __version__, categories, config, dates, help_text, mirror, parse, people, places, recap,
               search, shortcuts, sources)
from .filewrite import is_within
from .text import collapse_ws, fix_surrogates_deep, name_key, scrub_dashes

log = logging.getLogger("daybook.app")

APP_ID = "sam-daybook"                       # what /api/ping answers in "app" (the launcher checks it)
WRITE_HEADER = "x-daybook"                   # required, with value 1, on every method but GET and HEAD
CLIENT_HEADER = "x-daybook-client"           # window id, used as the store's client_id
INSTALL_HEADER = "x-daybook-install"         # the install id of the database the window was opened for
# A window whose own server stopped, with another copy of the app now on its port: its requests name another
# database, so this one refuses them (421 Misdirected Request), and the window stops with this sentence
OTHER_COPY = ("This window belongs to another copy of SAM Daybook. Close it, then start SAM Daybook from its desktop "
              "icon.")
OTHER_COPY_STATUS = 421
SAFE_METHODS = ("GET", "HEAD")
REFUSED_FETCH_SITES = ("cross-site", "same-site")
JSON_TYPE = b"application/json"                  # what a JSONResponse says, with no charset
JSON_UTF8 = b"application/json; charset=utf-8"   # what the app's JSON answers say instead (SecurityMiddleware)
OPEN_TARGETS = ("folder", "notes_file", "mirror", "logs", "backups", "data")
FEED_SOURCE_KEYS = ("tracker_path", "matrix_path")
PEOPLE_SOURCE_KEYS = ("people_seed_path", "matrix_path")
NO_TELEMETRY = {"tracing": False, "metrics": False, "logs": False, "operation_spans": False,
                "auto_configure": False}

SERVER_ERROR = "Something went wrong. Details are in app.log (Settings, App, Open logs folder)."
# Start at login for a copy that runs from a removable drive: its Startup shortcut would start the copy
# on the drive, which is gone at the next sign-in
START_AT_LOGIN_REMOVABLE = "Not available while SAM Daybook runs from a removable drive."
REMOVABLE_DRIVE_TYPES = ("removable", "cdrom")   # the places.drive_type answers storage_problem calls removable

SETTING_CHOICES: Dict[str, Tuple[str, ...]] = {
    "sync_mode": ("live", "dry_run", "off"),
    "theme": ("system", "light", "dark"),
    # Classic first: the app as it is with no look chosen. The other five are the looks of web/css/looks.css
    "look": ("classic", "paper", "vivid", "editorial", "blueprint", "pixel"),
    "radar_mode": ("date", "category", "task"),
}
SETTING_NUMBERS: Dict[str, Tuple[int, int]] = {"port": (1024, 65535), "feed_refresh_minutes": (5, 1440)}
SETTING_FLAGS = ("feed_tracker_enabled", "feed_matrix_enabled", "start_at_login", "radar_collapsed",
                 "nav_collapsed", "coming_up_collapsed", "claude_include_private")
SETTING_LISTS = ("hidden_folders", "feed_done_statuses")
# what an error calls a setting: the label Settings shows; any other key reads as its own words
SETTING_LABELS: Dict[str, str] = {
    "mirror_root": "Folder Claude reads",
    "vendors_root": "Vendors folder",
    "tracker_path": "Renewals tracker",
    "matrix_path": "Contract matrix",
    "people_seed_path": "People file",
    "user_name": "Your name",
    "organization_name": "Organization",
    "claude_include_private": help_text.PRIVATE_SWITCH,
}
MAX_TEMPLATE = 20000
MAX_NAME = 120                                   # Your name and Organization, after their spaces are tidied
# Settings, Fiscal year starts in, is a list of the 12 months; this is for any other client
FISCAL_MONTH_ERROR = "The fiscal year must start in a month from 1 (January) to 12 (December)"
# The organization names the internal side on People, so it cannot be the name of another side (people.SIDES)
ORGANIZATION_IS_A_SIDE = "Organization cannot be Vendor or Reseller"

# the page when web\index.html is not in the app's folder
NOT_BUILT_PAGE = (
    "<!doctype html>\n<html lang=\"en\"><head><meta charset=\"utf-8\"><title>SAM Daybook</title></head>\n"
    "<body style=\"font-family: 'Segoe UI', system-ui, sans-serif; margin: 48px; color: #0F172A\">\n"
    "<p>A file is missing from the SAM Daybook folder (web\\index.html). Run Set up SAM Daybook again.</p>\n"
    "</body></html>\n")
TITLE_RE = re.compile(r"<title\b[^>]*>.*?</title\s*>", re.IGNORECASE | re.DOTALL)


def page_title(profile_name: str) -> str:
    """The window title: "SAM Daybook" for the real profile, "SAM Daybook (<profile>)" for every
    other one, so a script that looks for the acceptance window ("SAM Daybook (acceptance)") can
    never take the real window for it."""
    name = str(profile_name or "")
    return APP_NAME if name == "real" else f"{APP_NAME} ({name})"


def with_title(page: str, title: str) -> str:
    """page with its first <title> element replaced by title (added before </head> when it has none)."""
    tag = f"<title>{html.escape(title, quote=False)}</title>"
    if TITLE_RE.search(page):
        return TITLE_RE.sub(lambda _m: tag, page, count=1)
    return re.sub(r"(?i)</head\s*>", lambda m: tag + m.group(0), page, count=1)


# ---------------------------------------------------------------------------
# Security
# ---------------------------------------------------------------------------

class SecurityMiddleware:
    """Refuse requests that do not come from the app's own window (SPEC section 4).

    - Host must be 127.0.0.1:<port> or localhost:<port> (this also stops DNS rebinding).
    - An Origin header, when present, must be http://127.0.0.1:<port> or http://localhost:<port>.
    - Sec-Fetch-Site cross-site or same-site (another site, or another port on this PC) is refused.
    - OPTIONS is refused, so no CORS preflight ever succeeds.
    - Every method other than GET and HEAD needs X-Daybook: 1.
    Refusals are 403 {"error": ...}. Access-Control-* headers are removed from every response,
    and responses for / and /static get Cache-Control: no-cache. JSON that passes through says
    charset=utf-8: Windows PowerShell 5.1 (Invoke-RestMethod) reads JSON that names no charset
    as Latin-1, which garbles accented notes. Only fixed ASCII sentences skip it: the 403 and 421
    refusals, and the catch-all 500, which Starlette sends from outside this middleware.

    A window sends X-Daybook-Install, the install id of the database it was opened for (from
    bootstrap), with every later request. Another id means the window belongs to another copy
    of the app: its own server stopped and this one took the port (Edge keeps its windows and
    its crash journals per port). Its reads, saves, journal replays and Quit are refused with
    421 {"error": OTHER_COPY}, so they never reach this database, and the window stops. A
    request without the header (bootstrap, the launcher's ping, scripts) goes on as before.
    """

    def __init__(self, app: Any, *, port: int, install_id: Optional[str] = None) -> None:
        self.app = app
        self.hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        self.origins = {f"http://{host}" for host in self.hosts}
        self.install_id = install_id

    def refusal(self, scope: Dict[str, Any]) -> Optional[str]:
        """Why the request is refused, or None when it may go on."""
        headers = Headers(scope=scope)
        if headers.get("host", "").strip().lower() not in self.hosts:
            return "Refused: this request is not addressed to SAM Daybook."
        origin = headers.get("origin")
        if origin is not None and origin.strip().lower() not in self.origins:
            return "Refused: this request comes from another site."
        if headers.get("sec-fetch-site", "").strip().lower() in REFUSED_FETCH_SITES:
            return "Refused: this request comes from another site."
        method = str(scope.get("method") or "").upper()
        if method == "OPTIONS":
            return "Refused: SAM Daybook does not answer cross-origin requests."
        if method not in SAFE_METHODS and headers.get(WRITE_HEADER, "").strip() != "1":
            return "Refused: changes need the X-Daybook header."
        return None

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] != "http":                     # lifespan
            await self.app(scope, receive, send)
            return
        reason = self.refusal(scope)
        if reason is not None:
            log.warning("refused %s %s: %s", scope.get("method"), scope.get("path"), reason)
            await JSONResponse({"error": reason}, status_code=403)(scope, receive, send)
            return
        theirs = Headers(scope=scope).get(INSTALL_HEADER, "").strip()
        if theirs and self.install_id and theirs != self.install_id:
            log.warning("refused %s %s: a window of another copy of the app (install id %s, this database's is %s)",
                        scope.get("method"), scope.get("path"), theirs, self.install_id)
            await JSONResponse({"error": OTHER_COPY}, status_code=OTHER_COPY_STATUS)(scope, receive, send)
            return
        path = str(scope.get("path") or "")
        no_cache = path == "/" or path == "/static" or path.startswith("/static/")

        async def send_clean(message) -> None:
            if message["type"] == "http.response.start":
                headers = [(k, JSON_UTF8 if k.lower() == b"content-type" and v.strip().lower() == JSON_TYPE else v)
                           for k, v in message.get("headers", [])
                           if not k.lower().startswith(b"access-control-")
                           and not (no_cache and k.lower() == b"cache-control")]
                if no_cache:
                    headers.append((b"cache-control", b"no-cache"))
                message = dict(message, headers=headers)
            await send(message)

        await self.app(scope, receive, send_clean)


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

DEFAULT_ERRORS = {400: "That request is not valid", 403: "Not allowed", 404: "Not found",
                  409: "That name is already used"}

# Storage failures (BE-F13): the disk under the data folder is full, read only, gone or damaged. Each is a 503 that
# names the folder and the cause; any other sqlite3.Error or OSError is a bug (a 500, its traceback in app.log)
STORAGE_FAILURE = ("SAM Daybook could not write to its data folder ({folder}): {cause}. Check that the disk has "
                   "space, then try again.")
STORAGE_FAILURE_STATUS = 503
STORAGE_SQLITE_NAMES = ("SQLITE_IOERR", "SQLITE_READONLY", "SQLITE_CANTOPEN", "SQLITE_CORRUPT", "SQLITE_NOTADB")
STORAGE_SQLITE_MESSAGES = ("database or disk is full", "disk i/o error", "attempt to write a readonly database",
                           "unable to open database file", "database disk image is malformed",
                           "file is not a database")
# Windows: 19 the media is write protected, 21 the device is not ready, 39 the disk is full, 112 not enough space
STORAGE_WINERRORS = (19, 21, 39, 112)


def storage_failure(exc: BaseException) -> bool:
    """True when exc says the disk failed the data folder, not that the code has a bug.

    A sqlite3.Error counts by its SQLite error name (SQLITE_FULL, or a SQLITE_IOERR, SQLITE_READONLY,
    SQLITE_CANTOPEN, SQLITE_CORRUPT or SQLITE_NOTADB kind) or by the start of its message.
    An OSError counts for errno ENOSPC or one of STORAGE_WINERRORS.
    """
    if isinstance(exc, sqlite3.Error):
        name = str(getattr(exc, "sqlite_errorname", None) or "")
        if name == "SQLITE_FULL" or name.startswith(STORAGE_SQLITE_NAMES):
            return True
        return str(exc).strip().lower().startswith(STORAGE_SQLITE_MESSAGES)
    if isinstance(exc, OSError):
        return exc.errno == errno.ENOSPC or getattr(exc, "winerror", None) in STORAGE_WINERRORS
    return False


def _storage_cause(exc: BaseException) -> str:
    """The cause in a few words: the OS's own sentence for an OSError, SQLite's message otherwise."""
    text = (exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)) or type(exc).__name__
    return collapse_ws(str(text)).rstrip(" .")


def _error(status: int, message: Any) -> JSONResponse:
    text = scrub_dashes(str(message if message is not None else "")).strip()
    return JSONResponse({"error": text or DEFAULT_ERRORS.get(status, SERVER_ERROR)}, status_code=status)


def _install_error_handlers(app: FastAPI, data_dir: Path) -> None:
    """ValueError 400, LookupError 404, PermissionError 403, NameTaken 409, all as {"error": message}.

    A storage failure (storage_failure) is a 503 that names data_dir, even when Windows raised it as a
    PermissionError (a write-protected disk); any other sqlite3.Error or OSError is a 500 with its traceback
    in app.log.
    """
    def storage(request: Request, exc: Exception) -> JSONResponse:
        log.warning("%s %s could not use the data folder %s: %r", request.method, request.url.path, data_dir, exc)
        return _error(STORAGE_FAILURE_STATUS, STORAGE_FAILURE.format(folder=data_dir, cause=_storage_cause(exc)))

    def mapped(status: int) -> Callable:
        async def handle(request: Request, exc: Exception) -> JSONResponse:
            if storage_failure(exc):
                return storage(request, exc)
            return _error(status, exc)
        return handle

    async def disk_or_bug(request: Request, exc: Exception) -> JSONResponse:
        if storage_failure(exc):
            return storage(request, exc)
        return await bug(request, exc)

    async def bug(request: Request, exc: Exception) -> JSONResponse:
        # KeyError and IndexError are LookupErrors, but here they mean a bug, not "not found"
        log.error("%s %s failed", request.method, request.url.path, exc_info=exc)
        return _error(500, SERVER_ERROR)

    async def crash(request: Request, exc: Exception) -> JSONResponse:
        return _error(500, SERVER_ERROR)          # the server logs the traceback

    async def http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        message = {404: "Not found", 405: "Method not allowed"}.get(exc.status_code, exc.detail)
        return JSONResponse({"error": scrub_dashes(str(message))}, status_code=exc.status_code,
                            headers=getattr(exc, "headers", None))

    async def bad_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        problems = exc.errors()
        first = problems[0] if problems else {}
        where = " ".join(str(p) for p in first.get("loc", ()) if p not in ("body", "query", "path"))
        detail = f": {where} {first.get('msg', '')}".rstrip() if first else ""
        return _error(400, f"The request is not valid{detail}")

    for exc_type, status in ((categories.NameTaken, 409), (people.NameTaken, 409), (ValueError, 400),
                             (PermissionError, 403), (LookupError, 404), (RuntimeError, 500)):
        app.add_exception_handler(exc_type, mapped(status))
    for exc_type in (KeyError, IndexError):
        app.add_exception_handler(exc_type, bug)
    for exc_type in (sqlite3.Error, OSError):
        app.add_exception_handler(exc_type, disk_or_bug)
    app.add_exception_handler(StarletteHTTPException, http_error)
    app.add_exception_handler(RequestValidationError, bad_request)
    app.add_exception_handler(Exception, crash)


# ---------------------------------------------------------------------------
# Request helpers
# ---------------------------------------------------------------------------

async def json_body(request: Request) -> Dict[str, Any]:
    """The request body as a JSON object ({} when there is no body). ValueError (400) otherwise.

    A JSON escape can carry half an emoji (a lone UTF-16 surrogate), which neither SQLite nor
    any file can store as UTF-8: every string, keys included, gets U+FFFD in its place, so
    one such character never fails a whole save.
    """
    raw = await request.body()
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        raise ValueError("Send the request body as JSON") from None
    if not isinstance(data, dict):
        raise ValueError("Send the request body as a JSON object")
    return fix_surrogates_deep(data)


async def client_id(request: Request) -> str:
    """The window id from X-Daybook-Client ("unknown" when absent): the client_id of every write."""
    return collapse_ws(request.headers.get(CLIENT_HEADER, ""))[:100] or "unknown"


def _flag(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _label(key: str) -> str:
    """The name an error gives a setting or parameter: SETTING_LABELS, else the key in words ("Radar mode")."""
    if key in SETTING_LABELS:
        return SETTING_LABELS[key]
    text = key.replace("_", " ")
    return text[:1].upper() + text[1:]


def _int_param(value: Any, name: str, default: int, low: int, high: int) -> int:
    """A whole number from a query string or JSON value, within [low, high]."""
    if value is None or str(value).strip() == "":
        return default
    if isinstance(value, bool):
        raise ValueError(f"{_label(name)} must be a whole number")
    try:
        number = int(str(value).strip())
    except ValueError:
        raise ValueError(f"{_label(name)} must be a whole number") from None
    if not low <= number <= high:
        raise ValueError(f"{_label(name)} must be from {low} to {high}")
    return number


def _cat_id(value: Any) -> int:
    try:
        return int(str(value).strip())
    except ValueError:
        raise LookupError("Category not found") from None


def clean_setting(key: str, value: Any, known: Any) -> Any:
    """A user setting as stored, or ValueError. known: the keys the client may change."""
    if key not in known:
        raise ValueError(f"Unknown setting: {scrub_dashes(str(key))}")
    label = _label(key)
    if key in SETTING_CHOICES:
        choices = SETTING_CHOICES[key]
        if value not in choices:
            raise ValueError(f"{label} must be {', '.join(choices[:-1])}, or {choices[-1]}")
        return value
    if key in SETTING_NUMBERS:
        low, high = SETTING_NUMBERS[key]
        if value is None or str(value).strip() == "":
            raise ValueError(f"{label} must be a whole number from {low} to {high}")
        return _int_param(value, key, low, low, high)
    if key == "fiscal_year_start_month":
        if isinstance(value, bool) or not isinstance(value, (int, str)) or not str(value).strip().isdecimal():
            raise ValueError(FISCAL_MONTH_ERROR)
        month = int(str(value).strip())
        if not 1 <= month <= 12:
            raise ValueError(FISCAL_MONTH_ERROR)
        return month
    if key in SETTING_FLAGS:
        if isinstance(value, bool):
            return value
        if isinstance(value, int) and value in (0, 1):
            return bool(value)
        raise ValueError(f"{label} must be true or false")
    if key in SETTING_LISTS:
        if isinstance(value, str):
            value = value.split(",")
        if not isinstance(value, list) or not all(isinstance(v, (str, int, float)) for v in value):
            raise ValueError(f"{label} must be a list of names")
        out, seen = [], set()
        for item in value:
            text = collapse_ws(str(item))
            if text and name_key(text) not in seen:
                seen.add(name_key(text))
                out.append(text)
        return out
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValueError(f"{label} must be text")
    if key == "day_template":
        if len(value) > MAX_TEMPLATE:
            raise ValueError(f"The day template can be at most {MAX_TEMPLATE} characters")
        return value
    if key == "user_name":
        text = collapse_ws(value)
        if not 0 < len(text) <= MAX_NAME:
            raise ValueError(f"Your name must be 1 to {MAX_NAME} characters")
        return text
    if key == "organization_name":                     # blank is allowed: People then shows Internal
        text = collapse_ws(value)
        if len(text) > MAX_NAME:
            raise ValueError(f"{label} can be at most {MAX_NAME} characters")
        if text.casefold() in {side.casefold() for side in people.SIDES if side != people.INTERNAL}:
            raise ValueError(ORGANIZATION_IS_A_SIDE)
        return text
    if key == "servicenow_base_url":
        text = value.strip().rstrip("/")
        if text and not re.fullmatch(r"https?://[^\s/]+\S*", text, re.IGNORECASE):
            raise ValueError("Use a full address that starts with https://")
        return text
    text = value.strip().strip('"').strip()            # paths ("Copy as path" adds quotes)
    # a drive letter (C:\Notes) or a network share (\\server\share), checked as text: \Notes alone would
    # depend on the drive the app runs from, and C:Notes on that drive's current folder
    if text and not (os.path.splitdrive(text)[0] and os.path.isabs(text)):
        raise ValueError(f"{label}: use a full path that starts with a drive letter, like C:\\Notes, "
                         "or a network path.")
    return text


# ---------------------------------------------------------------------------
# The app
# ---------------------------------------------------------------------------

def _builtin_mime_types() -> None:
    """Use Python's built-in MIME table and skip the Windows registry.

    mimetypes reads the registry the first time it is asked anything (add_type below, or
    the first static file), which takes about 0.2 s of the 2-second launch (SPEC 4). The
    built-in table knows every type in web/, and .js and .css are set explicitly anyway.
    MimeTypes() itself would call init() (the registry read) unless inited is set first.
    """
    if mimetypes._db is None:
        mimetypes.inited = True
        mimetypes._db = mimetypes.MimeTypes()


def _port_in_use(port: int) -> bool:
    """True when another program listens on 127.0.0.1:port (the launcher's own bind test)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return True
    return False


def app_on_removable_drive() -> bool:
    """True when this copy's code runs from a removable drive: someone started it on the USB drive instead of running
    Set up. Its notes are still on the PC (a drive copy has no data folder, places.data_dirs), but the app leaves with
    the drive: Today says so, and Start at login is refused. Asked on each request; Windows answers from the drive
    letter alone (places.drive_type), without opening anything on the drive."""
    return places.drive_type(config.APP_DIR) in REMOVABLE_DRIVE_TYPES


def create_app(ctx) -> Any:
    """The FastAPI app for one context. ctx.port (set by the launcher) is the port it listens on."""
    listen_port = ctx.listen_port
    web_dir = Path(config.WEB_DIR)
    _builtin_mime_types()
    mimetypes.add_type("text/javascript", ".js")      # ES modules need it; the Windows registry can differ
    mimetypes.add_type("text/css", ".css")

    # No outbound network calls (SPEC 4): FastAPI's OpenTelemetry hooks stay off even if FASTAPI_OTEL_* or
    # OTEL_* environment variables appear later (only opentelemetry-api is installed, so they are no-ops today).
    app = FastAPI(title="SAM Daybook", version=__version__, docs_url=None, redoc_url=None, openapi_url=None,
                  telemetry=NO_TELEMETRY)
    _install_error_handlers(app, Path(ctx.profile.data_dir))
    app.add_middleware(SecurityMiddleware, port=listen_port, install_id=ctx.db.install_id())

    # -- shared pieces --------------------------------------------------------

    def in_background(key: str, fn: Callable[[], Any]) -> None:
        """Run fn on the jobs worker when there is one (the launcher), else now (tests)."""
        if ctx.jobs is not None:
            ctx.jobs.schedule(key, 0, fn)
            return
        try:
            fn()
        except Exception:
            log.exception("%s failed", key)

    def rescan() -> Dict[str, Any]:
        result = categories.rescan_vendors(ctx)
        ctx.feed.rematch()
        ctx.sync.forget_plans()             # the Planned writes preview starts over
        return result

    def seed_people() -> Dict[str, Any]:
        """people.seed once a people file or contract matrix is set where none was. As at startup
        (jobs._startup_people), the first seed counts as done only when a source was read."""
        result = people.seed(ctx)
        if result["sources_read"] > 0:
            ctx.settings.set("people_seeded", True)
        return result

    def category_or_404(value: Any) -> Dict[str, Any]:
        cat = categories.get_category(ctx, _cat_id(value))
        if cat is None:
            raise LookupError("Category not found")
        return cat

    def user_settings() -> Dict[str, Any]:
        """Settings the client sees and may change (internal keys such as feed_state stay out)."""
        values = ctx.settings.all()
        return {key: values.get(key) for key in ctx.settings.defaults()}

    def restart_required(values: Dict[str, Any]) -> list:
        try:
            port = int(values.get("port"))
        except (TypeError, ValueError):
            port = listen_port
        return ["port"] if port != listen_port else []

    def settings_payload() -> Dict[str, Any]:
        """GET and PATCH /api/settings. sources: the state of each path (sources.source_states, 1 s at most).
        backup: backups.Backups.status(), read fresh for Settings, App (the window's bootstrap can be older
        than the startup backup). app_on_removable_drive: Settings shows START_AT_LOGIN_REMOVABLE in place of
        the Start at login switch."""
        values = user_settings()
        profile = ctx.profile
        return {"settings": values,
                "profile": {"name": profile.name, "data_dir": str(profile.data_dir), "logs_dir": str(profile.logs_dir),
                            "app_dir": str(config.APP_DIR), "db_path": str(profile.db_path)},
                "restart_required": restart_required(values),
                "sources": sources.source_states(ctx),
                "backup": ctx.backups.status(),
                "app_on_removable_drive": app_on_removable_drive()}

    def setup_card() -> Dict[str, Any]:
        """bootstrap "setup", for the first-run card on Today (web/js/views/firstrun.js). needs_name: no name is set
        yet (a new database). suggested_mirror: Documents\\SAM Daybook as the folder Claude reads, only while a name
        is needed and no folder is set, so the card never offers to replace a folder; else "". Documents is looked
        up only then, so a set-up profile never asks the shell for it."""
        needs_name = not str(ctx.settings.get("user_name") or "").strip()
        suggested = ""
        if needs_name and not str(ctx.settings.get("mirror_root") or "").strip():
            suggested = str(places.documents_folder() / places.APP_FOLDER)
        return {"needs_name": needs_name, "suggested_mirror": suggested}

    def with_tag(text: str, cat: Dict[str, Any]) -> str:
        """text with the category's tag after any task or heading prefix, unless it already has it."""
        parsed = parse.parse_block(text)
        lookup = ctx.store.category_lookup()
        for value in parsed.category_values():
            if parse.resolve_category_value(value, lookup)[0] == cat["name"]:
                return text
        return text[:parsed.prefix_len] + cat["token"] + " " + text[parsed.prefix_len:]

    def mirror_root() -> Path:
        setting = str(ctx.settings.get("mirror_root") or "").strip()
        if not setting:
            raise LookupError(mirror.NO_FOLDER)
        return Path(setting)

    def open_path(target: Any, category_id: Any) -> Path:
        """The path for an Open button, always derived here (never taken from the client)."""
        if target in ("folder", "notes_file"):
            if category_id in (None, ""):
                raise ValueError("Choose a category to open")
            cat = category_or_404(category_id)
            if cat["kind"] != "vendor" or not cat["folder_path"]:
                raise LookupError(f"{scrub_dashes(cat['name'])} has no vendor folder. Use Remap folder on its page "
                                  "to link one.")
            if target == "folder":
                path, folder = Path(cat["folder_path"]), True
            else:
                path, folder = ctx.sync.target_path(cat), False
                if path is None:
                    raise LookupError("The notes file is not available")
        elif target == "mirror":
            path, folder = mirror_root(), True
        elif target == "backups":
            path, folder = ctx.backups.folder(), True          # the daily backups on this PC
        elif target == "logs":
            path, folder = Path(ctx.profile.logs_dir), True
        elif target == "data":
            path, folder = Path(ctx.profile.data_dir), True
        else:
            raise ValueError("Open one of: " + ", ".join(OPEN_TARGETS))
        if not (path.is_dir() if folder else path.is_file()):
            raise LookupError(f"Not found: {path}")
        return path

    def shutdown_after_response() -> None:
        if ctx.shutdown is None:
            log.info("quit requested, but no launcher is running this app")
            return
        log.info("quit requested from the app")
        try:
            ctx.shutdown()
        except Exception:
            log.exception("shutdown failed")

    # -- page and static files ------------------------------------------------

    title = page_title(ctx.profile.name)

    @app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
    def index():
        # read on every request, as the file response before it did, so an edited index.html shows at once
        page = web_dir / "index.html"
        text = page.read_text(encoding="utf-8") if page.is_file() else NOT_BUILT_PAGE
        return HTMLResponse(with_title(text, title))

    if web_dir.is_dir():
        app.mount("/static", StaticFiles(directory=str(web_dir)), name="static")

    # -- app ------------------------------------------------------------------

    @app.get("/api/ping")
    def ping():
        # install_id: the launcher opens a window here only when it matches its own database's (another copy of the
        # app on this PC can answer on the same port for the same profile name)
        return {"app": APP_ID, "profile": ctx.profile.name, "version": __version__, "pid": os.getpid(),
                "install_id": ctx.db.install_id()}

    @app.get("/api/bootstrap")
    def bootstrap():
        sync = ctx.sync.status()
        feed = ctx.feed.status()
        today = dates.today()
        # sources: every view can ask whether a source is set up; a share that does not answer reads
        # not_reachable after 1 s, so it never holds up Today (SPEC 4). backup: the daily backup's status
        # (backups.Backups.status, settings only), for the Today banner when it is stale. setup: the first-run
        # card (setup_card). install_id: names the window's crash journals and recent vendors and topics, so a
        # window never takes another copy's. app_on_removable_drive: Today's banner for a copy started on the USB
        # drive. fy_quarter: today's, counted from the stored fiscal_year_start_month
        fiscal = ctx.settings.get("fiscal_year_start_month")
        return {"app": APP_ID, "version": __version__, "profile": ctx.profile.name, "install_id": ctx.db.install_id(),
                "today": today.isoformat(), "now": dates.now_iso(), "fy_quarter": dates.fy_quarter(today, fiscal),
                "settings": user_settings(), "categories": categories.list_categories(ctx),
                "people": people.list_people(ctx), "sync": {"mode": sync["mode"], "global": sync["global"]},
                "feed": {"as_of": feed["as_of"], "warnings": feed["warnings"]},
                "sources": sources.source_states(ctx), "backup": ctx.backups.status(), "setup": setup_card(),
                "app_on_removable_drive": app_on_removable_drive()}

    @app.get("/api/help")
    def get_help():
        # the Help and shortcuts dialog (nav.js): the rows HOW_TO_USE.md shows too, and the lines on Claude
        return help_text.help_payload()

    @app.post("/api/quit")
    def quit_app(background: BackgroundTasks):
        background.add_task(shutdown_after_response)
        return {"ok": True}

    # -- days -----------------------------------------------------------------

    @app.get("/api/days/{day}")
    def get_day(day: str):
        return ctx.store.get_day(day)

    @app.post("/api/days/{day}/ops")
    def save_ops(day: str, body: Dict[str, Any] = Depends(json_body), client: str = Depends(client_id)):
        return ctx.store.apply_ops(day, body.get("ops"), collapse_ws(str(body.get("client_id") or ""))[:100] or client)

    @app.post("/api/days/{day}/append")
    def append(day: str, body: Dict[str, Any] = Depends(json_body), client: str = Depends(client_id)):
        return ctx.store.append_block(day, str(body.get("body") or ""), private=_flag(body.get("private")),
                                      task_ref=str(body.get("task_ref") or "") or None, client_id=client)

    @app.get("/api/radar")
    def radar(as_of: Optional[str] = None):
        return ctx.store.radar(as_of or None)

    @app.get("/api/coming-up")
    def coming_up(days: Optional[str] = None, past: Optional[str] = None):
        return ctx.feed.coming_up(days=_int_param(days, "days", 60, 0, 3660),
                                  past_days=_int_param(past, "past", 14, 0, 3660))

    @app.get("/api/history")
    def history(month: Optional[str] = None):
        return ctx.store.history_month(month or dates.today_iso()[:7])

    @app.get("/api/dates/parse")
    def parse_date(q: str = ""):
        try:
            found = dates.parse_human_date(q, dates.today())
        except (ValueError, OverflowError):
            found = None
        return {"date": found.isoformat() if found else None,
                "label": dates.fmt_weekday_date(found) if found else None}

    @app.get("/api/search")
    def search_notes(request: Request):
        q = request.query_params
        return search.search(ctx, q.get("q", ""), category_id=q.get("category") or None,
                             date_from=q.get("from") or None, date_to=q.get("to") or None,
                             open_only=_flag(q.get("open_only")), limit=q.get("limit") or 50)

    # -- tasks ----------------------------------------------------------------

    @app.post("/api/tasks/quick")
    def quick_task(body: Dict[str, Any] = Depends(json_body), client: str = Depends(client_id)):
        text = str(body.get("text") or "").strip()
        if not text:
            raise ValueError("Type a task first")
        return ctx.store.append_block(dates.today_iso(), parse.make_task_body(text), client_id=client)

    @app.get("/api/tasks/{block_id}")
    def task_detail(block_id: str):
        return ctx.store.task_detail(block_id)

    @app.post("/api/tasks/{block_id}/status")
    def task_status(block_id: str, body: Dict[str, Any] = Depends(json_body), client: str = Depends(client_id)):
        return ctx.store.set_task_status(block_id, str(body.get("status") or ""), client)

    @app.post("/api/tasks/{block_id}/due")
    def task_due(block_id: str, body: Dict[str, Any] = Depends(json_body), client: str = Depends(client_id)):
        return ctx.store.set_task_due(block_id, body.get("due") or None, client)

    @app.post("/api/tasks/{block_id}/waiting")
    def task_waiting(block_id: str, body: Dict[str, Any] = Depends(json_body), client: str = Depends(client_id)):
        name = body.get("name")
        return ctx.store.set_task_waiting(block_id, str(name) if name else None, client)

    @app.post("/api/tasks/{block_id}/update")
    def task_update(block_id: str, client: str = Depends(client_id)):
        return ctx.store.add_task_update(block_id, client)

    # -- categories -----------------------------------------------------------

    @app.get("/api/categories")
    def list_categories():
        return {"items": categories.list_categories(ctx)}

    @app.post("/api/categories")
    def create_category(body: Dict[str, Any] = Depends(json_body)):
        cat = categories.create_category(ctx, body.get("name"), str(body.get("kind") or "topic"), source="user")
        ctx.feed.rematch()
        return cat

    @app.post("/api/categories/rescan")
    def rescan_vendors():
        return rescan()

    @app.patch("/api/categories/{cat_id}")
    def update_category(cat_id: str, body: Dict[str, Any] = Depends(json_body)):
        cat = categories.update_category(ctx, _cat_id(cat_id), body)
        ctx.feed.rematch()
        return cat

    @app.post("/api/categories/{cat_id}/remap")
    def remap_folder(cat_id: str, body: Dict[str, Any] = Depends(json_body)):
        return categories.remap_folder(ctx, _cat_id(cat_id), body.get("folder_path"))

    @app.get("/api/categories/{cat_id}/record")
    def record(cat_id: str):
        cid = _cat_id(cat_id)
        content = ctx.store.category_content(cid, include_private=True)
        return {"category": content["category"], "sync": ctx.sync.vendor_status(cid),
                "key_dates": ctx.feed.items_for_category(cid), "feed_as_of": ctx.feed.status()["as_of"],
                "open_tasks": content["open_tasks"], "timeline": content["timeline"],
                "closed_tasks": content["closed_tasks"],
                "people": [p for p in people.list_people(ctx) if p["vendor_category_id"] == cid]}

    @app.post("/api/categories/{cat_id}/note")
    def add_note(cat_id: str, body: Dict[str, Any] = Depends(json_body), client: str = Depends(client_id)):
        cat = category_or_404(cat_id)
        text = str(body.get("text") or "").strip()
        if not text:
            raise ValueError("Type a note first")
        return ctx.store.append_block(dates.today_iso(), with_tag(text, cat), client_id=client)

    @app.post("/api/categories/{cat_id}/feed-links")
    def feed_link(cat_id: str, body: Dict[str, Any] = Depends(json_body)):
        cid = _cat_id(cat_id)
        ctx.feed.set_link(str(body.get("row_key") or ""), cid, str(body.get("action") or ""))
        return {"key_dates": ctx.feed.items_for_category(cid)}

    @app.get("/api/library")
    def library(kind: str = "vendor", include_hidden: Optional[str] = None):
        rows = ctx.store.library(kind)
        if not _flag(include_hidden):
            rows = [r for r in rows if not r["hidden"]]
        next_dates = ctx.feed.next_date_map()
        statuses = {v["category_id"]: v["status"] for v in ctx.sync.status()["vendors"]}
        for row in rows:
            row["next_date"] = next_dates.get(row["id"])
            row["sync_status"] = statuses.get(row["id"])
        return {"items": rows}

    # -- people ---------------------------------------------------------------

    @app.get("/api/people")
    def list_people():
        return {"items": people.list_people(ctx)}

    @app.post("/api/people")
    def create_person(body: Dict[str, Any] = Depends(json_body)):
        source = body.get("source") if body.get("source") in ("manual", "inline") else "manual"
        return people.create_person(ctx, body, source=source)

    @app.post("/api/people/refresh-seed")
    def refresh_seed():
        return people.seed(ctx)

    @app.patch("/api/people/{person_id}")
    def update_person(person_id: str, body: Dict[str, Any] = Depends(json_body)):
        return people.update_person(ctx, person_id, body)

    @app.get("/api/people/{person_id}/page")
    def person_page(person_id: str):
        return people.person_page(ctx, person_id)

    # -- renewal dates feed ---------------------------------------------------

    @app.get("/api/feed/status")
    def feed_status():
        return ctx.feed.status()

    @app.post("/api/feed/refresh")
    def feed_refresh():
        return ctx.feed.refresh()       # inline: the page shows the result (Feed has its own lock)

    @app.get("/api/feed/rows")
    def feed_rows(q: str = ""):
        return {"rows": ctx.feed.rows(q)}

    @app.post("/api/feed/make-task")
    def make_task(body: Dict[str, Any] = Depends(json_body), client: str = Depends(client_id)):
        key = str(body.get("key") or "").strip()
        if not key:
            raise ValueError("Choose a date first")
        return ctx.store.append_block(dates.today_iso(), ctx.feed.make_task_body(key), client_id=client)

    # -- recap ----------------------------------------------------------------

    @app.get("/api/recap")
    def build_recap(start: str = "", end: str = "", include_private: str = "0"):
        return recap.build(ctx, start or None, end or None, include_private)

    @app.post("/api/recap/save")
    def save_recap(body: Dict[str, Any] = Depends(json_body)):
        return {"path": recap.save(ctx, body.get("start") or None, body.get("end") or None,
                                   body.get("include_private", False))}

    # -- vendor sync ----------------------------------------------------------

    @app.get("/api/sync/status")
    def sync_status():
        return ctx.sync.status()

    @app.get("/api/sync/planned")
    def sync_planned():
        return {"mode": ctx.sync.mode(), "items": ctx.sync.planned_writes(), "generated_at": dates.now_iso()}

    @app.post("/api/sync/mode")
    def sync_mode(body: Dict[str, Any] = Depends(json_body)):
        return ctx.sync.set_mode(str(body.get("mode") or ""))

    @app.post("/api/sync/{cat_id}/overwrite")
    def sync_overwrite(cat_id: str):
        return ctx.sync.overwrite(_cat_id(cat_id))

    @app.post("/api/sync/{cat_id}/resume")
    def sync_resume(cat_id: str):
        return ctx.sync.resume(_cat_id(cat_id))

    @app.post("/api/sync/{cat_id}/stop")
    def sync_stop(cat_id: str):
        return ctx.sync.stop(_cat_id(cat_id))

    # -- open folders and files -----------------------------------------------

    @app.post("/api/open")
    def open_target(body: Dict[str, Any] = Depends(json_body)):
        path = open_path(body.get("target"), body.get("category_id"))
        opener = getattr(os, "startfile", None)
        if opener is None:
            raise RuntimeError("Opening folders works on Windows only")
        try:
            opener(str(path))
        except OSError as exc:
            raise RuntimeError(mirror.CANNOT_OPEN.format(path=path, reason=exc.strerror or exc)) from None
        return {"ok": True, "path": str(path)}

    # -- settings and recently deleted ----------------------------------------

    @app.get("/api/settings")
    def get_settings():
        return settings_payload()

    @app.patch("/api/settings")
    def patch_settings(body: Dict[str, Any] = Depends(json_body)):
        current = user_settings()
        cleaned = {key: clean_setting(key, value, current) for key, value in body.items()}
        changed = {key: value for key, value in cleaned.items() if value != current.get(key)}
        if "port" in changed and changed["port"] != listen_port and _port_in_use(changed["port"]):
            # the next launch could not listen there, and then Settings could not be reached to undo it
            raise ValueError(f"Port {changed['port']} is in use by another program. Pick another port.")
        internal: Dict[str, Any] = {}
        if "mirror_root" in changed or "vendors_root" in changed:
            folder = changed.get("mirror_root", current.get("mirror_root"))
            vendors = changed.get("vendors_root", current.get("vendors_root"))
            if "mirror_root" in changed:
                # a new folder for Claude: not a root or a known folder, and none that holds other files or
                # another copy's files, unless this database used it before (Clear, then Undo)
                problem = mirror.folder_problem(folder, vendors, ctx.mirror.used_folders())
                # the folder it replaces stays this database's, so it can be chosen again
                internal[mirror.USED_KEY] = mirror.with_used(ctx.settings.get(mirror.USED_KEY) or [],
                                                             current.get("mirror_root"))
            else:
                problem = mirror.INSIDE_VENDORS if folder and vendors and is_within(folder, vendors) else None
            if problem:
                raise ValueError(problem)
        if changed.get("start_at_login") is True and app_on_removable_drive():
            raise ValueError(START_AT_LOGIN_REMOVABLE)          # turning it off stays possible
        if "start_at_login" in changed:
            try:
                shortcuts.set_start_at_login(changed["start_at_login"], ctx.profile.name)
            except OSError as exc:
                log.warning("could not change the Startup shortcut: %s", exc)      # the details the answer points at
                raise RuntimeError("Could not change Start at login: Windows refused the Startup shortcut. "
                                   "Details are in app.log.") from None
        vendors_changed = "vendors_root" in changed
        # a people file or contract matrix set where none was (a new database starts with neither)
        people_source_added = any(changed.get(key) and not current.get(key) for key in PEOPLE_SOURCE_KEYS)
        mode = changed.pop("sync_mode", None)
        if vendors_changed:
            mode = "dry_run"                            # a new Vendors folder always starts in Dry run
        if changed:
            ctx.settings.update({**changed, **internal})
            ctx.sync.forget_plans()                     # the Planned writes preview starts over
        if vendors_changed:
            in_background("categories:rescan", rescan)
        if mode is not None:
            ctx.sync.set_mode(mode)                     # a switch to live reconciles (through jobs)
        if any(k.startswith("feed_") or k in FEED_SOURCE_KEYS for k in changed):
            in_background("feed:refresh", ctx.feed.refresh)
        if people_source_added:
            in_background("people:seed", seed_people)
        if "user_name" in changed:
            # every generated file says "Generated by SAM Daybook from <name>'s daily notes"
            in_background("sync:reconcile", ctx.sync.reconcile_all)
        # The folder Claude reads gets one job per request: rewrite_all (every file the app wrote there, older Daily
        # files too) writes what startup and mirror:vendors write, so one rewrite covers any of these saved together.
        # Each job has its own key: a job queued by a later request replaces only a waiting job with the same key
        if "mirror_root" in changed:
            # a folder used before gets its older Daily files rewritten too, so they follow the switch for private
            # lines and the fiscal year; a new folder has none, so rewrite_all writes there what startup writes.
            # Not mirror:startup, the key of a name change: a name saved while this waits would replace it
            in_background("mirror:folder", ctx.mirror.rewrite_all)
        elif "claude_include_private" in changed:
            # every file that shows private lines or leaves them out, older Daily files too
            in_background("mirror:private", ctx.mirror.rewrite_all)
        elif "fiscal_year_start_month" in changed:
            # every Daily file names its quarter under the date (render_day), older ones too
            in_background("mirror:fiscal_year", ctx.mirror.rewrite_all)
        elif "user_name" in changed:
            in_background("mirror:startup", ctx.mirror.startup)
        elif vendors_changed:
            # HOW_TO_USE.md names the Vendors folder, or has no Vendor notes line while none is set. The rewrites
            # above write it too, so this runs only without them
            in_background("mirror:vendors", lambda: ctx.mirror.regenerate(static=True))
        return settings_payload()

    @app.get("/api/deleted")
    def recently_deleted():
        return {"items": ctx.store.recently_deleted()}

    @app.post("/api/deleted/{block_id}/restore")
    def restore(block_id: str):
        return ctx.store.restore_block(block_id)

    return app
