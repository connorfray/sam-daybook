r"""Build the drive folder for sharing from committed code only, prove that it carries nothing of the builder's own,
then install it into a temp folder as a recipient would and start it there. Copy it to a USB stick, or write it to a
.zip for a download link, and check the stick or the .zip the same way.

    PY scripts\build_usb.py --out <new folder> [--to <drive> | --zip <new .zip>] [--port 8823] [--skip-tests]
    PY scripts\build_usb.py --check-stick <drive> --manifest <SHA-256 that --to printed> [--port 8823]
    PY scripts\build_usb.py --check-zip <.zip> --sha256 <SHA-256 that --zip printed> [--port 8823]

PY is the app's .venv Python with -B (build_runtime reads requirements with its packaging library). --out gets the
drive's layout:

    Set up SAM Daybook.cmd, Start here.txt     from usb\ in the repo, at the top
    SAM Daybook\                               Start SAM Daybook.cmd, daybook\ and web\ (ALLOW), runtime\, the
                                               bytecode, VERSION.txt and MANIFEST.json

The steps, in order:

1. Refusals, which write nothing (exit 2, with the reason): a port of an app in use on this PC (FORBIDDEN_PORTS);
   an --out that exists, is inside OneDrive, on a network or removable drive, is where SAM Daybook installs or keeps
   notes on this PC, is inside a copy of SAM Daybook (build_runtime refuses a runtime there; this app's folder is
   one), or is not in the temp folder, where builds go (so no other spelling of a synced folder can take one). Each
   is judged by the path as typed and by where it really is (links, 8.3 short names and the \\?\ prefix resolved).
   With --zip, the .zip the same way (zip_refusal): one that exists, does not end in .zip, is inside --out, inside
   OneDrive, on a network or removable drive, or not in the temp folder, or whose folder does not exist. Then a
   working tree with changes git has not committed (git status --porcelain lines other than "?? .claude/" and, while
   .venv is the link to the dev venv that the Working rules allow, "?? .venv"): the bundle carries the last commit
   only, so the tests must run on what it carries.
2. Unless --skip-tests: PYTEST, then fe_harness.py check all --strict. A failure stops the build (exit 1). Then
   --out is checked again, and the build makes it itself, so a folder that appeared meanwhile is never written into.
3. The runtime, from build_runtime, in <out>\SAM Daybook\runtime, copied without named streams. It goes before the
   code: build_runtime refuses a folder inside a copy of SAM Daybook, which <out>\SAM Daybook is once it holds
   daybook\__init__.py.
4. stage: git archive HEAD of ALLOW into <out>\SAM Daybook, and of STICK_FILES into <out> without their usb\
   folder. Committed text only, with the line ends .gitattributes sets (CRLF for the .cmd files and Start here).
5. compile_all: bytecode for daybook\ and runtime\Lib\, hash-based and never checked against the source, so a copy
   that changes file times (robocopy, a FAT or exFAT drive, Set up) never recompiles on the first start; each
   .pyc names its source from SAM Daybook down, so none holds the build folder (which holds the Windows user
   name).
6. write_manifest: VERSION.txt, then MANIFEST.json, the list of what may travel with the size and SHA-256 of each
   file, the two at the top included (see bundle_check).
7. bundle_check: each problem line, then "bundle_check: <n> files checked, <m> problems". A problem stops the build.
8. smoke: Set up SAM Daybook.cmd installs the drive folder into a temp LOCALAPPDATA, as a recipient's double-click
   does, then the installed copy starts there with --no-window and answers as a new install does, and quits. No file
   or folder of the installed copy may keep the download mark.
9. With --to: copy_to_stick. robocopy copies the drive folder's three entries to the top of the stick, listing each
   file, without named streams; then bundle_check runs on the stick, whose MANIFEST.json must be the build's. The
   last line gives the command that checks the stick, with the SHA-256 of that MANIFEST.json.
10. With --zip: the longest path and the deepest folder in the drive folder, printed; in a colleague's folder of
    EXTRACT_FOLDER_CHARS (110), a path too long for Windows' Extract All to write (too_long) or a folder too deep for
    it to make (too_deep) stops the build. Then make_zip writes the new .zip: every file of the drive folder by its
    path with /, deflated, so its top holds the drive's three entries with no folder around them; one line gives its
    path, file count, size and SHA-256. Then check_zip, below, with that SHA-256. The last line gives the command that
    checks a copy, with the .zip's SHA-256.

Every child process gets LOCALAPPDATA in a temp folder: the smoke's children its <temp>\L\u00f4cal AppData, every
other one (the tests, git, compileall, robocopy) a temp folder of its own, removed when it ends. The smoke's children
run in a Windows job that ends them all when the smoke ends, or when this process ends in any way.

--to and --check-stick take a drive letter only, like E:\, since the drive folder goes at the top of the stick, where
Start here says it is. For --to the drive must be removable and hold nothing at its top but the two folders Windows
keeps there, holding only what Windows keeps in them (bundle_check), so files already on a reused stick never travel
with the bundle; --out must not be on it. That is checked before the tests run (exit 2, with the reason) and again
before the copy.

--check-stick builds nothing and runs no tests. The stick's MANIFEST.json must be the build's (its SHA-256 is the
one --manifest gives, which --to printed), so a stick changed since the copy runs nothing on this PC. Then
bundle_check on the stick, as a drive, then the smoke from it, as a recipient's Set up runs from the stick. Nothing
is written to the stick: Set up copies it to the smoke's temp LOCALAPPDATA first, and the smoke checks that nothing
on the stick changed (what Windows writes in its own two folders aside).

check_zip checks a .zip the way a colleague gets it, from a download link, on one copy: the .zip is read once, into
a new folder in the temp folder, and that copy's SHA-256 must be the one --zip printed. Every step after reads the
copy only, so a .zip replaced meanwhile (OneDrive syncing a copy, say) is never checked in place of the one hashed.
(1) zipfile extracts the copy into a new folder there whose path has at least EXTRACT_FOLDER_CHARS characters, once
every entry name is proved to be a path inside that folder (no drive, no leading slash, no .. part, no colon); (2)
bundle_check on that folder, as a build folder, and its MANIFEST.json must be the build's (same SHA-256); (3) the
download mark (a Zone.Identifier stream with ZoneId=3) goes on that folder and every file and folder in it, as Extract
All leaves a downloaded .zip; (4) the smoke from there, which checks that nothing in the folder Set up ran from
changed; (5) the smoke also checks that the installed copy has no download mark (Set up removes them). The temp folder
is removed at the end; the .zip is only read. --check-zip builds nothing and runs no tests: the SHA-256 the copy must
have is the one --sha256 gives, which --zip printed, so a .zip changed since the build (a copy in OneDrive, say) runs
nothing on this PC; then the steps, with the MANIFEST.json the copy holds as the build's. Nothing is written beside
the .zip.

It prints the sizes and the smoke result; exit 0 when every step passed, 1 when one failed. A step that failed
leaves --out as it is: delete it before the next build. A stick that failed must be formatted before the next copy;
a .zip that failed is left too, and must not be shared. Nothing is written outside --out, the stick given with --to,
the .zip given with --zip and the temp folders, which are removed, and no window opens. Ports 8765, 8766 and 8770
are never used or contacted.
"""
from __future__ import annotations

import argparse
import contextlib
import ctypes
import hashlib
import http.client
import importlib.metadata as md
import importlib.util
import io
import json
import locale
import os
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
import zipfile
from ctypes import wintypes
from datetime import date
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace
from typing import Any, Dict, Iterable, Iterator, List, Optional, Set, Tuple

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from daybook import config, install, places  # noqa: E402


def _load(name: str):
    """scripts/<name>.py, loaded by its path (scripts is not a package)."""
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build_runtime = _load("build_runtime")
bundle_check = _load("bundle_check")

APP = bundle_check.APP                                  # "SAM Daybook"
ALLOW = ("daybook", "web", "Start SAM Daybook.cmd")     # what goes in SAM Daybook, from HEAD
STICK_FILES = ("usb/Set up SAM Daybook.cmd", "usb/Start here.txt")   # what goes at the top, from HEAD
STICK_FOLDER = "usb/"                                   # taken off the front of STICK_FILES
FORBIDDEN_PORTS = (8765, 8766, 8770)                    # the apps in use on this PC
DEFAULT_PORT = 8823                                     # the bundle smoke's port (Working rules)
UNTRACKED_CLAUDE = "?? .claude/"                        # git status lines a build allows
UNTRACKED_VENV_LINK = "?? .venv"                        # only while .venv is a link
LOCAL_APP_DATA = "L\u00f4cal AppData"                   # a space and a non-ASCII letter, as in a user name
PYTEST = [sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider"]
FE_CHECK = [sys.executable, "-B", str(SCRIPTS / "fe_harness.py"), "check", "all", "--strict"]
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
HOST = "127.0.0.1"
SET_UP_TIMEOUT_S = 300
SET_UP_ENDS_S = 2                                       # what Set up started may take to end after it (conhost)
SERVE_TIMEOUT_S = 20
QUIT_TIMEOUT_S = 30
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))    # 127.0.0.1, never through a proxy

PORT_KEPT = ("Port {port} is kept for the apps in use on this PC. Pick another with --port, like "
             f"{DEFAULT_PORT}.")
OUT_EXISTS = "{out} already exists. Delete it, or pick another --out."
OUT_IN_ONEDRIVE = "--out {out} is inside OneDrive. Pick a folder outside it."
OUT_NOT_ON_PC = "--out {out} is {problem}. Pick a folder on this PC."
OUT_IN_INSTALL = "--out {out} is where SAM Daybook installs or keeps notes on this PC. Pick a folder outside it."
OUT_IN_COPY = "--out {out} is inside {folder}, a copy of SAM Daybook. Pick a folder outside it."
OUT_NOT_IN_TEMP = "--out {out} is not in {temp}, the temp folder where builds go. Pick a new folder there."
DIRTY_TREE = ("Commit these changes or put them aside first. The bundle carries the last commit only, and the tests "
              "must run on what it carries:")
