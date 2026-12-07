"""Launcher: python -m daybook [--profile real|demo|acceptance] [--no-window] [--port N].

Flow (SPEC section 4):
1. Under pythonw, sys.stdout and sys.stderr are None: point both at logs\\app.log
   before anything can write to them, and log to that file only. When that folder
   cannot be written, the log goes to %LOCALAPPDATA%\\SAM Daybook\\logs instead
   (prepare_logging). With no console, every failure also shows one plain sentence
   with a next step in a message box (show_error). A data folder inside OneDrive,
   on a network drive or on a removable drive is refused with one sentence (exit 2)
   before the port, the lock or the database is touched.
2. Second launch fast path, stdlib only (no FastAPI or Uvicorn import): read the
   port and the install id from the database; if a Daybook for this profile and
   this database (the same install id) answers /api/ping there, open another
   window and exit. Another copy of the app on this PC has its own database, so
   its server never counts. When another program (or another copy) holds the
   port, the next ports are tried the same way, 10 in all, and the first free
   one is this launch's port (pick_port); a --port is used as is. The move is
   stored only when other programs held the ports passed over: past another
   copy, it is for this launch only (port_to_remember). The running server
   also records its port in data\\instance.json, which is checked next (the
   port setting changed while it ran, or it was started with --port).
3. Take the profile's instance lock (msvcrt.locking). If another launcher holds
   it, wait up to 5 s for its server to answer, open a window, and exit; when
   the lock frees instead, pick the port again. When other programs hold all 10
   ports, say so in one sentence and exit. With no console, a failure's message
   box shows once the lock and data\\instance.json are let go (show_error).
4. Listen on 127.0.0.1 first and open the Edge app window right away (its first
   request waits in the socket backlog while FastAPI loads), then build the
   context and hand the socket to Uvicorn in a thread with a file-only log
   config. Building the context upgrades an older database, after a copy in
   data\\backups, and refuses one that a newer copy of the app upgraded, with one
   sentence that says so (db.NewerDatabase). A port that step 2 moved to becomes
   the port setting once the context exists (remember_port), so the next launch
   starts there. Once Uvicorn serves, start the jobs and run the startup jobs in
   the background, so they never delay the window (target: Today in under 2
   seconds).
5. Quit (ctx.shutdown) flushes queued writes, then stops the server; the main
   thread waits for the server thread, closes the database, releases the lock.
"""
from __future__ import annotations

import argparse
import dataclasses
import importlib
import json
import logging
import logging.config
import os
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from daybook import __version__, config, places

log = logging.getLogger("daybook.launcher")

# pythonw starts with sys.stdout and sys.stderr set to None: no console shows anything, so show_error also opens
# a message box. Read at import, before main() points them at app.log.
NO_CONSOLE = sys.stdout is None or sys.stderr is None

APP_ID = "sam-daybook"              # what /api/ping answers in "app"
HOST = "127.0.0.1"
PING_TIMEOUT_S = 1.5
PORT_TRIES = 10                     # the port setting and the ports after it: the first free one is used (pick_port)
LOCK_WAIT_S = 5.0                   # another launcher is starting: wait this long for its server
START_TIMEOUT_S = 10.0              # Uvicorn must be serving within this
LOG_MAX_BYTES = 5_000_000           # app.log moves to app.log.1 past this size (checked at launch)
WINDOW_SIZE = "1440,900"
# What a failed launch says (SPEC 14): what happened, then the next step, then the log when there is one.
PORTS_BUSY = ("SAM Daybook could not start: ports {first} to {last} are all in use by other programs. "
              "Restart the PC, then start SAM Daybook again. Details: {log}")
PORT_BUSY = ("SAM Daybook could not start: port {port} is in use by another program. "
             "Restart the PC, then start SAM Daybook again. Details: {log}")
ALREADY_STARTING = ("SAM Daybook is already starting. Wait a few seconds for its window. "
                    "If none opens, start SAM Daybook again.")
COULD_NOT_START = ("SAM Daybook could not start. Try once more. "
                   "If it fails again, this file says what went wrong: {log}")
