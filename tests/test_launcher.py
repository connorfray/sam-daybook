"""Launcher, shortcuts, icon, and the .cmd file.

daybook.app is written separately, so the full launch is checked in a child
process against a stand-in app that answers /api/ping and /api/quit. Nothing
here opens a real window or touches the real desktop or Startup folder.
"""
from __future__ import annotations

import contextlib
import http.server
import importlib.util
import json
import os
import shutil
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zlib
from pathlib import Path

import pytest

import daybook.__main__ as launcher
from daybook import config, shortcuts
from daybook.context import build_context

ROOT = Path(__file__).resolve().parent.parent


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def free_ports(count: int) -> int:
    """The first of count ports in a row that are all free now (the first one from the OS, like free_port)."""
    for _ in range(100):
        first = free_port()
        if first + count - 1 <= 65535 and all(launcher.port_is_free(first + i) for i in range(1, count)):
            return first
    raise RuntimeError(f"found no {count} free ports in a row")


@contextlib.contextmanager
def listening(port: int):
    """Another program on 127.0.0.1:port: it takes connections and never answers them."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", port))
        sock.listen()
        yield sock


def start_ping_server(body: dict, port: int = 0):
    """Tiny stdlib HTTP server answering GET /api/ping with body."""
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/api/ping":
                self.send_error(404)
                return
            data = json.dumps(body).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@pytest.fixture
def ping_server():
    """A server answering /api/ping as SAM Daybook for the profile "test", with its own install id (another
    database than any test profile's until a test sets body["install_id"])."""
    body = {"app": "sam-daybook", "profile": "test", "version": "1.0.0", "pid": 1, "install_id": "f" * 32}
    server = start_ping_server(body)
    yield server.server_address[1], body
    server.shutdown()
    server.server_close()


def install_id_of(profile) -> str:
    """Make the profile's database, as a launch does (build_context), and return its install id."""
    ctx = build_context(profile)
    try:
        return ctx.db.install_id()
    finally:
        ctx.close()


def run_python(code: str, *args: str, timeout: float = 60) -> subprocess.CompletedProcess:
    """Run code in a child Python from the repo folder, with LOCALAPPDATA at this test's temp folder.

    conftest points LOCALAPPDATA there for every test; it is checked and passed on here, so a child that logs or
    keeps data in LOCALAPPDATA (main() before a profile exists, the fallback logs folder) never writes in the real one.
    """
    local_app_data = Path(os.environ["LOCALAPPDATA"])
    assert local_app_data.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()), local_app_data
    return subprocess.run([sys.executable, "-c", code, *args], cwd=ROOT, capture_output=True, text=True,
                          encoding="utf-8", timeout=timeout, env=dict(os.environ, LOCALAPPDATA=str(local_app_data)))


# ---------------------------------------------------------------------------
# arguments
# ---------------------------------------------------------------------------

def test_parse_args_defaults():
    args = launcher.parse_args([])
    assert args.profile is None
    assert args.no_window is False
    assert args.port is None


def test_parse_args_flags():
    args = launcher.parse_args(["--profile", "Acceptance", "--no-window", "--port", "8790"])
    assert args.profile == "acceptance"
    assert args.no_window is True
    assert args.port == 8790


@pytest.mark.parametrize("argv", [["--profile", "test"], ["--port", "0"], ["--port", "abc"], ["--port", "70000"]])
def test_parse_args_rejects_bad_values(argv):
    with pytest.raises(SystemExit):
        launcher.parse_args(argv)


# ---------------------------------------------------------------------------
# Edge discovery and the window
# ---------------------------------------------------------------------------

def test_find_edge_prefers_the_registry(monkeypatch, tmp_path):
    edge = tmp_path / "registry" / "msedge.exe"
    edge.parent.mkdir()
    edge.write_bytes(b"")
    fallback = tmp_path / "pf" / "msedge.exe"
    fallback.parent.mkdir()
    fallback.write_bytes(b"")
    monkeypatch.setattr(launcher, "registry_edge_paths", lambda: [str(edge)])
    monkeypatch.setattr(launcher, "EDGE_FALLBACK_PATHS", (str(fallback),))
    assert launcher.find_edge() == str(edge)


def test_find_edge_falls_back_to_program_files_in_order(monkeypatch, tmp_path):
    x86 = tmp_path / "x86" / "msedge.exe"
    x64 = tmp_path / "x64" / "msedge.exe"
    x64.parent.mkdir()
    x64.write_bytes(b"")
    monkeypatch.setattr(launcher, "registry_edge_paths", lambda: [str(tmp_path / "gone" / "msedge.exe")])
    monkeypatch.setattr(launcher, "EDGE_FALLBACK_PATHS", (str(x86), str(x64)))
    assert launcher.find_edge() == str(x64)
    x86.parent.mkdir()
    x86.write_bytes(b"")
    assert launcher.find_edge() == str(x86)


def test_find_edge_none_when_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(launcher, "registry_edge_paths", lambda: [])
    monkeypatch.setattr(launcher, "EDGE_FALLBACK_PATHS", (str(tmp_path / "a.exe"), str(tmp_path / "b.exe")))
    assert launcher.find_edge() is None


def test_fallback_paths_match_the_brief():
    assert launcher.EDGE_FALLBACK_PATHS == (
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    )


def test_registry_edge_paths_reads_hklm_then_hkcu(monkeypatch, tmp_path):
    import winreg
    opened = []

    class FakeKey:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_open(hive, path):
        opened.append((hive, path))
        if hive == winreg.HKEY_LOCAL_MACHINE:
            raise FileNotFoundError(path)
        return FakeKey()

    def fake_query(key, name):
        assert name == ""
        return '"%DAYBOOK_TEST_EDGE%\\msedge.exe"', winreg.REG_EXPAND_SZ

    monkeypatch.setattr(winreg, "OpenKey", fake_open)
    monkeypatch.setattr(winreg, "QueryValueEx", fake_query)
    monkeypatch.setenv("DAYBOOK_TEST_EDGE", str(tmp_path))
    assert launcher.registry_edge_paths() == [str(tmp_path) + "\\msedge.exe"]
    assert [hive for hive, _ in opened] == [winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER]
    assert {path for _, path in opened} == {launcher.EDGE_APP_PATHS_KEY}


def test_open_window_starts_edge_in_app_mode(monkeypatch):
    started = []

    class FakePopen:
        def __init__(self, args, **kwargs):
            started.append((args, kwargs))

    monkeypatch.setattr(launcher, "find_edge", lambda: r"C:\Edge\msedge.exe")
    monkeypatch.setattr(launcher.subprocess, "Popen", FakePopen)
    assert launcher.open_window(8790) == "edge"
    args, kwargs = started[0]
    assert args == [r"C:\Edge\msedge.exe", "--app=http://127.0.0.1:8790/", "--window-size=1440,900"]
    assert kwargs["creationflags"] & subprocess.DETACHED_PROCESS


def test_open_window_falls_back_to_the_default_browser(monkeypatch):
    import webbrowser
    opened = []
    monkeypatch.setattr(launcher, "find_edge", lambda: None)
    monkeypatch.setattr(webbrowser, "open", lambda url: opened.append(url) or True)
    assert launcher.open_window(8790) == "browser"
    assert opened == ["http://127.0.0.1:8790/"]


# ---------------------------------------------------------------------------
# single instance: ping, port check, lock
# ---------------------------------------------------------------------------

def test_ping_matches_app_and_profile(ping_server):
    port, body = ping_server
    info = launcher.ping(port)
    assert info == body
    ours = body["install_id"]
    assert launcher.is_our_server(info, "test", ours) is True
    assert launcher.is_our_server(info, "acceptance", ours) is False
    assert launcher.check_port(port, "test", ours) == "ours"
    assert launcher.check_port(port, "real", ours) == "copy"              # SAM Daybook for another profile
    assert launcher.check_port(port, "test", "e" * 32) == "copy"          # another copy's database


def test_ping_rejects_another_app(ping_server):
    port, body = ping_server
    body["app"] = "some-other-app"
    assert launcher.is_our_server(launcher.ping(port), "test", body["install_id"]) is False
    assert launcher.check_port(port, "test", body["install_id"]) == "other"


def test_a_server_with_another_install_id_is_not_ours():
    # another copy of the app on this PC: the same app and profile name, its own database
    assert not launcher.is_our_server({"app": "sam-daybook", "profile": "real", "install_id": "b" * 32},
                                      "real", "a" * 32)
    assert launcher.is_our_server({"app": "sam-daybook", "profile": "real", "install_id": "a" * 32}, "real", "a" * 32)


def test_a_server_without_an_install_id_is_not_ours():
    assert not launcher.is_our_server({"app": "sam-daybook", "profile": "real"}, "real", "a" * 32)
    # an empty id never matches, not even another empty one
    for theirs, ours in (("", ""), (None, None), ("", None), (None, "")):
        info = {"app": "sam-daybook", "profile": "real", "install_id": theirs}
        assert not launcher.is_our_server(info, "real", ours), (theirs, ours)


