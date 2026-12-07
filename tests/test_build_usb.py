"""scripts/build_usb.py: the drive folder for sharing, built from committed code only.

These are the fast checks. The refusals write nothing and run no tests; each build step runs on a small stand-in in
pytest's temp folder, or on the last commit (git archive, ls-tree and describe only read the repo); main's order
runs with every step replaced. The full build (a 40 MB runtime, the install into a temp LOCALAPPDATA and a start of
the installed copy on port 8823) is the full proof:

    PY scripts\\build_usb.py --out "$env:TEMP\\sam-daybook-usb"

The stick for copy_to_stick, --to and --check-stick is always a folder in pytest's temp folder, with places.drive_type
monkeypatched to call it a removable drive, and main takes that folder in place of a drive letter (drive_arg replaced):
nothing here reads or writes a real drive. The copies run Windows' own robocopy between temp folders.

The .zip for a download (--zip and --check-zip) is made from a small drive folder, and the zip check copies it into its
temp folder, extracts that copy, runs bundle_check on it and marks it as downloaded for real, in pytest's temp folder;
the smoke it then runs is a stand-in.

Nothing here starts SAM Daybook or contacts a port of an app in use. The smoke's own steps run on stand-ins: a Set up
.cmd that starts Python sleepers which end by themselves, and a small HTTP server on a free port that answers like
another SAM Daybook. Every process starts with no window, and nothing is written outside pytest's temp folders.
"""
from __future__ import annotations

import argparse
import codecs
import ctypes
import hashlib
import importlib.util
import json
import marshal
import os
import shutil
import socket
import subprocess
import sys
import time
import zipfile
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from daybook import install, places

ROOT = Path(__file__).resolve().parent.parent
APP = "SAM Daybook"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
PYTHON = sys._base_executable                   # the real python.exe: the venv's is a launcher with a child of its own

# A stand-in for a program Set up starts: writes its process id to argv[1], then sleeps argv[2] seconds and ends.
SLEEPER = "import os, sys, time\nopen(sys.argv[1], 'w').write(str(os.getpid()))\ntime.sleep(float(sys.argv[2]))\n"

# A stand-in for another SAM Daybook on the port: answers /api/ping with the process id in argv[2], logs each request
# to argv[3], and ends after a POST /api/quit or 30 s.
ANOTHER_DAYBOOK = r'''
import http.server, json, sys, time
port, pid, log = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3]

class Handler(http.server.BaseHTTPRequestHandler):
    def answer(self, body):
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def note(self):
        with open(log, "a") as fh:
            fh.write(f"{self.command} {self.path}\n")

    def do_GET(self):
        self.note()
        if self.path == "/api/ping":
            self.answer({"app": "sam-daybook", "profile": "real", "install_id": "another", "pid": pid})
        else:
            self.answer({"setup": {"needs_name": True}, "sources": {"tracker": {"state": "not_set_up"}},
                         "feed": {"warnings": []}})

    def do_POST(self):
        self.note()
        self.answer({"ok": True})
        self.server.done = True

    def log_message(self, *args):
        pass

server = http.server.HTTPServer(("127.0.0.1", port), Handler)
server.timeout, server.done, end = 0.5, False, time.monotonic() + 30
while not server.done and time.monotonic() < end:
    server.handle_request()
'''

# A drive folder as bundle_check needs it, without a MANIFEST.json (write_manifest makes it): the three files cmd.exe
# and Notepad read with CRLF line ends, and stand-ins that never run.
MINIMAL = {
    "Set up SAM Daybook.cmd": b"@echo off\r\necho Setting up SAM Daybook on this PC.\r\npause\r\n",
    "Start here.txt": b"SAM Daybook: start here\r\n",
    "SAM Daybook/Start SAM Daybook.cmd": b'@echo off\r\nstart "" /D "%~dp0" "%~dp0runtime\\pythonw.exe" -m daybook\r\n',
    "SAM Daybook/daybook/__main__.py": b'"""SAM Daybook."""\n',
    "SAM Daybook/daybook/__pycache__/__main__.cpython-312.pyc": b"\xcb\r\r\n\x01\x00\x00\x00 a stand-in",
    "SAM Daybook/web/index.html": b"<!doctype html>\n<title>SAM Daybook</title>\n",
    "SAM Daybook/runtime/pythonw.exe": b"MZ a stand-in, never run",
    "SAM Daybook/runtime/python312._pth": b"Lib\r\nDLLs\r\n..\r\nLib\\site-packages\r\n",
}