STOPPED = "SAM Daybook stopped because of an error. Start it again from its desktop icon. Details: {log}"
DATA_FOLDER_REFUSED = ("SAM Daybook will not keep notes in {folder}: it is {problem}. Run Set up SAM Daybook "
                       "to install it on this PC, then start it from its desktop icon.")
EDGE_APP_PATHS_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe"
EDGE_FALLBACK_PATHS = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
)


# ---------------------------------------------------------------------------
# Arguments, stdio, logging
# ---------------------------------------------------------------------------

def _port_number(text: str) -> int:
    try:
        port = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a port number: {text}")
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError(f"port must be 1 to 65535, not {port}")
    return port


class BadArguments(Exception):
    """A mistyped flag while there is no console (pythonw); main() logs it and shows it."""


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):
        if sys.stderr is None:          # pythonw: argparse would print to nowhere and exit silently
            raise BadArguments(f"{message}. Usage: {self.format_usage().strip()}")
        super().error(message)


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = _Parser(prog="python -m daybook", description="Start SAM Daybook.")
    parser.add_argument("--profile", type=str.lower, choices=("real", "demo", "acceptance"), default=None,
                        help="profile to run (default: SAM_DAYBOOK_PROFILE, else real)")
    parser.add_argument("--no-window", action="store_true", help="start the server without opening a window")
    parser.add_argument("--port", type=_port_number, default=None,
                        help="port for this run (default: the port setting)")
    return parser.parse_args(argv)


def app_log_path(logs_dir) -> Path:
    return Path(logs_dir) / "app.log"


def redirect_stdio(logs_dir) -> bool:
    """When sys.stdout or sys.stderr is None (pythonw), send both to logs_dir/app.log.

    Line-buffered UTF-8, so stray prints and tracebacks land in the log instead
    of crashing or vanishing. Returns True when it redirected.
    """
    if sys.stdout is not None and sys.stderr is not None:
        return False
    path = app_log_path(logs_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = open(path, "a", encoding="utf-8", errors="backslashreplace", buffering=1)
    sys.stdout = stream
    sys.stderr = stream
    return True


def trim_log(path: Path, max_bytes: int = LOG_MAX_BYTES) -> None:
    """Keep app.log small: past max_bytes it becomes app.log.1 (replacing the old one)."""
    try:
        if path.stat().st_size > max_bytes:
            os.replace(path, path.with_name(path.name + ".1"))
    except OSError:
        pass  # missing, or held open by the running instance


def build_log_config(log_path) -> Dict[str, Any]:
    """Logging dictConfig for the app and Uvicorn: one file handler, nothing on stdout or stderr."""
    fmt = "%(asctime)s %(levelname)s %(name)s: %(message)s"
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "default": {"format": fmt},
            "access": {"format": fmt},
        },
        "handlers": {
            "file": {
                "class": "logging.FileHandler",
                "filename": str(log_path),
                "encoding": "utf-8",
                "formatter": "default",
            },
        },
        "loggers": {
            "uvicorn": {"handlers": ["file"], "level": "INFO", "propagate": False},
            "uvicorn.error": {"level": "INFO"},
            "uvicorn.access": {"handlers": ["file"], "level": "WARNING", "propagate": False},
        },
        "root": {"handlers": ["file"], "level": "INFO"},
    }