def test_no_database_yet_means_no_server_is_ours(profile, ping_server):
    assert launcher.read_install_id(profile) is None
    assert launcher.check_port(ping_server[0], "test", None) == "copy"   # SAM Daybook, but never this database
    assert not profile.db_path.exists()                      # read-only, like read_port: nothing is made
    made = install_id_of(profile)
    assert launcher.read_install_id(profile) == made and len(made) == 32


def test_ping_none_for_non_json_and_missing_path(ping_server):
    port, _ = ping_server
    assert launcher.is_our_server(None, "test", "a" * 32) is False
    assert launcher.is_our_server({}, "test", "a" * 32) is False
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), http.server.SimpleHTTPRequestHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        assert launcher.ping(server.server_address[1]) is None     # 404, not our ping
    finally:
        server.shutdown()
        server.server_close()


def test_free_port_is_detected_without_waiting():
    port = free_port()
    t0 = time.monotonic()
    assert launcher.check_port(port, "test", None) == "free"
    assert time.monotonic() - t0 < 0.5      # a refused connect on Windows would take about 2 s


def test_lock_second_acquire_fails_while_held(tmp_path):
    path = tmp_path / "data" / "instance.lock"
    first = launcher.InstanceLock(path)
    second = launcher.InstanceLock(path)
    assert first.acquire() is True
    assert first.held
    assert second.acquire() is False
    first.release()
    assert not first.held
    assert second.acquire() is True
    second.release()


def test_lock_is_held_across_processes(tmp_path):
    path = tmp_path / "instance.lock"
    code = ("import sys; from daybook.__main__ import InstanceLock; lock = InstanceLock(sys.argv[1]); "
            "print(lock.acquire(), flush=True); sys.stdin.read()")
    child = subprocess.Popen([sys.executable, "-c", code, str(path)], cwd=ROOT, stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, text=True)
    try:
        assert child.stdout.readline().strip() == "True"
        assert launcher.InstanceLock(path).acquire() is False
    finally:
        child.stdin.close()
        child.wait(30)
    lock = launcher.InstanceLock(path)
    assert lock.acquire() is True          # released when the other process exits
    lock.release()


def test_read_port_from_settings(profile):
    assert launcher.read_port(profile) == 8799          # no database yet: profile default
    ctx = build_context(profile)
    ctx.settings.set("port", 8791)
    ctx.close()
    assert launcher.read_port(profile) == 8791


def test_read_port_while_the_app_holds_the_database(profile):
    ctx = build_context(profile)                        # the running server keeps its connection open
    try:
        ctx.settings.set("port", 8792)
        assert launcher.read_port(profile) == 8792
    finally:
        ctx.close()


def test_fast_path_does_not_import_the_web_stack(tmp_path):
    code = ("import sys; from daybook import config; import daybook.__main__ as m; "
            "p = config.custom_profile('t', sys.argv[1]); m.read_port(p); "
            "m.check_port(int(sys.argv[2]), 't', m.read_install_id(p)); "
            "print([n for n in ('fastapi', 'uvicorn', 'starlette', 'daybook.app') if n in sys.modules])")
    done = run_python(code, str(tmp_path), str(free_port()))
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "[]"


def test_second_launch_opens_a_window_and_takes_no_lock(ping_server, profile, monkeypatch):
    port, body = ping_server
    body["install_id"] = install_id_of(profile)          # the running server serves this profile's database
    opened = []
    monkeypatch.setattr(launcher, "open_window", lambda p: opened.append(p) or "test")
    assert launcher.run(profile, port, open_ui=True) == 0
    assert opened == [port]
    assert not profile.lock_path.exists()


def test_a_launch_never_opens_another_copys_window(ping_server, profile, monkeypatch):
    # another copy of the app on this PC (its own database) answers on this profile's port with the same app and
    # profile name: this launch starts its own server instead of opening a window on the other copy's notes
    port, body = ping_server
    assert body["install_id"] != install_id_of(profile)
    opened, served = [], []
    monkeypatch.setattr(launcher, "open_window", lambda p: opened.append(p) or "test")
    monkeypatch.setattr(launcher, "serve", lambda profile, port, open_ui, started, remember: served.append(port) or 7)
    assert launcher.run(profile, port, open_ui=True) == 7
    assert opened == [] and len(served) == 1


def test_racing_launcher_waits_for_the_other_server(profile, monkeypatch):
    port = free_port()
    holder = launcher.InstanceLock(profile.lock_path)
    assert holder.acquire()
    opened = []
    monkeypatch.setattr(launcher, "open_window", lambda p: opened.append(p) or "test")
    servers = []

    def other_launcher_serves():
        # the launcher that holds the lock makes the database (and its install id) while this one waits, so the
        # wait reads the id again on each try
        body = {"app": "sam-daybook", "profile": "test", "version": "1.0.0", "pid": 1,
                "install_id": install_id_of(profile)}
        servers.append(start_ping_server(body, port))

    assert launcher.read_install_id(profile) is None          # no database yet when the wait starts
    timer = threading.Timer(0.5, other_launcher_serves)
    timer.start()
    try:
        assert launcher.run(profile, port, open_ui=True) == 0
        assert opened == [port]
    finally:
        timer.join()
        for server in servers:
            server.shutdown()
            server.server_close()
        holder.release()


def test_racing_launcher_gives_up_after_the_wait(profile, monkeypatch):
    monkeypatch.setattr(launcher, "LOCK_WAIT_S", 1.0)
    errors = []
    monkeypatch.setattr(launcher, "show_error", errors.append)
    holder = launcher.InstanceLock(profile.lock_path)
    assert holder.acquire()
    try:
        assert launcher.run(profile, free_port(), open_ui=False) == 1
    finally:
        holder.release()
    assert len(errors) == 1


def test_serve_reports_a_taken_port_before_loading_anything(profile, monkeypatch):
    # another program took the port after the launch found it free: one sentence that names the port, and nothing
    # is loaded, so the port the launch moved to is not stored either
    errors = []
    monkeypatch.setattr(launcher, "show_error", errors.append)
    monkeypatch.setattr(launcher, "open_window", lambda p: pytest.fail("no window when the port is taken"))
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        port = other.getsockname()[1]
        assert launcher.serve(profile, port, open_ui=True, started=time.time(), remember=port) == 1
    assert errors == [f"SAM Daybook could not start: port {port} is in use by another program. Restart the PC, "
                      f"then start SAM Daybook again. Details: {profile.logs_dir / 'app.log'}"]
    assert not profile.db_path.exists()


def test_bind_listener_queues_connections_before_serving():
    port = free_port()
    sock = launcher.bind_listener(port)
    try:
        assert launcher.port_is_free(port) is False
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            pass                      # accepted by the backlog although nothing serves yet
    finally:
        sock.close()
    assert launcher.port_is_free(port) is True


def _send(port, method, path, body):
    import urllib.request
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(body).encode(), method=method,
                                     headers={"X-Daybook": "1", "Content-Type": "application/json"})
    return json.loads(opener.open(request, timeout=30).read())


def test_second_launch_after_a_port_change_opens_the_running_server(profile, monkeypatch):
    old_port = free_port()
    new_port = free_port()
    while new_port == old_port:
        new_port = free_port()
    c = build_context(profile)
    c.settings.set("port", old_port)
    install_id = c.db.install_id()
    c.close()
    monkeypatch.setattr(launcher, "LOCK_WAIT_S", 1.0)
    monkeypatch.setattr(launcher, "build_log_config", lambda path: None)     # keep this process's logging as is
    errors, opened = [], []
    monkeypatch.setattr(launcher, "show_error", errors.append)
    monkeypatch.setattr(launcher, "open_window", lambda p: opened.append(p) or "test")
    first = {}
    thread = threading.Thread(target=lambda: first.update(code=launcher.run(profile, None, open_ui=False)),
                              daemon=True)
    thread.start()
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline and not launcher.is_our_server(launcher.ping(old_port, 0.5), profile.name,
                                                                       install_id):
        time.sleep(0.05)
    try:
        assert json.loads((profile.data_dir / "instance.json").read_text(encoding="utf-8"))["port"] == old_port
        assert _send(old_port, "PATCH", "/api/settings", {"port": new_port})["restart_required"] == ["port"]
        code = launcher.run(profile, None, open_ui=True)     # the window was closed; the shortcut again
        also = launcher.run(profile, new_port, open_ui=True)   # --port on a second launch: the same server
    finally:
        _send(old_port, "POST", "/api/quit", {})
        thread.join(60)
    assert first.get("code") == 0
    assert (code, also) == (0, 0), errors
    assert opened == [old_port, old_port]
    assert not (profile.data_dir / "instance.json").exists()      # removed at Quit
    assert launcher.read_port(profile) == new_port                 # the next start uses the new port