NO_GIT = "Could not read the state of {repo} with git ({reason})."
TESTS_FAILED = "{what} failed (exit code {code}), so nothing was built."
BUILD_STOPPED = "The build stopped: {reason}. {out} is left as it is: delete it before you build again."
CHECK_FAILED = ("The drive folder has problems, so it was not installed or started. {out} is left as it is: delete "
                "it before you build again.")
READY = "The drive folder is ready: {out}"

# The smoke
SET_UP_STOPPED = "Set up SAM Daybook.cmd did not finish within {seconds} s, so it was stopped."
SET_UP_LEFT_RUNNING = "Set up left programs running when it ended. The smoke stopped them."
ANOTHER_APP = "Port {port} answers for another SAM Daybook (pid {pid}), not the copy the smoke started (pid {ours})."
SHORTCUT_CHANGED = "{path} changed while the smoke ran, though Set up runs with --no-shortcuts."

# The stick (--to and --check-stick)
RECYCLE_BIN = bundle_check.RECYCLE_BIN                  # one of bundle_check.WINDOWS_FOLDERS
DRIVE_KINDS = {"fixed": "a fixed drive", "remote": "a network drive", "cdrom": "a CD or DVD drive",
               "ramdisk": "a RAM disk"}                 # places.drive_type's answers; "unknown" is NO_SUCH_DRIVE
NO_SUCH_DRIVE = "not a drive Windows knows"
LISTED = 10                                             # names a refused stick lists, at most
# Each copy: no named streams (X), no links (they would be copied as what they point at), two tries a second apart
# (not robocopy's million, 30 s apart), the file list without the job header and summary or percentages
ROBOCOPY_ARGS = ("/COPY:DATX", "/XJ", "/R:2", "/W:1", "/NJH", "/NJS", "/NP")
NOT_A_DRIVE = "{text} is not a drive. Give one like E:\\"
TO_NEEDS_OUT = "--to goes with --out: the drive gets the folder that --out builds"
CHECK_NEEDS_MANIFEST = "--check-stick needs --manifest: the SHA-256 that --to printed for the drive folder"
MANIFEST_NEEDS_CHECK = "--manifest goes with --check-stick"
NOT_A_SHA256 = "{text} is not a SHA-256. Give the 64 hex digits that --to printed"
NOT_REMOVABLE = "Use a removable drive: {drive} is {kind}."
NOT_EMPTY = "Use an empty drive: {drive} already has files on it."           
UNREADABLE = "Could not read {drive} ({reason}). Check that the drive is plugged in, then try again."
OUT_ON_STICK = "--out {out} is on {drive}, the drive it is copied to. Pick a folder on this PC."
COPY_FAILED = ("Could not copy {out} to {drive} (robocopy error {code}). Format the drive, then build again with "
               "--to.")
NOT_THIS_BUILD = "The MANIFEST.json on {drive} is not the build's: its SHA-256 is {found}, not {expected}."
STICK_PROBLEMS = "{drive} has problems, so do not hand it on. Format it, then build again with --to."
COPIED = "The drive folder is on {drive}. Check it there with --check-stick {drive} --manifest {sha256}."
STICK_READY = "The drive is ready to hand on: {drive}"

# The .zip for a download link (--zip and --check-zip)
# Extract All writes no path longer than 259 characters (MAX_PATH less its closing NUL). Windows makes no folder whose
# path has 248 characters or more: CreateDirectory takes MAX_PATH less 12 (room for an 8.3 name), a buffer of 248 that
# includes the closing NUL, so a folder path must be less than 248 characters and 247 is the most. A colleague may
# extract into a folder of up to 110, its last \ included, like
# C:\Users\<user name>\OneDrive - <organization>\Desktop\<.zip name>\, so a path in the .zip may have 149 at most,
# and a folder 137
EXTRACT_FOLDER_CHARS = 110
EXTRACT_ALL_LIMIT = 259
EXTRACT_ALL_FOLDER_LIMIT = 247
EXTRACT_NAME = "Extracted from the zip"                 # the zip check's folder, made as long as a colleague's may be
ZIP_COPY_NAME = "copy.zip"                              # the zip check's one copy of the .zip, beside that folder
ZONE_MARK = b"[ZoneTransfer]\r\nZoneId=3\r\n"           # the download mark of a file from the internet (zone 3)
ZIP_NEEDS_OUT = "--zip goes with --out: the .zip holds the drive folder that --out builds"
ZIP_NOT_WITH_TO = "--zip and --to do not go together: build the .zip and the stick one at a time"
CHECK_ZIP_NEEDS_SHA256 = "--check-zip needs --sha256: the SHA-256 of the .zip, which --zip printed"
SHA256_NEEDS_CHECK_ZIP = "--sha256 goes with --check-zip"
NOT_A_ZIP_SHA256 = "{text} is not a SHA-256. Give the 64 hex digits that --zip printed"
ZIP_EXISTS = "{zip} already exists. Delete it, or pick another --zip."
ZIP_NOT_A_ZIP = "--zip {zip} does not end in .zip. Pick a name that does, like SAM Daybook.zip."
ZIP_IN_OUT = "--zip {zip} is inside --out {out}. Pick a file outside it."
ZIP_IN_ONEDRIVE = "--zip {zip} is inside OneDrive. Build it in the temp folder, then copy it there."
ZIP_NOT_ON_PC = "--zip {zip} is {problem}. Pick a file on this PC."
ZIP_NOT_IN_TEMP = "--zip {zip} is not in {temp}, the temp folder where builds go. Pick a new file there."
ZIP_NO_FOLDER = "--zip {zip} is in a folder that does not exist. Pick a file in a folder that exists."
LONGEST = ("longest path in the .zip: {length} characters, {total} in a folder of {folder} (Extract All writes {limit} "
           "at most)")
DEEPEST = ("deepest folder in the .zip: {length} characters, {total} in a folder of {folder} (Extract All makes "
           "{limit} at most)")
TOO_LONG = ("The .zip is not written: its longest path, {path}, has {length} characters, so in a folder of {folder} "
            "characters it would have {total}, more than the {limit} that Extract All can write.")
TOO_DEEP = ("The .zip is not written: its deepest folder, {path}, has {length} characters, so in a folder of {folder} "
            "characters it would have {total}, more than the {limit} that Extract All can make.")
ZIP_NOT_WRITTEN = "Could not write {zip} ({reason}). {out} is left as it is: delete it before you build again."
ZIPPED = "zip: {zip}, {files:,} files, {mb:.1f} MB, SHA-256 {sha256}"
ZIP_DONE = ('The .zip is ready to share: {zip}. Check it, or a copy of it, with --check-zip "{zip}" --sha256 '
            '{sha256}.')
ZIP_FAILED = "{zip} has problems, so do not share it. Delete it before you build again."
NOT_THIS_ZIP = "{zip} is not the build's .zip: its SHA-256 is {found}, not {expected}."
ZIP_COPY_FAILED = "{zip} has problems, so do not share it."
ZIP_READY = "The .zip is ready to share: {zip}"
NOT_EXTRACTED = "Could not extract {zip} ({reason})."
ENTRY_OUTSIDE = "entry {name}: not a path inside the folder the .zip is extracted to"
EXTRACTED = "extracted: {files:,} files into a folder of {length} characters"
ZIP_MANIFEST = "The MANIFEST.json in {zip} is not the build's: its SHA-256 is {found}, not {expected}."
MARKS_ADDED = "download marks: added to {count:,} files and folders, as Extract All leaves a downloaded .zip"
MARK_LEFT = "Set up left the download mark on {count:,} of the installed copy's files and folders, like {first}."


# ---------------------------------------------------------------------------
# child processes
# ---------------------------------------------------------------------------

@contextlib.contextmanager
def _temp_local_app_data() -> Iterator[Dict[str, str]]:
    """This process's environment for one child process, with LOCALAPPDATA at a new temp folder that is removed
    once the child has ended: no child of the build uses this PC's own (Global Constraints)."""
    folder = tempfile.mkdtemp(prefix="sam-daybook-child-")
    env = dict(os.environ)
    env["LOCALAPPDATA"] = folder
    try:
        yield env
    finally:
        shutil.rmtree(folder, ignore_errors=True)


CREATE_SUSPENDED = 0x00000004
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_BASIC_ACCOUNTING = 1                                # JOBOBJECTINFOCLASS values
JOB_EXTENDED_LIMITS = 9
PROCESS_TERMINATE, PROCESS_SET_QUOTA, PROCESS_SUSPEND_RESUME = 0x0001, 0x0100, 0x0800


class _BasicLimits(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD)]


class _IoCounters(ctypes.Structure):
    _fields_ = [(name, ctypes.c_ulonglong) for name in ("ReadOperationCount", "WriteOperationCount",
                                                        "OtherOperationCount", "ReadTransferCount",
                                                        "WriteTransferCount", "OtherTransferCount")]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", _BasicLimits), ("IoInfo", _IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]


class _Accounting(ctypes.Structure):
    _fields_ = [("TotalUserTime", ctypes.c_longlong), ("TotalKernelTime", ctypes.c_longlong),
                ("ThisPeriodTotalUserTime", ctypes.c_longlong), ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
                ("TotalPageFaultCount", wintypes.DWORD), ("TotalProcesses", wintypes.DWORD),
                ("ActiveProcesses", wintypes.DWORD), ("TotalTerminatedProcesses", wintypes.DWORD)]