def configure_logging(logs_dir) -> None:
    path = app_log_path(logs_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    logging.config.dictConfig(build_log_config(path))
    logging.captureWarnings(True)


def fallback_logs_dir() -> Path:
    """%LOCALAPPDATA%\\SAM Daybook\\logs: where a launch logs when its own logs folder cannot be written."""
    return places.local_app_data() / places.APP_FOLDER / "logs"


def _log_into(logs_dir: Path) -> Optional[Exception]:
    """Trim logs_dir\\app.log, log to it, and point pythonw's stdout and stderr at it. None when that worked, else
    the error. Logging is set up before the redirect: it opens app.log, so a file that cannot be written fails
    there, and stdout and stderr stay as they were for the next folder."""
    try:
        logs_dir.mkdir(parents=True, exist_ok=True)
        trim_log(app_log_path(logs_dir))
        configure_logging(logs_dir)
        redirect_stdio(logs_dir)
    except Exception as exc:
        return exc
    return None


def prepare_logging(logs_dir) -> Path:
    """Trim logs_dir\\app.log, log to it, and point pythonw's stdout and stderr at it. Returns the folder used and
    never raises.

    When logs_dir cannot be written (a file in its place, no permission, a read-only or full drive), all of that
    happens in fallback_logs_dir() instead, so a launch that fails still leaves a log. When neither can be written,
    logs_dir is returned and nothing is logged; show_error's message box still tells the user.
    """
    first = Path(logs_dir)
    problem = _log_into(first)
    if problem is None:
        return first
    try:
        fallback = fallback_logs_dir()
    except Exception:                   # no LOCALAPPDATA and no home folder either
        return first
    if fallback == first or _log_into(fallback) is not None:
        return first
    log.warning("could not write the logs folder %s (%s); logging in %s instead", first, problem, fallback)
    return fallback


def logs_before_a_profile() -> Path:
    """Where main() logs a failure that comes before there is a profile (a mistyped flag, an unknown profile): the
    real profile's logs folder (places.data_dirs), so a copy started from a drive writes nothing onto it."""
    try:
        return places.data_dirs(config.APP_DIR)[1]
    except OSError:                     # the app folder cannot be read
        return fallback_logs_dir()


def process_start_time() -> float:
    """Wall-clock time this process was created (GetProcessTimes); the current time as a fallback."""
    try:
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        kernel32.GetProcessTimes.restype = wintypes.BOOL
        times = [wintypes.FILETIME() for _ in range(4)]
        if kernel32.GetProcessTimes(kernel32.GetCurrentProcess(), *[ctypes.byref(t) for t in times]):
            ticks = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime   # 100 ns since 1601
            return ticks / 10_000_000 - 11_644_473_600
    except Exception:
        pass
    return time.time()


MB_ICONERROR, MB_SETFOREGROUND, MB_TOPMOST = 0x10, 0x10000, 0x40000


def _message_box(text: str) -> None:
    """Show text in a Windows message box with the error icon, in front of the app window that may already be open;
    returns when it is closed."""
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, "SAM Daybook", MB_ICONERROR | MB_SETFOREGROUND | MB_TOPMOST)
    except Exception:
        log.warning("could not show the message box", exc_info=True)


_held_boxes = threading.local()     # run() keeps a launch's message boxes here until it has let go of the lock


def show_error(text: str) -> None:
    """Log an error, and with no console (pythonw) also show it in a message box, since nothing else would.

    Inside run() the box waits until the launch has released the instance lock and removed data\\instance.json: a
    box stays open until it is closed, and a second launch meanwhile would otherwise wait for the lock and then say
    that SAM Daybook is still starting.
    """
    log.error("%s", text)
    if not NO_CONSOLE:
        return
    later = getattr(_held_boxes, "texts", None)
    if later is not None:
        later.append(text)
    else:
        _message_box(text)


def ports_busy(first: int, last: int, log_path) -> str:
    """The message for ports first to last all taken by other programs; first == last names one port."""
    if first == last:
        return PORT_BUSY.format(port=first, log=log_path)
    return PORTS_BUSY.format(first=first, last=last, log=log_path)


# ---------------------------------------------------------------------------
# Single instance
# ---------------------------------------------------------------------------

def read_port(profile: config.Profile) -> int:
    """Port from the settings table (plain sqlite3, read-only), else the profile default."""
    default = int(profile.default_settings().get("port") or 8770)
    path = Path(profile.db_path)
    if not path.exists():
        return default
    try:
        conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
        try:
            row = conn.execute("SELECT value FROM settings WHERE key='port'").fetchone()
        finally:
            conn.close()
        return int(json.loads(row[0])) if row else default
    except (sqlite3.Error, ValueError, TypeError):
        return default


def read_install_id(profile: config.Profile) -> Optional[str]:
    """The install id of the profile's database (plain sqlite3, read-only, like read_port), or None: no database
    yet, or none that a server has opened since install ids came in (Database.install_id makes it)."""
    path = Path(profile.db_path)
    if not path.exists():
        return None
    try:
        conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
        try:
            row = conn.execute("SELECT value FROM meta WHERE key='install_id'").fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    return str(row[0]) if row and row[0] else None