def test_a_stale_instance_file_is_ignored(profile, monkeypatch):
    profile.data_dir.mkdir(parents=True, exist_ok=True)
    (profile.data_dir / "instance.json").write_text(json.dumps({"port": free_port(), "pid": 1}), encoding="utf-8")
    assert launcher.read_instance_port(profile) is not None
    monkeypatch.setattr(launcher, "serve", lambda profile, port, open_ui, started, remember: 7)
    started = time.monotonic()
    assert launcher.run(profile, free_port(), open_ui=False) == 7    # nothing answers there: start as usual
    assert time.monotonic() - started < 1.0
    (profile.data_dir / "instance.json").write_text("not json", encoding="utf-8")
    assert launcher.read_instance_port(profile) is None


def test_wait_for_other_takes_the_lock_when_it_frees(profile):
    holder = launcher.InstanceLock(profile.lock_path)
    assert holder.acquire()
    threading.Timer(0.3, holder.release).start()
    lock = launcher.InstanceLock(profile.lock_path)
    assert launcher.wait_for_other(profile, free_port(), lock, open_ui=False) is None
    assert lock.held
    lock.release()


# ---------------------------------------------------------------------------
# a busy port: the next free one, remembered
# ---------------------------------------------------------------------------

def test_a_port_held_by_another_program_moves_to_the_next_free_one(profile):
    with listening(p := free_ports(2)):
        assert launcher.pick_port(p, "test", None) == ("free", p + 1)
    assert launcher.pick_port(p, "test", None) == ("free", p)          # free again: the port itself


def test_a_server_of_ours_past_a_busy_port_is_found():
    # this profile's server moved past a busy port when it started: a later launch finds it there. Another copy of
    # the app (another database) on that port is passed over like any other program.
    p = free_ports(3)
    ours = "a" * 32
    other_program = start_ping_server({"app": "some-other-app"}, p)
    daybook = start_ping_server({"app": "sam-daybook", "profile": "test", "version": "1.0.0", "pid": 1,
                                 "install_id": ours}, p + 1)
    try:
        assert launcher.pick_port(p, "test", ours) == ("ours", p + 1)
        assert launcher.pick_port(p, "test", "b" * 32) == ("free", p + 2)
    finally:
        for server in (other_program, daybook):
            server.shutdown()
            server.server_close()


def test_ten_busy_ports_give_one_plain_message(profile, monkeypatch):
    p = launcher.read_port(profile)            # port_is_free -> False and ping -> None for every port
    probed, shown_errors = [], []
    monkeypatch.setattr(launcher, "port_is_free", lambda port: probed.append(port) or False)
    monkeypatch.setattr(launcher, "ping", lambda port, timeout=None: None)
    monkeypatch.setattr(launcher, "show_error", shown_errors.append)
    monkeypatch.setattr(launcher, "serve", lambda *args, **kwargs: pytest.fail("no server when every port is taken"))
    assert launcher.run(profile, open_ui=False) == 1 and f"ports {p} to {p + 9}" in shown_errors[0]
    assert launcher.PORT_TRIES == 10 and probed == list(range(p, p + 10))
    assert shown_errors == [f"SAM Daybook could not start: ports {p} to {p + 9} are all in use by other programs. "
                            f"Restart the PC, then start SAM Daybook again. Details: {profile.logs_dir / 'app.log'}"]
    assert not profile.db_path.exists()                 # nothing loaded, nothing stored


def test_the_ports_tried_stop_at_65535(monkeypatch):
    probed = []
    monkeypatch.setattr(launcher, "port_is_free", lambda port: probed.append(port) or False)
    monkeypatch.setattr(launcher, "ping", lambda port, timeout=None: None)
    assert launcher.pick_port(65530, "test", None) == ("none", 65530)
    assert probed == [65530, 65531, 65532, 65533, 65534, 65535]


def test_an_explicit_port_is_never_changed(profile, monkeypatch):
    # --port names the one port for this run: when another program holds it, the launch stops with the one-port
    # sentence and tries no other port, though the next one is free. A free --port is used and never stored.
    p = free_ports(2)
    tried, errors = [], []
    is_free, bind = launcher.port_is_free, launcher.bind_listener
    monkeypatch.setattr(launcher, "port_is_free", lambda port: tried.append(port) or is_free(port))
    monkeypatch.setattr(launcher, "ping", lambda port, timeout=None: tried.append(port))     # None: not SAM Daybook
    monkeypatch.setattr(launcher, "bind_listener", lambda port: tried.append(port) or bind(port))
    monkeypatch.setattr(launcher, "show_error", errors.append)
    monkeypatch.setattr(launcher, "open_window", lambda port: pytest.fail("no window when the port is taken"))
    with listening(p):
        assert launcher.run(profile, p, open_ui=True) == 1
    assert set(tried) == {p}
    assert errors == [f"SAM Daybook could not start: port {p} is in use by another program. Restart the PC, "
                      f"then start SAM Daybook again. Details: {profile.logs_dir / 'app.log'}"]
    assert not profile.db_path.exists()                 # nothing loaded, nothing stored
    served = []
    monkeypatch.setattr(launcher, "serve",
                        lambda profile, port, open_ui, started, remember: served.append((port, remember)) or 0)
    assert launcher.run(profile, p, open_ui=False) == 0 and served == [(p, None)]


def test_the_chosen_port_is_saved(ctx):
    launcher.remember_port(ctx, ctx.settings.get("port"))       # the port setting already: nothing to store
    assert not ctx.settings.is_stored("port")
    launcher.remember_port(ctx, 8771)
    assert ctx.settings.get("port") == 8771


def test_only_a_moved_port_is_saved():
    assert launcher.port_to_remember(8771, 8770, explicit=False) == 8771
    assert launcher.port_to_remember(8770, 8770, explicit=False) is None
    assert launcher.port_to_remember(8823, 8823, explicit=True) is None
    assert launcher.port_to_remember(8824, 8823, explicit=True) is None          # a --port is never stored
    # what held the ports passed over (check_port): other programs, so stored; another copy of the app, so not
    assert launcher.port_to_remember(8772, 8770, explicit=False, passed=["other", "other"]) == 8772
    assert launcher.port_to_remember(8772, 8770, explicit=False, passed=["other", "copy"]) is None


def test_another_copy_on_the_port_moves_this_launch_only(profile, monkeypatch):
    """Another copy of SAM Daybook (its own database, or another profile) holds the port setting: this launch starts
    on the next free port, but does not store it. That copy is usually there for a while only (one Set up just
    started, a test copy), so the next launch tries the port setting again, where this copy's windows, crash
    journals and recent vendors live (Edge keeps them per port). A port another program holds is stored, as before."""
    p = free_ports(3)
    c = build_context(profile)
    c.settings.set("port", p)
    ours = c.db.install_id()
    c.close()
    served = []
    monkeypatch.setattr(launcher, "serve",
                        lambda profile, port, open_ui, started, remember: served.append((port, remember)) or 0)
    monkeypatch.setattr(launcher, "open_window", lambda port: pytest.fail("never a window on another copy"))
    for other in ({"profile": "test", "install_id": "b" * 32}, {"profile": "acceptance", "install_id": ours}):
        server = start_ping_server({"app": "sam-daybook", "version": "1.0.0", "pid": 1, **other}, p)
        try:
            assert launcher.check_port(p, "test", ours) == "copy"
            assert launcher.run(profile, None, open_ui=True) == 0
        finally:
            server.shutdown()
            server.server_close()
    assert served == [(p + 1, None), (p + 1, None)] and launcher.read_port(profile) == p
    with listening(p):                                  # another program: the move is the port setting from now on
        assert launcher.run(profile, None, open_ui=True) == 0
    assert served[-1] == (p + 1, p + 1)


def test_a_launch_that_waited_for_the_lock_picks_its_port_again(profile, monkeypatch):
    """Another launcher held the lock and the port setting (bound, not serving yet) and then stopped within the wait.
    Once this launch has the lock it picks its port again: the port setting is free by then, so it starts there and
    stores nothing, instead of serving on (and storing) the port it moved to before the wait. If a server of this
    database answers by then, it opens a window on it instead."""
    p = launcher.read_port(profile)                     # port_is_free and ping are stand-ins: no port is touched
    busy, answers = {p}, {}
    monkeypatch.setattr(launcher, "port_is_free", lambda port: port not in busy)
    monkeypatch.setattr(launcher, "ping", lambda port, timeout=None: answers.get(port))
    served, opened = [], []
    monkeypatch.setattr(launcher, "serve",
                        lambda profile, port, open_ui, started, remember: served.append((port, remember)) or 0)
    monkeypatch.setattr(launcher, "open_window", lambda port: opened.append(port) or "test")
    ours = install_id_of(profile)

    def launch_while_another_stops(stop) -> int:
        holder = launcher.InstanceLock(profile.lock_path)
        assert holder.acquire()

        def other_launcher_stops():
            stop()
            holder.release()

        timer = threading.Timer(0.5, other_launcher_stops)
        timer.start()
        try:
            return launcher.run(profile, None, open_ui=True)
        finally:
            timer.join()
            holder.release()

    assert launch_while_another_stops(busy.clear) == 0
    assert served == [(p, None)] and opened == []
    busy.add(p)
    assert launch_while_another_stops(lambda: answers.update({p: {"app": "sam-daybook", "profile": "test",
                                                                   "install_id": ours}})) == 0
    assert served == [(p, None)] and opened == [p]