_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_ntdll = ctypes.WinDLL("ntdll")
for _name, _result, _args in (
        ("CreateJobObjectW", wintypes.HANDLE, [ctypes.c_void_p, wintypes.LPCWSTR]),
        ("SetInformationJobObject", wintypes.BOOL, [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]),
        ("QueryInformationJobObject", wintypes.BOOL,
         [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]),
        ("AssignProcessToJobObject", wintypes.BOOL, [wintypes.HANDLE, wintypes.HANDLE]),
        ("TerminateJobObject", wintypes.BOOL, [wintypes.HANDLE, wintypes.UINT]),
        ("OpenProcess", wintypes.HANDLE, [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]),
        ("CloseHandle", wintypes.BOOL, [wintypes.HANDLE])):
    _function = getattr(_kernel32, _name)
    _function.restype, _function.argtypes = _result, _args
_ntdll.NtResumeProcess.restype = ctypes.c_long
_ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]


class _Job:
    """A Windows job for processes the smoke starts. start() starts a process suspended, puts it in the job, then
    lets it run, so it and everything it starts in turn (robocopy, the installer, its check) are in the job from
    their first instruction. Closing the job, or this process ending in any way (its window closed, Task Manager),
    ends every process still in it, so nothing the smoke started outlives it."""

    def __init__(self) -> None:
        self.handle = _kernel32.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = _ExtendedLimits()
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not _kernel32.SetInformationJobObject(self.handle, JOB_EXTENDED_LIMITS, ctypes.byref(limits),
                                                 ctypes.sizeof(limits)):
            error = ctypes.get_last_error()
            self.close()
            raise ctypes.WinError(error)

    def start(self, args, **kwargs) -> subprocess.Popen:
        """subprocess.Popen(args, **kwargs), in the job. When it cannot be put in the job, it is ended before it ran
        and OSError is raised."""
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | CREATE_SUSPENDED
        proc = subprocess.Popen(args, **kwargs)
        try:
            process = _kernel32.OpenProcess(PROCESS_TERMINATE | PROCESS_SET_QUOTA | PROCESS_SUSPEND_RESUME, False,
                                            proc.pid)
            if not process:
                raise ctypes.WinError(ctypes.get_last_error())
            try:
                if not _kernel32.AssignProcessToJobObject(self.handle, process):
                    raise ctypes.WinError(ctypes.get_last_error())
                status = _ntdll.NtResumeProcess(process)
                if status != 0:
                    raise OSError(f"Windows did not let the process start (NTSTATUS {status & 0xFFFFFFFF:#010x})")
            finally:
                _kernel32.CloseHandle(process)
        except BaseException:
            proc.kill()
            proc.wait()
            raise
        return proc

    def running(self) -> int:
        """The number of processes still running in the job (a console program's conhost.exe counts)."""
        info = _Accounting()
        if not _kernel32.QueryInformationJobObject(self.handle, JOB_BASIC_ACCOUNTING, ctypes.byref(info),
                                                   ctypes.sizeof(info), None):
            raise ctypes.WinError(ctypes.get_last_error())
        return info.ActiveProcesses

    def ended(self, within: float) -> bool:
        """Every process in the job has ended, or ends within that many seconds."""
        end = time.monotonic() + within
        while self.running():
            if time.monotonic() > end:
                return False
            time.sleep(0.02)
        return True

    def stop(self) -> None:
        """End every process in the job now."""
        _kernel32.TerminateJobObject(self.handle, 1)

    def close(self) -> None:
        """Close the job, which ends every process still in it."""
        if self.handle:
            _kernel32.CloseHandle(self.handle)
            self.handle = None


# ---------------------------------------------------------------------------
# refusals
# ---------------------------------------------------------------------------

def _git(repo: Path, *args: str) -> bytes:
    """What git prints for args in repo. Read only: no optional locks, so git status does not even refresh the
    index. Raises RuntimeError with git's message when it fails, OSError when git cannot start."""
    with _temp_local_app_data() as env:
        done = subprocess.run(["git", "--no-optional-locks", "-C", str(repo), *args], capture_output=True,
                              stdin=subprocess.DEVNULL, creationflags=NO_WINDOW, env=env)
    if done.returncode != 0:
        message = done.stderr.decode("utf-8", "replace").strip() or f"exit code {done.returncode}"
        raise RuntimeError(f"git {args[0]}: {message}")
    return done.stdout


def git_status(repo: Path) -> List[str]:
    """git status --porcelain in repo: one line per change git has not committed, untracked files included."""
    text = _git(repo, "status", "--porcelain").decode("utf-8", "replace")
    return [line for line in text.splitlines() if line.strip()]


def port_refusal(port: int) -> Optional[str]:
    """Why the build must not use port, or None."""
    return PORT_KEPT.format(port=port) if port in FORBIDDEN_PORTS else None


def _key(path) -> str:
    """The path as Windows compares it: full, in any capitals, the \\\\?\\ prefix taken off. Text only."""
    return places._key(path)


def _within(path, folder) -> bool:
    """path is folder or inside it, from the path text."""
    a, b = _key(path), _key(folder).rstrip("\\/")
    return a == b or a.startswith(b + os.sep)


def _real(path) -> Path:
    """Where path really is: the \\\\?\\ prefix taken off, then links, junctions, 8.3 short names and subst drives
    resolved for the folders of it that exist (os.path.realpath); the rest as typed. Nothing is written."""
    return Path(os.path.realpath(places._plain(path)))


def _install_place(path: Path) -> bool:
    """path is %LOCALAPPDATA%\\SAM Daybook, %LOCALAPPDATA%\\Programs\\SAM Daybook* (an installed copy, or a
    folder Set up makes beside it), or inside one of them."""
    lad = places.local_app_data()
    if _within(path, lad / APP):
        return True
    programs = _key(lad / "Programs").rstrip("\\/") + os.sep
    key = _key(path)
    return key.startswith(programs) and key[len(programs):].split(os.sep)[0].startswith(APP.lower())


def _copy_holding(path: Path) -> Optional[Path]:
    """The folder that holds daybook\\__init__.py (a copy of SAM Daybook) among path and the folders above it, links
    followed as far as they exist, as build_runtime looks for one; None when there is none."""
    real = Path(os.path.realpath(path))
    for folder in (real, *real.parents):
        if (folder / "daybook" / "__init__.py").is_file():
            return folder
    return None


def _place_refusal(out: Path, path: Path) -> Optional[str]:
    """Why --out, at path (as typed, or where it really is), must not be used for a build: inside OneDrive, on a
    network or removable drive, or where SAM Daybook installs or keeps notes on this PC."""
    problem = places.storage_problem(path)
    if problem == places.INSIDE_ONEDRIVE:
        return OUT_IN_ONEDRIVE.format(out=out)
    if problem:
        return OUT_NOT_ON_PC.format(out=out, problem=problem)
    if _install_place(path):
        return OUT_IN_INSTALL.format(out=out)
    return None


def out_refusal(out: Path) -> Optional[str]:
    """Why --out must not be used, or None. The path as typed is judged first, from its text, so a network path is
    refused without asking its server; then where it really is. Nothing is written."""
    if os.path.lexists(out):
        return OUT_EXISTS.format(out=out)
    refusal = _place_refusal(out, Path(out))
    if refusal:
        return refusal
    real = _real(out)
    if any(_within(real, _real(root)) for root in places.onedrive_roots()):
        return OUT_IN_ONEDRIVE.format(out=out)
    refusal = _place_refusal(out, real)
    if refusal:
        return refusal
    holder = _copy_holding(out)
    if holder is not None:
        return OUT_IN_COPY.format(out=out, folder=holder)
    temp = tempfile.gettempdir()
    if not _within(real, _real(temp)):
        return OUT_NOT_IN_TEMP.format(out=out, temp=temp)
    return None


def tree_refusal(repo: Path) -> Optional[str]:
    """Why the working tree in repo cannot be built: the changes git has not committed, one per line after
    DIRTY_TREE, or why git could not tell. None when it is clean. "?? .claude/" is allowed, and "?? .venv" while
    repo\\.venv is a link (a junction to the dev venv)."""
    try:
        lines = git_status(repo)
    except (OSError, RuntimeError) as exc:
        return NO_GIT.format(repo=repo, reason=exc)
    allowed = {UNTRACKED_CLAUDE}
    venv = Path(repo) / ".venv"
    if os.path.islink(venv) or os.path.isjunction(venv):
        allowed.add(UNTRACKED_VENV_LINK)
    changes = [line for line in lines if line not in allowed]
    if not changes:
        return None
    return "\n".join([DIRTY_TREE] + [f"  {line}" for line in changes])


def run_tests() -> Optional[str]:
    """PYTEST, then fe_harness.py check all --strict, in the repo, their output shown as they run, each with
    LOCALAPPDATA in a temp folder. The reason the build stops when one fails, else None."""
    for args, what in ((PYTEST, "The tests"), (FE_CHECK, "fe_harness.py check all --strict")):
        sys.stdout.flush()
        with _temp_local_app_data() as env:
            done = subprocess.run(args, cwd=str(ROOT), stdin=subprocess.DEVNULL, creationflags=NO_WINDOW, env=env)
        if done.returncode != 0:
            return TESTS_FAILED.format(what=what, code=done.returncode)
    return None


# ---------------------------------------------------------------------------
# the build
# ---------------------------------------------------------------------------