def instance_path(profile: config.Profile) -> Path:
    """data\\instance.json: the port and pid of the running server (written once it listens)."""
    return Path(profile.data_dir) / "instance.json"


def read_instance_port(profile: config.Profile) -> Optional[int]:
    """The port the running server listens on, as it recorded it, or None.

    It differs from the port setting after a port change in Settings (that applies after
    Quit) or a launch with --port. A file left by a crash names a port nothing answers on.
    """
    try:
        port = json.loads(instance_path(profile).read_text(encoding="utf-8")).get("port")
    except (OSError, ValueError, AttributeError):
        return None
    return port if isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535 else None


def write_instance(profile: config.Profile, port: int) -> None:
    try:
        instance_path(profile).parent.mkdir(parents=True, exist_ok=True)
        instance_path(profile).write_text(json.dumps({"port": port, "pid": os.getpid()}), encoding="utf-8")
    except OSError:
        log.warning("could not record the port in %s", instance_path(profile), exc_info=True)


def remove_instance(profile: config.Profile) -> None:
    try:
        instance_path(profile).unlink()
    except OSError:
        pass


def port_is_free(port: int) -> bool:
    """True when nothing listens on 127.0.0.1:port.

    A bind test answers instantly; a refused connect on Windows takes about 2 s.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((HOST, port))
        except OSError:
            return False
    return True


def ping(port: int, timeout: float = PING_TIMEOUT_S) -> Optional[Dict[str, Any]]:
    """GET /api/ping on 127.0.0.1 (no proxy). The parsed JSON object, or None."""
    import http.client          # imported here: a cold first launch never pings, so it skips these
    import urllib.request
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(f"http://{HOST}:{port}/api/ping", headers={"Accept": "application/json"})
    try:
        with opener.open(request, timeout=timeout) as response:
            data = json.loads(response.read(65536).decode("utf-8"))
    except (OSError, ValueError, http.client.HTTPException):
        return None
    return data if isinstance(data, dict) else None


def is_our_server(info: Optional[Dict[str, Any]], profile_name: str, install_id: Optional[str]) -> bool:
    """info (a /api/ping answer) is SAM Daybook for this profile and this database: the same non-empty install id.

    Another copy of the app on this PC answers for the same profile name but with its own database's id, and a
    server from before install ids sends none; neither counts, so a launch never opens a window on their notes.
    """
    return (bool(info) and info.get("app") == APP_ID and info.get("profile") == profile_name
            and bool(install_id) and info.get("install_id") == install_id)


def check_port(port: int, profile_name: str, install_id: Optional[str]) -> str:
    """'free' (nothing listening), 'ours' (Daybook for this profile and database, see is_our_server), 'copy'
    (another copy of Daybook, or another profile: SAM Daybook with another database), or 'other' (another program).
    """
    if port_is_free(port):
        return "free"
    info = ping(port)
    if is_our_server(info, profile_name, install_id):
        return "ours"
    if info and info.get("app") == APP_ID:
        if info.get("profile") != profile_name:
            log.warning("port %d answers for SAM Daybook profile %r, not %r", port, info.get("profile"), profile_name)
        else:
            log.warning("port %d answers for SAM Daybook with install id %r, not this database's %r (another copy, "
                        "or a server from before install ids)", port, info.get("install_id"), install_id)
        return "copy"
    log.warning("port %d is in use and does not answer as SAM Daybook", port)
    return "other"


def ports_to_try(preferred: int) -> range:
    """The ports pick_port tries, in order: preferred and the ones after it, PORT_TRIES in all, none past 65535."""
    return range(preferred, min(preferred + PORT_TRIES, 65536))


def pick_port(preferred: int, profile_name: str, install_id: Optional[str],
              seen: Optional[Dict[int, str]] = None) -> Tuple[str, int]:
    """Where a launch without --port goes: the first of ports_to_try(preferred) that check_port finds ours or free.

    ("ours", port) when this profile's server answers there (it moved there when it started), ("free", port) when
    nothing listens there, ("none", preferred) when other programs, or other copies of the app, hold all of them.
    seen, when given, gets what check_port found on each port tried (port_to_remember reads it).
    """
    for port in ports_to_try(preferred):
        found = check_port(port, profile_name, install_id)
        if seen is not None:
            seen[port] = found
        if found in ("ours", "free"):
            return found, port
    return "none", preferred


def port_to_remember(chosen: int, preferred: int, explicit: bool, passed: Iterable[str] = ()) -> Optional[int]:
    """The port to store as the port setting: chosen when pick_port moved off preferred (the port setting), else
    None. A --port (explicit) is for one run only and is never stored.

    passed is what check_port found on the ports this launch passed over. When another copy of the app held one
    ('copy'), the move is for this launch only: that copy is usually there for a while (a copy Set up just started,
    a test copy), and on the port setting are this copy's crash journals and recent vendors (Edge keeps them per
    port), so the next launch tries it again. A move past other programs only is stored.
    """
    if explicit or chosen == preferred or "copy" in passed:
        return None
    return chosen


def remember_port(ctx, port: int) -> None:
    """Store port as the port setting when it differs from it, so the next launch starts on the port this one
    moved to."""
    before = ctx.settings.get("port")
    if before != port:
        ctx.settings.set("port", port)
        log.info("port setting changed from %s to %d, the port this launch moved to", before, port)


class InstanceLock:
    """Exclusive lock on a profile's instance.lock (msvcrt.locking on byte 0).

    Windows drops the lock when the process exits or crashes, so it never goes stale.
    """

    def __init__(self, path) -> None:
        self.path = Path(path)
        self._fh = None

    @property
    def held(self) -> bool:
        return self._fh is not None

    def acquire(self) -> bool:
        """Try once, without waiting. True when this object holds the lock."""
        if self._fh is not None:
            return True
        import msvcrt
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.path, "a+b")
        try:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            fh.close()
            return False
        self._fh = fh
        return True

    def release(self) -> None:
        fh, self._fh = self._fh, None
        if fh is None:
            return
        import msvcrt
        try:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        finally:
            fh.close()


# ---------------------------------------------------------------------------
# Window
# ---------------------------------------------------------------------------

def registry_edge_paths() -> List[str]:
    """msedge.exe paths from the App Paths key, HKLM first, then HKCU."""
    try:
        import winreg
    except ImportError:
        return []
    found: List[str] = []
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(hive, EDGE_APP_PATHS_KEY) as key:
                value, _kind = winreg.QueryValueEx(key, "")
        except OSError:
            continue
        if isinstance(value, str) and value.strip():
            found.append(os.path.expandvars(value.strip().strip('"')))
    return found


def find_edge() -> Optional[str]:
    """First existing msedge.exe: App Paths registry key, then the two Program Files paths."""
    for path in registry_edge_paths() + list(EDGE_FALLBACK_PATHS):
        if path and os.path.isfile(path):
            return path
    return None


def app_url(port: int) -> str:
    return f"http://{HOST}:{port}/"


def open_window(port: int) -> str:
    """Open the app in an Edge app-mode window (detached); fall back to the default browser."""
    url = app_url(port)
    edge = find_edge()
    if edge:
        try:
            subprocess.Popen(
                [edge, f"--app={url}", f"--window-size={WINDOW_SIZE}"],
                creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                close_fds=True)
            return "edge"
        except OSError:
            log.exception("could not start Edge at %s", edge)
    import webbrowser
    webbrowser.open(url)
    return "browser"


# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------

def wait_for_other(profile: config.Profile, port: int, lock: InstanceLock, open_ui: bool) -> Optional[int]:
    """Another launcher holds the lock. Exit code once its server answers; None if we got the lock.

    The other server may listen on another port than ours (it was started with --port),
    so the port it recorded is pinged too. Plain pings here (no bind probe), so this loop
    can never take the port while the other launcher is binding it. The install id is
    read again on each try: on a first start, the other launcher makes the database
    while this one waits.
    """
    deadline = time.monotonic() + LOCK_WAIT_S
    while time.monotonic() < deadline:
        install_id = read_install_id(profile)
        recorded = read_instance_port(profile)
        for candidate in [port] + ([recorded] if recorded and recorded != port else []):
            if is_our_server(ping(candidate, timeout=0.5), profile.name, install_id):
                log.info("another launcher started SAM Daybook on port %d; %s", candidate,
                         "opening a window" if open_ui else "done")
                if open_ui:
                    open_window(candidate)
                return 0
        if lock.acquire():
            return None
        time.sleep(0.2)
    log.warning("another launcher holds %s, and no server answered within %g s", profile.lock_path, LOCK_WAIT_S)
    show_error(ALREADY_STARTING)
    return 1


def make_shutdown(ctx, server) -> Any:
    """ctx.shutdown for Quit: flush queued writes, then ask Uvicorn to stop."""
    def shutdown() -> None:
        log.info("quit: flushing queued writes")
        try:
            if ctx.jobs is not None:
                ctx.jobs.stop(flush=True)
        except Exception:
            log.exception("flushing jobs failed")
        server.should_exit = True
    return shutdown


def wait_until_started(server, thread: threading.Thread, timeout: float = START_TIMEOUT_S) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if server.started:
            return True
        if not thread.is_alive():
            return False
        time.sleep(0.01)
    return bool(server.started)


def bind_listener(port: int, tries: int = 5) -> socket.socket:
    """Listen on 127.0.0.1:port before the web stack loads.

    Importing FastAPI takes about a second, so the window opens first: the
    browser's request waits in this socket's backlog until Uvicorn takes the
    socket over, instead of being refused. A second launcher started at the same
    moment probes the port with a brief bind (port_is_free), which can make this
    bind fail for an instant, so it is tried a few times, 50 ms apart. Raises
    OSError when the port stays taken.
    """
    for attempt in range(1, tries + 1):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind((HOST, port))
            sock.listen(128)
            return sock
        except OSError:
            sock.close()
            if attempt == tries:
                raise
            time.sleep(0.05)
    raise OSError(f"could not listen on port {port}")      # not reached


def preload_web_server() -> threading.Thread:
    """Import Uvicorn and fill platform's uname cache in a background thread.

    Meanwhile the main thread imports FastAPI and builds the app. Much of that time is
    file and DLL loading, which runs outside the GIL, so the two overlap (about 0.3 s
    saved on this PC). Uvicorn also calls platform.system() just before it serves a
    socket it was handed; on Windows the first call runs a WMI query (about 0.2 s here),
    so that runs now too. A failure here is harmless: the main thread imports Uvicorn
    itself, and Uvicorn fills the cache itself.
    """
    def run() -> None:
        try:
            import uvicorn            # noqa: F401
            import uvicorn.server     # noqa: F401
            import platform
            platform.uname()
        except Exception:
            log.debug("preloading the web server failed", exc_info=True)

    thread = threading.Thread(target=run, name="daybook-preload", daemon=True)
    thread.start()
    return thread


def import_beside(name: str, preload: threading.Thread) -> Any:
    """importlib.import_module(name) while the preload thread imports Uvicorn.

    Python refuses, very rarely, an import that would deadlock with another thread's
    import ("deadlock detected"); then wait for the preload and import once more.
    """
    try:
        return importlib.import_module(name)
    except RuntimeError as exc:
        if "deadlock" not in str(exc):
            raise
        log.warning("importing %s raced the preload thread (%s); trying again", name, exc)
        preload.join(30)
        return importlib.import_module(name)


# what build_context imports (daybook.context imports the rest when it builds the context)
CONTEXT_MODULES = ("daybook.context", "daybook.store", "daybook.feed", "daybook.vendor_sync", "daybook.mirror",
                   "daybook.jobs")


def build_app_context(profile: config.Profile, preload: threading.Thread) -> Any:
    """build_context(profile, with_jobs=True), its modules imported while Uvicorn loads beside it."""
    for name in CONTEXT_MODULES:
        import_beside(name, preload)
    return import_beside("daybook.context", preload).build_context(profile, with_jobs=True)


def create_web_app(ctx, preload: threading.Thread) -> Any:
    """daybook.app.create_app(ctx), imported while the preload thread imports Uvicorn."""
    return import_beside("daybook.app", preload).create_app(ctx)


def serve(profile: config.Profile, port: int, *, open_ui: bool, started: float,
          remember: Optional[int] = None) -> int:
    """Run the server until Quit. Caller holds the instance lock. remember (port_to_remember), when not None,
    becomes the port setting once the context exists."""
    log_path = app_log_path(profile.logs_dir)
    try:
        sock = bind_listener(port)
    except OSError as exc:
        log.warning("could not listen on %s:%d (%s)", HOST, port, exc.strerror or exc)
        show_error(ports_busy(port, port, log_path))
        return 1
    log.info("listening on %s (%.2f s after process start)", app_url(port), time.time() - started)
    write_instance(profile, port)      # a later launch finds this server even after a port change
    try:
        return _serve_listening(profile, port, sock, open_ui=open_ui, started=started, log_path=log_path,
                                remember=remember)
    finally:
        remove_instance(profile)


def _serve_listening(profile: config.Profile, port: int, sock: socket.socket, *, open_ui: bool, started: float,
                     log_path: Path, remember: Optional[int]) -> int:
    """serve() once the socket listens: open the window, build the app, run Uvicorn until Quit."""
    if open_ui:
        how = open_window(port)
        log.info("window launched with %s (%.2f s after process start)", how, time.time() - started)
    from daybook.db import NewerDatabase        # before the preload thread starts; a second launch never loads it
    ctx = None
    try:
        preload = preload_web_server()          # Uvicorn loads while the context is built (SPEC 4: 2 s)
        ctx = build_app_context(profile, preload)
        ctx.port = port
        if remember is not None:
            remember_port(ctx, remember)        # the next launch starts on the port this one moved to
        app = create_web_app(ctx, preload)
        import uvicorn
        server = uvicorn.Server(uvicorn.Config(
            app, host=HOST, port=port, log_config=build_log_config(log_path),
            access_log=False, timeout_graceful_shutdown=5))
    except Exception as exc:
        if isinstance(exc, NewerDatabase):      # a newer copy of the app upgraded it: what to do, not "send the log"
            log.error("%s has schema version %d, from a newer SAM Daybook", profile.db_path, exc.version)
            message = str(exc)
        else:
            log.exception("could not create the app")
            message = COULD_NOT_START.format(log=log_path)
        sock.close()
        if ctx is not None:
            ctx.close()
        show_error(message)
        return 1
    ctx.shutdown = make_shutdown(ctx, server)
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, name="daybook-server", daemon=True)
    thread.start()
    if not wait_until_started(server, thread):
        log.error("the web server did not start serving within %g s", START_TIMEOUT_S)
        server.should_exit = True
        thread.join(5)
        sock.close()
        ctx.close()
        show_error(COULD_NOT_START.format(log=log_path))
        return 1
    log.info("serving on %s (%.2f s after process start)", app_url(port), time.time() - started)
    ctx.jobs.start()
    ctx.jobs.run_startup()
    while thread.is_alive():
        try:
            thread.join(0.5)
        except KeyboardInterrupt:
            log.info("interrupted; shutting down")
            ctx.shutdown()
    ctx.close()           # flushes anything queued after Quit, then closes the database
    if not server.should_exit:
        log.error("server stopped unexpectedly")
        return 1
    log.info("stopped")
    return 0


def run(profile: config.Profile, port: Optional[int] = None, *, open_ui: bool = True,
        started: Optional[float] = None) -> int:
    """Single-instance launch for profile.

    port (--port) is the port for this run only, used as is. Without it the launch uses the port setting, or, when
    other programs hold that port, the first free one after it (pick_port), which then becomes the port setting
    (port_to_remember). With no console, a failure's message box shows once the launch has let go of the instance
    lock and data\\instance.json (show_error).
    """
    boxes: List[str] = []
    _held_boxes.texts = boxes
    try:
        return _launch(profile, port, open_ui=open_ui, started=started)
    finally:
        _held_boxes.texts = None
        for text in boxes:
            _message_box(text)


def _open_running(port: int, open_ui: bool, started: float) -> int:
    """This profile's server answers on port: open another window there (or nothing, with --no-window)."""
    log.info("already running on port %d; %s (%.2f s after process start)", port,
             "opening a window" if open_ui else "nothing to do", time.time() - started)
    if open_ui:
        open_window(port)
    return 0