def test_a_failed_launch_shows_its_box_after_letting_go(profile, monkeypatch):
    """With no console a failed launch shows one message box and waits until it is closed. The instance lock and
    data\\instance.json are let go first: a second double-click meanwhile starts as usual, instead of waiting 5 s
    and saying that SAM Daybook is already starting."""
    shown = []

    def box(text):
        probe = launcher.InstanceLock(profile.lock_path)
        free = probe.acquire()
        probe.release()
        shown.append((text.split(":")[0].split(".")[0], free, (profile.data_dir / "instance.json").exists()))

    monkeypatch.setattr(launcher, "NO_CONSOLE", True)
    monkeypatch.setattr(launcher, "_message_box", box)
    monkeypatch.setattr(launcher, "open_window", lambda port: "test")
    real_is_free = launcher.port_is_free
    monkeypatch.setattr(launcher, "port_is_free", lambda port: False)              # other programs hold all 10
    monkeypatch.setattr(launcher, "ping", lambda port, timeout=None: None)
    assert launcher.run(profile, None, open_ui=False) == 1
    monkeypatch.setattr(launcher, "port_is_free", real_is_free)
    build_context(profile).close()                      # a newer copy of the app upgraded this database
    conn = sqlite3.connect(profile.db_path)
    conn.execute("UPDATE meta SET value='99' WHERE key='schema_version'")
    conn.commit()
    conn.close()
    monkeypatch.setattr(launcher, "create_web_app", lambda ctx, preload: pytest.fail("stops before the web app"))
    assert launcher.run(profile, free_port(), open_ui=False) == 1
    assert shown == [("SAM Daybook could not start", True, False),
                     ("This database was made by a newer SAM Daybook (version 99)", True, False)]


def test_a_launch_on_a_busy_port_serves_on_the_next_one_and_remembers_it(profile, monkeypatch):
    # another program holds the port setting: the server starts on the next free port, which becomes the port
    # setting once the context exists, so the next launch goes straight there
    p = free_ports(2)
    c = build_context(profile)
    c.settings.set("port", p)
    install_id = c.db.install_id()
    c.close()
    monkeypatch.setattr(launcher, "build_log_config", lambda path: None)     # keep this process's logging as is
    errors, opened, first = [], [], {}
    monkeypatch.setattr(launcher, "show_error", errors.append)
    monkeypatch.setattr(launcher, "open_window", lambda port: opened.append(port) or "test")
    with listening(p):
        thread = threading.Thread(target=lambda: first.update(code=launcher.run(profile, None, open_ui=False)),
                                  daemon=True)
        thread.start()
        deadline = time.monotonic() + 60
        while thread.is_alive() and time.monotonic() < deadline and not launcher.is_our_server(
                launcher.ping(p + 1, 0.5), profile.name, install_id):
            time.sleep(0.05)
        try:
            assert launcher.read_port(profile) == p + 1
            assert launcher.run(profile, None, open_ui=True) == 0      # the shortcut again: a window on p + 1
        finally:
            if thread.is_alive():
                _send(p + 1, "POST", "/api/quit", {})
            thread.join(60)
    assert first.get("code") == 0, errors
    assert opened == [p + 1] and errors == []
    assert launcher.read_port(profile) == p + 1                     # the next start uses it too


# ---------------------------------------------------------------------------
# pythonw stdio and logging
# ---------------------------------------------------------------------------