def _archive(repo: Path, paths: Iterable[str], into: Path, strip: str = "") -> None:
    """git archive HEAD of paths, extracted into the folder into. strip is taken off the front of each name, and
    the folder it names is not made."""
    data = _git(repo, "archive", "--format=tar", "HEAD", "--", *paths)
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        members = []
        for member in tar.getmembers():
            if strip:
                if member.isdir() and member.name.rstrip("/") + "/" == strip:
                    continue
                if not member.name.startswith(strip):
                    raise RuntimeError(f"git archive gave {member.name}, which is not in {strip}")
                member.name = member.name[len(strip):]
            members.append(member)
        into.mkdir(parents=True, exist_ok=True)
        tar.extractall(into, members=members, filter="data")


def stage(repo: Path, out: Path) -> Path:
    """The committed app in out\\SAM Daybook (ALLOW) and the two drive files at the top of out (STICK_FILES, without
    their usb folder), from git archive HEAD: committed text only, with the line ends .gitattributes sets. Returns
    out\\SAM Daybook."""
    out = Path(out)
    app = out / APP
    _archive(repo, ALLOW, app)
    _archive(repo, STICK_FILES, out, strip=STICK_FOLDER)
    missing = [rel for rel in ALLOW if not (app / rel).exists()]
    missing += [rel for rel in STICK_FILES if not (out / rel[len(STICK_FOLDER):]).is_file()]
    if missing:
        raise RuntimeError(f"git archive HEAD did not give {', '.join(missing)}")
    return app


def compile_all(out: Path) -> None:
    """Bytecode for out\\SAM Daybook\\daybook and runtime\\Lib, from this Python (the one the runtime is a copy of):
    hash-based and never checked against the source (unchecked-hash), so robocopy, a FAT or exFAT drive or Set up
    can change file times and the first start still uses it; each file named from SAM Daybook down (-s and -p), so
    no .pyc holds the build folder. Raises RuntimeError with compileall's output when a file does not compile."""
    app = Path(out) / APP
    args = [sys.executable, "-B", "-m", "compileall", "-f", "-q", "-j", "0", "--invalidation-mode", "unchecked-hash",
            "-s", str(app), "-p", APP, str(app / "daybook"), str(app / "runtime" / "Lib")]
    with _temp_local_app_data() as env:
        done = subprocess.run(args, capture_output=True, stdin=subprocess.DEVNULL, creationflags=NO_WINDOW, env=env)
    if done.returncode != 0:
        output = (done.stdout + done.stderr).decode(locale.getencoding(), "replace").strip()
        raise RuntimeError(f"compileall could not compile every file:\n{output}")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _entry(path: Path, rel: str) -> Dict[str, Any]:
    return {"path": rel, "bytes": path.stat().st_size, "sha256": _sha256(path)}


def write_manifest(out: Path) -> Path:
    """out\\SAM Daybook\\VERSION.txt (git describe --always and the build date), then MANIFEST.json, in the format
    bundle_check reads: UTF-8 JSON without a BOM, {"files": [{"path", "bytes", "sha256"}, ...], "top": [...]}: one
    entry for every file under SAM Daybook but the manifest itself (VERSION.txt and every .pyc included), by its path
    relative to SAM Daybook with /, sorted; then the two files at the top of out. Returns the manifest's path."""
    out = Path(out)
    app = out / APP
    describe = _git(ROOT, "describe", "--always").decode("ascii", "replace").strip()
    today = date.today()
    version = f"{APP} {describe}\r\nBuilt {today:%b} {today.day}, {today.year}\r\n"
    (app / "VERSION.txt").write_bytes(version.encode("ascii", "replace"))
    manifest = app / "MANIFEST.json"
    entries = []
    for folder, _dirs, names in os.walk(app):
        for name in names:
            path = Path(folder) / name
            rel = path.relative_to(app).as_posix()
            if rel.lower() != "manifest.json":
                entries.append(_entry(path, rel))
    entries.sort(key=lambda entry: entry["path"])
    top = [_entry(out / name, name) for name in bundle_check.TOP_FILES]
    manifest.write_bytes((json.dumps({"files": entries, "top": top}, indent=1) + "\n").encode("utf-8"))
    return manifest


def manifest_sha256(folder: Path) -> str:
    """The SHA-256 of folder\\SAM Daybook\\MANIFEST.json, in hex: which build a drive folder holds, since the manifest
    holds the SHA-256 of every other file. Raises OSError when it cannot be read."""
    return _sha256(Path(folder) / APP / "MANIFEST.json")


def _count(folder: Path) -> Tuple[int, int]:
    """(files, bytes) under folder; (0, 0) when it does not exist."""
    files = size = 0
    for root, _dirs, names in os.walk(folder):
        for name in names:
            files += 1
            size += os.path.getsize(os.path.join(root, name))
    return files, size


# ---------------------------------------------------------------------------
# the smoke
# ---------------------------------------------------------------------------

def child_env(local_app_data: Path) -> Dict[str, str]:
    """The environment for the smoke's children, as a double-click on this PC has it: no Python settings of a
    developer (a double-click has none, and the runtime still reads PYTHONIOENCODING and PYTHONUTF8), no
    SAM_DAYBOOK_PROFILE (the installed copy runs its real profile, as a recipient's does), and LOCALAPPDATA at
    local_app_data, a temp folder."""
    drop = ("LOCALAPPDATA", config.ENV_PROFILE.upper())
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith("PYTHON") and key.upper() not in drop}
    env["LOCALAPPDATA"] = str(local_app_data)
    return env


def snapshot(folder: Path, skip: Iterable[str] = ()) -> Dict[str, Tuple[bool, int, int]]:
    """Every entry under folder by its relative path: whether it is a folder, its size and its change time. Equal
    snapshots mean nothing was added, removed or written there. skip names folders at the top of folder that are left
    out with all they hold, in any capitals (the two Windows keeps at the top of a drive, where it may write while the
    smoke runs from a stick). {} when folder does not exist."""
    leave_out = {name.lower() for name in skip}
    found: Dict[str, Tuple[bool, int, int]] = {}
    top = True
    for root, dirs, names in os.walk(folder):
        if top:
            dirs[:] = [name for name in dirs if name.lower() not in leave_out]
            top = False
        for name, is_dir in [(name, True) for name in dirs] + [(name, False) for name in names]:
            path = os.path.join(root, name)
            info = os.lstat(path)
            found[os.path.relpath(path, folder)] = (is_dir, info.st_size, info.st_mtime_ns)
    return found


def watched(local_app_data: Path) -> Dict[str, Tuple[bool, int, int]]:
    """What local_app_data\\SAM Daybook (a recipient's notes) and every local_app_data\\Programs\\SAM Daybook* (an
    installed copy and the folders Set up makes beside it) hold, by full path, as snapshot() reads it; {} while none
    of them exists. The smoke compares this for the real LOCALAPPDATA before and after it runs."""
    lad = Path(local_app_data)
    roots = [lad / APP]
    try:
        roots += sorted((entry for entry in (lad / "Programs").iterdir()
                         if entry.name.lower().startswith(APP.lower())), key=lambda entry: entry.name.lower())
    except OSError:
        pass                                             # no Programs folder
    found: Dict[str, Tuple[bool, int, int]] = {}
    for root in roots:
        if not os.path.lexists(root):
            continue
        info = os.lstat(root)
        is_dir = stat.S_ISDIR(info.st_mode)
        found[str(root)] = (is_dir, info.st_size, info.st_mtime_ns)
        if is_dir and not (os.path.islink(root) or os.path.isjunction(root)):
            found.update({str(root / rel): entry for rel, entry in snapshot(root).items()})
    return found


def _shortcuts() -> Dict[str, Tuple[bool, int, int]]:
    """Every entry named SAM Daybook* on the desktop, in the Start menu's Programs folder and in Startup, by full
    path, with whether it is a folder, its size and its change time: Set up runs with --no-shortcuts in the smoke,
    so none of them may change. Read only."""
    found: Dict[str, Tuple[bool, int, int]] = {}
    for folder in (places.desktop_folder(), places.programs_folder(), places.startup_folder()):
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if entry.name.lower().startswith(APP.lower()):
                        info = entry.stat(follow_symlinks=False)
                        found[entry.path] = (entry.is_dir(follow_symlinks=False), info.st_size, info.st_mtime_ns)
        except OSError:
            continue                                     # no such folder
    return found