def _launch(profile: config.Profile, port: Optional[int], *, open_ui: bool, started: Optional[float]) -> int:
    """run(), before its message boxes show."""
    started = started or time.time()
    explicit = bool(port)
    preferred = port or read_port(profile)
    install_id = read_install_id(profile)       # None before the database exists: then no server is ours
    seen: Dict[int, str] = {}                   # what held each port pick_port tried
    if explicit:
        found, chosen = check_port(preferred, profile.name, install_id), preferred
    else:
        found, chosen = pick_port(preferred, profile.name, install_id, seen)
    if found == "ours":
        return _open_running(chosen, open_ui, started)
    running = read_instance_port(profile)
    if running and running != chosen and check_port(running, profile.name, install_id) == "ours":
        # the port setting changed (it applies after Quit), or the server was started with --port
        log.info("already running on port %d (port %d applies after Quit); %s", running, preferred,
                 "opening a window" if open_ui else "nothing to do")
        if open_ui:
            open_window(running)
        return 0
    lock = InstanceLock(profile.lock_path)
    if not lock.acquire():
        code = wait_for_other(profile, chosen, lock, open_ui)
        if code is not None:
            return code
        if not explicit:
            # the launcher that held the lock stopped without serving: what it held may be free again, and the
            # database it made has an install id now, so the port picked before the wait is out of date
            seen = {}
            found, chosen = pick_port(preferred, profile.name, read_install_id(profile), seen)
    try:
        if found == "ours":
            return _open_running(chosen, open_ui, started)
        if found == "none":
            tried = ports_to_try(preferred)
            show_error(ports_busy(tried[0], tried[-1], app_log_path(profile.logs_dir)))
            return 1
        if chosen != preferred:
            log.info("port %d is in use (%s); starting on port %d, the next free one", preferred,
                     "another copy of SAM Daybook" if seen.get(preferred) == "copy" else "another program", chosen)
        return serve(profile, chosen, open_ui=open_ui, started=started,
                     remember=port_to_remember(chosen, preferred, explicit, seen.values()))
    finally:
        lock.release()