def test_redirect_stdio_when_stdout_is_none(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    logs = tmp_path / "logs"
    assert launcher.redirect_stdio(logs) is True
    stream = sys.stdout
    try:
        assert sys.stderr is stream
        assert stream.line_buffering is True
        assert stream.encoding.lower().replace("-", "") == "utf8"
        print("hello from pythonw")
        sys.stderr.write("caf\u00e9 error line\n")
    finally:
        stream.close()
    text = (logs / "app.log").read_text(encoding="utf-8")
    assert "hello from pythonw" in text
    assert "caf\u00e9 error line" in text


def test_redirect_stdio_when_only_stderr_is_none(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "stderr", None)
    assert launcher.redirect_stdio(tmp_path) is True
    try:
        assert sys.stdout is sys.stderr
    finally:
        sys.stdout.close()


def test_redirect_stdio_leaves_a_console_alone(tmp_path):
    before = (sys.stdout, sys.stderr)
    assert launcher.redirect_stdio(tmp_path) is False
    assert (sys.stdout, sys.stderr) == before
    assert not (tmp_path / "app.log").exists()


def test_log_config_has_only_file_handlers(tmp_path):
    log_path = tmp_path / "app.log"
    cfg = launcher.build_log_config(log_path)
    assert cfg["handlers"], "needs at least one handler"
    for handler in cfg["handlers"].values():
        assert handler["class"] == "logging.FileHandler"
        assert Path(handler["filename"]) == log_path
        assert handler["encoding"] == "utf-8"
        assert "stream" not in handler
    assert "ext://sys" not in json.dumps(cfg)
    assert cfg["root"]["handlers"] == ["file"]
    assert {"uvicorn", "uvicorn.error", "uvicorn.access"} <= set(cfg["loggers"])
    assert cfg["disable_existing_loggers"] is False


def test_uvicorn_logs_go_to_the_file_only(tmp_path):
    log_path = tmp_path / "app.log"
    code = (
        "import logging, sys, uvicorn\n"
        "from daybook.__main__ import build_log_config\n"
        "async def app(scope, receive, send):\n"
        "    pass\n"
        "uvicorn.Config(app, host='127.0.0.1', port=1, log_config=build_log_config(sys.argv[1]), access_log=False)\n"
        "logging.getLogger('uvicorn.error').info('uvicorn line')\n"
        "logging.getLogger('daybook.test').warning('daybook line')\n"
    )
    done = run_python(code, str(log_path))
    assert done.returncode == 0, done.stderr
    assert done.stdout == ""
    assert done.stderr == ""
    text = log_path.read_text(encoding="utf-8")
    assert "uvicorn line" in text
    assert "daybook line" in text


def test_trim_log_moves_a_large_log_aside(tmp_path):
    log_path = tmp_path / "app.log"
    log_path.write_text("x" * 100, encoding="utf-8")
    launcher.trim_log(log_path, max_bytes=50)
    assert not log_path.exists()
    assert (tmp_path / "app.log.1").read_text(encoding="utf-8") == "x" * 100
    launcher.trim_log(log_path, max_bytes=50)          # missing file: nothing to do


def test_an_unwritable_logs_folder_falls_back_to_local_app_data(tmp_path):
    # prepare_logging runs in a child process, like main() below, so this process keeps its own logging setup
    blocked = tmp_path / "logs"
    blocked.write_text("a file, not a folder")
    done = run_python("import sys; import daybook.__main__ as m; print(m.prepare_logging(sys.argv[1]))", str(blocked))
    assert done.returncode == 0, done.stderr
    used = Path(done.stdout.strip())
    assert used == tmp_path / "LocalAppData" / "SAM Daybook" / "logs" and (used / "app.log").is_file()


def test_no_console_means_stdout_or_stderr_was_none_at_import(tmp_path):
    out = tmp_path / "no_console.txt"
    code = ("import sys; out = open(sys.argv[1], 'w', encoding='utf-8'); sys.stdout = None; "
            "import daybook.__main__ as m; out.write(repr(m.NO_CONSOLE))")                    # how pythonw starts
    done = run_python(code, str(out))
    assert done.returncode == 0, done.stderr
    assert out.read_text(encoding="utf-8") == "True"
    done = run_python("import daybook.__main__ as m; print(m.NO_CONSOLE)")                    # a console
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "False"


def test_show_error_uses_a_message_box_without_a_console(monkeypatch):
    shown = []
    monkeypatch.setattr(launcher, "NO_CONSOLE", True)
    monkeypatch.setattr(launcher, "_message_box", shown.append)
    launcher.show_error("x")
    assert shown == ["x"]


def test_show_error_stays_quiet_with_a_console(monkeypatch):
    shown = []
    monkeypatch.setattr(launcher, "NO_CONSOLE", False)
    monkeypatch.setattr(launcher, "_message_box", shown.append)
    launcher.show_error("x")
    assert shown == []


def test_launcher_messages_name_a_next_step():
    text = (ROOT / "daybook" / "__main__.py").read_text(encoding="utf-8")
    for part in ("could not start: ports", "is already starting. Wait a few seconds", "could not start. Try once more",
                 "stopped because of an error. Start it again", "will not keep notes in"):
        assert part in text


def test_a_launch_that_failed_twice_points_at_its_log_not_at_a_person():
    """someone who downloaded SAM Daybook may not know the person who
    shared it, so the message names the file that says what went wrong."""
    assert launcher.COULD_NOT_START == ("SAM Daybook could not start. Try once more. If it fails again, this file says "
                                        "what went wrong: {log}")
    assert "gave you" not in (ROOT / "daybook" / "__main__.py").read_text(encoding="utf-8")


BAD_ARGS = r'''
# Four launches the way pythonw starts them, each failing before there is a profile: three mistyped flags,
# then an unknown profile in SAM_DAYBOOK_PROFILE. The app folder is a temp folder.
import json, os, sys
from pathlib import Path
from daybook import config
import daybook.__main__ as launcher

config.APP_DIR = Path(sys.argv[1])
shown = []
launcher._message_box = shown.append         # first: no message box can show on the screen
launcher.NO_CONSOLE = True                   # pythonw


def must_not_run(*args, **kwargs):
    raise AssertionError("main() went on to run() after a bad flag or profile")


launcher.run = must_not_run                  # so no window, server or port is touched, whatever main() does


def launch(argv):
    sys.stdout = None                        # pythonw: every launch starts with no console
    sys.stderr = None
    try:
        return launcher.main(argv)
    except SystemExit as exc:
        return exc.code


codes = [launch(argv) for argv in (["--profile", "acceptence"], ["--port", "80800"], ["--no-windows"])]
os.environ[config.ENV_PROFILE] = "acceptence"
codes.append(launch([]))
Path(sys.argv[2]).write_text(json.dumps({"codes": codes, "shown": shown}), encoding="utf-8")
'''


@pytest.mark.parametrize("data_folder", [False, True], ids=["new_install", "app_folder_with_data"])
def test_a_mistyped_flag_under_pythonw_is_logged(tmp_path, data_folder):
    # before there is a profile, main() logs where the real profile would (places.data_dirs): in LOCALAPPDATA,
    # so a copy started from a drive writes nothing onto it, or beside the code when the app folder has a data
    # folder (a copy from before installs)
    app = tmp_path / "app"
    app.mkdir()
    if data_folder:
        (app / "data").mkdir()
    local = tmp_path / "LocalAppData" / "SAM Daybook"
    logs, untouched = (app / "logs", local) if data_folder else (local / "logs", app / "logs")
    out = tmp_path / "result.json"
    done = run_python(BAD_ARGS, str(app), str(out))
    assert done.returncode == 0, done.stderr
    assert done.stdout == "" and done.stderr == ""
    result = json.loads(out.read_text(encoding="utf-8"))
    assert result["codes"] == [2, 2, 2, 2]
    assert len(result["shown"]) == 4 and all(t.startswith("SAM Daybook did not start") for t in result["shown"])
    assert result["shown"][3] == "SAM Daybook did not start. Unknown profile 'acceptence'. Use real, demo or acceptance."
    log = logs / "app.log"
    assert log.is_file(), "a mistyped flag under pythonw left no trace in app.log"
    text = log.read_text(encoding="utf-8")
    assert "acceptence" in text and "80800" in text and "--no-windows" in text and "Unknown profile" in text
    assert not untouched.exists()


BLOCKED_LOGS = r'''
# main() the way pythonw runs it, for a profile whose logs folder cannot be made (a file is in its place), with
# run() failing: where does it log, and which log does its message name?
import json, sys
from pathlib import Path
from daybook import config
import daybook.__main__ as launcher

root, out = Path(sys.argv[1]), Path(sys.argv[2])
config.resolve_profile = lambda name=None: config.custom_profile("test", root)
shown, logs_dirs = [], []
launcher._message_box = shown.append         # first: no message box can show on the screen
launcher.NO_CONSOLE = True                   # pythonw


def failing_run(profile, *args, **kwargs):
    logs_dirs.append(str(profile.logs_dir))
    raise RuntimeError("the server broke")


launcher.run = failing_run                   # so no window, server or port is touched
sys.stdout = None                            # pythonw
sys.stderr = None
code = launcher.main([])
out.write_text(json.dumps({"code": code, "shown": shown, "logs_dirs": logs_dirs}), encoding="utf-8")
'''


def test_a_launch_with_a_blocked_logs_folder_logs_in_local_app_data_and_says_where(tmp_path):
    root = tmp_path / "profile"
    root.mkdir()
    (root / "logs").write_text("a file, not a folder", encoding="utf-8")
    out = tmp_path / "result.json"
    done = run_python(BLOCKED_LOGS, str(root), str(out))
    assert done.returncode == 0, done.stderr
    assert done.stdout == "" and done.stderr == ""
    fallback = tmp_path / "LocalAppData" / "SAM Daybook" / "logs"
    result = json.loads(out.read_text(encoding="utf-8"))
    assert result["code"] == 1 and result["logs_dirs"] == [str(fallback)]          # the app's own logs go there too
    assert result["shown"] == ["SAM Daybook stopped because of an error. Start it again from its desktop icon. "
                               f"Details: {fallback / 'app.log'}"]
    text = (fallback / "app.log").read_text(encoding="utf-8")
    assert "launching (profile test" in text and "the server broke" in text


REFUSED = r'''
# main() the way pythonw runs it, for a profile whose data folder sits in the OneDrive folder the test names.
import json, sys
from pathlib import Path
from daybook import config
import daybook.__main__ as launcher

copied = config.custom_profile("test", Path(sys.argv[1]))
config.resolve_profile = lambda name=None: copied
shown = []
launcher._message_box = shown.append         # first: no message box can show on the screen
launcher.NO_CONSOLE = True                   # pythonw


def must_not_run(*args, **kwargs):
    raise AssertionError("main() went on to run() with a data folder inside OneDrive")


launcher.run = must_not_run                  # so no window, server or database can start, whatever main() does
sys.stdout = None                            # pythonw
sys.stderr = None
code = launcher.main([])
Path(sys.argv[2]).write_text(json.dumps({"code": code, "shown": shown}), encoding="utf-8")
'''


def app_log_text(root: Path) -> str:
    """Every app.log under root, joined."""
    return "".join(p.read_text(encoding="utf-8") for p in sorted(Path(root).rglob("app.log")))


def test_main_refuses_a_data_folder_inside_onedrive(tmp_path, monkeypatch):
    # resolve_profile returns a custom profile whose data_dir is under a fake OneDriveCommercial; main() runs in
    # a child process, like the other main() tests here, so this process keeps its own logging setup
    onedrive = tmp_path / "OneDrive - Example Org"
    monkeypatch.setenv("OneDriveCommercial", str(onedrive))          # the child process inherits it
    app = onedrive / "Desktop" / "SAM Daybook"
    out = tmp_path / "result.json"
    done = run_python(REFUSED, str(app), str(out))
    assert done.returncode == 0, done.stderr
    assert done.stdout == "" and done.stderr == ""
    result = json.loads(out.read_text(encoding="utf-8"))
    assert result["code"] == 2 and "inside OneDrive" in app_log_text(tmp_path)
    refused = (f"SAM Daybook will not keep notes in {app / 'data'}: it is inside OneDrive. Run Set up SAM Daybook "
               "to install it on this PC, then start it from its desktop icon.")
    assert refused in app_log_text(tmp_path) and result["shown"] == [refused]       # and in a message box
    assert not (app / "data").exists()                               # nothing is made where notes may not go


# ---------------------------------------------------------------------------
# full launch in a child process (stand-in app)
# ---------------------------------------------------------------------------

E2E = r'''
# Runs main() the way pythonw does (no stdout or stderr) for the acceptance profile,
# moved under a temp folder, with a stand-in daybook.app.
import json, sys, threading, time, types, urllib.request
from pathlib import Path

from daybook import config
import daybook.__main__ as launcher

root, port, out = Path(sys.argv[1]), int(sys.argv[2]), Path(sys.argv[3])
config.ACCEPTANCE_ROOT = root
sys.stdout = None
sys.stderr = None


def create_app(ctx):
    from fastapi import FastAPI      # loaded when the launcher imports daybook.app, like the real one
    print("stray print from the app")
    app = FastAPI()

    @app.get("/api/ping")
    def ping():
        return {"app": "sam-daybook", "profile": ctx.profile.name, "version": "test", "pid": 0,
                "install_id": ctx.db.install_id()}

    @app.post("/api/quit")
    def quit_app():
        threading.Timer(0.05, ctx.shutdown).start()
        return {"ok": True}

    return app


fake = types.ModuleType("daybook.app")
fake.create_app = create_app
sys.modules["daybook.app"] = fake
opened = []
early = {}


def fake_open_window(p):
    # like Edge: the first window asks for a page at once, before the app has loaded
    opened.append(p)
    if len(opened) == 1:
        threading.Thread(target=lambda: early.update(info=launcher.ping(p, timeout=30)), daemon=True).start()
    return "test"


launcher.open_window = fake_open_window
shown = []
launcher._message_box = shown.append         # first: no message box can show on the screen
launcher.NO_CONSOLE = True                   # pythonw
argv = ["--profile", "acceptance", "--port", str(port)]
result = {}


def second_launch_then_quit():
    deadline = time.monotonic() + 30
    # the id is read again on each try: the first launch makes the database while this waits
    while time.monotonic() < deadline and not launcher.is_our_server(
            launcher.ping(port, 0.5), "acceptance", launcher.read_install_id(config.acceptance_profile())):
        time.sleep(0.05)
    result["second"] = launcher.main(argv)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(f"http://127.0.0.1:{port}/api/quit", data=b"{}", method="POST",
                                     headers={"X-Daybook": "1", "Content-Type": "application/json"})
    result["quit"] = json.loads(opener.open(request, timeout=10).read())


threading.Thread(target=second_launch_then_quit, daemon=True).start()
result["first"] = launcher.main(argv)
lock = launcher.InstanceLock(config.acceptance_profile().lock_path)
result["lock_free"] = lock.acquire()
lock.release()
result["opened"] = opened
result["early"] = early.get("info")
result["shown"] = shown
result["install_id"] = launcher.read_install_id(config.acceptance_profile())
out.write_text(json.dumps(result), encoding="utf-8")
'''


def test_main_under_pythonw_second_launch_and_quit(tmp_path):
    port = free_port()
    root = tmp_path / "_acceptance"
    out = tmp_path / "result.json"
    done = run_python(E2E, str(root), str(port), str(out), timeout=120)
    assert done.returncode == 0, done.stderr
    assert done.stdout == ""            # pythonw: nothing reaches a console
    assert done.stderr == ""
    result = json.loads(out.read_text(encoding="utf-8"))
    assert result["first"] == 0
    assert result["second"] == 0
    assert result["quit"] == {"ok": True}
    assert result["lock_free"] is True
    assert result["opened"] == [port, port]          # first launch, then the second launch
    assert result["early"]["app"] == "sam-daybook"   # a request sent before the app loaded was answered
    assert len(result["install_id"]) == 32 and result["early"]["install_id"] == result["install_id"]
    assert result["shown"] == []                     # no message box on a launch that works
    assert (root / "data" / "daybook.db").is_file()
    log_text = (root / "logs" / "app.log").read_text(encoding="utf-8")
    assert "launching (profile acceptance" in log_text
    assert "stray print from the app" in log_text                 # stdout went to app.log
    assert f"listening on http://127.0.0.1:{port}/" in log_text
    assert "window launched with test" in log_text
    assert f"serving on http://127.0.0.1:{port}/" in log_text
    assert log_text.index("window launched") < log_text.index("serving on")   # window first, then the app
    assert "Application startup complete" in log_text            # Uvicorn's own log reached the file
    assert f"already running on port {port}" in log_text
    assert "quit: flushing queued writes" in log_text
    assert "stopped" in log_text


# ---------------------------------------------------------------------------
# shortcuts
# ---------------------------------------------------------------------------

def norm(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


def test_create_shortcut_round_trip(tmp_path):
    lnk = tmp_path / "SAM Daybook test.lnk"
    shortcuts.create_shortcut(lnk, shortcuts.pythonw_path(), "-m daybook --profile acceptance", config.APP_DIR,
                              shortcuts.ICON, "SAM Daybook (acceptance profile)")
    info = shortcuts.read_shortcut(lnk)
    assert norm(info["TargetPath"]) == norm(str(shortcuts.pythonw_path()))
    assert info["Arguments"] == "-m daybook --profile acceptance"
    assert norm(info["WorkingDirectory"]) == norm(str(config.APP_DIR))
    assert norm(info["IconLocation"]) == norm(f"{shortcuts.ICON},0")
    assert info["Description"] == "SAM Daybook (acceptance profile)"


def test_start_at_login_adds_and_removes_the_shortcut(tmp_path):
    startup = tmp_path / "Startup"      # its own folder: PowerShell keeps a cache in the temp LOCALAPPDATA beside it
    startup.mkdir()
    path = shortcuts.set_start_at_login(True, "acceptance", folder=startup)
    assert path == startup / "SAM Daybook (acceptance).lnk"
    info = shortcuts.read_shortcut(path)
    assert info["Arguments"] == "-m daybook --profile acceptance"    # its target: test_start_at_login_targets_pythonw_path
    assert shortcuts.set_start_at_login(False, "acceptance", folder=startup) == path
    assert not path.exists()
    assert list(startup.iterdir()) == []


def test_pythonw_path_prefers_the_runtime(tmp_path):
    """runtime\\pythonw.exe when the copy carries its own Python (a USB or installed copy), else the .venv's (a
    developer copy, like a git checkout), the same choice Start SAM Daybook.cmd makes."""
    runtime = tmp_path / "runtime" / "pythonw.exe"
    venv = tmp_path / ".venv" / "Scripts" / "pythonw.exe"
    assert shortcuts.pythonw_path(tmp_path) == venv                  # neither yet: the .venv's path
    for exe in (runtime, venv):
        exe.parent.mkdir(parents=True)
        exe.touch()
    assert shortcuts.pythonw_path(tmp_path) == runtime               # the runtime wins, even beside a .venv
    runtime.unlink()
    assert shortcuts.pythonw_path(tmp_path) == venv
    assert shortcuts.pythonw_path() == shortcuts.pythonw_path(config.APP_DIR)     # by default, this copy's
    assert not hasattr(shortcuts, "PYTHONW")                         # replaced: no shortcut names the .venv directly


def test_start_at_login_targets_pythonw_path(tmp_path, monkeypatch):
    """The Startup shortcut starts the running copy (shortcuts.APP_DIR) with the Python that pythonw_path() names
    for it, so a copy with its own runtime never points at a .venv it does not have."""
    startup = tmp_path / "Startup"
    startup.mkdir()
    app = tmp_path / "SAM Daybook"
    runtime = app / "runtime" / "pythonw.exe"
    runtime.parent.mkdir(parents=True)
    runtime.touch()
    monkeypatch.setattr(shortcuts, "APP_DIR", app)
    info = shortcuts.read_shortcut(shortcuts.set_start_at_login(True, "acceptance", folder=startup))
    assert norm(info["TargetPath"]) == norm(str(runtime))
    assert norm(info["WorkingDirectory"]) == norm(str(app))
    assert info["Arguments"] == "-m daybook --profile acceptance"
    runtime.unlink()                                   # no runtime: the .venv's pythonw, as in a developer copy
    info = shortcuts.read_shortcut(shortcuts.set_start_at_login(True, "acceptance", folder=startup))
    assert norm(info["TargetPath"]) == norm(str(app / ".venv" / "Scripts" / "pythonw.exe"))
    assert norm(info["WorkingDirectory"]) == norm(str(app))


def test_start_at_login_keeps_another_copys_shortcut(tmp_path, monkeypatch):
    """Two copies on one PC (a developer's and the one Set up installs) use one Startup shortcut name. Turning Start
    at login on or off in this copy never repoints or deletes the other copy's: this copy's goes beside it as
    SAM Daybook (installed).lnk, Set up's name for the same case on the desktop, and off removes only this copy's.
    Real shortcuts, in a temp folder."""
    startup = tmp_path / "Startup"
    startup.mkdir()
    app = tmp_path / "This copy"
    runtime = app / "runtime" / "pythonw.exe"
    runtime.parent.mkdir(parents=True)
    runtime.touch()
    monkeypatch.setattr(shortcuts, "APP_DIR", app)
    other = tmp_path / "Other copy"
    other_python = other / ".venv" / "Scripts" / "pythonw.exe"
    theirs, ours = startup / "SAM Daybook.lnk", startup / "SAM Daybook (installed).lnk"
    shortcuts.create_shortcut(theirs, other_python, "-m daybook", other, other / "web" / "icons" / "daybook.ico",
                              "SAM Daybook")
    assert shortcuts.set_start_at_login(True, "real", folder=startup) == ours
    assert norm(shortcuts.read_shortcut(theirs)["TargetPath"]) == norm(str(other_python))
    info = shortcuts.read_shortcut(ours)
    assert norm(info["TargetPath"]) == norm(str(runtime)) and norm(info["WorkingDirectory"]) == norm(str(app))
    assert shortcuts.set_start_at_login(True, "real", folder=startup) == ours          # again: the same one
    assert sorted(p.name for p in startup.iterdir()) == ["SAM Daybook (installed).lnk", "SAM Daybook.lnk"]
    assert shortcuts.set_start_at_login(False, "real", folder=startup) == ours
    assert [p.name for p in startup.iterdir()] == ["SAM Daybook.lnk"]
    assert norm(shortcuts.read_shortcut(theirs)["TargetPath"]) == norm(str(other_python))
    assert shortcuts.set_start_at_login(False, "real", folder=startup) == theirs        # off again: still kept
    assert [p.name for p in startup.iterdir()] == ["SAM Daybook.lnk"]


@pytest.fixture
def fake_lnks(monkeypatch, tmp_path):
    """read_shortcut and create_shortcut on a dict instead of PowerShell, for files in tmp_path only: lnks[path] is
    the shortcut's {"TargetPath", "WorkingDirectory"}, or None for one that cannot be read."""
    lnks = {}

    def read(path):
        info = lnks[Path(path)]
        if info is None:
            raise OSError("PowerShell failed with exit code 1")
        return info

    def create(lnk, target, args, workdir, icon, description):
        assert Path(lnk).resolve().is_relative_to(tmp_path.resolve()), lnk
        lnks[Path(lnk)] = {"TargetPath": str(target), "WorkingDirectory": str(workdir)}
        Path(lnk).write_bytes(b"a stand-in shortcut")
        return Path(lnk)

    monkeypatch.setattr(shortcuts, "read_shortcut", read)
    monkeypatch.setattr(shortcuts, "create_shortcut", create)
    monkeypatch.setattr(shortcuts, "APP_DIR", tmp_path / "This copy")
    return lnks


def plant_lnk(lnks, path: Path, app) -> None:
    """A shortcut that starts the copy in app (None: one that cannot be read)."""
    path.write_bytes(b"a stand-in shortcut")
    lnks[path] = None if app is None else {"TargetPath": str(Path(app) / "runtime" / "pythonw.exe"),
                                           "WorkingDirectory": str(app)}


def test_start_at_login_never_takes_a_shortcut_it_cannot_tell_apart(tmp_path, fake_lnks):
    """A Startup shortcut that cannot be read counts as another copy's and is kept. When both names start other
    copies, turning it on fails (Settings says so) and changes neither. When the plain name is free again, this
    copy takes it and drops its second one, so it never starts twice at sign in."""
    startup = tmp_path / "Startup"
    startup.mkdir()
    plain, second = startup / "SAM Daybook.lnk", startup / "SAM Daybook (installed).lnk"
    plant_lnk(fake_lnks, plain, None)
    assert shortcuts.set_start_at_login(True, "real", folder=startup) == second
    assert fake_lnks[plain] is None and fake_lnks[second]["WorkingDirectory"] == str(tmp_path / "This copy")
    assert shortcuts.set_start_at_login(False, "real", folder=startup) == second
    assert plain.exists() and not second.exists()
    plant_lnk(fake_lnks, second, tmp_path / "Third copy")
    with pytest.raises(OSError):
        shortcuts.set_start_at_login(True, "real", folder=startup)
    assert fake_lnks[second]["WorkingDirectory"] == str(tmp_path / "Third copy") and fake_lnks[plain] is None
    second.unlink()
    assert shortcuts.set_start_at_login(True, "real", folder=startup) == second       # this copy's second one
    plain.unlink()                                                                     # the other copy's went
    assert shortcuts.set_start_at_login(True, "real", folder=startup) == plain
    assert sorted(p.name for p in startup.iterdir()) == ["SAM Daybook.lnk"]
    assert fake_lnks[plain]["WorkingDirectory"] == str(tmp_path / "This copy")


def test_the_desktop_shortcut_keeps_another_copys(tmp_path, fake_lnks, monkeypatch):
    """python -m daybook.shortcuts --desktop follows the same rule as Start at login and Set up."""
    desktop = tmp_path / "Desktop"
    desktop.mkdir()
    monkeypatch.setattr(shortcuts, "desktop_folder", lambda: desktop)
    plant_lnk(fake_lnks, desktop / "SAM Daybook.lnk", tmp_path / "Other copy")
    assert shortcuts.create_desktop_shortcut() == desktop / "SAM Daybook (installed).lnk"
    assert fake_lnks[desktop / "SAM Daybook.lnk"]["WorkingDirectory"] == str(tmp_path / "Other copy")
    assert shortcuts.create_desktop_shortcut() == desktop / "SAM Daybook (installed).lnk"
    (desktop / "SAM Daybook.lnk").unlink()
    assert shortcuts.create_desktop_shortcut() == desktop / "SAM Daybook.lnk"
    assert sorted(p.name for p in desktop.iterdir()) == ["SAM Daybook.lnk"]


def test_start_at_login_skips_scratch_profiles(monkeypatch):
    def must_not_run(*args, **kwargs):
        raise AssertionError("PowerShell must not run for a test profile")
    monkeypatch.setattr(shortcuts, "run_powershell", must_not_run)
    assert shortcuts.set_start_at_login(True, "test") is None
    assert shortcuts.set_start_at_login(False, "test") is None


def test_shortcut_names_targets_and_folders():
    assert shortcuts.launch_args("real") == "-m daybook"
    assert shortcuts.launch_args("acceptance") == "-m daybook --profile acceptance"
    assert shortcuts.ICON == config.APP_DIR / "web" / "icons" / "daybook.ico"
    assert shortcuts.desktop_shortcut_path().name == "SAM Daybook.lnk"
    assert shortcuts.startup_shortcut_path().name == "SAM Daybook.lnk"
    assert shortcuts.startup_shortcut_path("acceptance").name == "SAM Daybook (acceptance).lnk"
    assert shortcuts.startup_shortcut_path().parent.name == "Startup"
    with pytest.raises(ValueError):
        shortcuts.create_app_shortcut(Path("unused.lnk"), "test")


def test_create_shortcut_checks_its_path(tmp_path):
    with pytest.raises(ValueError):
        shortcuts.create_shortcut(tmp_path / "x.txt", "a", "", tmp_path, "i.ico", "d")
    with pytest.raises(ValueError):
        shortcuts.create_shortcut(tmp_path / "missing" / "x.lnk", "a", "", tmp_path, "i.ico", "d")


# ---------------------------------------------------------------------------
# icon, .cmd, acceptance script
# ---------------------------------------------------------------------------

def read_png(data: bytes):
    """Width, height, and RGBA rows of a non-interlaced 8-bit RGBA PNG with filter 0 rows."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos, idat, width, height = 8, b"", 0, 0
    while pos < len(data):
        length, tag = struct.unpack(">I4s", data[pos:pos + 8])
        chunk = data[pos + 8:pos + 8 + length]
        if tag == b"IHDR":
            width, height, depth, color = struct.unpack(">IIBB", chunk[:10])
            assert (depth, color) == (8, 6)
        elif tag == b"IDAT":
            idat += chunk
        pos += 12 + length
    raw = zlib.decompress(idat)
    stride = 1 + width * 4
    rows = [raw[y * stride + 1:(y + 1) * stride] for y in range(height)]
    return width, height, rows


def pixel(rows, x, y):
    return tuple(rows[y][x * 4:x * 4 + 4])


def test_icon_files_are_valid():
    ico = (config.WEB_DIR / "icons" / "daybook.ico").read_bytes()
    reserved, kind, count = struct.unpack("<HHH", ico[:6])
    assert (reserved, kind, count) == (0, 1, 4)
    sizes = []
    for i in range(count):
        w, h, _, _, planes, bpp, length, offset = struct.unpack("<BBBBHHII", ico[6 + 16 * i:22 + 16 * i])
        width, height, _ = read_png(ico[offset:offset + length])
        assert (w or 256, h or 256) == (width, height)
        assert (planes, bpp) == (1, 32)
        sizes.append(width)
    assert sizes == [16, 32, 48, 256]

    width, height, rows = read_png((config.WEB_DIR / "icons" / "daybook.png").read_bytes())
    assert (width, height) == (256, 256)
    assert pixel(rows, 0, 0)[3] == 0                         # transparent corner
    assert pixel(rows, 30, 128) == (0x0D, 0x94, 0x88, 255)   # teal square
    assert pixel(rows, 128, 60) == (255, 255, 255, 255)      # white page


def test_make_icon_is_deterministic():
    spec = importlib.util.spec_from_file_location("make_icon", ROOT / "scripts" / "make_icon.py")
    make_icon = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(make_icon)
    png = make_icon.png_bytes(256, make_icon.render(256))
    assert png == (config.WEB_DIR / "icons" / "daybook.png").read_bytes()


START_CMD = ROOT / "Start SAM Daybook.cmd"
CMD_NO_PYTHON = "SAM Daybook cannot start: its runtime folder is missing. Run Set up SAM Daybook again."
CMD_NO_CODE = ("SAM Daybook cannot start: its files are missing. If you opened it from a .zip file, extract the "
               "whole folder first.")


def cmd_text() -> str:
    """Start SAM Daybook.cmd as checked out: ASCII with CRLF line ends only (cmd.exe can miss a goto label in a
    file with LF line ends)."""
    text = START_CMD.read_bytes().decode("ascii")
    assert "\r\n" in text and "\n" not in text.replace("\r\n", "")
    return text


def run_start_cmd(cmd: Path, args: str = "") -> subprocess.CompletedProcess:
    """cmd.exe runs the .cmd as a double-click does, its path quoted whole (/s keeps a path with parentheses
    intact), with Enter for its pause and no window, from the temp folder rather than the .cmd's own. Its start
    line never runs here: the tests give it no pythonw.exe, or a copy whose start line only echoes (start shows a
    dialog when its program is missing or is not a program)."""
    return subprocess.run(f'cmd /d /s /c ""{cmd}" {args}"', input="\n", capture_output=True, text=True, timeout=60,
                          cwd=tempfile.gettempdir(), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def test_start_cmd_runs_pythonw_from_the_app_folder():
    """Every path starts at the .cmd's own folder, with no cd (cmd.exe cannot make a network folder current), and
    pythonw starts in the app folder, where -m daybook finds the code."""
    text = cmd_text()
    assert 'start "" /D "%~dp0" "%DAYBOOK_PYTHONW%" -m daybook %*' in text
    checks = ("%~dp0daybook\\__main__.py", "%~dp0runtime\\pythonw.exe", "%~dp0.venv\\Scripts\\pythonw.exe")
    assert all(path in text for path in checks), [path for path in checks if path not in text]
    assert [text.index(path) for path in checks] == sorted(text.index(path) for path in checks)   # in this order


def test_start_cmd_picks_the_runtime_then_the_venv(tmp_path):
    """What the .cmd would start, from a copy whose start line only echoes its arguments (the pythonw.exe files here
    are empty stand-ins): the runtime, even beside a .venv, else the .venv, with the copy's own folder as the working
    folder (a name with spaces, parentheses and &) and the arguments as typed."""
    launch = 'start "" /D '
    text = cmd_text()
    assert text.count(launch) == 1
    echoing = text.replace(launch, "echo /D ")
    assert 'start ""' not in echoing
    folder = tmp_path / "Notes & more (1)" / "SAM Daybook"
    for rel in ("daybook/__main__.py", "runtime/pythonw.exe", ".venv/Scripts/pythonw.exe"):
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).touch()
    (folder / START_CMD.name).write_bytes(echoing.encode("ascii"))
    for chosen in (folder / "runtime" / "pythonw.exe", folder / ".venv" / "Scripts" / "pythonw.exe"):
        done = run_start_cmd(folder / START_CMD.name, "--profile acceptance")
        assert (done.returncode, done.stdout.strip()) == (0, f'/D "{folder}\\" "{chosen}" -m daybook --profile acceptance')
        (folder / "runtime" / "pythonw.exe").unlink(missing_ok=True)    # next: a developer copy, only its .venv


def test_start_cmd_prefers_the_runtime_and_explains_a_missing_one():
    text = cmd_text()
    assert "runtime\\pythonw.exe" in text and ".venv\\Scripts\\pythonw.exe" in text and "pause" in text
    assert "cd /d" not in text and text.index("runtime\\pythonw.exe") < text.index(".venv\\Scripts")
    for sentence in (CMD_NO_CODE, CMD_NO_PYTHON):                                 # then a pause, so a
        assert f"echo {sentence}\r\npause\r\nexit /b 1\r\n" in text               # double-click shows it
    echoed = [line for line in text.split("\r\n") if line.startswith("echo ")]    # Set up runs from a
    assert len(echoed) == 2 and [line for line in echoed if "drive" in line.lower()] == []    # drive or a .zip


def test_a_copy_without_python_prints_one_sentence(tmp_path):
    shutil.copy(START_CMD, tmp_path)
    (tmp_path / "daybook").mkdir()
    (tmp_path / "daybook" / "__main__.py").touch()
    done = run_start_cmd(tmp_path / START_CMD.name)
    assert done.returncode == 1 and "SAM Daybook cannot start" in done.stdout
    assert CMD_NO_PYTHON in done.stdout and CMD_NO_CODE not in done.stdout


def test_a_copy_without_its_code_says_to_extract_the_whole_folder(tmp_path):
    """The .cmd alone (opened inside a .zip file, or copied without its folder) says so, in a folder whose name has
    spaces, a non-ASCII letter and parentheses. With the code there, a runtime folder without pythonw.exe and no
    .venv is a missing runtime."""
    folder = tmp_path / "D\u00e2ybook copy (1)" / "SAM Daybook"
    folder.mkdir(parents=True)
    shutil.copy(START_CMD, folder)
    done = run_start_cmd(folder / START_CMD.name)
    assert done.returncode == 1 and CMD_NO_CODE in done.stdout and CMD_NO_PYTHON not in done.stdout
    (folder / "daybook").mkdir()
    (folder / "daybook" / "__main__.py").touch()
    (folder / "runtime").mkdir()
    done = run_start_cmd(folder / START_CMD.name)
    assert done.returncode == 1 and CMD_NO_PYTHON in done.stdout and CMD_NO_CODE not in done.stdout


def test_cmd_and_start_here_keep_crlf_in_every_checkout():
    assert {"*.cmd text eol=crlf", "usb/*.txt text eol=crlf"} <= set((ROOT / ".gitattributes").read_text("ascii").splitlines())


def load_setup_acceptance():
    spec = importlib.util.spec_from_file_location("setup_acceptance", ROOT / "scripts" / "setup_acceptance.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_setup_acceptance_refuses_while_the_app_runs(monkeypatch, tmp_path):
    setup = load_setup_acceptance()
    scratch = config.custom_profile("acceptance", tmp_path)
    monkeypatch.setattr(config, "acceptance_profile", lambda: scratch)
    setup.ensure_not_running()                         # no lock file yet
    holder = launcher.InstanceLock(scratch.lock_path)
    assert holder.acquire()
    try:
        with pytest.raises(SystemExit):
            setup.ensure_not_running()
    finally:
        holder.release()
    setup.ensure_not_running()


def test_setup_acceptance_refuses_other_folders(monkeypatch, tmp_path):
    setup = load_setup_acceptance()
    assert setup.acceptance_dir() == config.APP_DIR / "_acceptance"
    monkeypatch.setattr(config, "ACCEPTANCE_ROOT", tmp_path / "_acceptance")
    with pytest.raises(SystemExit):
        setup.acceptance_dir()
    monkeypatch.setattr(config, "ACCEPTANCE_ROOT", config.APP_DIR / "data")
    with pytest.raises(SystemExit):
        setup.acceptance_dir()


# ---------------------------------------------------------------------------
# scripts/acceptance_run.py derives its paths
# ---------------------------------------------------------------------------

def load_acceptance_run():
    spec = importlib.util.spec_from_file_location("acceptance_run", ROOT / "scripts" / "acceptance_run.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_acceptance_run_names_no_user_or_session_paths():
    text = (ROOT / "scripts" / "acceptance_run.py").read_text("utf-8")
    assert "dwhit07" not in text and "scratchpad" not in text


def test_acceptance_run_paths_come_from_the_profile_and_the_environment(monkeypatch, tmp_path):
    from daybook import places
    library = tmp_path / "Larkfield Group" / "Site - Documents"
    monkeypatch.setattr(places, "sync_roots", lambda: [library])
    monkeypatch.setenv("SAM_DAYBOOK_SCRATCH", str(tmp_path / "scratch"))
    run = load_acceptance_run()
    assert run.ACCEPTANCE_ROOT == config.ACCEPTANCE_ROOT
    assert run.SCRATCH_ROOT == tmp_path / "scratch" / "sam-daybook-acceptance"
    assert library in run.NEVER_TOUCH and Path.home() / ".claude" in run.NEVER_TOUCH
    monkeypatch.delenv("SAM_DAYBOOK_SCRATCH")
    assert load_acceptance_run().SCRATCH_ROOT == Path(tempfile.gettempdir()) / "sam-daybook-acceptance"


def test_acceptance_run_protects_each_real_database(ctx, monkeypatch, tmp_path):
    # the app folder's database is missing here (a copy run from a worktree); --real-db names the real one
    here = config.custom_profile("real", tmp_path / "worktree")
    monkeypatch.setattr(config, "real_profile", lambda: here)
    tracker = tmp_path / "Library" / "Renewals.xlsx"
    ctx.settings.set("tracker_path", str(tracker))
    run = load_acceptance_run()
    never = {run.norm_path(p) for p in run.paths_never_touch([ctx.profile.db_path])}
    for path in (tracker, ctx.profile.data_dir, ctx.profile.data_dir.parent / "logs", here.data_dir, here.logs_dir):
        assert run.norm_path(path) in never
    assert run.norm_path(Path.cwd()) not in never                       # a blank path adds nothing, not "."
    with pytest.raises(run.Refuse):
        run.paths_never_touch([tmp_path / "missing" / "daybook.db"])
    assert run.parse_args(["--relaunch-cmd", "x", "--real-db", "a.db", "--real-db", "b.db"]).real_db == ["a.db", "b.db"]


def test_acceptance_run_from_a_copy_with_no_database_must_name_the_live_one(ctx, monkeypatch, tmp_path, capsys):
    """Run from a worktree, the app folder has no database, so without --real-db the live
    profile's data and logs folders would not be on the never-touch list: the run is refused before any server
    is asked anything."""
    here = config.custom_profile("real", tmp_path / "worktree")
    monkeypatch.setattr(config, "real_profile", lambda: here)
    monkeypatch.setenv("SAM_DAYBOOK_SCRATCH", str(tmp_path / "scratch"))
    run = load_acceptance_run()
    monkeypatch.setattr(run.Server, "ping", lambda *a, **k: pytest.fail("a server was asked"))
    root = run.SCRATCH_ROOT / "run"                  # never made: the run stops before it is looked at
    argv = ["--root", str(root), "--port", "8815", "--evidence", str(tmp_path / "evidence"), "--relaunch-cmd", "x"]
    assert run.main(argv) == 2
    out = capsys.readouterr().out.strip().splitlines()
    assert len(out) == 1 and out[0].startswith("REFUSED: ") and "--real-db" in out[0] and str(here.db_path) in out[0]
    assert run.main(argv + ["--real-db", str(ctx.profile.db_path)]) == 2    # named: the next check speaks instead
    out = capsys.readouterr().out
    assert out.startswith("REFUSED: ") and f"--root {root} is not a folder" in out and "--real-db" not in out