def _api(port: int, path: str, *, post: bool = False, timeout: float = 5.0) -> Any:
    """The JSON answer of GET (or POST, with the X-Daybook header every change needs) http://127.0.0.1:<port><path>.
    The ports of the apps in use are refused."""
    if port in FORBIDDEN_PORTS:
        raise ValueError(PORT_KEPT.format(port=port))
    headers = {"Accept": "application/json"}
    if post:
        headers["X-Daybook"] = "1"
    request = urllib.request.Request(f"http://{HOST}:{port}{path}", data=b"" if post else None, headers=headers,
                                     method="POST" if post else "GET")
    with _OPENER.open(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _port_answers(port: int) -> bool:
    """Something listens on 127.0.0.1:port."""
    if port in FORBIDDEN_PORTS:
        raise ValueError(PORT_KEPT.format(port=port))
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(1.0)
        return sock.connect_ex((HOST, port)) == 0


def _wait_for_ping(port: int, server: subprocess.Popen, deadline: float) -> Optional[Dict[str, Any]]:
    """/api/ping's answer once SAM Daybook answers on port, or None when the deadline passes or the server exits.
    The answer names the process that gave it (pid): the caller checks that it is server."""
    while time.monotonic() < deadline:
        if server.poll() is not None:
            return None
        try:
            answer = _api(port, "/api/ping", timeout=max(0.2, min(5.0, deadline - time.monotonic())))
        except (OSError, ValueError, http.client.HTTPException):
            time.sleep(0.1)
            continue
        if isinstance(answer, dict) and answer.get("app") == "sam-daybook":
            return answer
        time.sleep(0.1)
    return None


def _pyc(folder: Path) -> Set[str]:
    """The .pyc files under folder, by relative path in lower case."""
    return {path.relative_to(folder).as_posix().lower() for path in Path(folder).rglob("*.pyc")}


def _tail(path: Path, count: int = 15) -> List[str]:
    """The last lines of a text file, indented, for a problem report; [] when it cannot be read."""
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return [f"  {line}" for line in lines[-count:] if line.strip()]


def _remove_tree(path: Path) -> None:
    """Delete a folder the smoke made, clearing read-only marks, with a few tries while antivirus or the indexer
    still holds a file that was just copied."""
    def writable_then_again(func, name, exc):
        os.chmod(name, stat.S_IWRITE)
        func(name)

    for attempt in range(10):
        if not os.path.lexists(path):
            return
        try:
            shutil.rmtree(path, onexc=writable_then_again)
        except OSError:
            if attempt == 9:
                raise
            time.sleep(0.5)


def _cmd() -> str:
    """Windows' cmd.exe by its full path, so a program of that name in the current folder never runs."""
    return os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32", "cmd.exe")


def _set_up(out: Path, temp: Path, lad: Path, env: Dict[str, str], problems: List[str]) -> bool:
    """Run out\\Set up SAM Daybook.cmd as a recipient does (cmd.exe, Enter for its pause), with --no-shortcuts
    --no-start, from the temp folder, in a job: when it has not finished within SET_UP_TIMEOUT_S, it and everything
    it started are ended; whatever it started that still runs after it ended is ended too, and reported. True when
    it installed the copy in lad\\Programs\\SAM Daybook and left no other folder there."""
    target = lad / "Programs" / APP
    cmd = _cmd()
    output = temp / "set up output.txt"
    enter = temp / "enter.txt"
    enter.write_bytes(b"\r\n")
    job = _Job()
    try:
        with open(enter, "rb") as stdin, open(output, "wb") as fh:
            proc = job.start(f'"{cmd}" /d /s /c ""{out / bundle_check.TOP_FILES[0]}" --no-shortcuts --no-start"',
                             executable=cmd, stdin=stdin, stdout=fh, stderr=subprocess.STDOUT, cwd=str(temp),
                             env=env, creationflags=NO_WINDOW)
            try:
                code = proc.wait(SET_UP_TIMEOUT_S)
            except subprocess.TimeoutExpired:
                job.stop()
                proc.wait(10)
                code = None
        if code is not None and not job.ended(SET_UP_ENDS_S):
            job.stop()
            problems.append(SET_UP_LEFT_RUNNING)
    finally:
        job.close()
    text = output.read_bytes().decode(locale.getencoding(), "replace")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if code is None:
        problems.append(SET_UP_STOPPED.format(seconds=SET_UP_TIMEOUT_S))
        problems.extend(f"  {line}" for line in lines)
        return False
    if (code != 0 or install.DONE_NOT_STARTED.format(target=target) not in lines
            or not (target / "runtime" / "python.exe").is_file()):
        problems.append(f"Set up SAM Daybook.cmd did not install the copy (exit code {code}):")
        problems.extend(f"  {line}" for line in lines)
        return False
    others = sorted(entry.name for entry in (lad / "Programs").iterdir() if entry.name != APP)
    if others:
        problems.append(f"Set up left {', '.join(others)} in {lad / 'Programs'}.")
    return True


def _start_and_quit(port: int, temp: Path, lad: Path, env: Dict[str, str], state: SimpleNamespace,
                    result: Dict[str, Any]) -> None:
    """Start the installed copy's runtime\\python.exe -m daybook --no-window --port <port> (python.exe, not pythonw:
    any problem goes to its log, never to a message box) in a job (state.job, which the smoke closes), check that the
    copy that answers is this one and what a new install answers, then Quit it."""
    problems: List[str] = result["problems"]
    target = lad / "Programs" / APP
    app_log = lad / APP / "logs" / "app.log"
    console = temp / "server output.txt"
    started = time.monotonic()
    state.job = _Job()
    with open(console, "wb") as fh:
        state.server = state.job.start(
            [str(target / "runtime" / "python.exe"), "-m", "daybook", "--no-window", "--port", str(port)],
            cwd=str(target), env=env, stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.STDOUT,
            creationflags=NO_WINDOW)
    ping = _wait_for_ping(port, state.server, started + SERVE_TIMEOUT_S)
    if ping is None:
        code = state.server.poll()
        problems.append(f"no answer on port {port} within {SERVE_TIMEOUT_S} s"
                        + ("" if code is None else f": the app exited with code {code}"))
        problems.extend(_tail(console) + _tail(app_log))
        return
    if ping.get("pid") != state.server.pid:
        problems.append(ANOTHER_APP.format(port=port, pid=ping.get("pid"), ours=state.server.pid))
        return                                           # nothing read from it, and no Quit
    result["serving_s"] = round(time.monotonic() - started, 2)
    if ping.get("profile") != "real" or not ping.get("install_id"):
        problems.append(f"/api/ping answered {ping}, not the real profile with an install id")
    boot = _api(port, "/api/bootstrap", timeout=10)
    setup = boot.get("setup") or {}
    if setup.get("needs_name") is not True:
        problems.append(f"bootstrap setup is {setup}: a new install needs a name")
    states = {name: (entry or {}).get("state") for name, entry in (boot.get("sources") or {}).items()}
    if not states or set(states.values()) != {"not_set_up"}:
        problems.append(f"bootstrap sources are {states}: on a new install none is set up")
    warnings = (boot.get("feed") or {}).get("warnings")
    if warnings != []:
        problems.append(f"bootstrap feed warnings are {warnings}: a new install has none")
    _api(port, "/api/quit", post=True)
    try:
        code = state.server.wait(QUIT_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        problems.append(f"the app did not stop within {QUIT_TIMEOUT_S} s of Quit")
        return
    if code != 0:
        problems.append(f"the app exited with code {code} after Quit")
        problems.extend(_tail(app_log))
    if not (lad / APP / "data" / "daybook.db").is_file():
        problems.append(f"no database in {lad / APP / 'data'}: the installed copy kept its notes somewhere else")


def smoke(out: Path, port: int, *, drive: bool = False) -> Dict[str, Any]:
    """Install the drive folder out as a recipient would, start it and check it, with every child's LOCALAPPDATA at
    <temp>\\L\u00f4cal AppData (a new temp folder, removed at the end), and every child in a job that ends with the
    smoke, or with this process:

    Set up SAM Daybook.cmd --no-shortcuts --no-start with Enter on stdin (robocopy to SAM Daybook.setup, the
    installer from there, the .setup folder removed), which must finish within SET_UP_TIMEOUT_S and leave nothing
    running; the installed copy's runtime\\python.exe -m daybook --no-window --port <port>, which must answer
    /api/ping within 20 s as itself (app sam-daybook, its own pid, profile real, an install id) and bootstrap as a
    new install (setup.needs_name true, every source not_set_up, no feed warnings), then stop with exit code 0 after
    POST /api/quit. Then no .pyc that the bundle does not carry may be under the installed copy (the precompiled
    files were used), and no file or folder of it may have the download mark (marked: Set up removes every one, which
    a folder extracted from a downloaded .zip has); nothing under out may have changed (with drive, out is the top of
    a stick: what Windows writes in the two folders it keeps there is left out), the real %LOCALAPPDATA%\\SAM Daybook
    and %LOCALAPPDATA%\\Programs\\SAM Daybook* must be as they were, and so must every SAM Daybook* shortcut on the
    desktop, in the Start menu and in Startup.

    Returns {"serving_s", "new_pyc", "ok", "problems"}: seconds from the start to the first answer (None without
    one), the .pyc files written by Set up's check or the start (None when Set up failed), and one line per problem.
    Raises ValueError, before anything runs, for a port of the apps in use.
    """
    if port in FORBIDDEN_PORTS:
        raise ValueError(PORT_KEPT.format(port=port))
    out = Path(os.path.abspath(out))
    skip = bundle_check.WINDOWS_FOLDERS if drive else ()
    result: Dict[str, Any] = {"serving_s": None, "new_pyc": None, "ok": False, "problems": []}
    problems: List[str] = result["problems"]
    real_lad = places.local_app_data()
    real_before, out_before, shortcuts_before = watched(real_lad), snapshot(out, skip=skip), _shortcuts()
    bundle_pyc = _pyc(out / APP)
    temp = Path(tempfile.mkdtemp(prefix="sam-daybook-smoke-"))
    lad = temp / LOCAL_APP_DATA
    target = lad / "Programs" / APP
    state = SimpleNamespace(server=None, job=None)
    try:
        lad.mkdir()
        env = child_env(lad)
        installed = False
        try:
            if _port_answers(port):
                problems.append(f"Port {port} is in use by another program. Pick another with --port.")
            else:
                installed = _set_up(out, temp, lad, env, problems)
                if installed:
                    _start_and_quit(port, temp, lad, env, state, result)
        except Exception as exc:                         # one line in the report, like every other problem
            problems.append(f"the smoke stopped: {type(exc).__name__}: {exc}")
        finally:
            if state.server is not None and state.server.poll() is None:
                state.server.kill()                      # the copy this smoke started, and nothing else
                try:
                    state.server.wait(10)
                except subprocess.TimeoutExpired:
                    problems.append(f"could not stop the copy started for the smoke (pid {state.server.pid})")
            if state.job is not None:
                state.job.close()                        # ends anything the copy started
        if installed:
            added = sorted(_pyc(target) - bundle_pyc)
            result["new_pyc"] = len(added)
            if added:
                problems.append(f"{len(added)} .pyc files were written that the bundle does not carry, like "
                                f"{added[0]}: their modules were not precompiled")
            left = marked(target)
            if left:
                problems.append(MARK_LEFT.format(count=len(left), first=left[0]))
        if snapshot(out, skip=skip) != out_before:
            problems.append(f"something under {out} changed while the smoke ran")
        if watched(real_lad) != real_before:
            problems.append(f"{real_lad / APP} or {real_lad / 'Programs' / APP}* changed while the smoke ran")
        shortcuts_after = _shortcuts()
        for path in sorted(set(shortcuts_before) | set(shortcuts_after)):
            if shortcuts_before.get(path) != shortcuts_after.get(path):
                problems.append(SHORTCUT_CHANGED.format(path=path))
    finally:
        try:
            _remove_tree(temp)
        except OSError as exc:
            problems.append(f"could not remove {temp}: {exc}")
    result["ok"] = not problems
    return result


def _smoke_line(result: Dict[str, Any], what: str = "smoke") -> str:
    serving = "no answer" if result.get("serving_s") is None else f"serving in {result['serving_s']:.1f} s"
    pyc = "no .pyc count" if result.get("new_pyc") is None else f"{result['new_pyc']} new .pyc"
    return f"{what}: {'ok' if result.get('ok') else 'failed'} ({serving}, {pyc})"


# ---------------------------------------------------------------------------
# the stick
# ---------------------------------------------------------------------------

def drive_arg(text: str) -> Path:
    """The top of the drive that text names, for --to and --check-stick: E:, E:\\ or E:/, in any capitals, give
    E:\\. Anything else, a folder on a drive included, is refused while the arguments are read: the drive folder goes
    at the top of the stick, where Start here says it is, and nothing else may be on the stick. Text only: nothing
    is read."""
    value = text.strip()
    letter = value[:1]
    if letter.isascii() and letter.isalpha() and value[1:] in (":", ":\\", ":/"):
        return Path(f"{letter.upper()}:\\")
    raise argparse.ArgumentTypeError(NOT_A_DRIVE.format(text=text))


def _sha256_arg(text: str) -> str:
    """--manifest: 64 hex digits in any capitals, a full stop after them (copied from the end of a sentence) taken
    off; returned in lower case."""
    value = text.strip().rstrip(".").lower()
    if not bundle_check.SHA256.fullmatch(value):
        raise argparse.ArgumentTypeError(NOT_A_SHA256.format(text=text))
    return value


def _zip_sha256_arg(text: str) -> str:
    """--sha256: the SHA-256 that --zip printed for the .zip, read as _sha256_arg reads --manifest."""
    value = text.strip().rstrip(".").lower()
    if not bundle_check.SHA256.fullmatch(value):
        raise argparse.ArgumentTypeError(NOT_A_ZIP_SHA256.format(text=text))
    return value


def _kept_by_windows(entry: os.DirEntry) -> bool:
    """entry, at the top of a drive, is one of the two folders Windows keeps there, holding only what Windows keeps
    in it (bundle_check.windows_folder_problems: a file deleted into $RECYCLE.BIN, or one of anyone's in System
    Volume Information when the drive lets it be read, would travel with the bundle). A file or a link is never one
    of them."""
    if entry.is_symlink() or entry.is_junction() or not entry.is_dir(follow_symlinks=False):
        return False
    if entry.name.lower() not in {folder.lower() for folder in bundle_check.WINDOWS_FOLDERS}:
        return False
    return not bundle_check.windows_folder_problems(entry.path)


def stick_refusal(drive: Path, *, empty: bool) -> Optional[str]:
    """Why drive must not be used as the stick, or None. It must be a removable drive (places.drive_type). With
    empty (for a copy) it must also hold nothing at its top but the two folders Windows keeps there, so files already
    on a reused stick never travel with the bundle: then NOT_EMPTY, followed by the names found (LISTED at most).
    Reads only the top of the drive and Windows' two folders, and writes nothing."""
    kind = places.drive_type(drive)
    if kind != "removable":
        return NOT_REMOVABLE.format(drive=drive, kind=DRIVE_KINDS.get(kind, NO_SUCH_DRIVE))
    if not empty:
        return None
    try:
        with os.scandir(drive) as found:
            names = sorted((entry.name for entry in found if not _kept_by_windows(entry)),
                           key=lambda name: (name.lower(), name))
    except OSError as exc:
        return UNREADABLE.format(drive=drive, reason=exc.strerror or exc)
    if not names:
        return None
    lines = [NOT_EMPTY.format(drive=drive)] + [f"  {name}" for name in names[:LISTED]]
    if len(names) > LISTED:
        lines.append(f"  and {len(names) - LISTED:,} more")
    return "\n".join(lines)


def _to_refusal(out: Path, drive: Optional[Path]) -> Optional[str]:
    """Why the build must not copy to drive (--to), checked before the tests run; None without --to. --out on that
    drive would put the build there, beside the copy."""
    if drive is None:
        return None
    if _within(out, drive):
        return OUT_ON_STICK.format(out=out, drive=drive)
    return stick_refusal(drive, empty=True)


def _robocopy() -> str:
    """Windows' robocopy by its full path, so a program of that name in the current folder never runs."""
    return os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32", "robocopy.exe")


def _bundle_check_on(drive: Path) -> bool:
    """bundle_check on the stick, as a drive: each problem line, then "bundle_check on <drive>: <n> files checked,
    <m> problems". True when there is no problem."""
    problems, checked = bundle_check.scan(drive, drive=True)
    for line in problems:
        print(line)
    print(f"bundle_check on {drive}: {bundle_check.summary(checked, len(problems))}")
    return not problems


def _same_build(drive: Path, expected: str) -> bool:
    """The stick's MANIFEST.json has the SHA-256 expected; else NOT_THIS_BUILD is printed."""
    try:
        found = manifest_sha256(drive)
    except OSError as exc:
        found = f"unknown ({exc.strerror or exc})"
    if found == expected:
        return True
    print(NOT_THIS_BUILD.format(drive=drive, found=found, expected=expected))
    return False


def copy_to_stick(out: Path, drive: Path) -> None:
    """Copy the drive folder out to the top of drive, a USB stick like E:\\, then check it there.

    Refused with SystemExit, before anything is copied, unless drive is a removable drive that holds nothing at its
    top but the two folders Windows keeps there (stick_refusal). Then Windows' robocopy copies out\\SAM Daybook (/E)
    and the two files at the top of out, and nothing else there, each without named streams or links
    (ROBOCOPY_ARGS), listing each file as it goes, and leaves the stick's own top folder as it is (/NODCOPY). Then
    bundle_check on the drive (_bundle_check_on), and the stick's MANIFEST.json must be out's. SystemExit too when
    robocopy fails (exit code 8 or more) or a check fails: the drive must then be formatted before the next copy.
    main passes the top of a drive (drive_arg); a test passes a folder."""
    out, drive = Path(out), Path(drive)
    refusal = stick_refusal(drive, empty=True)
    if refusal:
        raise SystemExit(refusal)
    for args in ([str(out / APP), str(drive / APP), "/E", "/DCOPY:DAX"],
                 [str(out), str(drive), *bundle_check.TOP_FILES, "/NODCOPY"]):
        sys.stdout.flush()
        with _temp_local_app_data() as env:
            done = subprocess.run([_robocopy(), *args, *ROBOCOPY_ARGS], stdin=subprocess.DEVNULL,
                                  creationflags=NO_WINDOW, env=env)
        if done.returncode >= 8:
            raise SystemExit(COPY_FAILED.format(out=out, drive=drive, code=done.returncode))
    checked = _bundle_check_on(drive)
    if not (_same_build(drive, manifest_sha256(out)) and checked):
        raise SystemExit(STICK_PROBLEMS.format(drive=drive))


def _check_stick(drive: Path, port: int, expected: str) -> int:
    """--check-stick: the stick's MANIFEST.json must be the build's (expected, its SHA-256), then bundle_check on the
    stick, then the smoke from it. main's exit codes: 2 for a refusal (a port of the apps in use, a drive that is
    not removable), 1 for a problem or a failed smoke. Nothing on the stick runs before its manifest and every file
    it lists are proved to be the build's."""
    refusal = port_refusal(port) or stick_refusal(drive, empty=False)
    if refusal:
        print(refusal)
        return 2
    if not _same_build(drive, expected) or not _bundle_check_on(drive):
        print(STICK_PROBLEMS.format(drive=drive))
        return 1
    sys.stdout.flush()
    result = smoke(drive, port, drive=True)
    print(_smoke_line(result))
    for line in result["problems"]:
        print(line)
    if not result["ok"]:
        return 1
    print(STICK_READY.format(drive=drive))
    return 0


# ---------------------------------------------------------------------------
# the .zip for a download link (--zip and --check-zip)
# ---------------------------------------------------------------------------

def _zip_place_refusal(zip_file: Path, path: Path) -> Optional[str]:
    """Why the .zip, at path (as typed, or where it really is), must not be written there: inside OneDrive, or on a
    network or removable drive. From the text and the drive type only."""
    problem = places.storage_problem(path)
    if problem == places.INSIDE_ONEDRIVE:
        return ZIP_IN_ONEDRIVE.format(zip=zip_file)
    if problem:
        return ZIP_NOT_ON_PC.format(zip=zip_file, problem=problem)
    return None


def zip_refusal(zip_file: Path, out: Path) -> Optional[str]:
    """Why --zip must not be written at zip_file for a build into out, or None: it exists, its name does not end in
    .zip, it is inside out (it would travel in the drive folder), inside OneDrive or on a network or removable drive
    (build it here, then copy it there), not in the temp folder, or its folder does not exist (the build makes none).
    The path as typed is judged first, from its text, then where it really is, as out_refusal judges --out. Nothing
    is written."""
    if os.path.lexists(zip_file):
        return ZIP_EXISTS.format(zip=zip_file)
    if not os.fspath(zip_file).lower().endswith(".zip"):
        return ZIP_NOT_A_ZIP.format(zip=zip_file)
    real = _real(zip_file)
    if _within(zip_file, out) or _within(real, _real(out)):
        return ZIP_IN_OUT.format(zip=zip_file, out=out)
    refusal = _zip_place_refusal(zip_file, Path(zip_file))
    if refusal:
        return refusal
    if any(_within(real, _real(root)) for root in places.onedrive_roots()):
        return ZIP_IN_ONEDRIVE.format(zip=zip_file)
    refusal = _zip_place_refusal(zip_file, real)
    if refusal:
        return refusal
    temp = tempfile.gettempdir()
    if not _within(real, _real(temp)):
        return ZIP_NOT_IN_TEMP.format(zip=zip_file, temp=temp)
    if not real.parent.is_dir():
        return ZIP_NO_FOLDER.format(zip=zip_file)
    return None


def _paths(out: Path) -> List[str]:
    """Every file in the drive folder out by its path from out down with \\, sorted: what Extract All writes from
    the .zip of out into the folder it makes."""
    return sorted(os.path.relpath(os.path.join(folder, name), out)
                  for folder, _dirs, names in os.walk(out) for name in names)


def longest_path(out: Path) -> str:
    """The longest path of a file in the drive folder out, from out down with \\, as Extract All writes it into the
    folder it makes (the first in sort order of the longest); "" when out holds no file."""
    return max(_paths(out), key=len, default="")


def deepest_folder(out: Path) -> str:
    """The longest path of a folder that Extract All makes from the .zip of the drive folder out, from out down with
    \\ (the first in sort order of the longest); "" when every file is at the top. The .zip has no entry for a
    folder, so Extract All makes only the folders above its files, and the deepest holds a file."""
    folders = sorted({os.path.dirname(path) for path in _paths(out)} - {""})
    return max(folders, key=len, default="")


def too_long(path: str) -> Optional[str]:
    """Why no .zip may be written when path is its longest path, or None: in a colleague's folder of
    EXTRACT_FOLDER_CHARS characters (its last \\ included) it would pass EXTRACT_ALL_LIMIT, the longest path that
    Windows' Extract All can write."""
    total = EXTRACT_FOLDER_CHARS + len(path)
    if total <= EXTRACT_ALL_LIMIT:
        return None
    return TOO_LONG.format(path=path, length=len(path), folder=EXTRACT_FOLDER_CHARS, total=total,
                           limit=EXTRACT_ALL_LIMIT)


def too_deep(path: str) -> Optional[str]:
    """Why no .zip may be written when path is its deepest folder, or None: in a colleague's folder of
    EXTRACT_FOLDER_CHARS characters (its last \\ included) it would pass EXTRACT_ALL_FOLDER_LIMIT, the longest path of
    a folder that Windows makes, so Extract All could not make it."""
    total = EXTRACT_FOLDER_CHARS + len(path)
    if total <= EXTRACT_ALL_FOLDER_LIMIT:
        return None
    return TOO_DEEP.format(path=path, length=len(path), folder=EXTRACT_FOLDER_CHARS, total=total,
                           limit=EXTRACT_ALL_FOLDER_LIMIT)


def make_zip(out: Path, zip_file: Path) -> Dict[str, Any]:
    """Write the drive folder out to a new .zip at zip_file: every file under out by its path from out with /, the two
    at the top first, deflated, and no entry for a folder (a drive folder that passed bundle_check has no empty folder
    and no link), so the .zip's top holds the drive's three entries and no folder wraps them. Raises FileExistsError,
    and writes nothing, when zip_file exists; a .zip that an error cut short is removed. Returns {"files", "bytes",
    "sha256"}: how many files it holds, its size and its SHA-256."""
    out, zip_file = Path(out), Path(zip_file)
    names = sorted((os.path.relpath(os.path.join(folder, name), out).replace(os.sep, "/")
                    for folder, _dirs, files in os.walk(out) for name in files),
                   key=lambda rel: ("/" in rel, rel.lower(), rel))
    fh = open(zip_file, "xb")                   # exclusive: a .zip made since the check is never written over
    try:
        with fh, zipfile.ZipFile(fh, "w", compression=zipfile.ZIP_DEFLATED, strict_timestamps=False) as zf:
            for rel in names:
                zf.write(out / rel, rel)
    except BaseException:
        fh.close()
        with contextlib.suppress(OSError):
            zip_file.unlink()
        raise
    return {"files": len(names), "bytes": zip_file.stat().st_size, "sha256": _sha256(zip_file)}


def extract_folder(temp: Path) -> Path:
    """temp\\<EXTRACT_NAME, then x to fill>: a folder whose path has EXTRACT_FOLDER_CHARS characters, as deep as a
    colleague's may be, or more when temp's own path leaves no room. Text only: nothing is made."""
    temp = Path(temp)
    room = EXTRACT_FOLDER_CHARS - len(str(temp / EXTRACT_NAME))
    fill = " " + "x" * (room - 1) if room > 1 else "x" * max(room, 0)      # never a space at the end of a name
    return temp / (EXTRACT_NAME + fill)


def _outside(name: str) -> bool:
    """The .zip entry name is not a path inside the folder it is extracted to: it has a drive, starts with / or \\,
    has a .. part, or has a colon (a drive, or a stream of a file)."""
    path = PureWindowsPath(name)
    return bool(path.drive or path.root) or ".." in path.parts or ":" in name


def add_marks(folder: Path) -> int:
    """Give folder and every file and folder in it the download mark that Windows' Extract All leaves on what it
    extracts from a downloaded .zip: a Zone.Identifier stream holding [ZoneTransfer] and ZoneId=3. Returns how many
    got one."""
    paths = [os.fspath(folder)]
    for root, dirs, names in os.walk(folder):
        paths += [os.path.join(root, name) for name in dirs + names]
    for path in paths:
        with open(path + bundle_check.MARK_STREAM, "wb") as fh:
            fh.write(ZONE_MARK)
    return len(paths)


def marked(folder: Path) -> List[str]:
    """folder and each file and folder in it that has the download mark (bundle_check.has_mark), by its path from
    folder's parent with \\, sorted in any capitals. Reads only."""
    folder = Path(folder)
    paths = [folder] + [Path(root) / name for root, dirs, names in os.walk(folder) for name in dirs + names]
    return sorted((os.path.relpath(path, folder.parent) for path in paths if bundle_check.has_mark(path)),
                  key=lambda rel: (rel.lower(), rel))


def _reason(exc: BaseException) -> str:
    """The short reason a step failed, for a line of the report."""
    if isinstance(exc, OSError) and exc.strerror:
        return exc.strerror
    return str(exc) or type(exc).__name__


def check_zip(zip_file: Path, port: int, manifest: Optional[str] = None, *, sha256: str) -> bool:
    """Check the .zip at zip_file the way a colleague gets it (the module docstring has the steps), on one copy:
    zip_file is read once, into a new temp folder (_copy_once), and the copy's SHA-256 must be sha256, the one --zip
    printed (else NOT_THIS_ZIP, and nothing in it is read); every step after reads that copy only. It is extracted
    into extract_folder() of the temp folder, once every entry name is proved to be a path inside it; bundle_check
    there, and the SHA-256 of its MANIFEST.json must be manifest (the build's; with None, that of the MANIFEST.json the
    copy holds, which sha256 has proved is the build's .zip); the download mark on it all (add_marks); then the smoke
    from there on port, which checks the installed copy for marks too. A step that fails stops the check. Prints a
    line for each step and each problem, naming zip_file; True when every step passed. The temp folder is removed at
    the end, and nothing is written beside zip_file. Raises ValueError, before anything is read, for a port of the
    apps in use."""
    if port in FORBIDDEN_PORTS:
        raise ValueError(PORT_KEPT.format(port=port))
    zip_file = Path(zip_file)
    temp = Path(tempfile.mkdtemp(prefix="sam-daybook-zip-"))
    ok = False
    try:
        copy = temp / ZIP_COPY_NAME
        found = _copy_once(zip_file, copy)
        if found != sha256:
            print(NOT_THIS_ZIP.format(zip=zip_file, found=found, expected=sha256))
        else:
            ok = _check_extracted(zip_file, copy, extract_folder(temp), port, manifest)
    finally:
        try:
            _remove_tree(temp)
        except OSError as exc:
            print(f"could not remove {temp}: {_reason(exc)}")
            ok = False
    return ok


def _copy_once(zip_file: Path, copy: Path) -> str:
    """Copy zip_file to copy, a new file, reading zip_file once from start to end, and return the copy's SHA-256 in
    hex: what check_zip then extracts is what it hashed, whatever happens to zip_file meanwhile. "unknown (<reason>)"
    when zip_file cannot be read or the copy cannot be written."""
    try:
        with open(zip_file, "rb") as source, open(copy, "xb") as target:
            shutil.copyfileobj(source, target, 1 << 20)
        return _sha256(copy)
    except OSError as exc:
        return f"unknown ({_reason(exc)})"


def _check_extracted(zip_file: Path, copy: Path, folder: Path, port: int, manifest: Optional[str]) -> bool:
    """check_zip's steps once its copy of zip_file is proved to be the .zip: copy is extracted into folder (not made
    yet). The lines name zip_file, the .zip that was given."""
    folder.mkdir()
    try:
        with zipfile.ZipFile(copy) as zf:
            infos = zf.infolist()
            outside = [info.filename for info in infos if _outside(info.filename)]
            for name in outside:
                print(ENTRY_OUTSIDE.format(name=name))
            if outside:
                return False
            if manifest is None and bundle_check.MANIFEST in zf.namelist():
                manifest = hashlib.sha256(zf.read(bundle_check.MANIFEST)).hexdigest()
            zf.extractall(folder)
    except Exception as exc:                        # not a .zip, a damaged one, a file that cannot be written
        print(NOT_EXTRACTED.format(zip=zip_file, reason=_reason(exc)))
        return False
    print(EXTRACTED.format(files=sum(1 for info in infos if not info.is_dir()), length=len(str(folder))))
    problems, checked = bundle_check.scan(folder, drive=False)
    for line in problems:
        print(line)
    print(f"bundle_check on the extracted .zip: {bundle_check.summary(checked, len(problems))}")
    same = True
    if manifest is not None:
        try:
            found = manifest_sha256(folder)
        except OSError as exc:
            found = f"unknown ({_reason(exc)})"
        if found != manifest:
            print(ZIP_MANIFEST.format(zip=zip_file, found=found, expected=manifest))
            same = False
    if problems or not same:
        return False
    print(MARKS_ADDED.format(count=add_marks(folder)))
    sys.stdout.flush()
    result = smoke(folder, port)
    print(_smoke_line(result, "smoke from the extracted .zip"))
    for line in result["problems"]:
        print(line)
    return bool(result["ok"])


def _zip_after_build(out: Path, zip_file: Path, port: int) -> int:
    """--zip, once every step of the build passed: the longest path and the deepest folder (too_long and too_deep
    each stop the build), the .zip (zip_refusal again first: the build took minutes), then check_zip against the
    build's MANIFEST.json and the SHA-256 printed for the .zip. main's exit code; the last line gives the command that
    checks a copy."""
    longest, deepest = longest_path(out), deepest_folder(out)
    print(LONGEST.format(length=len(longest), total=EXTRACT_FOLDER_CHARS + len(longest), folder=EXTRACT_FOLDER_CHARS,
                         limit=EXTRACT_ALL_LIMIT))
    print(DEEPEST.format(length=len(deepest), total=EXTRACT_FOLDER_CHARS + len(deepest), folder=EXTRACT_FOLDER_CHARS,
                         limit=EXTRACT_ALL_FOLDER_LIMIT))
    refusals = [refusal for refusal in (too_long(longest), too_deep(deepest)) if refusal]
    for refusal in refusals:
        print(refusal)
    if refusals:
        return 1
    refusal = zip_refusal(zip_file, out)
    if refusal:
        print(refusal)
        return 2
    try:
        made = make_zip(out, zip_file)
    except FileExistsError:
        print(ZIP_EXISTS.format(zip=zip_file))
        return 2
    except (OSError, ValueError, zipfile.LargeZipFile) as exc:
        print(ZIP_NOT_WRITTEN.format(zip=zip_file, reason=_reason(exc), out=out))
        return 1
    print(ZIPPED.format(zip=zip_file, files=made["files"], mb=made["bytes"] / 1e6, sha256=made["sha256"]))
    sys.stdout.flush()
    if not check_zip(zip_file, port, manifest_sha256(out), sha256=made["sha256"]):
        print(ZIP_FAILED.format(zip=zip_file))
        return 1
    print(ZIP_DONE.format(zip=zip_file, sha256=made["sha256"]))
    return 0


def _check_zip_copy(zip_file: Path, port: int, expected: str) -> int:
    """--check-zip: check_zip, whose copy of the .zip must have the SHA-256 expected (the one --zip printed), so a .zip
    changed since the build runs nothing on this PC, with the MANIFEST.json the copy holds as the build's. main's exit
    codes: 2 for a port of the apps in use, 1 for a .zip that is not the build's or fails the check. The .zip is read
    once, and nothing is written beside it."""
    refusal = port_refusal(port)
    if refusal:
        print(refusal)
        return 2
    sys.stdout.flush()
    if not check_zip(zip_file, port, sha256=expected):
        print(ZIP_COPY_FAILED.format(zip=zip_file))
        return 1
    print(ZIP_READY.format(zip=zip_file))
    return 0


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def _port_number(text: str) -> int:
    try:
        port = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a port number: {text}")
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError(f"port must be 1 to 65535, not {port}")
    return port


def _stopped(exc: BaseException, out: Path) -> None:
    """The lines for a step that failed: the details of exc, then BUILD_STOPPED with its first line."""
    lines = str(exc).strip().splitlines() or [type(exc).__name__]
    for line in lines[1:]:
        print(line)
    print(BUILD_STOPPED.format(reason=lines[0].rstrip(".:"), out=out))


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Build the SAM Daybook drive folder for a USB drive or a .zip from the last "
                                                 "commit, check it, then install and start it in a temp folder. Copy "
                                                 "it to a USB stick or write it to a .zip, or check a stick or a .zip "
                                                 "the same way.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--out", type=Path, help="the drive folder to make, in the temp folder; it must not exist yet")
    mode.add_argument("--check-stick", type=drive_arg, metavar="DRIVE",
                      help="build nothing: check the drive folder on this removable drive, like E:\\, then install it "
                           "from there in a temp folder and start it")
    mode.add_argument("--check-zip", type=Path, metavar="ZIP",
                      help="build nothing: check this .zip, or a copy of it, the way a colleague gets it (extracted, "
                           "with the download mark), then install it from there in a temp folder and start it")
    parser.add_argument("--to", type=drive_arg, metavar="DRIVE",
                        help="after the build, copy the drive folder to this removable drive, like E:\\, which must "
                             "be empty, and check it there")
    parser.add_argument("--zip", type=Path, metavar="ZIP",
                        help="after the build, write the drive folder to this new .zip in the temp folder, for a "
                             "download link, and check it the way a colleague gets it")
    parser.add_argument("--manifest", type=_sha256_arg, metavar="SHA256",
                        help="with --check-stick: the SHA-256 of the drive folder's MANIFEST.json, which --to printed")
    parser.add_argument("--sha256", type=_zip_sha256_arg, metavar="SHA256",
                        help="with --check-zip: the SHA-256 of the .zip, which --zip printed")
    parser.add_argument("--port", type=_port_number, default=DEFAULT_PORT,
                        help=f"the port the installed copy starts on for the smoke (default {DEFAULT_PORT})")
    parser.add_argument("--skip-tests", action="store_true",
                        help="do not run the tests and the page check first")
    args = parser.parse_args(argv)
    if args.to is not None and args.out is None:
        parser.error(TO_NEEDS_OUT)
    if args.check_stick is not None and args.manifest is None:
        parser.error(CHECK_NEEDS_MANIFEST)
    if args.manifest is not None and args.check_stick is None:
        parser.error(MANIFEST_NEEDS_CHECK)
    if args.zip is not None and args.out is None:
        parser.error(ZIP_NEEDS_OUT)
    if args.zip is not None and args.to is not None:
        parser.error(ZIP_NOT_WITH_TO)
    if args.check_zip is not None and args.sha256 is None:
        parser.error(CHECK_ZIP_NEEDS_SHA256)
    if args.sha256 is not None and args.check_zip is None:
        parser.error(SHA256_NEEDS_CHECK_ZIP)
    if args.check_stick is not None:
        return _check_stick(args.check_stick, args.port, args.manifest)
    if args.check_zip is not None:
        return _check_zip_copy(Path(os.path.abspath(args.check_zip)), args.port, args.sha256)
    out = Path(os.path.abspath(args.out))
    zip_file = None if args.zip is None else Path(os.path.abspath(args.zip))
    refusal = (port_refusal(args.port) or out_refusal(out) or _to_refusal(out, args.to)
               or (zip_refusal(zip_file, out) if zip_file is not None else None) or tree_refusal(ROOT))
    if refusal:
        print(refusal)
        return 2
    if not args.skip_tests:
        failed = run_tests()
        if failed:
            print(failed)
            return 1
    refusal = out_refusal(out)                  # again: the tests take minutes
    if refusal:
        print(refusal)
        return 2
    try:
        out.mkdir(parents=True)                 # without exist_ok: a folder made since the check is refused as well
    except FileExistsError:
        print(OUT_EXISTS.format(out=out))
        return 2
    except OSError as exc:
        _stopped(exc, out)
        return 1
    try:
        runtime = build_runtime.build_runtime(out / APP / "runtime")
    except (FileExistsError, RuntimeError, md.PackageNotFoundError) as exc:
        with contextlib.suppress(OSError):
            out.rmdir()                         # empty: build_runtime refuses before it writes anything
        print(exc)
        return 2
    except OSError as exc:
        _stopped(exc, out)
        return 1
    print(f"runtime: {runtime['files']:,} files, {runtime['bytes'] / 1e6:.1f} MB")
    try:
        stage(ROOT, out)
        compile_all(out)
        write_manifest(out)
    except (OSError, RuntimeError, ValueError, tarfile.TarError) as exc:
        _stopped(exc, out)
        return 1
    problems, checked = bundle_check.scan(out, drive=False)
    for line in problems:
        print(line)
    print(f"bundle_check: {bundle_check.summary(checked, len(problems))}")
    if problems:
        print(CHECK_FAILED.format(out=out))
        return 1
    files, size = _count(out)
    print(f"bundle: {files:,} {'file' if files == 1 else 'files'}, {size / 1e6:.1f} MB in {out}")
    sys.stdout.flush()
    result = smoke(out, args.port)
    print(_smoke_line(result))
    for line in result["problems"]:
        print(line)
    if not result["ok"]:
        return 1
    print(READY.format(out=out))
    if zip_file is not None:
        return _zip_after_build(out, zip_file, args.port)
    if args.to is None:
        return 0
    try:
        copy_to_stick(out, args.to)
        sha256 = manifest_sha256(out)
    except (SystemExit, OSError) as exc:
        print(exc)
        return 1
    print(COPIED.format(drive=args.to, sha256=sha256))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