def main(argv: Optional[List[str]] = None) -> int:
    started = process_start_time()
    try:
        args = parse_args(argv)
    except BadArguments as exc:
        prepare_logging(logs_before_a_profile())
        show_error(f"SAM Daybook did not start: {exc}. Check the shortcut or Start SAM Daybook.cmd.")
        return 2
    try:
        profile = config.resolve_profile(args.profile)
    except ValueError as exc:       # an unknown name in SAM_DAYBOOK_PROFILE
        prepare_logging(logs_before_a_profile())
        show_error(f"SAM Daybook did not start. {exc}")
        return 2
    except Exception:               # the app folder or LOCALAPPDATA cannot be read
        logs_dir = prepare_logging(logs_before_a_profile())
        log.exception("could not find the data folder")
        show_error(COULD_NOT_START.format(log=app_log_path(logs_dir)))
        return 1
    logs_dir = prepare_logging(profile.logs_dir)
    if logs_dir != profile.logs_dir:        # its own cannot be written: the app's logs go where this one went
        profile = dataclasses.replace(profile, logs_dir=logs_dir)
    log.info("SAM Daybook %s launching (profile %s, pid %d, %s)", __version__, profile.name, os.getpid(),
             Path(sys.executable).name)
    problem = places.storage_problem(profile.data_dir)
    if problem:                     # notes there could be lost to sync, a dropped share or a pulled drive
        show_error(DATA_FOLDER_REFUSED.format(folder=profile.data_dir, problem=problem))
        return 2
    try:
        return run(profile, args.port, open_ui=not args.no_window, started=started)
    except Exception:
        log.exception("launcher failed")
        show_error(STOPPED.format(log=app_log_path(profile.logs_dir)))
        return 1


if __name__ == "__main__":
    sys.exit(main())