def load_build_usb():
    spec = importlib.util.spec_from_file_location("build_usb", ROOT / "scripts" / "build_usb.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build_usb = load_build_usb()
bundle_check = build_usb.bundle_check           # the check build_usb runs, loaded from scripts/bundle_check.py


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def never(*args, **kwargs):
    raise AssertionError("this step must not run")


def git(*args: str) -> str:
    """git in the repo, read only."""
    done = subprocess.run(["git", "--no-optional-locks", "-C", str(ROOT), *args], capture_output=True, check=True,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return done.stdout.decode("utf-8")


def write(path: Path, data) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        data = data.encode("utf-8")
    path.write_bytes(data)
    return path


def files_under(folder: Path) -> list:
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())


def running(pid: int) -> bool:
    """The process with this id still runs. Read only: a handle that may only wait on it, and a wait of 0 ms."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel32.OpenProcess(0x00100000, False, pid)              # SYNCHRONIZE
    if not handle:
        return False
    try:
        return kernel32.WaitForSingleObject(handle, 0) == 0x102         # WAIT_TIMEOUT: not signaled, so running
    finally:
        kernel32.CloseHandle(handle)


def gone(pid: int, within: float = 5.0) -> bool:
    """The process has ended, or ends within that many seconds."""
    end = time.monotonic() + within
    while running(pid):
        if time.monotonic() > end:
            return False
        time.sleep(0.1)
    return True


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    assert port not in build_usb.FORBIDDEN_PORTS
    return port


def stand_in_set_up(out: Path, tmp_path: Path, *lines: str) -> Path:
    """out\\Set up SAM Daybook.cmd as a stand-in: @echo off, then lines, where {python} is the real python.exe and
    {sleeper} the SLEEPER script (both quoted)."""
    sleeper = write(tmp_path / "sleeper.py", SLEEPER)
    text = "\r\n".join(["@echo off"] + [line.format(python=f'"{PYTHON}"', sleeper=f'"{sleeper}"') for line in lines])
    return write(out / "Set up SAM Daybook.cmd", (text + "\r\n").encode("mbcs"))


@pytest.fixture
def shortcut_folders(tmp_path, monkeypatch):
    """The desktop, the Start menu's Programs folder and Startup, as temp folders, each with a SAM Daybook.lnk
    stand-in (as a PC with a developer copy has): what the smoke watches."""
    folders = SimpleNamespace(desktop=tmp_path / "Desktop", programs=tmp_path / "Programs menu",
                              startup=tmp_path / "Startup")
    for name in ("desktop", "programs", "startup"):
        folder = getattr(folders, name)
        write(folder / "SAM Daybook.lnk", "a shortcut")
        monkeypatch.setattr(places, f"{name}_folder", lambda folder=folder: folder)
    return folders


# ---------------------------------------------------------------------------
# the plan's tests: what may travel, and the refusals
# ---------------------------------------------------------------------------

def test_the_allowlist_has_no_developer_folders():
    assert not set(build_usb.ALLOW) & {"tests", "scripts", "docs", ".claude", "data", "logs", "_acceptance"}
    assert build_usb.ALLOW == ("daybook", "web", "Start SAM Daybook.cmd")
    assert build_usb.STICK_FILES == ("usb/Set up SAM Daybook.cmd", "usb/Start here.txt")
    # Set up leaves these names out of an install, so none of them may be what the bundle carries
    assert not {name.lower() for name in build_usb.ALLOW} & install.NOT_COPIED


@pytest.mark.parametrize("port", [8765, 8766, 8770])
def test_the_usual_ports_are_refused(tmp_path, monkeypatch, capsys, port):
    """The apps in use listen there: refused before git, the tests or the build run."""
    assert build_usb.FORBIDDEN_PORTS == (8765, 8766, 8770) and build_usb.DEFAULT_PORT == 8823
    monkeypatch.setattr(build_usb, "git_status", never)
    monkeypatch.setattr(build_usb, "run_tests", never)
    assert build_usb.main(["--out", str(tmp_path / "o"), "--port", str(port), "--skip-tests"]) == 2
    assert capsys.readouterr().out.splitlines() == [
        f"Port {port} is kept for the apps in use on this PC. Pick another with --port, like 8823."]
    assert not (tmp_path / "o").exists()


def test_a_dirty_tree_is_refused(tmp_path, monkeypatch, capsys):      # git status -> " M daybook/app.py" -> 2
    """The bundle carries the last commit, so the tests must run on it: a change git has not committed stops the
    build before the tests, each changed line listed (the untracked .claude folder is allowed)."""
    monkeypatch.setattr(build_usb, "git_status", lambda repo: [" M daybook/app.py", "?? .claude/", "?? notes.txt"])
    monkeypatch.setattr(build_usb, "run_tests", never)
    assert build_usb.main(["--out", str(tmp_path / "o")]) == 2
    assert capsys.readouterr().out.splitlines() == [
        "Commit these changes or put them aside first. The bundle carries the last commit only, and the tests must "
        "run on what it carries:",
        "   M daybook/app.py",
        "  ?? notes.txt",
    ]
    assert not (tmp_path / "o").exists()


def test_only_claude_and_the_venv_link_may_be_untracked(tmp_path, monkeypatch):
    """git status --porcelain may list "?? .claude/" (Claude's own folder), and "?? .venv" only while .venv is the
    link to the dev venv in a worktree. A real .venv folder is a change like any
    other (where git ignores it, git never lists it)."""
    import _winapi
    repo, venv = tmp_path / "repo", tmp_path / "dev venv"
    repo.mkdir()
    venv.mkdir()
    lines = ["?? .claude/", "?? .venv"]
    monkeypatch.setattr(build_usb, "git_status", lambda folder: list(lines))
    assert build_usb.tree_refusal(repo).splitlines()[1:] == ["  ?? .venv"]
    _winapi.CreateJunction(str(venv), str(repo / ".venv"))
    try:
        assert build_usb.tree_refusal(repo) is None
        lines.append(" D web/index.html")
        assert build_usb.tree_refusal(repo).splitlines()[1:] == ["   D web/index.html"]
    finally:
        os.rmdir(repo / ".venv")                         # the link only
    (repo / ".venv").mkdir()
    lines.remove(" D web/index.html")
    assert build_usb.tree_refusal(repo).splitlines()[1:] == ["  ?? .venv"]
    monkeypatch.setattr(build_usb, "git_status", lambda folder: [])
    assert build_usb.tree_refusal(repo) is None


def test_a_tree_git_cannot_read_is_refused(tmp_path, monkeypatch):
    def broken(repo):
        raise RuntimeError("git status: fatal: not a git repository")

    monkeypatch.setattr(build_usb, "git_status", broken)
    assert build_usb.tree_refusal(tmp_path) == (f"Could not read the state of {tmp_path} with git "
                                                "(git status: fatal: not a git repository).")


def test_an_out_folder_in_onedrive_is_refused(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OneDriveCommercial", str(tmp_path / "od"))
    monkeypatch.setattr(build_usb, "git_status", never)
    out = tmp_path / "od" / "usb"
    assert build_usb.main(["--out", str(out), "--skip-tests"]) == 2
    assert capsys.readouterr().out.splitlines() == [f"--out {out} is inside OneDrive. Pick a folder outside it."]
    assert not (tmp_path / "od").exists()


def test_an_out_folder_that_exists_is_refused_and_left_alone(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(build_usb, "git_status", never)
    out = write(tmp_path / "o" / "keep.txt", "an earlier build").parent
    assert build_usb.main(["--out", str(out), "--skip-tests"]) == 2
    assert capsys.readouterr().out.splitlines() == [f"{out} already exists. Delete it, or pick another --out."]
    assert files_under(out) == ["keep.txt"] and (out / "keep.txt").read_text(encoding="utf-8") == "an earlier build"


def test_an_out_folder_inside_a_copy_of_sam_daybook_is_refused(tmp_path, monkeypatch, capsys):
    """build_runtime refuses a runtime inside a copy of SAM Daybook (this app's folder too), so the build says so
    before the tests run, not after."""
    monkeypatch.setattr(build_usb, "git_status", never)
    copy = write(tmp_path / "copy" / "daybook" / "__init__.py", "").parent.parent
    for out, holder in ((copy / "usb", copy), (copy / "web" / "usb", copy), (ROOT / "usb-build", ROOT)):
        assert build_usb.main(["--out", str(out), "--skip-tests"]) == 2
        assert capsys.readouterr().out.splitlines() == [
            f"--out {out} is inside {os.path.realpath(holder)}, a copy of SAM Daybook. Pick a folder outside it."]
        assert not out.exists()


def test_an_out_folder_where_sam_daybook_installs_or_keeps_notes_is_refused(tmp_path, monkeypatch, capsys):
    """%LOCALAPPDATA%\\SAM Daybook and %LOCALAPPDATA%\\Programs\\SAM Daybook* belong to an installed copy (conftest
    points LOCALAPPDATA at a temp folder)."""
    monkeypatch.setattr(build_usb, "git_status", never)
    lad = Path(os.environ["LOCALAPPDATA"])
    for out in (lad / "SAM Daybook" / "usb", lad / "Programs" / "SAM Daybook", lad / "Programs" / "sam daybook.usb"):
        assert build_usb.main(["--out", str(out), "--skip-tests"]) == 2
        assert capsys.readouterr().out.splitlines() == [
            f"--out {out} is where SAM Daybook installs or keeps notes on this PC. Pick a folder outside it."]
    assert not lad.exists()


def test_an_out_folder_is_judged_where_it_really_is(tmp_path, monkeypatch):
    """Another spelling of a refused folder is refused too: a link (a junction, like an 8.3 short name or a subst
    drive, leads to OneDrive's own folder), or a path with the \\\\?\\ prefix. Nothing is written."""
    import _winapi
    monkeypatch.setattr(build_usb.tempfile, "tempdir", str(tmp_path))
    onedrive = tmp_path / "OneDrive - Example Org"
    onedrive.mkdir()
    monkeypatch.setenv("OneDriveCommercial", str(onedrive))
    alias = tmp_path / "od alias"
    _winapi.CreateJunction(str(onedrive), str(alias))
    try:
        assert build_usb.out_refusal(alias / "usb") == (
            f"--out {alias / 'usb'} is inside OneDrive. Pick a folder outside it.")
    finally:
        os.rmdir(alias)                                                  # the link only
    short = ctypes.create_unicode_buffer(1024)
    ctypes.windll.kernel32.GetShortPathNameW(str(onedrive), short, len(short))
    if short.value and Path(short.value) != onedrive:                   # this drive makes 8.3 names: ONEDRI~1
        out = Path(short.value) / "usb"
        assert build_usb.out_refusal(out) == f"--out {out} is inside OneDrive. Pick a folder outside it."
    lad = Path(os.environ["LOCALAPPDATA"])
    for out in (Path("\\\\?\\" + str(lad / "Programs" / "SAM Daybook")), Path("\\\\?\\" + str(lad / APP / "usb"))):
        assert build_usb.out_refusal(out) == (
            f"--out {out} is where SAM Daybook installs or keeps notes on this PC. Pick a folder outside it.")
    assert list(onedrive.iterdir()) == [] and not lad.exists()


@pytest.mark.parametrize("kind, where", [("remote", "on a network drive"), ("removable", "on a removable drive"),
                                         ("cdrom", "on a removable drive")])
def test_an_out_folder_off_this_pc_is_refused(tmp_path, monkeypatch, kind, where):
    """A network drive (Z:\\ here) or a stick: about 58 MB would go there, and a stick would carry the build beside
    whatever else is on it. --to copies the drive folder to a stick once it is built and checked."""
    monkeypatch.setattr(build_usb.tempfile, "tempdir", str(tmp_path))
    out = tmp_path / "usb"
    monkeypatch.setattr(places, "drive_type", lambda path: kind if Path(path) == out else "fixed")
    assert build_usb.out_refusal(out) == f"--out {out} is {where}. Pick a folder on this PC."


def test_an_out_folder_outside_the_temp_folder_is_refused(tmp_path, monkeypatch):
    """Builds go in the temp folder (the Working rules keep proof folders there), so no other spelling of a synced
    folder (a SharePoint library OneDrive keeps in sync, Claude's own folder) can take one."""
    temp = tmp_path / "Temp"
    temp.mkdir()
    monkeypatch.setattr(build_usb.tempfile, "tempdir", str(temp))
    for out in (tmp_path / "Example Org" / "Team Site - Documents" / "usb", tmp_path / ".claude" / "usb"):
        assert build_usb.out_refusal(out) == (
            f"--out {out} is not in {temp}, the temp folder where builds go. Pick a new folder there.")
    assert build_usb.out_refusal(temp / "sam-daybook-usb") is None
    assert sorted(p.name for p in tmp_path.iterdir()) == ["Temp"]


# ---------------------------------------------------------------------------
# each step
# ---------------------------------------------------------------------------

def test_stage_lays_out_the_drive_from_the_last_commit(tmp_path):
    """git archive HEAD: the allowlist in SAM Daybook, the two usb files at the top without their folder, with the
    CRLF line ends that .gitattributes asks for."""
    out = tmp_path / "o"
    assert build_usb.stage(ROOT, out) == out / APP
    assert sorted(p.name for p in out.iterdir()) == sorted([APP, "Set up SAM Daybook.cmd", "Start here.txt"])
    assert sorted(p.name for p in (out / APP).iterdir()) == sorted(build_usb.ALLOW)
    committed = [name for name in git("ls-tree", "-r", "-z", "--name-only", "HEAD", "--", *build_usb.ALLOW)
                 .split("\0") if name]
    assert files_under(out / APP) == sorted(committed) and "daybook/__main__.py" in committed
    for rel in bundle_check.CRLF_FILES:
        assert bundle_check.crlf_only((out / rel).read_bytes()), rel
    for name in ("Set up SAM Daybook.cmd", "Start here.txt"):        # the committed text, line ends aside
        blob = subprocess.run(["git", "--no-optional-locks", "-C", str(ROOT), "show", f"HEAD:usb/{name}"],
                              capture_output=True, check=True,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        assert (out / name).read_bytes().replace(b"\r\n", b"\n") == blob.replace(b"\r\n", b"\n")


def test_compile_all_keeps_the_build_path_out_of_the_bytecode(tmp_path):
    """Bytecode for the app and runtime\\Lib, hash-based and never checked against the source (unchecked-hash: a
    copy that changes file times does not recompile), naming its source from SAM Daybook down, never by the build
    folder (which holds the Windows user name)."""
    out = tmp_path / "o"
    app = out / APP
    sources = {"daybook/mod.py": "VALUE = 1\n", "runtime/Lib/pkg/__init__.py": "",
               "runtime/Lib/pkg/deep.py": "def f():\n    return 2\n"}
    for rel, text in sources.items():
        write(app / rel, text)
    write(app / "web" / "js" / "app.js", "export {};\n")
    build_usb.compile_all(out)
    tag = sys.implementation.cache_tag
    expected = {f"{rel.rsplit('/', 1)[0]}/__pycache__/{rel.rsplit('/', 1)[1][:-3]}.{tag}.pyc": rel for rel in sources}
    assert sorted(p.relative_to(app).as_posix() for p in app.rglob("*.pyc")) == sorted(expected)
    for pyc, source in expected.items():
        data = (app / pyc).read_bytes()
        assert int.from_bytes(data[4:8], "little") == 0b01, pyc        # hash-based, check_source off
        assert marshal.loads(data[16:]).co_filename == "SAM Daybook\\" + source.replace("/", "\\")
        assert str(tmp_path).encode("utf-8") not in data and b"dwhit07" not in data.lower()


def test_compile_all_stops_on_a_file_that_does_not_compile(tmp_path):
    out = tmp_path / "o"
    write(out / APP / "daybook" / "broken.py", "def (:\n")
    (out / APP / "runtime" / "Lib").mkdir(parents=True)
    with pytest.raises(RuntimeError, match=r"broken\.py"):
        build_usb.compile_all(out)


def test_the_manifest_lists_every_file_as_bundle_check_reads_it(tmp_path):
    """VERSION.txt (git describe and the build date), then MANIFEST.json: UTF-8 JSON without a BOM, every file under
    SAM Daybook but the manifest itself (VERSION.txt and the bytecode included), by its path from SAM Daybook with
    /, with its size and SHA-256, then the two files at the top the same way. bundle_check takes it as the list of
    what may travel, and checks each file against it."""
    out = tmp_path / "o"
    for rel, data in MINIMAL.items():
        write(out / rel, data)
    before = date.today()
    manifest = build_usb.write_manifest(out)
    assert manifest == out / APP / "MANIFEST.json"
    days = {before, date.today(), before + timedelta(days=1)}            # a build that runs past midnight
    describe = git("describe", "--always").strip()
    assert (out / APP / "VERSION.txt").read_bytes().decode("ascii") in {
        f"SAM Daybook {describe}\r\nBuilt {d:%b} {d.day}, {d.year}\r\n" for d in days}
    raw = manifest.read_bytes()
    assert not raw.startswith(codecs.BOM_UTF8)
    listing = json.loads(raw.decode("utf-8"))
    on_disk = [rel for rel in files_under(out / APP) if rel != "MANIFEST.json"]
    assert "VERSION.txt" in on_disk and "daybook/__pycache__/__main__.cpython-312.pyc" in on_disk
    assert listing == {"files": [{"path": rel, "bytes": (out / APP / rel).stat().st_size,
                                  "sha256": hashlib.sha256((out / APP / rel).read_bytes()).hexdigest()}
                                 for rel in on_disk],
                       "top": [{"path": name, "bytes": (out / name).stat().st_size,
                                "sha256": hashlib.sha256((out / name).read_bytes()).hexdigest()}
                               for name in ("Set up SAM Daybook.cmd", "Start here.txt")]}
    assert bundle_check.check(out) == []
    (out / "Start here.txt").write_bytes(MINIMAL["Start here.txt"] + b"My notes\r\n")
    assert bundle_check.check(out) == ["changed Start here.txt: not the file MANIFEST.json lists"]


def test_the_smoke_runs_its_children_as_a_double_click_would(tmp_path, monkeypatch):
    """No Python settings of a developer (a double-click has none; the runtime still reads PYTHONIOENCODING and
    PYTHONUTF8), no SAM_DAYBOOK_PROFILE (the installed copy runs its real profile, as a recipient's does), and
    LOCALAPPDATA in the smoke's temp folder, its name with a space and a non-ASCII letter."""
    for name, value in (("PYTHONPATH", str(ROOT)), ("PYTHONUTF8", "1"), ("PythonIOEncoding", "utf-8"),
                        ("SAM_DAYBOOK_PROFILE", "acceptance")):
        monkeypatch.setenv(name, value)
    assert build_usb.LOCAL_APP_DATA == "L\u00f4cal AppData"
    lad = tmp_path / build_usb.LOCAL_APP_DATA
    env = build_usb.child_env(lad)
    assert env["LOCALAPPDATA"] == str(lad)
    assert not [k for k in env if k.upper().startswith("PYTHON") or k.upper() == "SAM_DAYBOOK_PROFILE"]
    assert {k.upper(): v for k, v in env.items()}["PATH"] == os.environ["PATH"]


def test_the_smoke_watches_the_folders_of_a_real_install(tmp_path):
    """%LOCALAPPDATA%\\SAM Daybook and %LOCALAPPDATA%\\Programs\\SAM Daybook*, every entry: the smoke compares them
    before and after, so a child that missed the temp LOCALAPPDATA is caught. Other programs are not watched."""
    lad = tmp_path / "Local"
    assert build_usb.watched(lad) == {}
    write(lad / "Programs" / "Other app" / "x.txt", "x")
    assert build_usb.watched(lad) == {}
    for rel in ("SAM Daybook/data/daybook.db", "Programs/SAM Daybook/daybook/__init__.py",
                "Programs/SAM Daybook.setup/runtime/python.exe"):
        write(lad / rel, "x")
    before = build_usb.watched(lad)
    assert sorted(before) == sorted(str(lad / rel) for rel in (
        "SAM Daybook", "SAM Daybook/data", "SAM Daybook/data/daybook.db",
        "Programs/SAM Daybook", "Programs/SAM Daybook/daybook", "Programs/SAM Daybook/daybook/__init__.py",
        "Programs/SAM Daybook.setup", "Programs/SAM Daybook.setup/runtime",
        "Programs/SAM Daybook.setup/runtime/python.exe"))
    write(lad / "SAM Daybook" / "data" / "daybook.db", "the notes, changed")
    assert build_usb.watched(lad) != before


def test_the_smoke_never_uses_the_usual_ports(tmp_path):
    for port in build_usb.FORBIDDEN_PORTS:
        with pytest.raises(ValueError, match=f"Port {port} is kept"):
            build_usb.smoke(tmp_path, port)
    assert list(tmp_path.iterdir()) == []


def test_set_up_runs_windows_cmd_by_its_full_path(tmp_path, monkeypatch):
    """cmd.exe by its full path, as robocopy is named, so a cmd.exe in the current folder never runs; and
    --no-shortcuts --no-start reach the installer through the .cmd."""
    seen = {}

    def popen(args, **kwargs):
        seen.update(kwargs, args=args)
        raise OSError("recorded, not run")

    monkeypatch.setattr(build_usb.subprocess, "Popen", popen)
    out, temp = tmp_path / "o", tmp_path / "t"
    lad = temp / build_usb.LOCAL_APP_DATA
    lad.mkdir(parents=True)
    with pytest.raises(OSError, match="recorded"):
        build_usb._set_up(out, temp, lad, build_usb.child_env(lad), [])
    cmd = os.path.join(os.environ["SystemRoot"], "System32", "cmd.exe")
    assert seen.get("executable") == cmd
    assert seen["args"] == f'"{cmd}" /d /s /c ""{out / "Set up SAM Daybook.cmd"}" --no-shortcuts --no-start"'
    assert seen["cwd"] == str(temp) and seen["env"]["LOCALAPPDATA"] == str(lad)


def test_a_set_up_that_hangs_is_stopped_with_all_it_started(tmp_path, monkeypatch):
    """Set up's own programs (robocopy, the installer, its check) run under cmd.exe: when Set up has not finished
    within SET_UP_TIMEOUT_S, all of them are stopped and the smoke reports it, instead of waiting for them."""
    out, temp = tmp_path / "o", tmp_path / "t"
    lad = temp / build_usb.LOCAL_APP_DATA
    lad.mkdir(parents=True)
    pid_file = tmp_path / "sleeper.pid"
    stand_in_set_up(out, tmp_path, f'{{python}} -B {{sleeper}} "{pid_file}" 8')
    monkeypatch.setattr(build_usb, "SET_UP_TIMEOUT_S", 2)
    problems = []
    started = time.monotonic()
    assert build_usb._set_up(out, temp, lad, build_usb.child_env(lad), problems) is False
    assert time.monotonic() - started < 6
    assert problems[0] == "Set up SAM Daybook.cmd did not finish within 2 s, so it was stopped."
    assert gone(int(pid_file.read_text()), within=2)


def test_a_program_set_up_leaves_running_is_stopped_and_reported(tmp_path):
    """With --no-start, Set up starts nothing that outlives it: whatever still runs when it ends (a start of the app
    that slipped through, which would use the default port 8770) is reported and stopped."""
    out, temp = tmp_path / "o", tmp_path / "t"
    lad = temp / build_usb.LOCAL_APP_DATA
    lad.mkdir(parents=True)
    pid_file = tmp_path / "sleeper.pid"
    waiter = write(tmp_path / "wait_for.py", "import os, sys, time\nend = time.monotonic() + 5\n"
                                             "while not os.path.exists(sys.argv[1]) and time.monotonic() < end:\n"
                                             "    time.sleep(0.05)\n")
    stand_in_set_up(out, tmp_path, f'start "" /b {{python}} -B {{sleeper}} "{pid_file}" 8',
                    f'{{python}} -B "{waiter}" "{pid_file}"', "exit /b 0")
    problems = []
    started = time.monotonic()
    assert build_usb._set_up(out, temp, lad, build_usb.child_env(lad), problems) is False
    assert time.monotonic() - started < 6
    assert "Set up left programs running when it ended. The smoke stopped them." in problems
    assert gone(int(pid_file.read_text()), within=2)


# Run as its own process: start a sleeper the way the smoke starts the installed copy, print its id, wait to be ended.
KEEPER = "\n".join([
    "import importlib.util, subprocess, sys, time",
    "spec = importlib.util.spec_from_file_location('build_usb', sys.argv[1])",
    "build_usb = importlib.util.module_from_spec(spec)",
    "spec.loader.exec_module(build_usb)",
    "job = build_usb._Job()",
    "child = job.start([sys.argv[2], '-I', '-B', '-c', 'import time; time.sleep(30)'], stdin=subprocess.DEVNULL,",
    "                  creationflags=build_usb.NO_WINDOW)",
    "print(child.pid, flush=True)",
    "time.sleep(60)",
])


def test_what_the_smoke_starts_ends_with_the_build(tmp_path):
    """build_usb's window closed, or the build ended in Task Manager, in the middle of the smoke: the copy it started
    (here a sleeper) ends with it, instead of keeping port 8823 and its temp folder with no window to quit it from."""
    keeper = write(tmp_path / "keeper.py", KEEPER)
    env = dict(os.environ, PYTHONPATH=str(Path(sys.prefix) / "Lib" / "site-packages"))     # the venv's packages
    parent = subprocess.Popen([PYTHON, "-B", str(keeper), str(ROOT / "scripts" / "build_usb.py"), PYTHON], env=env,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              creationflags=NO_WINDOW, text=True)
    try:
        pid = int(parent.stdout.readline())
        assert running(pid)
    finally:
        parent.kill()
        parent.wait(10)
    assert gone(pid, within=5)


def test_the_smoke_quits_only_the_copy_it_started(tmp_path, monkeypatch):
    """/api/ping names the process that answers. When another SAM Daybook answers on the port (a second smoke started
    a moment later), the smoke reports it and leaves it alone: no bootstrap read, no Quit posted to it."""
    port, log = free_port(), tmp_path / "requests.txt"
    script = write(tmp_path / "another_daybook.py", ANOTHER_DAYBOOK)
    real_popen = subprocess.Popen

    def popen(args, **kwargs):                          # the installed copy's python.exe -m daybook, as a stand-in
        stand_in = [PYTHON, "-I", "-B", str(script), str(port), str(os.getpid()), str(log)]
        return real_popen(stand_in, **kwargs)

    monkeypatch.setattr(build_usb.subprocess, "Popen", popen)
    temp = tmp_path / "t"
    lad = temp / build_usb.LOCAL_APP_DATA
    (lad / "Programs" / APP).mkdir(parents=True)
    state = SimpleNamespace(server=None, job=None)
    result = {"serving_s": None, "new_pyc": None, "ok": False, "problems": []}
    try:
        build_usb._start_and_quit(port, temp, lad, build_usb.child_env(lad), state, result)
    finally:
        if state.server is not None and state.server.poll() is None:
            state.server.kill()
            state.server.wait(10)
        if getattr(state, "job", None) is not None:
            state.job.close()
    assert result["problems"] == [f"Port {port} answers for another SAM Daybook (pid {os.getpid()}), not the copy "
                                  f"the smoke started (pid {state.server.pid})."]
    assert log.read_text(encoding="utf-8").splitlines() == ["GET /api/ping"]


def test_the_smoke_watches_the_shortcuts_set_up_must_not_make(tmp_path, monkeypatch, shortcut_folders):
    """Set up runs with --no-shortcuts: a SAM Daybook shortcut made or changed on the desktop, in the Start menu or in
    Startup while the smoke runs means the flag was lost (and a desktop may be in OneDrive)."""
    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr(build_usb.tempfile, "tempdir", str(temp))
    monkeypatch.setattr(build_usb, "_port_answers", lambda port: False)

    def set_up_makes_shortcuts(out, temp, lad, env, problems):
        write(shortcut_folders.desktop / "SAM Daybook (installed).lnk", "a new shortcut")
        write(shortcut_folders.startup / "SAM Daybook.lnk", "changed")
        write(shortcut_folders.programs / "Other app.lnk", "not watched")
        return False

    monkeypatch.setattr(build_usb, "_set_up", set_up_makes_shortcuts)
    result = build_usb.smoke(make_drive_folder(tmp_path / "o"), free_port())
    assert result["problems"] == [
        f"{shortcut_folders.desktop / 'SAM Daybook (installed).lnk'} changed while the smoke ran, though Set up runs "
        "with --no-shortcuts.",
        f"{shortcut_folders.startup / 'SAM Daybook.lnk'} changed while the smoke ran, though Set up runs with "
        "--no-shortcuts.",
    ]
    assert list(temp.iterdir()) == []


# ---------------------------------------------------------------------------
# main: the order of the steps (each one replaced)
# ---------------------------------------------------------------------------

MANIFEST_STAND_IN = b'{"files": [], "top": []}\n'      # what the steps' write_manifest writes


@pytest.fixture
def steps(monkeypatch):
    """Every step of main replaced by one that records its call; the tree is clean and the tests pass. The runtime
    step reports its own numbers, stage writes two files (2.5 MB), write_manifest a small MANIFEST.json, the check
    finds nothing and the smoke is ok. The check and the smoke record whether they were told a drive."""
    calls = []

    def runtime(out):
        calls.append(("runtime", out))
        return {"files": 1226, "bytes": 39_900_000}

    def stage(repo, out):
        calls.append(("stage", repo, out))
        write(out / "Start here.txt", b"x" * 500_000)
        write(out / APP / "web" / "index.html", b"x" * 2_000_000)
        return out / APP

    def manifest(out):
        calls.append(("manifest", out))
        return write(out / APP / "MANIFEST.json", MANIFEST_STAND_IN)

    def scan(root, drive=None):
        calls.append(("check", root, drive))
        return list(found.problems), 2373

    def smoke(out, port, drive=False):
        calls.append(("smoke", out, port, drive))
        return dict(found.smoke)

    found = SimpleNamespace(calls=calls, problems=[],
                            smoke={"serving_s": 1.34, "new_pyc": 0, "ok": True, "problems": []})
    monkeypatch.setattr(build_usb, "git_status", lambda repo: [])
    monkeypatch.setattr(build_usb, "run_tests", lambda: calls.append("tests"))
    monkeypatch.setattr(build_usb.build_runtime, "build_runtime", runtime)
    monkeypatch.setattr(build_usb, "stage", stage)
    monkeypatch.setattr(build_usb, "compile_all", lambda out: calls.append(("compile", out)))
    monkeypatch.setattr(build_usb, "write_manifest", manifest)
    monkeypatch.setattr(build_usb.bundle_check, "scan", scan)
    monkeypatch.setattr(build_usb, "smoke", smoke)
    return found


def test_main_runs_the_tests_then_builds_the_runtime_before_the_code(tmp_path, steps, capsys):
    """The runtime goes first: build_runtime refuses a folder inside a copy of SAM Daybook, which SAM Daybook is
    once stage has put daybook\\__init__.py in it."""
    out = tmp_path / "o"
    assert build_usb.main(["--out", str(out)]) == 0
    assert steps.calls == ["tests", ("runtime", out / APP / "runtime"), ("stage", ROOT, out), ("compile", out),
                           ("manifest", out), ("check", out, False), ("smoke", out, 8823, False)]
    assert capsys.readouterr().out.splitlines() == [
        "runtime: 1,226 files, 39.9 MB",
        "bundle_check: 2,373 files checked, 0 problems",
        f"bundle: 3 files, 2.5 MB in {out}",
        "smoke: ok (serving in 1.3 s, 0 new .pyc)",
        f"The drive folder is ready: {out}",
    ]


def test_skip_tests_skips_only_the_tests(tmp_path, steps):
    out = tmp_path / "o"
    assert build_usb.main(["--out", str(out), "--port", "8824", "--skip-tests"]) == 0
    assert [call[0] for call in steps.calls] == ["runtime", "stage", "compile", "manifest", "check", "smoke"]
    assert steps.calls[-1] == ("smoke", out, 8824, False)


def test_an_out_folder_made_while_the_tests_ran_is_refused(tmp_path, steps, monkeypatch, capsys):
    """--out is checked again once the tests have run (minutes), and the build makes the folder itself, so one that
    appeared since (another build, a sync tool) is never written into."""
    out = tmp_path / "o"

    def tests_then_a_folder_appears():
        steps.calls.append("tests")
        write(out / "keep.txt", "made by something else")

    monkeypatch.setattr(build_usb, "run_tests", tests_then_a_folder_appears)
    assert build_usb.main(["--out", str(out)]) == 2
    assert steps.calls == ["tests"]
    assert capsys.readouterr().out.splitlines() == [f"{out} already exists. Delete it, or pick another --out."]
    assert files_under(out) == ["keep.txt"]


def test_every_child_of_the_build_gets_a_temp_local_app_data(tmp_path, monkeypatch):
    """Global Constraints: every child process a script starts gets LOCALAPPDATA pointed at a temp folder (the tests
    and the page check, git, compileall and robocopy too), removed once the child has ended."""
    seen = []
    drive_folder = make_drive_folder(tmp_path / "o2")

    def run(args, **kwargs):
        env = kwargs.get("env")
        seen.append(env)
        assert env is not None and Path(env["LOCALAPPDATA"]).is_dir(), args
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(build_usb.subprocess, "run", run)
    assert build_usb.run_tests() is None
    build_usb.git_status(ROOT)
    build_usb.compile_all(tmp_path / "o")
    stick = tmp_path / "stick"
    stick.mkdir()
    monkeypatch.setattr(places, "drive_type", lambda path: "removable")
    with pytest.raises(SystemExit):                     # nothing was copied, so the check on the stick fails
        build_usb.copy_to_stick(drive_folder, stick)
    assert len(seen) == 6                               # pytest, the page check, git, compileall, 2 robocopy
    real = os.path.normcase(os.environ["LOCALAPPDATA"])
    for env in seen:
        lad = env["LOCALAPPDATA"]
        assert os.path.normcase(lad) != real and Path(lad).is_relative_to(build_usb.tempfile.gettempdir())
        assert not os.path.exists(lad)                  # removed once the child ended


def test_a_bundle_check_problem_stops_before_the_smoke(tmp_path, steps, capsys):
    steps.problems = ["extra SAM Daybook/web/notes.txt"]
    assert build_usb.main(["--out", str(tmp_path / "o"), "--skip-tests"]) == 1
    assert "smoke" not in [call[0] for call in steps.calls]
    lines = capsys.readouterr().out.splitlines()
    assert lines[1:3] == ["extra SAM Daybook/web/notes.txt", "bundle_check: 2,373 files checked, 1 problem"]


def test_a_failed_smoke_fails_the_build(tmp_path, steps, capsys):
    steps.smoke = {"serving_s": None, "new_pyc": 3, "ok": False,
                   "problems": ["no answer on port 8823 within 20 s"]}
    assert build_usb.main(["--out", str(tmp_path / "o"), "--skip-tests"]) == 1
    assert capsys.readouterr().out.splitlines()[-2:] == ["smoke: failed (no answer, 3 new .pyc)",
                                                         "no answer on port 8823 within 20 s"]


def test_failed_tests_build_nothing(tmp_path, steps, monkeypatch, capsys):
    monkeypatch.setattr(build_usb, "run_tests", lambda: "The tests failed (exit code 1), so nothing was built.")
    assert build_usb.main(["--out", str(tmp_path / "o")]) == 1
    assert steps.calls == [] and not (tmp_path / "o").exists()
    assert capsys.readouterr().out.splitlines() == ["The tests failed (exit code 1), so nothing was built."]


def test_run_tests_runs_pytest_then_the_strict_page_check(monkeypatch):
    ran, codes = [], [0, 0]

    def run(args, **kwargs):
        ran.append([str(a) for a in args])
        assert kwargs["cwd"] == str(ROOT) and kwargs["stdin"] == subprocess.DEVNULL
        return SimpleNamespace(returncode=codes[len(ran) - 1])

    monkeypatch.setattr(build_usb.subprocess, "run", run)
    assert build_usb.run_tests() is None
    assert ran == [[sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider"],
                   [sys.executable, "-B", str(ROOT / "scripts" / "fe_harness.py"), "check", "all", "--strict"]]
    ran.clear()
    codes[0] = 1
    assert build_usb.run_tests() == "The tests failed (exit code 1), so nothing was built."
    assert len(ran) == 1                                                # the page check does not run
    ran.clear()
    codes[:] = [0, 1]
    assert build_usb.run_tests() == ("fe_harness.py check all --strict failed (exit code 1), so nothing was "
                                     "built.")


def test_a_step_that_fails_stops_the_build_and_says_what_is_left(tmp_path, steps, monkeypatch, capsys):
    def compile_fails(out):
        raise RuntimeError("compileall could not compile every file")

    monkeypatch.setattr(build_usb, "compile_all", compile_fails)
    out = tmp_path / "o"
    assert build_usb.main(["--out", str(out), "--skip-tests"]) == 1
    assert capsys.readouterr().out.splitlines()[-1] == (
        f"The build stopped: compileall could not compile every file. {out} is left as it is: delete it before you "
        "build again.")
    assert [call[0] for call in steps.calls] == ["runtime", "stage"]


# ---------------------------------------------------------------------------
# the stick: copy_to_stick, --to and --check-stick
# ---------------------------------------------------------------------------

def removable(monkeypatch, *sticks: Path) -> None:
    """places.drive_type calls each stick (a temp folder) a removable drive, and any other path a fixed one."""
    keys = {os.path.normcase(os.path.abspath(stick)) for stick in sticks}
    monkeypatch.setattr(places, "drive_type",
                        lambda path: "removable" if os.path.normcase(os.path.abspath(path)) in keys else "fixed")


def as_drive(monkeypatch) -> None:
    """main takes a temp folder for --to and --check-stick, which otherwise take a drive letter only."""
    monkeypatch.setattr(build_usb, "drive_arg", Path)


def make_drive_folder(out: Path) -> Path:
    """A small drive folder as the build leaves it: MINIMAL, then VERSION.txt and MANIFEST.json from write_manifest."""
    for rel, data in MINIMAL.items():
        write(out / rel, data)
    build_usb.write_manifest(out)
    return out


def test_copy_refuses_a_fixed_disk(tmp_path):
    with pytest.raises(SystemExit) as refused: build_usb.copy_to_stick(tmp_path, tmp_path)
    assert str(refused.value) == f"Use a removable drive: {tmp_path} is a fixed drive."
    assert list(tmp_path.iterdir()) == []


def test_copy_refuses_a_stick_that_has_files(tmp_path, monkeypatch):
    monkeypatch.setattr(places, "drive_type", lambda p: "removable")
    stick = tmp_path / "stick"; stick.mkdir(); (stick / "Q3 notes.xlsx").touch()
    with pytest.raises(SystemExit, match="already has files") as refused:
        build_usb.copy_to_stick(tmp_path / "out", stick)
    assert str(refused.value).splitlines() == [f"Use an empty drive: {stick} already has files on it.",
                                               "  Q3 notes.xlsx"]
    assert files_under(stick) == ["Q3 notes.xlsx"] and not (tmp_path / "out").exists()


def test_only_the_folders_windows_keeps_may_be_on_the_stick(tmp_path, monkeypatch):
    """System Volume Information may hold only the two files Windows keeps there (when the stick lets it be read, as
    FAT and exFAT do), and $RECYCLE.BIN only its folders and their desktop.ini files: a file deleted from the stick
    would travel with the bundle, as would anything else at the top, hidden or not, or a link (never one of Windows'
    folders). Nothing is copied."""
    import _winapi
    assert build_usb.RECYCLE_BIN in bundle_check.WINDOWS_FOLDERS
    stick = tmp_path / "stick"
    removable(monkeypatch, stick)
    write(stick / "System Volume Information" / "WPSettings.dat", b"\x0c\x00\x00\x00")
    kept_there = write(stick / "System Volume Information" / "Q3 renewals.xlsx", b"PK\x03\x04")
    write(stick / "$RECYCLE.BIN" / "S-1-5-21-1" / "desktop.ini", "[.ShellClassInfo]\r\n")
    deleted = write(stick / "$RECYCLE.BIN" / "S-1-5-21-1" / "$RQ3A1B2.xlsx", b"PK\x03\x04")
    write(stick / ".fseventsd" / "fseventsd-uuid", "")                     # what a Mac leaves on a stick
    write(stick / "autorun.inf", "")
    with pytest.raises(SystemExit) as refused:
        build_usb.copy_to_stick(tmp_path / "o", stick)
    assert str(refused.value).splitlines() == [f"Use an empty drive: {stick} already has files on it.",
                                               "  $RECYCLE.BIN", "  .fseventsd", "  autorun.inf",
                                               "  System Volume Information"]
    deleted.unlink()
    kept_there.unlink()
    write(stick / "$RECYCLE.BIN" / "S-1-5-21-2" / "desktop.ini", "")
    (stick / ".fseventsd" / "fseventsd-uuid").unlink()
    (stick / ".fseventsd").rmdir()
    (stick / "autorun.inf").unlink()
    assert build_usb.stick_refusal(stick, empty=True) is None
    assert not (tmp_path / "o").exists()
    elsewhere = tmp_path / "Elsewhere"
    elsewhere.mkdir()
    _winapi.CreateJunction(str(elsewhere), str(stick / "$RECYCLE.BIN" / "S-1-5-21-3"))
    try:
        assert build_usb.stick_refusal(stick, empty=True).splitlines()[1:] == ["  $RECYCLE.BIN"]
    finally:
        os.rmdir(stick / "$RECYCLE.BIN" / "S-1-5-21-3")                   # the link only
    os.rename(stick / "System Volume Information", tmp_path / "System Volume Information")    # off the stick
    _winapi.CreateJunction(str(elsewhere), str(stick / "System Volume Information"))
    try:
        assert build_usb.stick_refusal(stick, empty=True).splitlines()[1:] == ["  System Volume Information"]
    finally:
        os.rmdir(stick / "System Volume Information")                      # the link only


def test_a_refusal_lists_ten_names_at_most(tmp_path, monkeypatch):
    stick = tmp_path / "stick"
    removable(monkeypatch, stick)
    for n in range(1, 13):
        write(stick / f"Photo {n:02}.jpg", "")
    write(stick / "System Volume Information", "a file, not the folder Windows keeps")
    assert build_usb.stick_refusal(stick, empty=True).splitlines() == (
        [f"Use an empty drive: {stick} already has files on it."] + [f"  Photo {n:02}.jpg" for n in range(1, 11)]
        + ["  and 3 more"])
    assert build_usb.stick_refusal(stick, empty=False) is None             # --check-stick: the type only


def test_a_stick_that_cannot_be_read_is_refused(tmp_path, monkeypatch):
    stick = tmp_path / "stick"                                              # not there, as a card reader with no card
    removable(monkeypatch, stick)
    with pytest.raises(SystemExit) as refused:
        build_usb.copy_to_stick(tmp_path / "o", stick)
    assert str(refused.value) == (f"Could not read {stick} (The system cannot find the path specified). Check that "
                                  "the drive is plugged in, then try again.")
    assert not stick.exists()


def test_copy_puts_the_drive_folder_at_the_top_of_the_stick_and_checks_it_there(tmp_path, monkeypatch, capsys):
    """Windows' robocopy copies the drive folder to the top of the stick, beside the folders Windows keeps there, then
    bundle_check finds no problem on the stick. The stick's name has spaces, brackets and a non-ASCII letter."""
    out = make_drive_folder(tmp_path / "o")
    stick = tmp_path / "USB stick (E) d\N{LATIN SMALL LETTER O WITH CIRCUMFLEX}cs"
    write(stick / "System Volume Information" / "IndexerVolumeGuid", "{4E3C2A10-0000}")
    write(stick / "$RECYCLE.BIN" / "S-1-5-21-1" / "desktop.ini", "[.ShellClassInfo]\r\n")
    removable(monkeypatch, stick)
    assert build_usb.copy_to_stick(out, stick) is None
    carried = files_under(out)
    assert len(carried) == 10 and f"{APP}/MANIFEST.json" in carried and f"{APP}/VERSION.txt" in carried
    assert files_under(stick) == sorted(carried + ["$RECYCLE.BIN/S-1-5-21-1/desktop.ini",
                                                   "System Volume Information/IndexerVolumeGuid"])
    for rel in carried:
        assert (stick / rel).read_bytes() == (out / rel).read_bytes(), rel
    # the 10 files of the drive folder, and the two in Windows' folders, which are read on a drive
    assert capsys.readouterr().out.splitlines() == [f"bundle_check on {stick}: 12 files checked, 0 problems"]


def test_copy_carries_the_drive_folder_only_and_no_streams(tmp_path, monkeypatch):
    """robocopy copies the three entries of the drive folder without their named streams (a DLP tag, a note kept in a
    stream), and nothing else that sits in the build folder beside them, even in a folder named like Windows' own."""
    out = make_drive_folder(tmp_path / "o")
    write(out / "notes.txt", "Q3 renewals")
    write(out / "$RECYCLE.BIN" / "S-1-5-21-1" / "$RQ3A1B2.xlsx", b"PK\x03\x04")
    write(out / "System Volume Information" / "notes.txt", "Dana Whitlock")
    with open(f"{out / APP / 'web' / 'index.html'}:sec.endpointdlp", "wb") as fh:
        fh.write(b"<dlp>sensitive information types</dlp>")
    stick = tmp_path / "stick"
    stick.mkdir()
    removable(monkeypatch, stick)
    assert build_usb.copy_to_stick(out, stick) is None
    assert files_under(stick) == [rel for rel in files_under(out)
                                  if rel.split("/")[0] in (APP, "Set up SAM Daybook.cmd", "Start here.txt")]
    assert bundle_check.named_streams(out / APP / "web" / "index.html") == ["sec.endpointdlp"]
    assert bundle_check.named_streams(stick / APP / "web" / "index.html") == []


def test_a_stick_whose_manifest_is_not_the_builds_fails(tmp_path, monkeypatch, capsys):
    """After the copy, the stick's MANIFEST.json must be the build's, byte for byte (its SHA-256): bundle_check then
    proves every other file against it."""
    out = make_drive_folder(tmp_path / "o")
    stick = tmp_path / "stick"
    stick.mkdir()
    removable(monkeypatch, stick)
    built = build_usb.manifest_sha256(out)
    assert built == hashlib.sha256((out / APP / "MANIFEST.json").read_bytes()).hexdigest()
    monkeypatch.setattr(build_usb, "manifest_sha256", lambda folder: "0" * 64 if Path(folder) == stick else built)
    with pytest.raises(SystemExit) as failed:
        build_usb.copy_to_stick(out, stick)
    assert str(failed.value) == f"{stick} has problems, so do not hand it on. Format it, then build again with --to."
    assert capsys.readouterr().out.splitlines()[-1] == (
        f"The MANIFEST.json on {stick} is not the build's: its SHA-256 is {'0' * 64}, not {built}.")


def test_a_problem_on_the_stick_after_the_copy_fails_it(tmp_path, monkeypatch, capsys):
    out = make_drive_folder(tmp_path / "o")
    write(out / APP / "web" / "notes.txt", "not in the manifest")
    stick = tmp_path / "stick"
    stick.mkdir()
    removable(monkeypatch, stick)
    with pytest.raises(SystemExit) as failed:
        build_usb.copy_to_stick(out, stick)
    assert str(failed.value) == f"{stick} has problems, so do not hand it on. Format it, then build again with --to."
    assert capsys.readouterr().out.splitlines() == ["extra SAM Daybook/web/notes.txt",
                                                    f"bundle_check on {stick}: 11 files checked, 1 problem"]


def test_a_copy_robocopy_cannot_make_fails(tmp_path, monkeypatch, capsys):
    stick = tmp_path / "stick"
    stick.mkdir()
    removable(monkeypatch, stick)
    out = tmp_path / "no build here"
    with pytest.raises(SystemExit) as failed:
        build_usb.copy_to_stick(out, stick)
    assert str(failed.value) == (f"Could not copy {out} to {stick} (robocopy error 16). Format the drive, then build "
                                 "again with --to.")
    assert list(stick.iterdir()) == [] and capsys.readouterr().out == ""


@pytest.mark.parametrize("text", ["E:", "e:", "E:\\", "e:/", " E:\\ "])
def test_to_and_check_stick_take_a_drive(text):
    assert build_usb.drive_arg(text) == Path("E:\\")


@pytest.mark.parametrize("text", ["E:\\SAM Daybook", "E:SAM", "E", "", "1:\\", "\\\\server\\share", "C:\\Users"])
def test_a_folder_is_not_a_drive(text):
    """The drive folder goes at the top of the stick, where Start here says it is. Text only: nothing is read."""
    with pytest.raises(argparse.ArgumentTypeError, match=r"is not a drive\. Give one like E:\\"):
        build_usb.drive_arg(text)


def test_to_and_check_stick_go_with_the_right_arguments(tmp_path, monkeypatch, capsys):
    """--to goes with --out (after the build), --check-stick goes alone (nothing is built), and a folder on a drive is
    not a drive. Each is refused while the arguments are read, before anything runs. Should one ever get further, every
    drive is a fixed one here and each step that would read a stick fails the test."""
    monkeypatch.setattr(places, "drive_type", lambda path: "fixed")
    for step in ("git_status", "copy_to_stick", "smoke"):
        monkeypatch.setattr(build_usb, step, never)
    monkeypatch.setattr(build_usb.bundle_check, "scan", never)
    out = str(tmp_path / "o")
    for argv, says in ((["--check-stick", "E:\\", "--to", "E:\\"], "--to goes with --out"),
                       (["--out", out, "--check-stick", "E:\\"], "not allowed with argument"),
                       ([], "one of the arguments --out --check-stick --check-zip is required"),
                       (["--out", out, "--to", "E:\\SAM Daybook"], "argument --to: E:\\SAM Daybook is not a drive")):
        with pytest.raises(SystemExit) as stopped:
            build_usb.main(argv)
        assert stopped.value.code == 2
        assert says in capsys.readouterr().err, argv
    assert list(tmp_path.iterdir()) == []


def test_to_copies_the_drive_folder_to_the_stick_after_the_build(tmp_path, steps, monkeypatch, capsys):
    out, stick = tmp_path / "o", tmp_path / "stick"
    stick.mkdir()
    removable(monkeypatch, stick)
    as_drive(monkeypatch)
    assert build_usb.main(["--out", str(out), "--to", str(stick), "--skip-tests"]) == 0
    assert steps.calls[-3:] == [("check", out, False), ("smoke", out, 8823, False), ("check", stick, True)]
    assert files_under(stick) == files_under(out) == ["SAM Daybook/MANIFEST.json", "SAM Daybook/web/index.html",
                                                      "Start here.txt"]
    sha = hashlib.sha256(MANIFEST_STAND_IN).hexdigest()
    assert capsys.readouterr().out.splitlines()[-3:] == [
        f"The drive folder is ready: {out}",
        f"bundle_check on {stick}: 2,373 files checked, 0 problems",
        f"The drive folder is on {stick}. Check it there with --check-stick {stick} --manifest {sha}.",
    ]
    # a build that fails copies nothing
    steps.smoke = {"serving_s": None, "new_pyc": None, "ok": False, "problems": ["no answer on port 8823 within 20 s"]}
    shutil.rmtree(stick / APP)
    (stick / "Start here.txt").unlink()
    assert build_usb.main(["--out", str(tmp_path / "o2"), "--to", str(stick), "--skip-tests"]) == 1
    assert list(stick.iterdir()) == []


def test_to_refuses_the_stick_before_anything_is_built(tmp_path, steps, monkeypatch, capsys):
    """Before the tests and the build, which take minutes: a drive that is not removable, a stick with files on it,
    and an --out on the stick itself (the build would write there)."""
    stick, out = tmp_path / "stick", tmp_path / "o"
    write(stick / "Q3 notes.xlsx", "")
    as_drive(monkeypatch)
    assert build_usb.main(["--out", str(out), "--to", str(stick)]) == 2              # a temp folder on C:
    removable(monkeypatch, stick)
    assert build_usb.main(["--out", str(out), "--to", str(stick)]) == 2
    (stick / "Q3 notes.xlsx").unlink()
    assert build_usb.main(["--out", str(stick / "build"), "--to", str(stick)]) == 2
    assert steps.calls == [] and not out.exists() and list(stick.iterdir()) == []
    assert capsys.readouterr().out.splitlines() == [
        f"Use a removable drive: {stick} is a fixed drive.",
        f"Use an empty drive: {stick} already has files on it.",
        "  Q3 notes.xlsx",
        f"--out {stick / 'build'} is on {stick}, the drive it is copied to. Pick a folder on this PC.",
    ]


def test_a_copy_that_fails_fails_the_build(tmp_path, steps, monkeypatch, capsys):
    stick, out = tmp_path / "stick", tmp_path / "o"
    stick.mkdir()
    removable(monkeypatch, stick)
    as_drive(monkeypatch)
    copy_failed = (f"Could not copy {out} to {stick} (robocopy error 16). Format the drive, then build again with "
                   "--to.")

    def copy_fails(out, drive):
        raise SystemExit(copy_failed)

    monkeypatch.setattr(build_usb, "copy_to_stick", copy_fails)
    assert build_usb.main(["--out", str(out), "--to", str(stick), "--skip-tests"]) == 1
    assert capsys.readouterr().out.splitlines()[-2:] == [f"The drive folder is ready: {out}", copy_failed]


def stick_with_manifest(tmp_path: Path) -> tuple:
    """A stick (a temp folder) holding the steps' MANIFEST.json, and its SHA-256 as --to prints it."""
    stick = tmp_path / "stick"
    write(stick / APP / "MANIFEST.json", MANIFEST_STAND_IN)
    return stick, hashlib.sha256(MANIFEST_STAND_IN).hexdigest()


def test_check_stick_checks_the_drive_then_sets_it_up_from_there(tmp_path, steps, monkeypatch, capsys):
    """No tests, git or build: the stick's MANIFEST.json must be the build's, then bundle_check on the stick (as a
    drive), then the smoke from it, which Set up first copies to the smoke's temp LOCALAPPDATA, so nothing is written
    to the stick."""
    stick, sha = stick_with_manifest(tmp_path)
    removable(monkeypatch, stick)
    as_drive(monkeypatch)
    monkeypatch.setattr(build_usb, "git_status", never)
    monkeypatch.setattr(build_usb, "run_tests", never)
    assert build_usb.main(["--check-stick", str(stick), "--manifest", sha.upper() + "."]) == 0   # as copied
    assert steps.calls == [("check", stick, True), ("smoke", stick, 8823, True)]
    assert capsys.readouterr().out.splitlines() == [
        f"bundle_check on {stick}: 2,373 files checked, 0 problems",
        "smoke: ok (serving in 1.3 s, 0 new .pyc)",
        f"The drive is ready to hand on: {stick}",
    ]


def test_check_stick_needs_the_manifest_that_to_printed(tmp_path, monkeypatch, capsys):
    """--check-stick runs the stick's Set up and its Python on this PC, so the stick must first prove it holds the
    build that was checked: the SHA-256 of its MANIFEST.json, which lists every file with its own, is the one --to
    printed. Each mistake is refused while the arguments are read."""
    monkeypatch.setattr(places, "drive_type", lambda path: "removable")
    for step in ("git_status", "copy_to_stick", "smoke"):
        monkeypatch.setattr(build_usb, step, never)
    monkeypatch.setattr(build_usb.bundle_check, "scan", never)
    as_drive(monkeypatch)
    stick, sha = stick_with_manifest(tmp_path)
    for argv, says in ((["--check-stick", str(stick)], "--check-stick needs --manifest"),
                       (["--check-stick", str(stick), "--manifest", sha[:-1]], f"{sha[:-1]} is not a SHA-256"),
                       (["--out", str(tmp_path / "o"), "--manifest", sha], "--manifest goes with --check-stick")):
        with pytest.raises(SystemExit) as stopped:
            build_usb.main(argv)
        assert stopped.value.code == 2
        assert says in capsys.readouterr().err, argv


def test_check_stick_runs_nothing_from_a_stick_that_is_not_the_build(tmp_path, steps, monkeypatch, capsys):
    """A stick changed since the copy can rewrite its own MANIFEST.json: one that is not the build's is refused
    before anything on it is read or run."""
    stick, sha = stick_with_manifest(tmp_path)
    removable(monkeypatch, stick)
    as_drive(monkeypatch)
    expected = "a" * 64
    assert build_usb.main(["--check-stick", str(stick), "--manifest", expected]) == 1
    (stick / APP / "MANIFEST.json").unlink()
    assert build_usb.main(["--check-stick", str(stick), "--manifest", expected]) == 1
    assert steps.calls == []
    lines = capsys.readouterr().out.splitlines()
    problems = f"{stick} has problems, so do not hand it on. Format it, then build again with --to."
    assert lines[:2] == [f"The MANIFEST.json on {stick} is not the build's: its SHA-256 is {sha}, not {expected}.",
                         problems]
    assert lines[2].startswith(f"The MANIFEST.json on {stick} is not the build's: its SHA-256 is unknown (")
    assert lines[2].endswith(f"), not {expected}.") and lines[3:] == [problems]


def test_check_stick_finds_a_file_deleted_on_the_stick(tmp_path, monkeypatch, capsys):
    """bundle_check reads the stick as a drive: a file deleted into its $RECYCLE.BIN after the copy travels with it,
    so the stick is not handed on, and nothing on it runs."""
    out = make_drive_folder(tmp_path / "o")
    stick = tmp_path / "stick"
    shutil.copytree(out, stick)
    write(stick / "$RECYCLE.BIN" / "S-1-5-21-1" / "$RQ3A1B2.xlsx", "deleted after the copy")
    removable(monkeypatch, stick)
    as_drive(monkeypatch)
    monkeypatch.setattr(build_usb, "smoke", never)
    assert build_usb.main(["--check-stick", str(stick), "--manifest", build_usb.manifest_sha256(out)]) == 1
    assert capsys.readouterr().out.splitlines() == [
        "extra $RECYCLE.BIN/S-1-5-21-1/$RQ3A1B2.xlsx",
        "file $RECYCLE.BIN/S-1-5-21-1/$RQ3A1B2.xlsx",
        f"bundle_check on {stick}: 11 files checked, 2 problems",
        f"{stick} has problems, so do not hand it on. Format it, then build again with --to.",
    ]


def test_check_stick_refuses_a_fixed_disk_and_the_usual_ports(tmp_path, steps, monkeypatch, capsys):
    stick, sha = stick_with_manifest(tmp_path)
    as_drive(monkeypatch)
    assert build_usb.main(["--check-stick", str(stick), "--manifest", sha]) == 2
    removable(monkeypatch, stick)
    assert build_usb.main(["--check-stick", str(stick), "--manifest", sha, "--port", "8770"]) == 2
    assert steps.calls == []
    assert capsys.readouterr().out.splitlines() == [
        f"Use a removable drive: {stick} is a fixed drive.",
        "Port 8770 is kept for the apps in use on this PC. Pick another with --port, like 8823.",
    ]


def test_check_stick_stops_on_a_problem_and_fails_with_the_smoke(tmp_path, steps, monkeypatch, capsys):
    stick, sha = stick_with_manifest(tmp_path)
    removable(monkeypatch, stick)
    as_drive(monkeypatch)
    steps.problems = ["extra Q3 notes.xlsx"]
    assert build_usb.main(["--check-stick", str(stick), "--manifest", sha]) == 1
    assert steps.calls == [("check", stick, True)]                          # no smoke
    assert capsys.readouterr().out.splitlines() == [
        "extra Q3 notes.xlsx",
        f"bundle_check on {stick}: 2,373 files checked, 1 problem",
        f"{stick} has problems, so do not hand it on. Format it, then build again with --to.",
    ]
    steps.problems = []
    changed = f"something under {stick} changed while the smoke ran"
    steps.smoke = {"serving_s": 2.04, "new_pyc": 0, "ok": False, "problems": [changed]}
    assert build_usb.main(["--check-stick", str(stick), "--manifest", sha, "--port", "8824"]) == 1
    assert steps.calls[-1] == ("smoke", stick, 8824, True)
    assert capsys.readouterr().out.splitlines()[-2:] == ["smoke: failed (serving in 2.0 s, 0 new .pyc)", changed]


def test_the_smoke_leaves_out_what_windows_writes_at_the_top_of_a_drive(tmp_path, monkeypatch, shortcut_folders):
    """--check-stick runs the smoke on a drive, where Windows may write in System Volume Information (or
    $RECYCLE.BIN) while it runs. Those two folders at the top of a drive are left out of the check that nothing under
    it changed; anything else is not, and in a build folder they are folders like any other. The port answers here,
    so the smoke stops before Set up and starts nothing."""
    drive, temp = tmp_path / "stick", tmp_path / "temp"
    write(drive / "System Volume Information" / "IndexerVolumeGuid", "{4E3C2A10-0000}")
    write(drive / APP / "web" / "index.html", "<!doctype html>")
    write(drive / APP / "System Volume Information" / "x.txt", "a")
    temp.mkdir()
    monkeypatch.setattr(build_usb.tempfile, "tempdir", str(temp))          # the smoke's own temp folder
    planted = []

    def windows_writes_while_it_runs(port):
        for rel in planted:
            write(drive / rel, "written while the smoke ran")
        return True

    monkeypatch.setattr(build_usb, "_port_answers", windows_writes_while_it_runs)
    in_use = "Port 8823 is in use by another program. Pick another with --port."
    planted[:] = ["System Volume Information/WPSettings.dat", "$RECYCLE.BIN/S-1-5-21-1/desktop.ini"]
    assert build_usb.smoke(drive, 8823, drive=True)["problems"] == [in_use]
    changed = [in_use, f"something under {drive} changed while the smoke ran"]
    planted[:] = ["SAM Daybook/web/notes.txt"]
    assert build_usb.smoke(drive, 8823, drive=True)["problems"] == changed
    planted[:] = ["SAM Daybook/System Volume Information/x.txt"]           # only at the top: a file grows here
    assert build_usb.smoke(drive, 8823, drive=True)["problems"] == changed
    planted[:] = ["System Volume Information/WPSettings.dat"]              # not a drive: watched like any folder
    assert build_usb.smoke(drive, 8823)["problems"] == changed
    planted[:] = ["$RECYCLE.BIN/S-1-5-21-1/$RQ3A1B2.xlsx"]
    assert build_usb.smoke(drive, 8823)["problems"] == changed
    assert list(temp.iterdir()) == []                                       # the smoke removed its temp folders


def test_an_installed_copy_that_keeps_a_download_mark_fails_the_smoke(tmp_path, monkeypatch, shortcut_folders):
    """Set up removes the download mark from what it installs (install.strip_web_marks): one left on a file or folder
    of the installed copy would make Windows warn before it runs. The smoke checks every one, in every build. Set up
    and the start are stand-ins here, so nothing runs."""
    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr(build_usb.tempfile, "tempdir", str(temp))
    monkeypatch.setattr(build_usb, "_port_answers", lambda port: False)
    monkeypatch.setattr(build_usb, "_start_and_quit", lambda *args: None)
    left = []

    def set_up(out, temp, lad, env, problems):
        target = lad / "Programs" / APP
        write(target / "runtime" / "python.exe", "a stand-in")
        write(target / "web" / "index.html", "<!doctype html>")
        for rel in left:
            with open(f"{target / rel}:Zone.Identifier", "wb") as fh:
                fh.write(b"[ZoneTransfer]\r\nZoneId=3\r\n")
        return True

    monkeypatch.setattr(build_usb, "_set_up", set_up)
    out = make_drive_folder(tmp_path / "o")
    assert build_usb.smoke(out, 8823)["problems"] == []
    left[:] = ["web/index.html", "runtime"]
    result = build_usb.smoke(out, 8823)
    assert result["problems"] == ["Set up left the download mark on 2 of the installed copy's files and folders, like "
                                  "SAM Daybook\\runtime."]
    assert result["ok"] is False and list(temp.iterdir()) == []


# ---------------------------------------------------------------------------
# the .zip for a download: --zip and --check-zip
# ---------------------------------------------------------------------------

def temp_folder(tmp_path: Path, monkeypatch) -> Path:
    """tmp_path\\Temp, made, as the temp folder: where builds and .zip files go, and where the smoke and the zip check
    make their own folders."""
    temp = tmp_path / "Temp"
    temp.mkdir()
    monkeypatch.setattr(build_usb.tempfile, "tempdir", str(temp))
    return temp


def zip_of(folder: Path, zip_file: Path, *, leave_out=(), add=()) -> Path:
    """A .zip of every file under folder by its path with /, without the paths in leave_out and with the (name, data)
    entries in add: a .zip that is not quite the build's."""
    with zipfile.ZipFile(zip_file, "x", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel in files_under(folder):
            if rel not in leave_out:
                zf.write(folder / rel, rel)
        for name, data in add:
            zf.writestr(name, data)
    return zip_file


def ok_smoke(seen: dict):
    """A stand-in for the smoke that records the folder it was given and what was in it, and passes."""
    def smoke(out, port, drive=False):
        out = Path(out)
        entries = [out, *sorted(out.rglob("*"))]
        seen.update(out=out, port=port, drive=drive, files=files_under(out), entries=len(entries),
                    unmarked=[str(p) for p in entries if not bundle_check.has_mark(p)])
        return {"serving_s": 1.04, "new_pyc": 0, "ok": True, "problems": []}
    return smoke


def entries_beside(path: Path) -> list:
    """What the folder holding path holds: each name with its size and change time."""
    return sorted((p.name, p.stat().st_size, p.stat().st_mtime_ns) for p in path.parent.iterdir())


def sha256_of(path: Path) -> str:
    """The SHA-256 of the file, in hex, as --zip prints it for the .zip it wrote."""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@pytest.mark.parametrize("case", ["exists", "not a .zip", "inside --out", "in OneDrive", "on a stick", "not in temp",
                                  "no such folder"])
def test_a_zip_path_is_refused_before_anything_runs(tmp_path, monkeypatch, capsys, case):
    """--zip is judged with --out, before git, the tests or the build run (exit 2, with the reason), and nothing is
    written: a file that is there already, a name without .zip, a file inside --out (it would travel in the drive
    folder), inside OneDrive or on a stick (build it here, then copy it), outside the temp folder, or in a folder that
    does not exist."""
    temp = temp_folder(tmp_path, monkeypatch)
    onedrive = tmp_path / "OneDrive - Example Org"
    onedrive.mkdir()
    monkeypatch.setenv("OneDriveCommercial", str(onedrive))
    monkeypatch.setattr(build_usb, "git_status", never)
    monkeypatch.setattr(build_usb, "run_tests", never)
    out = temp / "sam-daybook-usb"
    earlier = write(temp / "SAM Daybook.zip", "an earlier .zip")
    zip_file = {"exists": earlier, "not a .zip": temp / "SAM Daybook.zip.txt", "inside --out": out / "SAM Daybook.zip",
                "in OneDrive": onedrive / "SAM Daybook.zip", "on a stick": temp / "SAM Daybook 2.zip",
                "not in temp": tmp_path / "Shared" / "SAM Daybook.zip",
                "no such folder": temp / "zips" / "SAM Daybook.zip"}[case]
    says = {"exists": f"{zip_file} already exists. Delete it, or pick another --zip.",
            "not a .zip": f"--zip {zip_file} does not end in .zip. Pick a name that does, like SAM Daybook.zip.",
            "inside --out": f"--zip {zip_file} is inside --out {out}. Pick a file outside it.",
            "in OneDrive": f"--zip {zip_file} is inside OneDrive. Build it in the temp folder, then copy it there.",
            "on a stick": f"--zip {zip_file} is on a removable drive. Pick a file on this PC.",
            "not in temp": f"--zip {zip_file} is not in {temp}, the temp folder where builds go. Pick a new file "
                           "there.",
            "no such folder": f"--zip {zip_file} is in a folder that does not exist. Pick a file in a folder that "
                              "exists."}[case]
    stick = os.path.normcase(str(temp / "SAM Daybook 2.zip"))
    monkeypatch.setattr(places, "drive_type",
                        lambda path: "removable" if os.path.normcase(os.path.abspath(path)) == stick else "fixed")
    assert build_usb.main(["--out", str(out), "--zip", str(zip_file)]) == 2
    assert capsys.readouterr().out.splitlines() == [says]
    assert [p.name for p in temp.iterdir()] == ["SAM Daybook.zip"] and earlier.read_text("utf-8") == "an earlier .zip"
    assert list(onedrive.iterdir()) == []
    assert sorted(p.name for p in tmp_path.iterdir()) == ["OneDrive - Example Org", "Temp"]


def test_a_zip_path_is_judged_where_it_really_is(tmp_path, monkeypatch):
    """Another spelling of a refused place is refused too, as for --out: a link into OneDrive, or a path inside --out
    with the \\\\?\\ prefix. Nothing is written."""
    import _winapi
    temp = temp_folder(tmp_path, monkeypatch)
    onedrive = tmp_path / "OneDrive - Example Org"
    onedrive.mkdir()
    monkeypatch.setenv("OneDriveCommercial", str(onedrive))
    out = temp / "o"
    alias = temp / "od alias"
    _winapi.CreateJunction(str(onedrive), str(alias))
    try:
        zip_file = alias / "SAM Daybook.zip"
        assert build_usb.zip_refusal(zip_file, out) == (
            f"--zip {zip_file} is inside OneDrive. Build it in the temp folder, then copy it there.")
    finally:
        os.rmdir(alias)                                                  # the link only
    zip_file = Path("\\\\?\\" + str(out / "SAM Daybook.zip"))
    assert build_usb.zip_refusal(zip_file, out) == f"--zip {zip_file} is inside --out {out}. Pick a file outside it."
    assert build_usb.zip_refusal(temp / "SAM Daybook.ZIP", out) is None
    assert list(onedrive.iterdir()) == [] and list(temp.iterdir()) == []


def test_zip_and_check_zip_go_with_the_right_arguments(tmp_path, monkeypatch, capsys):
    """--zip goes with --out (and not with --to), --check-zip goes alone with the --sha256 that --zip printed. Each
    mistake is refused while the arguments are read, before anything runs."""
    for step in ("git_status", "run_tests", "smoke", "make_zip", "check_zip"):
        monkeypatch.setattr(build_usb, step, never)
    out, zip_file, sha = str(tmp_path / "o"), str(tmp_path / "SAM Daybook.zip"), "a" * 64
    for argv, says in ((["--check-stick", "E:\\", "--manifest", sha, "--zip", zip_file], "--zip goes with --out"),
                       (["--out", out, "--zip", zip_file, "--to", "E:\\"], "--zip and --to do not go together"),
                       (["--check-zip", zip_file], "--check-zip needs --sha256"),
                       (["--out", out, "--sha256", sha], "--sha256 goes with --check-zip"),
                       (["--check-zip", zip_file, "--sha256", sha[:-1]],
                        f"{sha[:-1]} is not a SHA-256. Give the 64 hex digits that --zip printed"),
                       (["--out", out, "--check-zip", zip_file, "--sha256", sha], "not allowed with argument"),
                       (["--check-zip", zip_file, "--sha256", sha, "--manifest", sha],
                        "--manifest goes with --check-stick")):
        with pytest.raises(SystemExit) as stopped:
            build_usb.main(argv)
        assert stopped.value.code == 2
        assert says in capsys.readouterr().err, argv
    assert list(tmp_path.iterdir()) == []


def test_the_zip_holds_the_drive_folder_at_its_top(tmp_path):
    """Exactly the files of the drive folder, by their paths with /, deflated, so the .zip's top holds the drive's
    three entries and no folder wraps them: Extract All makes the folder. A file that is there is never written
    over."""
    out = make_drive_folder(tmp_path / "o")
    zip_file = tmp_path / "SAM Daybook.zip"
    made = build_usb.make_zip(out, zip_file)
    carried = files_under(out)
    with zipfile.ZipFile(zip_file) as zf:
        infos = zf.infolist()
        assert sorted(info.filename for info in infos) == carried and len(carried) == 10
        assert {info.filename.split("/")[0] for info in infos} == {"Set up SAM Daybook.cmd", "Start here.txt", APP}
        assert all(info.compress_type == zipfile.ZIP_DEFLATED and not info.is_dir() and "\\" not in info.filename
                   for info in infos)
        for rel in carried:
            assert zf.read(rel) == (out / rel).read_bytes(), rel
    sha = hashlib.sha256(zip_file.read_bytes()).hexdigest()
    assert made == {"files": 10, "bytes": zip_file.stat().st_size, "sha256": sha}
    with pytest.raises(FileExistsError):
        build_usb.make_zip(out, zip_file)
    assert hashlib.sha256(zip_file.read_bytes()).hexdigest() == sha


def test_a_path_too_long_for_extract_all_is_refused(tmp_path):
    """Windows' Extract All writes no path longer than 259 characters. A colleague may extract into a folder of up to
    110, like C:\\Users\\<user name>\\OneDrive - <organization>\\Desktop\\<the .zip's name>\\, so the longest path in
    the .zip may have 149 at most."""
    assert (build_usb.EXTRACT_FOLDER_CHARS, build_usb.EXTRACT_ALL_LIMIT) == (110, 259)
    at_limit = "SAM Daybook\\runtime\\" + "x" * 129
    assert len(at_limit) == 149 and build_usb.too_long(at_limit) is None
    over = at_limit + "y"
    assert build_usb.too_long(over) == (
        f"The .zip is not written: its longest path, {over}, has 150 characters, so in a folder of 110 characters it "
        "would have 260, more than the 259 that Extract All can write.")
    out = tmp_path / "o"
    for rel in ("Start here.txt", "SAM Daybook/web/index.html", "SAM Daybook/runtime/Lib/a/c.py",
                "SAM Daybook/runtime/Lib/a/b.py"):
        write(out / rel, "")
    assert build_usb.longest_path(out) == "SAM Daybook\\runtime\\Lib\\a\\b.py"      # the first of the longest


def test_a_folder_too_deep_for_extract_all_is_refused(tmp_path):
    """Windows makes no folder whose path has 248 characters or more: CreateDirectory takes MAX_PATH less 12 (room
    for an 8.3 name), 248 with the closing NUL, so a folder path may have 247 at most, and in a colleague's folder of
    110 the deepest folder in the .zip 137. The .zip has no entry for a folder: Extract All makes the folders that
    hold its files, so an empty folder does not count."""
    assert build_usb.EXTRACT_ALL_FOLDER_LIMIT == 247
    under = "SAM Daybook\\runtime\\" + "x" * 116
    at_limit, over = under + "y", under + "yz"
    assert (len(under), len(at_limit), len(over)) == (136, 137, 138)
    assert build_usb.too_deep(under) is None and build_usb.too_deep(at_limit) is None
    assert build_usb.too_deep(over) == (
        f"The .zip is not written: its deepest folder, {over}, has 138 characters, so in a folder of 110 characters it "
        "would have 248, more than the 247 that Extract All can make.")
    out = tmp_path / "o"
    for rel in ("Start here.txt", "SAM Daybook/web/index.html", "SAM Daybook/runtime/Lib/b/d.py",
                "SAM Daybook/runtime/Lib/a/c.py", "SAM Daybook/runtime/Lib/a/a_longer_name.py"):
        write(out / rel, "")
    (out / APP / "web" / "an empty folder" / "deeper still").mkdir(parents=True)
    assert build_usb.deepest_folder(out) == "SAM Daybook\\runtime\\Lib\\a"          # the first of the deepest
    assert build_usb.deepest_folder(tmp_path / "nothing") == ""


def test_zip_writes_the_zip_after_the_build_then_checks_it(tmp_path, steps, monkeypatch, capsys):
    """The .zip is written only once every step of the build passed (the tests, runtime, stage, compile, manifest,
    bundle_check, smoke), then checked as a colleague gets it, against the build's MANIFEST.json and the SHA-256 it
    printed for the .zip. The last line gives the command that checks a copy."""
    checked = []

    def check_zip(zip_file, port, manifest=None, *, sha256):
        checked.append((zip_file, port, manifest, sha256))
        print("(the zip check)")
        return True

    monkeypatch.setattr(build_usb, "check_zip", check_zip)
    out, zip_file = tmp_path / "o", tmp_path / "SAM Daybook.zip"
    assert build_usb.main(["--out", str(out), "--zip", str(zip_file), "--port", "8824"]) == 0
    assert steps.calls == ["tests", ("runtime", out / APP / "runtime"), ("stage", ROOT, out), ("compile", out),
                           ("manifest", out), ("check", out, False), ("smoke", out, 8824, False)]
    sha = sha256_of(zip_file)
    assert checked == [(zip_file, 8824, hashlib.sha256(MANIFEST_STAND_IN).hexdigest(), sha)]
    with zipfile.ZipFile(zip_file) as zf:
        assert sorted(zf.namelist()) == files_under(out)
    assert capsys.readouterr().out.splitlines()[-6:] == [
        f"The drive folder is ready: {out}",
        "longest path in the .zip: 26 characters, 136 in a folder of 110 (Extract All writes 259 at most)",
        "deepest folder in the .zip: 15 characters, 125 in a folder of 110 (Extract All makes 247 at most)",
        f"zip: {zip_file}, 3 files, 0.0 MB, SHA-256 {sha}",
        "(the zip check)",
        f'The .zip is ready to share: {zip_file}. Check it, or a copy of it, with --check-zip "{zip_file}" --sha256 '
        f"{sha}.",
    ]
    monkeypatch.setattr(build_usb, "check_zip", lambda zip_file, port, manifest=None, *, sha256: False)
    zip_file = tmp_path / "SAM Daybook 2.zip"
    assert build_usb.main(["--out", str(tmp_path / "o2"), "--zip", str(zip_file), "--skip-tests"]) == 1
    assert capsys.readouterr().out.splitlines()[-1] == (
        f"{zip_file} has problems, so do not share it. Delete it before you build again.")


def test_a_build_with_a_path_too_long_for_extract_all_writes_no_zip(tmp_path, steps, monkeypatch, capsys):
    """Both lengths are printed, then each rule that fails, and either rule alone stops the build: no .zip is
    written. Here the longest path is SAM Daybook\\web\\index.html (26) and the deepest folder SAM Daybook\\web
    (15)."""
    monkeypatch.setattr(build_usb, "check_zip", never)
    monkeypatch.setattr(build_usb, "EXTRACT_FOLDER_CHARS", 240)        # 240 + 26 = 266, 240 + 15 = 255
    out, zip_file = tmp_path / "o", tmp_path / "SAM Daybook.zip"
    assert build_usb.main(["--out", str(out), "--zip", str(zip_file), "--skip-tests"]) == 1
    assert not zip_file.exists()
    assert capsys.readouterr().out.splitlines()[-5:] == [
        f"The drive folder is ready: {out}",
        "longest path in the .zip: 26 characters, 266 in a folder of 240 (Extract All writes 259 at most)",
        "deepest folder in the .zip: 15 characters, 255 in a folder of 240 (Extract All makes 247 at most)",
        "The .zip is not written: its longest path, SAM Daybook\\web\\index.html, has 26 characters, so in a folder of "
        "240 characters it would have 266, more than the 259 that Extract All can write.",
        "The .zip is not written: its deepest folder, SAM Daybook\\web, has 15 characters, so in a folder of 240 "
        "characters it would have 255, more than the 247 that Extract All can make.",
    ]
    monkeypatch.setattr(build_usb, "EXTRACT_FOLDER_CHARS", 110)
    monkeypatch.setattr(build_usb, "EXTRACT_ALL_FOLDER_LIMIT", 124)    # 110 + 15 = 125: the folder rule alone
    out, zip_file = tmp_path / "o2", tmp_path / "SAM Daybook 2.zip"
    assert build_usb.main(["--out", str(out), "--zip", str(zip_file), "--skip-tests"]) == 1
    assert not zip_file.exists()
    assert capsys.readouterr().out.splitlines()[-3:] == [
        "longest path in the .zip: 26 characters, 136 in a folder of 110 (Extract All writes 259 at most)",
        "deepest folder in the .zip: 15 characters, 125 in a folder of 110 (Extract All makes 124 at most)",
        "The .zip is not written: its deepest folder, SAM Daybook\\web, has 15 characters, so in a folder of 110 "
        "characters it would have 125, more than the 124 that Extract All can make.",
    ]


def test_a_zip_that_cannot_be_written_fails_the_build_and_is_removed(tmp_path, steps, monkeypatch, capsys):
    """A file of the drive folder that another program holds with no sharing (a scanner, say) cannot be read into
    the .zip: the build fails with the reason, the part of the .zip already written is removed, and --out is left as
    it is."""
    import _winapi
    handles = []

    def smoke_then_a_file_is_held(out, port, drive=False):
        steps.calls.append(("smoke", out, port, drive))
        page = str(out / APP / "web" / "index.html")
        handles.append(_winapi.CreateFile(page, 0x80000000, 0, 0, 3, 0, 0))     # read, no sharing, open existing
        return dict(steps.smoke)

    monkeypatch.setattr(build_usb, "smoke", smoke_then_a_file_is_held)
    monkeypatch.setattr(build_usb, "check_zip", never)
    out, zip_file = tmp_path / "o", tmp_path / "SAM Daybook.zip"
    try:
        assert build_usb.main(["--out", str(out), "--zip", str(zip_file), "--skip-tests"]) == 1
    finally:
        for handle in handles:
            _winapi.CloseHandle(handle)
    assert len(handles) == 1 and sorted(p.name for p in tmp_path.iterdir()) == ["o"]
    assert files_under(out) == ["SAM Daybook/MANIFEST.json", "SAM Daybook/web/index.html", "Start here.txt"]
    assert capsys.readouterr().out.splitlines()[-1] == (
        f"Could not write {zip_file} (Permission denied). {out} is left as it is: delete it before you build again.")


def test_the_zip_check_extracts_as_deep_as_a_colleagues_folder():
    """The folder the check extracts into has a path of 110 characters, as deep as a colleague's may be, when the
    temp folder leaves room; else it is just deeper. Text only: nothing is made."""
    folder = build_usb.extract_folder(Path("C:\\Temp\\sam-daybook-zip-1"))
    assert folder.parent == Path("C:\\Temp\\sam-daybook-zip-1") and len(str(folder)) == 110
    deep = Path("C:\\" + "d" * 120)
    assert build_usb.extract_folder(deep).parent == deep and len(str(build_usb.extract_folder(deep))) > 123


def test_the_zip_check_extracts_marks_then_sets_up_from_the_extracted_folder(tmp_path, monkeypatch, capsys):
    """The .zip as a colleague gets it: copied once into the check's temp folder, where the copy's SHA-256 must be
    the one the build printed (else nothing is extracted), extracted from that copy into a folder at least 110
    characters long, bundle_check on it with its MANIFEST.json the build's, the download mark on every file and folder
    (Extract All's, for a downloaded .zip), then the smoke from there. The .zip is only read, and the temp folder is
    removed at the end."""
    out = make_drive_folder(tmp_path / "o")
    zip_file = tmp_path / "Shared" / "SAM Daybook.zip"
    zip_file.parent.mkdir()
    made = build_usb.make_zip(out, zip_file)
    temp = temp_folder(tmp_path, monkeypatch)
    seen = {}
    monkeypatch.setattr(build_usb, "smoke", ok_smoke(seen))
    beside, manifest = entries_beside(zip_file), build_usb.manifest_sha256(out)
    with pytest.raises(ValueError, match="Port 8770 is kept"):
        build_usb.check_zip(zip_file, 8770, manifest, sha256=made["sha256"])
    assert build_usb.check_zip(zip_file, 8824, manifest, sha256="0" * 64) is False    # not the .zip it wrote
    assert capsys.readouterr().out.splitlines() == [
        f"{zip_file} is not the build's .zip: its SHA-256 is {made['sha256']}, not {'0' * 64}."]
    assert seen == {} and list(temp.iterdir()) == []
    assert build_usb.check_zip(zip_file, 8824, manifest, sha256=made["sha256"]) is True
    folder = seen["out"]
    assert folder.parent.parent == temp and len(str(folder)) >= 110
    assert seen["files"] == files_under(out) and seen["unmarked"] == []
    assert (seen["port"], seen["drive"]) == (8824, False)
    assert list(temp.iterdir()) == [] and entries_beside(zip_file) == beside
    assert capsys.readouterr().out.splitlines() == [
        f"extracted: 10 files into a folder of {len(str(folder))} characters",
        "bundle_check on the extracted .zip: 10 files checked, 0 problems",
        f"download marks: added to {seen['entries']} files and folders, as Extract All leaves a downloaded .zip",
        "smoke from the extracted .zip: ok (serving in 1.0 s, 0 new .pyc)",
    ]


def test_the_zip_check_finds_a_file_the_zip_lacks(tmp_path, monkeypatch, capsys):
    out = make_drive_folder(tmp_path / "o")
    zip_file = zip_of(out, tmp_path / "SAM Daybook.zip", leave_out=["SAM Daybook/VERSION.txt"])
    temp = temp_folder(tmp_path, monkeypatch)
    monkeypatch.setattr(build_usb, "smoke", never)
    assert build_usb.check_zip(zip_file, 8823, build_usb.manifest_sha256(out), sha256=sha256_of(zip_file)) is False
    assert capsys.readouterr().out.splitlines()[1:] == [
        "missing SAM Daybook/VERSION.txt: listed in MANIFEST.json",
        "bundle_check on the extracted .zip: 9 files checked, 1 problem",
    ]
    assert list(temp.iterdir()) == []


def test_the_zip_check_finds_a_manifest_that_is_not_the_builds(tmp_path, monkeypatch, capsys):
    """A .zip of another build is whole by its own MANIFEST.json, so bundle_check finds nothing: its MANIFEST.json must
    be the build's."""
    out = make_drive_folder(tmp_path / "o")
    zip_file = tmp_path / "SAM Daybook.zip"
    made = build_usb.make_zip(out, zip_file)
    temp = temp_folder(tmp_path, monkeypatch)
    monkeypatch.setattr(build_usb, "smoke", never)
    assert build_usb.check_zip(zip_file, 8823, "0" * 64, sha256=made["sha256"]) is False
    assert capsys.readouterr().out.splitlines()[1:] == [
        "bundle_check on the extracted .zip: 10 files checked, 0 problems",
        f"The MANIFEST.json in {zip_file} is not the build's: its SHA-256 is {build_usb.manifest_sha256(out)}, not "
        f"{'0' * 64}.",
    ]
    assert list(temp.iterdir()) == []


def test_the_zip_check_extracts_nothing_from_a_zip_with_a_path_outside_its_folder(tmp_path, monkeypatch, capsys):
    """Every entry must be a path inside the folder it is extracted to: no drive, no leading slash, no .. part (and no
    colon, which would name a drive or a stream). One that is not stops the check before anything is extracted."""
    out = make_drive_folder(tmp_path / "o")
    names = ["../outside.txt", "C:/Users/Public/x.txt", "/top.txt", "SAM Daybook/web/../../../up.txt",
             "SAM Daybook/web/index.html:hidden"]
    zip_file = zip_of(out, tmp_path / "SAM Daybook.zip", add=[(name, "x") for name in names])
    temp = temp_folder(tmp_path, monkeypatch)
    monkeypatch.setattr(build_usb, "smoke", never)
    monkeypatch.setattr(build_usb.bundle_check, "scan", never)
    assert build_usb.check_zip(zip_file, 8823, build_usb.manifest_sha256(out), sha256=sha256_of(zip_file)) is False
    assert capsys.readouterr().out.splitlines() == [
        f"entry {name}: not a path inside the folder the .zip is extracted to" for name in names]
    assert list(temp.iterdir()) == [] and sorted(p.name for p in tmp_path.iterdir()) == ["SAM Daybook.zip", "Temp", "o"]


def test_the_zip_check_stops_on_a_zip_that_cannot_be_extracted(tmp_path, monkeypatch, capsys):
    """A .zip damaged before its SHA-256 was taken (a byte of the page changed in a stored entry, so its CRC-32 no
    longer matches) has that SHA-256, but zipfile cannot extract it: the check says so and stops, and what it had
    extracted goes with its temp folder."""
    out = make_drive_folder(tmp_path / "o")
    zip_file = tmp_path / "SAM Daybook.zip"
    with zipfile.ZipFile(zip_file, "x") as zf:          # stored, so the page's bytes are in the .zip as they are
        for rel in files_under(out):
            zf.write(out / rel, rel)
    data = zip_file.read_bytes()
    assert data.count(b"<title>SAM Daybook</title>") == 1
    zip_file.write_bytes(data.replace(b"<title>SAM Daybook</title>", b"<title>SAM Daybooc</title>"))
    temp = temp_folder(tmp_path, monkeypatch)
    monkeypatch.setattr(build_usb.bundle_check, "scan", never)
    monkeypatch.setattr(build_usb, "smoke", never)
    assert build_usb.check_zip(zip_file, 8823, build_usb.manifest_sha256(out), sha256=sha256_of(zip_file)) is False
    assert capsys.readouterr().out.splitlines() == [
        f"Could not extract {zip_file} (Bad CRC-32 for file 'SAM Daybook/web/index.html')."]
    assert list(temp.iterdir()) == []


def test_the_zip_check_fails_when_its_temp_folder_cannot_be_removed(tmp_path, monkeypatch, capsys):
    """A file of the extracted folder that a program still holds open (a scanner reading a new file, say) stops the
    removal of the check's temp folder, after 10 tries half a second apart: the check says so and fails, though every
    step passed."""
    out = make_drive_folder(tmp_path / "o")
    zip_file = tmp_path / "SAM Daybook.zip"
    made = build_usb.make_zip(out, zip_file)
    temp = temp_folder(tmp_path, monkeypatch)
    seen, handles, waits = {}, [], []
    smoke = ok_smoke(seen)

    def smoke_then_a_file_is_held(folder, port, drive=False):
        handles.append(open(Path(folder) / APP / "runtime" / "pythonw.exe", "rb"))   # Python's open: no delete sharing
        return smoke(folder, port, drive)

    monkeypatch.setattr(build_usb, "smoke", smoke_then_a_file_is_held)
    real_sleep = time.sleep
    monkeypatch.setattr(build_usb.time, "sleep", waits.append)
    try:
        assert build_usb.check_zip(zip_file, 8823, build_usb.manifest_sha256(out), sha256=made["sha256"]) is False
    finally:
        for handle in handles:
            handle.close()
        monkeypatch.setattr(build_usb.time, "sleep", real_sleep)
    check_temp = seen["out"].parent
    assert check_temp.parent == temp and waits == [0.5] * 9
    assert capsys.readouterr().out.splitlines()[-2:] == [
        "smoke from the extracted .zip: ok (serving in 1.0 s, 0 new .pyc)",
        f"could not remove {check_temp}: The process cannot access the file because it is being used by another "
        "process"]
    build_usb._remove_tree(check_temp)                  # the program has let go
    assert list(temp.iterdir()) == []


def test_check_zip_proves_the_zip_is_the_builds_first_and_writes_nothing_beside_it(tmp_path, monkeypatch, capsys):
    """--check-zip builds nothing and runs no tests. A .zip whose SHA-256 is not the one --zip printed is refused
    before anything in it is read; then the zip check runs as after a build, with the MANIFEST.json the .zip holds as
    the build's. The .zip is only read: nothing is written beside it (a copy in OneDrive stays as it is)."""
    out = make_drive_folder(tmp_path / "o")
    zip_file = tmp_path / "Shared" / "SAM Daybook.zip"
    zip_file.parent.mkdir()
    made = build_usb.make_zip(out, zip_file)
    temp = temp_folder(tmp_path, monkeypatch)
    for step in ("git_status", "run_tests", "smoke"):
        monkeypatch.setattr(build_usb, step, never)
    beside = entries_beside(zip_file)
    wrong = "a" * 64
    assert build_usb.main(["--check-zip", str(zip_file), "--sha256", wrong]) == 1
    assert capsys.readouterr().out.splitlines() == [
        f"{zip_file} is not the build's .zip: its SHA-256 is {made['sha256']}, not {wrong}.",
        f"{zip_file} has problems, so do not share it.",
    ]
    gone = zip_file.parent / "gone.zip"
    assert build_usb.main(["--check-zip", str(gone), "--sha256", wrong]) == 1
    assert capsys.readouterr().out.startswith(f"{gone} is not the build's .zip: its SHA-256 is unknown (")
    assert build_usb.main(["--check-zip", str(zip_file), "--sha256", made["sha256"], "--port", "8770"]) == 2
    assert capsys.readouterr().out.splitlines() == [
        "Port 8770 is kept for the apps in use on this PC. Pick another with --port, like 8823."]
    seen = {}
    monkeypatch.setattr(build_usb, "smoke", ok_smoke(seen))
    assert build_usb.main(["--check-zip", str(zip_file), "--sha256", made["sha256"].upper() + "."]) == 0   # as copied
    assert capsys.readouterr().out.splitlines()[1:] == [
        "bundle_check on the extracted .zip: 10 files checked, 0 problems",
        f"download marks: added to {seen['entries']} files and folders, as Extract All leaves a downloaded .zip",
        "smoke from the extracted .zip: ok (serving in 1.0 s, 0 new .pyc)",
        f"The .zip is ready to share: {zip_file}",
    ]
    assert seen["files"] == files_under(out) and seen["port"] == 8823 and seen["unmarked"] == []
    assert entries_beside(zip_file) == beside and list(temp.iterdir()) == []


def test_check_zip_judges_the_copy_it_hashed_though_the_zip_is_replaced_meanwhile(tmp_path, monkeypatch, capsys):
    """--check-zip reads the .zip once, into the check's own temp folder, then hashes and extracts that copy. A .zip
    in OneDrive that is replaced once it was read (here by another build, whole by its own MANIFEST.json, just before
    the check opens the .zip to extract it) is never read again: the check judges the copy whose SHA-256 is the
    build's, and writes nothing beside the .zip."""
    out = make_drive_folder(tmp_path / "o")
    zip_file = tmp_path / "OneDrive" / "SAM Daybook.zip"
    zip_file.parent.mkdir()
    made = build_usb.make_zip(out, zip_file)
    other = make_drive_folder(tmp_path / "other")
    write(other / APP / "web" / "another.js", "// another build\n")
    build_usb.write_manifest(other)
    another = tmp_path / "another build.zip"
    build_usb.make_zip(other, another)
    temp = temp_folder(tmp_path, monkeypatch)
    for step in ("git_status", "run_tests"):
        monkeypatch.setattr(build_usb, step, never)
    seen, opened = {}, []
    monkeypatch.setattr(build_usb, "smoke", ok_smoke(seen))
    real_zip_file = zipfile.ZipFile

    def replaced_then_opened(file, *args, **kwargs):     # OneDrive syncs another build over the .zip meanwhile
        opened.append(Path(file))
        shutil.copyfile(another, zip_file)
        return real_zip_file(file, *args, **kwargs)

    monkeypatch.setattr(build_usb.zipfile, "ZipFile", replaced_then_opened)
    assert build_usb.main(["--check-zip", str(zip_file), "--sha256", made["sha256"]]) == 0
    assert seen["files"] == files_under(out) and "SAM Daybook/web/another.js" not in seen["files"]
    assert len(opened) == 1 and opened[0].parent.parent == temp          # the copy, in the check's temp folder
    assert capsys.readouterr().out.splitlines()[-1] == f"The .zip is ready to share: {zip_file}"
    assert sha256_of(zip_file) == sha256_of(another)                     # replaced, as OneDrive did
    assert [p.name for p in zip_file.parent.iterdir()] == ["SAM Daybook.zip"] and list(temp.iterdir()) == []
