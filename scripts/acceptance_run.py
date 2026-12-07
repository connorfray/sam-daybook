"""Acceptance run for SAM Daybook: SPEC section 15, items 2 to 10, driven through the real UI.

Run it from the app folder while the server under test is running on --port.

    Acceptance profile (once, after item 1 left the acceptance server running on 8766):
        .venv\\Scripts\\python.exe -B scripts\\acceptance_run.py
            --relaunch-shortcut "<Desktop>\\SAM Daybook (acceptance).lnk"

    Throwaway profile (development):
        .venv\\Scripts\\python.exe -B scripts\\acceptance_run.py --root <folder> --port 8815 --evidence <folder>
            --relaunch-cmd "<python.exe> -B <serve_e2e.py> <folder> 8815 --no-sources"

How it works. Headless Edge (Playwright, 1280x800) types, clicks, and presses keys the way a user
does: the notes, the check-offs, the privacy toggle, the feed refresh, the recap copy, Overwrite with
app version, and Quit all go through the UI. HTTP is used for GET reads only, to verify. The one
direct write is item 9's hand edit: a line appended to Quillstream_Notes.md, as Notepad would save it.
The clipboard is the headless browser's own (clipboard-read and clipboard-write granted for the app's
origin, read with navigator.clipboard in the page); the Windows clipboard is never used.

Paths are worked out, never typed in: the acceptance root is the app folder's _acceptance
(config.ACCEPTANCE_ROOT), and the scratch folder is sam-daybook-acceptance in SAM_DAYBOOK_SCRATCH, or in
the temp folder when that is not set.

Safety. It refuses to run unless --root is the acceptance root or a folder under the scratch folder, and
the server on --port answers as SAM Daybook. GET /api/settings must show vendors_root, mirror_root, the
data and logs folders, and the tracker, matrix and people seed files inside --root; the real path (links
followed) of --root, of each of those folders and of the Quillstream folder must stay inside the real path
of --root and outside the never-touch list: every folder OneDrive syncs (places.sync_roots, SharePoint
libraries included), .claude, and for each real database its stored source paths (Vendors folder,
mirror, tracker, matrix, people seed) and its data and logs folders. The real databases are the app
folder's own and each --real-db PATH, so a run from another copy of the code (a worktree) still protects
the real profile's paths; when the app folder has no database, the run is refused unless --real-db names
the live one. Ports 8765
(often another local app) and 8770 (the real profile) are refused. --relaunch-shortcut is allowed only with the
acceptance root, and only for a shortcut that runs the venv's pythonw.exe with "--profile acceptance"
in the app folder. It never tags Kestrelware or Mossgate (Talmere), never clicks "Open file", and in --evidence it
writes only its own files (results.json, itemNN*.png, and the files each item names).

Order: item 2's before-listing of the Vendors tree, then the prep notes (Oct 28 and Nov 3 for a run on
Nov 4), then items 2 to 10. A failed item is recorded and the run goes on where later items can still
run. Item 4's check that the private bullet never reaches the Vendors tree runs again after items 8, 9
and 10 (each rewrites or reconciles Quillstream_Notes.md); a failed re-check fails item 4. Item 10 quits
from the nav menu and relaunches (--relaunch-shortcut: Start-Process on the .lnk, then only the new
windows titled exactly "SAM Daybook (acceptance)" are closed with UI Automation; --relaunch-cmd: the
command is started with a hidden console, its output in item10_relaunch_cmd.log). The relaunched server
is left running.

results.json keeps every check with its result. A failed check keeps the detail that explains it; a
passed check keeps a short pass note.

Output: one PASS or FAIL line per item with its numbers. Exit code 0 when every item passes, 1 when
any fails, 2 when the run is refused.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import importlib.util
import json
import os
import re
import shutil
import socket
import sqlite3
import stat
import statistics
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

sys.dont_write_bytecode = True

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))
from daybook import config as daybook_config, places  # noqa: E402  (the app folder's own daybook)

ACCEPTANCE_ROOT = daybook_config.ACCEPTANCE_ROOT
ACCEPTANCE_PROFILE = "acceptance"
ENV_SCRATCH = "SAM_DAYBOOK_SCRATCH"
SCRATCH_ROOT = Path(os.environ.get(ENV_SCRATCH) or tempfile.gettempdir()) / "sam-daybook-acceptance"
DEFAULT_EVIDENCE = APP_DIR / "docs" / "acceptance"
DEFAULT_PORT = 8766
FORBIDDEN_PORTS = (8765, 8770)
VENV_PYTHONW = APP_DIR / ".venv" / "Scripts" / "pythonw.exe"
# Never read or written by this script (checked against --evidence and the server's settings, by text and
# by the real path of every profile folder). These paths themselves are never opened: they are compared as
# text only. Every folder OneDrive syncs (SharePoint libraries included) and .claude; each real database's
# stored paths and its data and logs folders are added at run time (paths_never_touch).
NEVER_TOUCH = (*places.sync_roots(), Path.home() / ".claude")
# Window titles (contract 1): the real profile's window is "SAM Daybook"; every other profile's window is
# "SAM Daybook (<profile>)". Windows are matched on the exact acceptance title, so the real window (and any
# window that was already open) is never timed, touched or closed.
APP_TITLE = "SAM Daybook"
WINDOW_TITLE = "SAM Daybook (acceptance)"
VIEWPORT = {"width": 1280, "height": 800}
TYPE_DELAY_MS = 15
TRACKER_NAME = "Renewals_Tracker_TEST.xlsx"

EM_DASH = chr(0x2014)
EN_DASH = chr(0x2013)

# What gets typed (SPEC section 15 and the run plan).
GLASSWING_NOTE = "Glasswing notice came in for the Cobaltine renewal; asked Joe to confirm the term"
STANDUP = "## Standup"
SEB_KASK = "confirm seat count with the department"
PO_TASK = "ask procurement for the PO number"
CLOSED_Y_TASK = "send the standup notes to the team"        # typed done on Nov 3, so closed that day
STANDUP_KIDS = ["[ ] " + SEB_KASK, "[ ] " + PO_TASK, "Department wants a quote by Friday", "[x] " + CLOSED_Y_TASK]
HEADING = "## Quillstream renewal @Quillstream"
BULLETS = ["Caleb sent the 1, 2 and 3 year quotes", "3 year quote holds the current price per domain",
           "Priya prefers the 3 year option"]
TASK_TEXT = "send revised form"
TASK_TYPED = "[ ] send revised form due:fri wait:[Caleb Nwosu]"
PRIVATE_NOTE = "@Quillstream budget ceiling is 60k for the 3 year term"
PRIVATE_NEEDLES = ("60k", "budget ceiling")                  # never in any file under the Vendors root
DASH_NOTE = "@Quillstream call went well " + EM_DASH + " they will hold the price for 3 years"
DASH_NOTE_SCRUBBED = "call went well, they will hold the price for 3 years"
DASH_TASK_TEXT = "confirm the domain count"
DASH_TASK = "[ ] @Quillstream " + DASH_TASK_TEXT + " " + EM_DASH + " Caleb has the list"
DASH_TASK_DONE = "[x] @Quillstream " + DASH_TASK_TEXT + " " + EM_DASH + " Caleb has the list"
DASH_TASK_SCRUBBED = DASH_TASK_TEXT + ", Caleb has the list"
HAND_EDIT = "Hand edit: call Caleb on Monday"
W9_NOTE = "Asked Caleb for the W-9"

TITLES = {
    2: ("Under a heading tagged @Quillstream I type three indented bullets: all three show on the Quillstream record, "
        "and within about 10 seconds Vendors\\Quillstream\\Quillstream_Notes.md holds them. A before-and-after listing "
        "of that folder (names, sizes, modified times) shows no other change, and the other two fake vendors "
        "have no notes file."),
    3: ("Indented under the same heading, `[ ] send revised form due:fri wait:[Caleb Nwosu]` appears under "
        "Waiting on with the right Friday. Checking it in the panel checks it in the note and moves it to "
        "Closed in the record and the notes file."),
    4: "A private bullet tagged to a vendor shows in the app and the mirror, not in the vendor folder file.",
    5: "Yesterday's view shows its notes and what was on my radar at the end of that day.",
    6: "Search finds a word from last week in under 200 ms.",
    7: ("The Coming up strip shows tracker notice-by and end dates from a test copy of the tracker; that "
        "file's hash and modified time are unchanged after a refresh."),
    8: "The weekly recap copies as plain text with no em dashes.",
    9: ("Hand-editing Quillstream_Notes.md pauses that vendor with a clear banner; Overwrite restores the app "
        "version."),
    10: ("Quit from the menu and relaunch: everything persists, and a dated backup exists in the profile's "
         "_backups folder."),
}

# Pass limits for the timed waits ("about 10 seconds" and so on; the vendor write debounce is 10 s).
LIMIT_ITEM2_FILE_S = 12.0           # from the last keystroke of the third bullet to the file holding all three
ITEM2_SETTLE_S = 5.0                # a second Vendors listing at least this long after the first one
LIMIT_ITEM3_FILE_S = 20.0
LIMIT_ITEM9_PAUSE_S = 30.0
LIMIT_SEARCH_MS = 200.0             # keystroke to result on screen, the input debounce included
PRIVATE_WATCH_S = 15.0
QUIT_PORT_S = 15.0
MIRROR_REWRITE_S = 40.0             # a mirror file rewritten after a change (10 s debounce, then the write)
RECONCILE_WAIT_S = 60.0             # the relaunched app's startup reconcile of Quillstream

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

class Refuse(Exception):
    """The run must not start."""


class CheckFailed(Exception):
    """A required check failed; the item stops here."""


def fmt_date(d: dt.date) -> str:
    """Nov 3, 2026"""
    return f"{MONTHS[d.month - 1]} {d.day}, {d.year}"


def fmt_short(d: dt.date) -> str:
    """Fri, Nov 6"""
    return f"{WEEKDAYS[d.weekday()]}, {MONTHS[d.month - 1]} {d.day}"


def fmt_weekday_date(d: dt.date) -> str:
    """Tue, Nov 3, 2026"""
    return f"{WEEKDAYS[d.weekday()]}, {fmt_date(d)}"


def now_text() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def wall_text(t: Optional[float]) -> Optional[str]:
    if t is None:
        return None
    return dt.datetime.fromtimestamp(t).astimezone().isoformat(timespec="milliseconds")


def r1(x: Optional[float]) -> Optional[float]:
    return None if x is None else round(float(x), 1)


def r2(x: Optional[float]) -> Optional[float]:
    return None if x is None else round(float(x), 2)


def norm_path(p: Any) -> str:
    """Absolute, case-folded path text. Pure string work: it never opens or stats the path."""
    return os.path.normcase(os.path.abspath(str(p))).rstrip("\\/")


def real_path(p: Any) -> str:
    """norm_path after following links. It opens the path, so it is used on --root (and the scratch folder) only."""
    return os.path.normcase(os.path.realpath(os.path.abspath(str(p)))).rstrip("\\/")


def is_inside(child: Any, parent: Any, allow_same: bool = True) -> bool:
    c, p = norm_path(child), norm_path(parent)
    if c == p:
        return allow_same
    return c.startswith(p + os.sep)


def read_text(path: Path) -> Optional[str]:
    """File text (UTF-8), or None while it is missing or being written."""
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def file_facts(path: Path) -> Dict[str, Any]:
    """SHA-256, size, modified time (ns) and file id of a file, read without changing it."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    st = os.stat(path)
    return {"sha256": h.hexdigest(), "size": st.st_size, "mtime_ns": st.st_mtime_ns, "ino": st.st_ino}


def md_sections(text: str) -> Dict[str, List[str]]:
    """'## ' sections of a Markdown file: {heading text: [lines]}."""
    out: Dict[str, List[str]] = {}
    current = None
    for line in (text or "").splitlines():
        if line.startswith("## "):
            current = line[3:].strip()
            out[current] = []
        elif current is not None:
            out[current].append(line)
    return out


def section(text: str, prefix: str) -> Optional[List[str]]:
    for title, lines in md_sections(text).items():
        if title.startswith(prefix):
            return lines
    return None


def has_spaced_en_dash(text: str) -> bool:
    return re.search(r"[ \t]" + EN_DASH + r"[ \t]", text or "") is not None


def strip_prefix(body: str) -> str:
    """Body without a task or heading prefix (as parse.strip_prefix)."""
    return re.sub(r"^(?:\[[ xX\-]\][ \t]|#{1,3}[ \t]+)", "", body or "", count=1)


def list_tree(top: Path) -> List[Dict[str, Any]]:
    """Every folder and file under top: relative path, type, size, modified time (ns), file id."""
    entries: Dict[str, Dict[str, Any]] = {}

    def add(path: str, rel: str) -> None:
        st = os.stat(path, follow_symlinks=False)
        is_dir = stat.S_ISDIR(st.st_mode)
        entries[rel] = {"path": rel, "type": "dir" if is_dir else "file", "size": None if is_dir else st.st_size,
                        "mtime_ns": st.st_mtime_ns, "ino": st.st_ino}

    add(str(top), ".")
    for dirpath, dirnames, filenames in os.walk(str(top)):
        dirnames.sort()
        for name in dirnames + sorted(filenames):
            full = os.path.join(dirpath, name)
            add(full, os.path.relpath(full, str(top)))
    return [entries[k] for k in sorted(entries)]


def diff_trees(before: List[Dict[str, Any]], after: List[Dict[str, Any]]) -> Dict[str, Any]:
    b = {e["path"]: e for e in before}
    a = {e["path"]: e for e in after}
    added = sorted(set(a) - set(b))
    removed = sorted(set(b) - set(a))
    changed = []
    for path in sorted(set(a) & set(b)):
        what = [k for k in ("type", "size", "mtime_ns", "ino") if a[path][k] != b[path][k]]
        if what:
            changed.append({"path": path, "type": a[path]["type"], "changed": what,
                            "before": {k: b[path][k] for k in what}, "after": {k: a[path][k] for k in what}})
    return {"added": [a[p] for p in added], "removed": [b[p] for p in removed], "changed": changed}


def cell_iso(value: Any) -> Optional[str]:
    """Excel date or date text -> ISO date, else None (text like 'TBD' has no date)."""
    if value is None:
        return None
    if isinstance(value, dt.datetime):
        return value.date().isoformat()
    if isinstance(value, dt.date):
        return value.isoformat()
    text = str(value).strip()
    text = re.sub(r"\s+\d{1,2}:\d{2}(:\d{2})?(\s*[AaPp][Mm])?$", "", text)
    for form in ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d", "%Y/%m/%d", "%m-%d-%Y", "%b %d, %Y", "%B %d, %Y",
                 "%b %d %Y", "%B %d %Y", "%d-%b-%Y", "%d %b %Y"):
        try:
            return dt.datetime.strptime(text, form).date().isoformat()
        except ValueError:
            continue
    return None


def is_yes(value: Any) -> bool:
    return str(value or "").strip().lower() in ("yes", "y", "true", "x")


def norm_header(value: Any) -> str:
    return " ".join(str(value or "").split()).lower()


def local_naive(text: Any) -> Optional[dt.datetime]:
    """An ISO time from the app (naive local, or with an offset) as a naive local datetime."""
    try:
        value = dt.datetime.fromisoformat(str(text))
    except (TypeError, ValueError):
        return None
    return value.astimezone().replace(tzinfo=None) if value.tzinfo is not None else value


def expected_title(profile: Optional[str], stopped: bool = False) -> str:
    """Contract 1: 'SAM Daybook' for the real profile and 'SAM Daybook (<profile>)' for every other profile;
    the stopped screen: 'SAM Daybook (stopped)' and 'SAM Daybook (<profile>, stopped)'."""
    name = str(profile or "").strip()
    if not name or name == "real":
        return f"{APP_TITLE} (stopped)" if stopped else APP_TITLE
    return f"{APP_TITLE} ({name}, stopped)" if stopped else f"{APP_TITLE} ({name})"


# ---------------------------------------------------------------------------
# Safety checks (pure: they compare text, and open only paths inside --root)
# ---------------------------------------------------------------------------

SETTINGS_FOLDERS = ("vendors_root", "mirror_root")
PROFILE_FOLDERS = ("data_dir", "logs_dir")
SETTINGS_FILES = ("tracker_path", "matrix_path", "people_seed_path")


def load_pin_settings():
    """scripts/pin_settings.py beside this file, loaded by its path."""
    spec = importlib.util.spec_from_file_location("pin_settings", Path(__file__).resolve().parent / "pin_settings.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def paths_never_touch(real_dbs: Iterable[Any] = ()) -> List[Path]:
    """NEVER_TOUCH plus, for each real database, its data and logs folders and its stored source paths, no
    repeats.

    The real databases are the app folder's own (config.real_profile, found with places.data_dirs) and each
    of real_dbs (--real-db), whose logs folder is the logs folder beside its data folder. The app folder's
    database may be missing (a worktree has none): its folders are still added. The code defaults for the
    source paths are blank, so they are the values stored in each database, read with
    pin_settings.effective (a read-only open that never creates the file); a blank path adds nothing.
    Refuse when a --real-db is not a file, or a database that is there cannot be read.
    """
    real = daybook_config.real_profile()
    found: List[Path] = list(NEVER_TOUCH)
    databases = [(real.db_path, real.data_dir, real.logs_dir, False)]
    for db in real_dbs or ():
        db = Path(db)
        databases.append((db, db.parent, db.parent.parent / "logs", True))
    effective = load_pin_settings().effective
    for db, data_dir, logs_dir, named in databases:
        found += [data_dir, logs_dir]
        if not db.is_file():
            if named:
                raise Refuse(f"--real-db {db} is not a file")
            continue
        try:
            stored = effective(db, real.default_settings())
        except (OSError, sqlite3.Error, ValueError) as exc:
            raise Refuse(f"the stored paths in {db} could not be read ({type(exc).__name__}: {exc})") from None
        found += [Path(stored[key].strip()) for key in daybook_config.PATH_KEYS
                  if isinstance(stored.get(key), str) and stored[key].strip()]
    seen, out = set(), []
    for p in found:
        key = norm_path(p)
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def never_touch_hit(path: Any, never: Iterable[Any]) -> Optional[str]:
    """The never-touch entry that path is, lies inside, or holds; None when clear. Text only, nothing is opened."""
    for bad in never:
        if is_inside(path, bad) or is_inside(bad, path):
            return str(bad)
    return None


def shortcut_problems(info: Dict[str, Any]) -> List[str]:
    """Why a shortcut (as daybook.shortcuts.read_shortcut reads it) is not the acceptance profile's launcher.

    It must run the venv's pythonw.exe with '-m daybook' and '--profile acceptance' (the last --profile given)
    in the app folder. Empty when it does. Paths are compared as text; nothing is opened."""
    problems: List[str] = []
    target = str(info.get("TargetPath") or "").strip()
    if not target or norm_path(target) != norm_path(VENV_PYTHONW):
        problems.append(f"its target is {target or '(none)'}, not {VENV_PYTHONW}")
    args = str(info.get("Arguments") or "")
    tokens = args.split()
    pairs = [tokens[i:i + 2] for i in range(len(tokens))]
    if ["-m", "daybook"] not in pairs:
        problems.append(f"its arguments ({args!r}) do not run -m daybook")
    profiles = []
    for i, tok in enumerate(tokens):
        if tok == "--profile" and i + 1 < len(tokens):
            profiles.append(tokens[i + 1])
        elif tok.startswith("--profile="):
            profiles.append(tok.split("=", 1)[1])
    if ["--profile", ACCEPTANCE_PROFILE] not in pairs or not profiles or profiles[-1] != ACCEPTANCE_PROFILE:
        problems.append(f"its arguments ({args!r}) do not contain --profile {ACCEPTANCE_PROFILE} as the profile")
    workdir = str(info.get("WorkingDirectory") or "").strip()
    if not workdir or norm_path(workdir) != norm_path(APP_DIR):
        problems.append(f"its working folder is {workdir or '(none)'}, not {APP_DIR}")
    return problems


def profile_problems(root: Path, settings: Dict[str, Any], quillstream_folder: Optional[str], evidence: Path,
                     is_acceptance: bool, real_dbs: Iterable[Any] = ()) -> List[str]:
    """Why the server's profile is not safe to drive (empty when it is).

    First by text: vendors_root, mirror_root, the data and logs folders, and the tracker, matrix and people
    seed files (when set) must be inside --root, the Quillstream folder inside vendors_root, and none of them
    may touch the never-touch list. Only when all of that holds are real paths (links followed) worked out:
    the real path of --root must stay where it should (the acceptance folder itself, or inside the
    scratch folder), and the real path of every one of those paths must be inside the real path of --root and
    clear of the never-touch list. --evidence must stay clear of the never-touch list and the profile's
    Vendors and mirror folders by real path too."""
    problems: List[str] = []
    s = settings.get("settings") or {}
    prof = settings.get("profile") or {}
    never = paths_never_touch(real_dbs)
    named: List[Tuple[str, Any]] = []
    for key in SETTINGS_FOLDERS:
        named.append((key, s.get(key)))
        if not s.get(key):
            problems.append(f"the server's {key} is not set")
    for key in PROFILE_FOLDERS:
        named.append((key, prof.get(key)))
        if not prof.get(key):
            problems.append(f"the server's {key} is not set")
    for key in SETTINGS_FILES:              # empty: that source is not read at all
        named.append((key, s.get(key)))
    if quillstream_folder:
        named.append(("Quillstream folder", quillstream_folder))
        if s.get("vendors_root") and not is_inside(quillstream_folder, s["vendors_root"], allow_same=False):
            problems.append(f"the Quillstream folder ({quillstream_folder}) is not inside the Vendors root ({s['vendors_root']})")
    for key, value in named:
        if not value:
            continue
        if not is_inside(value, root, allow_same=False):
            problems.append(f"the server's {key} ({value}) is not inside --root {root}")
        hit = never_touch_hit(value, never)
        if hit:
            problems.append(f"the server's {key} ({value}) touches {hit}")
    hit = never_touch_hit(root, never) or never_touch_hit(evidence, never)
    if hit:
        problems.append(f"--root or --evidence touches {hit}")
    for key in SETTINGS_FOLDERS:
        if s.get(key) and (is_inside(evidence, s[key]) or is_inside(s[key], evidence)):
            problems.append(f"--evidence {evidence} overlaps the server's {key} ({s[key]})")
    if problems:
        return problems                     # nothing is opened until every path checks out as text

    real_root = real_path(root)
    hit = never_touch_hit(real_root, never)
    if hit:
        problems.append(f"--root {root} leads to {real_root}, which touches {hit}")
    if is_acceptance:
        where = norm_path(os.path.join(real_path(APP_DIR), ACCEPTANCE_ROOT.name))
        if real_root != where:
            problems.append(f"--root {root} leads to {real_root}, not {where}")
    elif not is_inside(real_root, real_path(SCRATCH_ROOT), allow_same=False):
        problems.append(f"--root {root} leads to {real_root}, outside the scratch folder {SCRATCH_ROOT}")
    real_of: Dict[str, str] = {}
    for key, value in named:
        if not value:
            continue
        rp = real_path(value)
        real_of[key] = rp
        if not is_inside(rp, real_root, allow_same=False):
            problems.append(f"the server's {key} ({value}) leads to {rp}, outside {real_root}")
        hit = never_touch_hit(rp, never)
        if hit:
            problems.append(f"the server's {key} ({value}) leads to {rp}, which touches {hit}")
    if quillstream_folder and "vendors_root" in real_of and not is_inside(real_of["Quillstream folder"], real_of["vendors_root"],
                                                                      allow_same=False):
        problems.append(f"the Quillstream folder leads to {real_of['Quillstream folder']}, outside the Vendors root "
                        f"{real_of['vendors_root']}")
    real_evidence = real_path(evidence)
    hit = never_touch_hit(real_evidence, never)
    if hit:
        problems.append(f"--evidence {evidence} leads to {real_evidence}, which touches {hit}")
    for key in SETTINGS_FOLDERS:
        if key in real_of and (is_inside(real_evidence, real_of[key]) or is_inside(real_of[key], real_evidence)):
            problems.append(f"--evidence {evidence} overlaps the server's {key} ({real_of[key]})")
    return problems


# ---------------------------------------------------------------------------
# Reading results (files, the sync log, the recap text)
# ---------------------------------------------------------------------------

def find_in_tree(top: Path, needles: Iterable[str]) -> Tuple[List[Dict[str, Any]], int]:
    """Files under top whose bytes hold any needle (case-insensitive, UTF-8): (hits, files read).

    A file that cannot be read is a hit too ({"path", "error"}): it was not checked."""
    needles = list(needles)
    wanted = [n.lower().encode("utf-8") for n in needles]
    hits: List[Dict[str, Any]] = []
    count = 0
    for dirpath, dirnames, filenames in os.walk(str(top)):
        dirnames.sort()
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, str(top))
            data = None
            error = ""
            for _ in range(3):              # a file being written in place may be busy for a moment
                try:
                    with open(full, "rb") as f:
                        data = f.read().lower()
                    break
                except OSError as exc:
                    error = f"{type(exc).__name__}: {exc}"
                    time.sleep(0.3)
            if data is None:
                hits.append({"path": rel, "error": error})
                continue
            count += 1
            found = [n for n, w in zip(needles, wanted) if w in data]
            if found:
                hits.append({"path": rel, "found": found})
    return hits, count


def tree_changes(before: List[Dict[str, Any]], after: List[Dict[str, Any]], rel_notes: str) -> Dict[str, Any]:
    """Item 2's reading of two Vendors listings: what was added, removed or changed besides the notes file."""
    diff = diff_trees(before, after)
    added = [e["path"] for e in diff["added"]]
    changed_files = [c for c in diff["changed"] if c["type"] == "file"]
    changed_dirs = [c for c in diff["changed"] if c["type"] == "dir"]
    parent_rel = os.path.dirname(rel_notes)
    other_dirs = [c for c in changed_dirs if not (c["path"] == parent_rel and c["changed"] == ["mtime_ns"])]
    at_root = ([e["path"] for e in diff["added"] + diff["removed"] if os.sep not in e["path"]]
               + [c["path"] for c in diff["changed"] if c["path"] == "." or (c["type"] == "file" and os.sep not in c["path"])])
    return {"diff": diff, "added": added, "removed": diff["removed"], "changed_files": changed_files,
            "other_dirs": other_dirs, "at_root": at_root,
            "other_changes": (len(diff["removed"]) + len(changed_files) + len(other_dirs)
                              + len([a for a in added if a != rel_notes]))}


def sync_log_entries(text: str) -> List[Dict[str, str]]:
    """Lines of logs\\sync_YYYY-MM.log: time, action, result, bytes, hash, path, detail (tab separated)."""
    out = []
    for line in (text or "").splitlines():
        parts = line.split("\t")
        if len(parts) >= 6:
            out.append({"time": parts[0], "action": parts[1], "result": parts[2], "bytes": parts[3],
                        "hash": parts[4], "path": parts[5], "detail": parts[6] if len(parts) > 6 else ""})
    return out


def last_write_entry(entries: List[Dict[str, str]], path: Any) -> Optional[Dict[str, str]]:
    """The last logged write (or first creation) of path."""
    for e in reversed(entries):
        if e["action"] in ("write", "create") and e["result"] in ("written", "created") and norm_path(e["path"]) == norm_path(path):
            return e
    return None


def recap_sections(text: str) -> Dict[str, Dict[str, Any]]:
    """The plain-text recap: {section title: {"count": n, "groups": {group name ("" when none): [item lines]}}}.

    Item lines are given without their '- '. Sections are separated by blank lines (recap._render)."""
    out: Dict[str, Dict[str, Any]] = {}
    current: Optional[Dict[str, Any]] = None
    group = ""
    for line in (text or "").replace("\r\n", "\n").split("\n")[1:]:      # the first line is the title
        if not line.strip():
            current = None
            continue
        head = re.match(r"^(.+) \((\d+)\)$", line)
        if current is None:
            if head and not line.startswith("- "):
                current = {"count": int(head.group(2)), "groups": {}}
                out[head.group(1)] = current
                group = ""
            continue
        if line.startswith("- "):
            current["groups"].setdefault(group, []).append(line[2:])
        else:
            group = line
            current["groups"].setdefault(group, [])
    return out


def open_at_end_of(blocks: Iterable[Dict[str, Any]], day: str) -> List[Dict[str, Any]]:
    """Task blocks open at the end of day (SPEC 5: opened_on <= day and closed_on empty or later)."""
    out = []
    for b in blocks:
        t = b.get("task") or {}
        if t.get("opened_on") and t["opened_on"] <= day and (not t.get("closed_on") or t["closed_on"] > day):
            out.append(b)
    return out


# ---------------------------------------------------------------------------
# HTTP (GET only) and processes
# ---------------------------------------------------------------------------

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # 127.0.0.1 never goes to a proxy


class Server:
    def __init__(self, port: int) -> None:
        if port in FORBIDDEN_PORTS:
            raise Refuse(f"port {port} is not allowed")
        self.port = port
        self.origin = f"http://127.0.0.1:{port}"

    def get(self, path: str, params: Optional[Dict[str, Any]] = None, timeout: float = 15.0) -> Any:
        url = self.origin + path
        if params:
            url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        req = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
        with _OPENER.open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def get_text(self, path: str, timeout: float = 15.0) -> str:
        """GET a page (the app's HTML) as text."""
        req = urllib.request.Request(self.origin + path, headers={"Accept": "text/html"}, method="GET")
        with _OPENER.open(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", "replace")

    def ping(self, timeout: float = 2.0) -> Optional[Dict[str, Any]]:
        try:
            info = self.get("/api/ping", timeout=timeout)
        except (OSError, ValueError, urllib.error.URLError):
            return None
        return info if isinstance(info, dict) and info.get("app") == "sam-daybook" else None

    def listening(self) -> bool:
        try:
            with socket.create_connection(("127.0.0.1", self.port), timeout=0.5):
                return True
        except OSError:
            return False


def powershell(script: str, timeout: float = 90.0) -> Tuple[int, str, str]:
    exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    proc = subprocess.run([str(exe), "-NoProfile", "-NonInteractive", "-Command", script],
                          capture_output=True, text=True, timeout=timeout)
    return proc.returncode, proc.stdout, proc.stderr


PS_UIA = "Add-Type -AssemblyName UIAutomationClient; Add-Type -AssemblyName UIAutomationTypes; "


def list_app_windows() -> List[int]:
    """NativeWindowHandle of every top-level window named exactly 'SAM Daybook (acceptance)' (UI Automation).

    The real profile's window is named 'SAM Daybook', so it never matches."""
    script = (PS_UIA + "$root = [System.Windows.Automation.AutomationElement]::RootElement; "
              "$cond = New-Object System.Windows.Automation.PropertyCondition("
              "[System.Windows.Automation.AutomationElement]::NameProperty, '" + WINDOW_TITLE + "'); "
              "foreach ($w in $root.FindAll([System.Windows.Automation.TreeScope]::Children, $cond)) "
              "{ [string]$w.Current.NativeWindowHandle }")
    code, out, err = powershell(script)
    if code != 0:
        raise RuntimeError(f"listing windows failed: {err.strip()[:300]}")
    return sorted({int(x) for x in out.split() if x.strip().isdigit()})


def close_app_window(handle: int) -> str:
    """WindowPattern.Close on one window, after checking it is still named exactly 'SAM Daybook (acceptance)'."""
    script = (PS_UIA + f"$el = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]{int(handle)}); "
              "if ($el.Current.Name -ne '" + WINDOW_TITLE + "') { 'skipped, now named ' + $el.Current.Name; exit 0 }; "
              "$p = $el.GetCurrentPattern([System.Windows.Automation.WindowPattern]::Pattern); $p.Close(); 'closed'")
    code, out, err = powershell(script)
    return (out.strip() or err.strip()[:300] or f"exit {code}")


# ---------------------------------------------------------------------------
# In-page scripts (read the DOM; they never change the app's data)
# ---------------------------------------------------------------------------

JS_BOOTED = "() => document.documentElement.dataset.booted === '1'"

JS_EDIT_STATE = r"""() => {
  const a = document.activeElement;
  if (!a || !a.classList || !a.classList.contains('ed-input')) return null;
  const b = a.closest('.ed-block');
  const p = b && b.parentElement ? b.parentElement.closest('.ed-block') : null;
  return {id: b ? b.dataset.id : null, parent: p ? p.dataset.id : null, value: a.value,
          private: !!b && b.classList.contains('is-private')};
}"""

JS_NEW_EDIT = r"""(old) => {
  const a = document.activeElement;
  if (!a || !a.classList || !a.classList.contains('ed-input')) return false;
  const b = a.closest('.ed-block');
  return !!b && b.dataset.id !== old;
}"""

JS_EDITING_CONTAINS = r"""(t) => {
  const a = document.activeElement;
  return !!a && !!a.classList && a.classList.contains('ed-input') && a.value.includes(t);
}"""

JS_EDIT_VALUE_IS = r"""(v) => {
  const a = document.activeElement;
  return !!a && !!a.classList && a.classList.contains('ed-input') && a.value === v;
}"""

JS_NOT_EDITING = r"""() => !document.querySelector('.day-editor .ed-block.is-editing')"""

JS_AC_ACTIVE = r"""(kind) => {
  const p = document.querySelector('.popover.ac-pop.ac-' + kind);
  if (!p || !p.isConnected) return null;
  const a = p.querySelector('.ac-item.active .ac-label');
  return a ? a.textContent : '';
}"""

JS_DAY_READY = r"""(title) => Array.from(document.querySelectorAll('.day-page')).some((p) => {
  const t = p.querySelector('.day-title');
  return !!t && t.textContent === title && !!p.querySelector('.day-editor .ed-root .ed-block');
})"""

JS_BLOCK_STATE = r"""(id) => {
  const b = document.querySelector('.day-editor .ed-block[data-id="' + id + '"]');
  if (!b) return null;
  const row = b.querySelector(':scope > .ed-row');
  const lock = row ? row.querySelector('.ed-lock') : null;
  const text = row ? row.querySelector('.ed-text') : null;
  const check = row ? row.querySelector('.ed-check') : null;
  const p = b.parentElement ? b.parentElement.closest('.ed-block') : null;
  return {cls: b.className, text: text ? text.textContent : '', editing: b.classList.contains('is-editing'),
          isPrivate: b.classList.contains('is-private'),
          lockPressed: lock ? lock.getAttribute('aria-pressed') : null,
          lockOpacity: lock ? getComputedStyle(lock).opacity : null,
          lockLabel: lock ? lock.getAttribute('aria-label') : null,
          checked: !!check && check.classList.contains('checked'),
          ariaChecked: check ? check.getAttribute('aria-checked') : null,
          chips: Array.from(row ? row.querySelectorAll('.ed-text .chip') : []).map((c) => ({
            cls: c.className, text: c.textContent.trim(), title: c.getAttribute('title') || ''})),
          parent: p ? p.dataset.id : null};
}"""

JS_DAY_OUTLINE = r"""() => {
  const walk = (container) => Array.from(container.children).filter((e) => e.classList.contains('ed-block')).map((b) => {
    const row = b.querySelector(':scope > .ed-row');
    const t = row ? row.querySelector('.ed-text') : null;
    const kids = b.querySelector(':scope > .ed-children');
    return {id: b.dataset.id, text: t ? t.textContent : '', cls: b.className, children: kids ? walk(kids) : []};
  });
  const root = document.querySelector('.day-editor .ed-root');
  return root ? walk(root) : null;
}"""

JS_RADAR = r"""() => {
  const rowInfo = (r) => ({
    id: r.dataset.id,
    text: (r.querySelector('.radar-text') || {textContent: ''}).textContent,
    done: r.classList.contains('is-done'),
    checked: !!(r.querySelector('.radar-check') || {}).checked,
    due: ((r.querySelector('.chip-due .chip-text') || {textContent: ''}).textContent || '').trim(),
    dueTitle: (r.querySelector('.chip-due') || {title: ''}).title || '',
    wait: ((r.querySelector('.chip-wait') || {textContent: ''}).textContent || '').trim(),
    closedText: ((r.querySelector('.radar-closed') || {textContent: ''}).textContent || '').trim(),
    struck: getComputedStyle(r.querySelector('.radar-text') || r).textDecorationLine.includes('line-through'),
    isPrivate: r.classList.contains('is-private')});
  const asof = document.querySelector('#radar .radar-asof');
  return {
    counts: (document.querySelector('#radar .radar-counts') || {textContent: ''}).textContent,
    openText: (document.querySelector('#radar .radar-counts .radar-open') || {textContent: ''}).textContent,
    lateText: (document.querySelector('#radar .radar-counts .radar-late') || {textContent: ''}).textContent,
    asof: asof && !asof.hidden ? Array.from(asof.querySelectorAll('.tab')).map((b) => ({text: b.textContent, active: b.classList.contains('active')})) : null,
    empty: (document.querySelector('#radar .radar-groups .empty') || {textContent: ''}).textContent,
    groups: Array.from(document.querySelectorAll('#radar .radar-group')).map((g) => ({
      key: (Array.from(g.classList).find((c) => c.startsWith('is-')) || ''),
      title: (g.querySelector('.radar-group-title') || {textContent: ''}).textContent,
      people: Array.from(g.querySelectorAll('.radar-person')).map((p) => ({
        name: (p.querySelector('.radar-person-name') || {textContent: ''}).textContent,
        rows: Array.from((p.nextElementSibling && p.nextElementSibling.classList.contains('radar-list')) ? p.nextElementSibling.querySelectorAll('.radar-row') : []).map(rowInfo)})),
      rows: Array.from(g.querySelectorAll('.radar-row')).map(rowInfo)}))};
}"""

JS_RECORD = r"""() => {
  const sec = (label) => document.querySelector('.rec-body section[aria-label="' + label + '"]');
  const texts = (root, sel) => root ? Array.from(root.querySelectorAll(sel)).map((e) => e.textContent) : [];
  const closed = document.querySelector('.rec-body details.rec-closed');
  const timeline = sec('Timeline');
  return {
    title: (document.querySelector('.rec-title') || {textContent: ''}).textContent,
    sync: (document.querySelector('.rec-sync-text') || {textContent: ''}).textContent,
    openTasks: texts(sec('Open tasks'), '.pg-task .pg-task-text'),
    closedTasks: texts(closed, '.pg-task .pg-task-text'),
    closedMeta: texts(closed, '.pg-task .pg-task-meta'),
    timelineText: timeline ? timeline.textContent : null,
    timelineLines: timeline ? Array.from(timeline.querySelectorAll('.pg-line')).map((l) => ({
      text: (l.querySelector('.pg-line-text') || {textContent: ''}).textContent,
      lock: !!l.querySelector('.pg-lock'),
      nodePrivate: !!(l.closest('.pg-node') && l.closest('.pg-node').classList.contains('is-private'))})) : []};
}"""

JS_RECORD_CHILDREN_OF = r"""(heading) => {
  const nodes = Array.from(document.querySelectorAll('.rec-timeline .pg-node'));
  const own = (n) => { const t = n.querySelector(':scope > .pg-line .pg-line-text'); return t ? t.textContent : ''; };
  const h = nodes.find((n) => own(n).includes(heading));
  if (!h) return null;
  return Array.from(h.querySelectorAll(':scope > ul.pg-outline > .pg-node')).map(own);
}"""

JS_BANNER = r"""() => {
  const b = document.querySelector('.rec-banner');
  if (!b) return null;
  return {text: (b.querySelector('.banner-text') || b).innerText,
          buttons: Array.from(b.querySelectorAll('.banner-actions button')).map((x) => x.textContent),
          role: b.getAttribute('role'), cls: b.className};
}"""

JS_STRIP = r"""() => Array.from(document.querySelectorAll('.coming .coming-list .coming-row')).map((li) => ({
  key: li.dataset.key || '',
  date: (li.querySelector('.coming-date') || {title: ''}).title || '',
  dateShort: (li.querySelector('.coming-date') || {textContent: ''}).textContent,
  label: (li.querySelector('.coming-label') || {textContent: ''}).textContent,
  title: (li.querySelector('.coming-title') || {textContent: ''}).textContent,
  chips: Array.from(li.querySelectorAll('.coming-what .chip-cat')).map((c) => c.textContent.trim()),
  flags: Array.from(li.querySelectorAll('.coming-flag')).map((c) => c.textContent.trim()),
  pastDue: li.classList.contains('past-due'),
  rel: (li.querySelector('.coming-rel') || {textContent: ''}).textContent}))"""

JS_SEARCH_SETUP = r"""() => {
  const input = document.querySelector('.srch-input');
  window.__acc = {lastInput: 0, rendered: 0, armed: false, mo: null};
  input.addEventListener('input', () => { if (window.__acc && window.__acc.armed) window.__acc.lastInput = performance.now(); });
  return true;
}"""

JS_SEARCH_ARM = r"""([day, word]) => {
  const s = window.__acc;
  s.lastInput = 0; s.rendered = 0; s.armed = true;
  performance.clearResourceTimings();
  const results = document.querySelector('.srch-results');
  const input = document.querySelector('.srch-input');
  if (s.mo) s.mo.disconnect();
  s.mo = new MutationObserver(() => {
    if (s.rendered || input.value !== word) return;
    const hit = Array.from(results.querySelectorAll('a.srch-hit')).find((a) => (a.getAttribute('href') || '').startsWith('#/day/' + day));
    if (hit) { s.rendered = performance.now(); s.mo.disconnect(); }
  });
  s.mo.observe(results, {childList: true, subtree: true, characterData: true});
  return true;
}"""

JS_SEARCH_READ = r"""(word) => {
  const s = window.__acc;
  s.armed = false;
  const re = new RegExp('[?&]q=' + word + '(&|$)');
  const list = performance.getEntriesByType('resource').filter((e) => e.name.includes('/api/search?') && re.test(e.name));
  const e = list[list.length - 1];
  return {lastInput: s.lastInput, rendered: s.rendered, requests: list.length,
          req: e ? e.responseEnd - e.requestStart : null, fetchStart: e ? e.startTime : null,
          status: (document.querySelector('.srch-status') || {textContent: ''}).textContent,
          hits: Array.from(document.querySelectorAll('.srch-results a.srch-hit')).map((a) => ({
            href: a.getAttribute('href'), date: (a.querySelector('.srch-hit-date') || {textContent: ''}).textContent,
            text: (a.querySelector('.srch-snippet') || {textContent: ''}).textContent}))};
}"""

JS_SEARCH_HITS = r"""() => Array.from(document.querySelectorAll('.srch-results a.srch-hit')).map((a) => ({
  href: a.getAttribute('href'), date: (a.querySelector('.srch-hit-date') || {textContent: ''}).textContent,
  text: (a.querySelector('.srch-snippet') || {textContent: ''}).textContent}))"""

JS_STOPPED_AFTER_RETRY = r"""() => {
  const s = document.querySelector('.shell-screen');
  if (s && s.textContent.includes('SAM Daybook has stopped')) return 'stopped';
  const m = Array.from(document.querySelectorAll('.modal')).find((x) => x.textContent.includes('Still not saved'));
  return m ? 'still' : null;
}"""

JS_STOPPED = r"""() => {
  const s = document.querySelector('.shell-screen');
  if (s && s.textContent.includes('SAM Daybook has stopped')) return 'stopped';
  const m = Array.from(document.querySelectorAll('.modal')).find((x) => x.textContent.includes('not saved'));
  return m ? 'unsaved' : null;
}"""


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------

class Item:
    def __init__(self, num: int) -> None:
        self.id = num
        self.title = TITLES[num]
        self.status = "FAIL"
        self.numbers: Dict[str, Any] = {}
        self.evidence: List[str] = []
        self.notes: List[str] = []
        self.checks: List[Dict[str, Any]] = []
        self.started = None
        self.finished = None

    def check(self, name: str, ok: Any, detail: Any = "", passed: Any = None) -> bool:
        """Record a check. detail explains a failure and is kept only when the check fails; a passed check
        keeps passed (a short note such as a measured time) or "ok"."""
        ok = bool(ok)
        if ok:
            note: Any = "ok" if passed is None else (passed if isinstance(passed, (int, float)) else str(passed)[:300])
        else:
            note = detail if isinstance(detail, (int, float)) else str(detail)[:2000]
        self.checks.append({"check": name, "ok": ok, "detail": note})
        return ok

    def require(self, name: str, ok: Any, detail: Any = "", passed: Any = None) -> None:
        if not self.check(name, ok, detail, passed):
            raise CheckFailed(f"{name}" + (f" ({str(detail)[:400]})" if str(detail) else ""))

    def note(self, text: str) -> None:
        self.notes.append(text)

    def to_json(self) -> Dict[str, Any]:
        return {"id": self.id, "title": self.title, "status": self.status, "numbers": self.numbers,
                "evidence": self.evidence, "notes": self.notes, "checks": self.checks,
                "started": self.started, "finished": self.finished}


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------

class Run:
    def __init__(self, args: argparse.Namespace, server: Server, ping: Dict[str, Any], settings: Dict[str, Any],
                 boot: Dict[str, Any]) -> None:
        self.args = args
        self.server = server
        self.origin = server.origin
        self.root = Path(args.root)
        self.evidence_dir = Path(args.evidence)
        s = settings["settings"]
        self.vendors_root = Path(s["vendors_root"])
        self.mirror_root = Path(s["mirror_root"])
        self.tracker_setting = Path(s["tracker_path"])
        self.done_statuses = [str(x) for x in (s.get("feed_done_statuses") or [])]
        self.data_dir = Path(settings["profile"]["data_dir"])
        self.logs_dir = Path(settings["profile"]["logs_dir"])
        self.ping_info = ping
        self.profile_name = str(ping.get("profile") or boot.get("profile") or "")
        self.today = dt.date.fromisoformat(boot["today"])
        self.yesterday = self.today - dt.timedelta(days=1)
        self.last_week = self.today - dt.timedelta(days=7)
        self.friday = self.today + dt.timedelta(days=((4 - self.today.weekday()) % 7) or 7)
        self.week_start = self.today - dt.timedelta(days=self.today.weekday())
        self.items: List[Item] = []
        self.prep: Dict[str, Any] = {"status": "not run", "notes": []}
        self.relaunch: Dict[str, Any] = {}
        self.run_notes: List[str] = []
        self.console: List[str] = []
        self.outside: List[str] = []
        self.dialogs: List[str] = []
        self.ops: List[Dict[str, Any]] = []
        self.started = now_text()
        self.t_first_typed: Optional[float] = None
        self.t_last_typed: Optional[float] = None          # time.monotonic() when the last type() call ended
        self.relaunch_wall: Optional[dt.datetime] = None   # naive local time of item 10's relaunch
        self.vendors_before: Optional[List[Dict[str, Any]]] = None
        self.quillstream: Optional[Dict[str, Any]] = None
        self.ids: Dict[str, str] = {}
        self.page = None
        self.context = None
        self.browser = None

    # -- evidence ---------------------------------------------------------------

    def ev_path(self, name: str) -> Path:
        return self.evidence_dir / name

    def save_text(self, it: Optional[Item], name: str, text: str) -> None:
        self.ev_path(name).write_text(text, encoding="utf-8", newline="")
        if it is not None and name not in it.evidence:
            it.evidence.append(name)

    def save_bytes(self, it: Optional[Item], name: str, data: bytes) -> None:
        self.ev_path(name).write_bytes(data)
        if it is not None and name not in it.evidence:
            it.evidence.append(name)

    def save_json(self, it: Optional[Item], name: str, data: Any) -> None:
        self.save_text(it, name, json.dumps(data, indent=2, ensure_ascii=True) + "\n")

    def shot(self, it: Item, name: str, scroll_to: Optional[str] = None) -> None:
        """Screenshot of the window; scroll_to brings that element to the top of its scroll area first."""
        try:
            if scroll_to:
                self.page.evaluate("(s) => { const e = document.querySelector(s); if (e) e.scrollIntoView({block: 'start'}); }",
                                   scroll_to)
            self.page.screenshot(path=str(self.ev_path(name)))
            if name not in it.evidence:
                it.evidence.append(name)
        except Exception as exc:          # a screenshot never decides an item
            it.note(f"screenshot {name} failed: {exc}")

    def write_results(self, finished: Optional[str] = None) -> None:
        data = {
            "script": "scripts/acceptance_run.py",
            "argv": sys.argv[1:],
            "started": self.started,
            "finished": finished,
            "server": {"root": str(self.root), "port": self.server.port, "origin": self.origin,
                       "profile": self.ping_info.get("profile"), "version": self.ping_info.get("version"),
                       "pid": self.ping_info.get("pid"), "vendors_root": str(self.vendors_root),
                       "mirror_root": str(self.mirror_root), "data_dir": str(self.data_dir)},
            "dates": {"today": self.today.isoformat(), "yesterday": self.yesterday.isoformat(),
                      "last_week": self.last_week.isoformat(), "friday": self.friday.isoformat(),
                      "week_start": self.week_start.isoformat()},
            "prep": self.prep,
            "relaunch": self.relaunch,
            "run_notes": self.run_notes,
            "items": [it.to_json() for it in self.items],
            "passed": sum(1 for it in self.items if it.status == "PASS"),
            "failed": sum(1 for it in self.items if it.status != "PASS"),
            "browser_console_errors": self.console[:200],
            "browser_dialogs": self.dialogs,
            "requests_outside_the_app": self.outside[:50],
        }
        self.save_json(None, "results.json", data)

    # -- browser -----------------------------------------------------------------

    def attach(self, page) -> None:
        def on_console(msg):
            if msg.type == "error":
                self.console.append(f"{now_text()} console error: {msg.text[:500]}")

        def on_response(resp):
            req = resp.request
            if req.method == "POST" and "/api/days/" in resp.url and resp.url.endswith("/ops"):
                self.ops.append({"t": time.monotonic(), "wall": time.time(), "url": resp.url,
                                 "post": req.post_data or "", "status": resp.status})

        def on_dialog(dialog):
            self.dialogs.append(f"{now_text()} {dialog.type}: {dialog.message[:200]}")
            try:
                dialog.dismiss()
            except Exception:
                pass

        page.on("console", on_console)
        page.on("pageerror", lambda err: self.console.append(f"{now_text()} page error: {str(err)[:500]}"))
        page.on("response", on_response)
        page.on("dialog", on_dialog)

    def open_app(self) -> None:
        page = self.context.new_page()
        self.attach(page)
        page.goto(self.origin + "/#/today", wait_until="domcontentloaded")
        page.wait_for_function(JS_BOOTED, timeout=30000)
        self.page = page
        self.wait_day(self.today)
        # The checks read the Radar panel grouped by date; show it that way if a setting hides or regroups it.
        if page.evaluate("() => document.getElementById('app').classList.contains('radar-collapsed')"):
            page.keyboard.press("Control+j")
            page.wait_for_function("() => !document.getElementById('app').classList.contains('radar-collapsed')", timeout=5000)
            self.run_notes.append("the Radar panel was collapsed; showed it with Ctrl+J")
        tab = page.locator("#radar .radar-tabs .tab[data-mode='date']")
        tab.wait_for(state="visible", timeout=10000)
        if "active" not in (tab.get_attribute("class") or ""):
            shown = page.locator("#radar .radar-tabs .tab.active").first.inner_text(timeout=5000)
            tab.click()
            page.wait_for_function("() => document.querySelector(\"#radar .radar-tabs .tab[data-mode='date']\").classList.contains('active')",
                                   timeout=5000)
            self.run_notes.append(f"the Radar panel showed {shown}; clicked By date")

    # -- waits ---------------------------------------------------------------------

    def poll(self, fn: Callable[[], Any], timeout: float, what: str, interval: float = 0.1) -> Any:
        """Call fn until it returns something truthy; CheckFailed after timeout seconds."""
        deadline = time.monotonic() + timeout
        while True:
            value = fn()
            if value:
                return value
            if time.monotonic() > deadline:
                raise CheckFailed(f"timed out after {timeout:g} s waiting for {what}")
            if self.page is not None:
                self.page.wait_for_timeout(int(interval * 1000))
            else:
                time.sleep(interval)

    def wait_js(self, script: str, arg: Any = None, timeout_s: float = 10.0, what: str = "") -> Any:
        try:
            return self.page.wait_for_function(script, arg=arg, timeout=int(timeout_s * 1000))
        except Exception as exc:
            if "Timeout" in type(exc).__name__ or "Timeout" in str(exc):
                raise CheckFailed(f"timed out after {timeout_s:g} s waiting for {what or 'the page'}") from None
            raise

    def wait_ops(self, needle: str, since: int, timeout: float = 15.0) -> Dict[str, Any]:
        """The first note save (POST /ops) after index since whose request holds needle."""
        deadline = time.monotonic() + timeout
        while True:
            for entry in self.ops[since:]:
                if needle in entry["post"]:
                    if entry["status"] != 200:
                        raise CheckFailed(f"the save of {needle!r} answered {entry['status']}")
                    return entry
            if time.monotonic() > deadline:
                raise CheckFailed(f"no save of {needle!r} within {timeout:g} s")
            self.page.wait_for_timeout(50)

    def wait_day(self, d: dt.date, timeout: float = 15.0) -> None:
        self.wait_js(JS_DAY_READY, fmt_weekday_date(d), timeout, f"the day view of {fmt_date(d)}")

    # -- API reads -----------------------------------------------------------------

    def day_blocks(self, d: dt.date) -> List[Dict[str, Any]]:
        return self.server.get(f"/api/days/{d.isoformat()}")["blocks"]

    def find_block(self, d: dt.date, pred: Callable[[Dict[str, Any]], bool]) -> Optional[Dict[str, Any]]:
        return next((b for b in self.day_blocks(d) if pred(b)), None)

    def block_by_text(self, d: dt.date, text: str) -> Optional[Dict[str, Any]]:
        return self.find_block(d, lambda b: text in (b.get("body") or ""))

    def sync_vendor(self, cat_id: int) -> Optional[Dict[str, Any]]:
        status = self.server.get("/api/sync/status")
        return next((v for v in status.get("vendors") or [] if int(v.get("category_id")) == int(cat_id)), None)

    def recap_quillstream_notes(self) -> Tuple[Optional[int], Dict[str, Any]]:
        recap = self.server.get("/api/recap", {"start": self.week_start.isoformat(), "end": self.today.isoformat()})
        m = re.search(r"^- Quillstream: (\d+) notes?\.$", recap.get("text") or "", re.M)
        return (int(m.group(1)) if m else None), recap

    def expected_quillstream_notes(self) -> int:
        """Non-private, non-empty blocks tagged Quillstream (own or inherited) from Monday to today."""
        cat_id = self.quillstream["id"]
        n = 0
        d = self.week_start
        while d <= self.today:
            for b in self.day_blocks(d):
                if b.get("eff_private") or not strip_prefix(b.get("body") or "").strip():
                    continue
                if any(int(c["id"]) == int(cat_id) for c in b.get("categories") or []):
                    n += 1
            d += dt.timedelta(days=1)
        return n

    # -- UI actions ----------------------------------------------------------------

    def type(self, text: str) -> None:
        if self.t_first_typed is None:
            self.t_first_typed = time.time()
        self.page.keyboard.type(text, delay=TYPE_DELAY_MS)
        # Playwright holds each key TYPE_DELAY_MS between down and up, so the last character went in that much earlier
        self.t_last_typed = time.monotonic() - TYPE_DELAY_MS / 1000.0

    def edit_state(self) -> Optional[Dict[str, Any]]:
        return self.page.evaluate(JS_EDIT_STATE)

    def nav(self, key: str) -> None:
        self.page.click(f"#nav a.nav-item[data-nav='{key}']")

    def goto_today(self) -> None:
        self.close_overlays()
        self.nav("today")
        self.wait_day(self.today)
        self.wait_js(JS_NOT_EDITING, None, 5, "no block in edit mode")

    def close_overlays(self) -> None:
        """Escape closes an open popover, menu or dialog (a block being edited is left by clicking elsewhere)."""
        for _ in range(3):
            if not self.page.query_selector("#overlays .popover, #overlays .menu, .popover, .modal"):
                return
            self.page.keyboard.press("Escape")
            self.page.wait_for_timeout(50)

    def goto_day_by_picker(self, d: dt.date) -> None:
        """The day header's date picker, as a user picks a date."""
        page = self.page
        page.click(".day-page .day-nav button[aria-label='Go to a date']")
        page.wait_for_selector(".datepicker .dp-grid", timeout=5000)
        iso = d.isoformat()
        for _ in range(24):
            if page.locator(f".datepicker .dp-day[data-iso='{iso}']").count():
                break
            first = page.get_attribute(".datepicker .dp-day", "data-iso") or iso
            label = "Previous month" if iso < first else "Next month"
            page.click(f".datepicker .dp-head button[aria-label='{label}']")
        page.click(f".datepicker .dp-day[data-iso='{iso}']")
        self.wait_day(d)
        self.wait_js(JS_NOT_EDITING, None, 5, "no block in edit mode")

    def edit_row(self, text: str) -> Dict[str, Any]:
        """Click a block's row (right end, clear of chips and links) and go to the end of its text."""
        loc = self.page.locator(".day-editor .ed-row .ed-text", has_text=text).first
        loc.wait_for(state="visible", timeout=10000)
        loc.scroll_into_view_if_needed()
        box = loc.bounding_box()
        self.page.mouse.click(box["x"] + box["width"] - 4, box["y"] + min(box["height"] / 2, 10))
        self.wait_js(JS_EDITING_CONTAINS, text if not text.startswith("@") else text[1:], 5,
                     f"edit mode on the block {text!r}")
        self.page.keyboard.press("Control+End")
        return self.edit_state()

    def edit_empty_day(self) -> Dict[str, Any]:
        """On an empty day: click its one empty block."""
        loc = self.page.locator(".day-editor .ed-root > .ed-block .ed-text").first
        loc.wait_for(state="visible", timeout=10000)
        loc.click()
        self.wait_js("() => { const a = document.activeElement; return !!a && a.classList.contains('ed-input'); }",
                     None, 5, "edit mode on the empty block")
        return self.edit_state()

    def enter_new(self, it: Optional[Item] = None) -> Dict[str, Any]:
        """Enter at the end of the block being edited; returns the new block's edit state."""
        before = self.edit_state()
        if not before:
            raise CheckFailed("no block is being edited")
        self.page.keyboard.press("Enter")
        try:
            self.page.wait_for_function(JS_NEW_EDIT, arg=before["id"], timeout=3000)
        except Exception:
            # An open token list takes Enter for its suggestion; the second Enter starts the block.
            if it is not None:
                it.note("Enter was taken by the token list once; pressed Enter again")
            self.page.keyboard.press("Enter")
            self.wait_js(JS_NEW_EDIT, before["id"], 3, "a new block after Enter")
        return self.edit_state()

    def type_new_block(self, text: str, it: Optional[Item] = None) -> Dict[str, Any]:
        """Enter, then type text; a "[ ] " carried over from a task above is kept or removed as needed."""
        st = self.enter_new(it)
        prefill = st["value"]
        if prefill:
            if text.startswith(prefill):
                text = text[len(prefill):]
            else:
                self.page.keyboard.press("Backspace")        # Backspace at the prefix removes it
                self.wait_js(JS_EDIT_VALUE_IS, "", 3, "the carried-over task prefix to go")
        self.type(text)
        return self.edit_state()

    def new_top_level_after(self, anchor_text: str) -> Dict[str, Any]:
        """A new top-level bullet: Enter at the end of a child block, then Shift+Tab."""
        self.edit_row(anchor_text)
        st = self.enter_new()
        for _ in range(4):
            if st["parent"] is None:
                break
            self.page.keyboard.press("Shift+Tab")
            old = st["parent"]
            self.wait_js(r"""(old) => { const a = document.activeElement; if (!a || !a.classList.contains('ed-input')) return false;
                const b = a.closest('.ed-block'); const p = b.parentElement.closest('.ed-block'); return !p || p.dataset.id !== old; }""",
                         old, 3, "the block to move out one level")
            st = self.edit_state()
        if st["value"]:
            self.page.keyboard.press("Backspace")
            self.wait_js(JS_EDIT_VALUE_IS, "", 3, "an empty block")
            st = self.edit_state()
        return st

    def escape_and_wait_save(self, needle: str, since: int, timeout: float = 15.0) -> Dict[str, Any]:
        self.page.keyboard.press("Escape")
        save = self.wait_ops(needle, since, timeout)
        self.wait_js(JS_NOT_EDITING, None, 5, "the block to leave edit mode")
        return save

    def ac_active(self, kind: str, want: str, timeout: float = 4.0) -> str:
        """Wait for the token list of kind (category, wait, due) to highlight want; returns what it shows."""
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            last = self.page.evaluate(JS_AC_ACTIVE, kind)
            if last == want:
                return last
            self.page.wait_for_timeout(50)
        return last if last is not None else "(no list open)"

    def open_record(self, name: str = "Quillstream") -> None:
        """Library, then the vendor's row, as a user opens a record."""
        self.close_overlays()
        self.nav("library")
        link = self.page.locator(".lib-row a.lib-name", has_text=name).first
        link.wait_for(state="visible", timeout=10000)
        link.click()
        self.wait_js(r"""(n) => { const t = document.querySelector('.rec-title'); return !!t && t.textContent.includes(n)
            && !!document.querySelector('.rec-body section[aria-label="Timeline"]'); }""", name, 10, f"the {name} record")

    def radar(self) -> Dict[str, Any]:
        return self.page.evaluate(JS_RADAR)

    def radar_rows(self) -> List[Dict[str, Any]]:
        return [r for g in self.radar()["groups"] for r in g["rows"]]

    def radar_texts(self) -> List[str]:
        return [r["text"] for r in self.radar_rows()]

    # -- the run -------------------------------------------------------------------

    def execute(self) -> int:
        from playwright.sync_api import sync_playwright

        self.evidence_dir.mkdir(parents=True, exist_ok=True)
        self.write_results()
        with sync_playwright() as p:
            self.browser = p.chromium.launch(channel="msedge", headless=True)
            try:
                self.context = self.browser.new_context(viewport=VIEWPORT, locale="en-US")
                self.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=self.origin)
                origin = self.origin
                self.context.on("request", lambda r: None if r.url.startswith((origin, "data:", "about:", "blob:"))
                                else self.outside.append(r.url))
                try:
                    self.open_app()
                    cats = self.server.get("/api/categories")["items"]
                    self.quillstream = next((c for c in cats if c["name"] == "Quillstream"), None)
                except Exception as exc:
                    self.run_notes.append(f"the app did not open in headless Edge: {type(exc).__name__}: {str(exc)[:500]}")
                    for num in range(2, 11):
                        it = Item(num)
                        it.note("not run: " + self.run_notes[-1])
                        self.items.append(it)
                        print(f"FAIL  item {num:>2}  not run: the app did not open", flush=True)
                else:
                    for num in range(2, 11):
                        self.run_item(num)
                        if num in (8, 9, 10):
                            self.recheck_private(num)
            finally:
                try:
                    self.browser.close()
                except Exception:
                    pass
        finished = now_text()
        self.write_results(finished)
        print()
        failed = [it.id for it in self.items if it.status != "PASS"]
        print(f"{len(self.items) - len(failed)} of {len(self.items)} items passed"
              + (f"; failed: {', '.join(map(str, failed))}" if failed else "") + f". Evidence: {self.evidence_dir}")
        return 1 if failed else 0

    def run_item(self, num: int) -> None:
        it = Item(num)
        self.items.append(it)
        it.started = now_text()
        fn = getattr(self, f"item{num}")
        try:
            if num == 2:
                self.before_listing(it)
                self.do_prep()
            fn(it)
            it.status = "PASS" if all(c["ok"] for c in it.checks) else "FAIL"
        except CheckFailed as exc:
            it.status = "FAIL"
            it.note(f"stopped: {exc}")
        except Exception as exc:
            it.status = "FAIL"
            it.note(f"error: {type(exc).__name__}: {str(exc)[:800]}")
            it.note(traceback.format_exc()[-2000:])
        if it.status != "PASS" and self.page is not None:
            self.shot(it, f"item{num:02d}.png" if f"item{num:02d}.png" not in it.evidence else f"item{num:02d}_failed.png")
        it.finished = now_text()
        self.write_results()
        print(f"{it.status}  item {num:>2}  {self.summary(it)}", flush=True)
        if it.status != "PASS":
            for c in it.checks:
                if not c["ok"]:
                    print(f"        failed check: {c['check']}: {str(c['detail'])[:300]}")
            for n in it.notes[:3]:
                print(f"        note: {n.splitlines()[0][:300]}")

    def item_by_id(self, num: int) -> Optional[Item]:
        return next((it for it in self.items if it.id == num), None)

    def recheck_private(self, after: int) -> None:
        """Item 4 again after items 8 and 9 rewrite Quillstream_Notes.md and after item 10's relaunch reconciles it:
        neither the notes file nor any other file under the Vendors root holds the private bullet's text.
        The checks are added to item 4; a failed one fails item 4."""
        it = self.item_by_id(4)
        if it is None:
            return
        stage = f"after item {after}"
        try:
            if not self.ids.get("private"):
                it.check(f"{stage}: re-check the Vendors tree for the private bullet", False,
                         "item 4 did not save its private bullet, so there is nothing to re-check")
            else:
                if after == 10:
                    self.wait_reconcile_after_relaunch(it, stage)
                notes = self.notes_path()
                text = read_text(notes)
                hits, files = find_in_tree(self.vendors_root, PRIVATE_NEEDLES)
                found = [n for n in PRIVATE_NEEDLES if text and n.lower() in text.lower()]
                it.numbers[f"recheck_{after}_files_read"] = files
                it.check(f"{stage}: Quillstream_Notes.md holds neither '60k' nor 'budget ceiling'",
                         text is not None and not found,
                         "the file is missing or unreadable" if text is None else f"it holds {found}",
                         passed=f"{len(text or '')} characters read")
                it.check(f"{stage}: no file under the Vendors root holds '60k' or 'budget ceiling'", not hits, hits,
                         passed=f"{files} files read")
                rechecks = it.numbers.setdefault("rechecks", [])
                rechecks.append({"after_item": after, "at": now_text(), "notes_file_chars": len(text or ""),
                                 "vendors_files_read": files, "hits": hits})
                if hits or found:
                    self.save_text(it, f"item04_recheck_after_item{after:02d}_Quillstream_Notes.md", text or "(missing)\n")
        except Exception as exc:
            it.check(f"{stage}: re-check the Vendors tree for the private bullet", False, f"{type(exc).__name__}: {exc}")
        failed = [c for c in it.checks if not c["ok"] and c["check"].startswith(stage + ":")]
        if failed and it.status == "PASS":
            it.status = "FAIL"
        self.write_results()
        print(f"{'FAIL' if failed else 'PASS'}  item  4  re-check {stage}: "
              + ("; ".join(f"{c['check']}: {str(c['detail'])[:200]}" for c in failed) if failed
                 else "the private bullet is in no file under the Vendors root"), flush=True)

    def wait_reconcile_after_relaunch(self, it: Item, stage: str) -> None:
        """Wait until the relaunched app has synced Quillstream (a sync event after the relaunch: its startup
        reconcile), so the re-check reads the file after the app had its chance to rewrite it."""
        since = self.relaunch_wall
        if since is None or not self.server.ping():
            it.check(f"{stage}: the relaunched app answers and has a relaunch time", False,
                     {"relaunch": wall_text(since.timestamp()) if since else None, "answers": bool(self.server.ping())})
            return
        cat_id = int(self.quillstream["id"])

        def event():
            for e in self.server.get("/api/sync/status").get("events") or []:
                at = local_naive(e.get("at"))
                if e.get("category_id") is not None and int(e["category_id"]) == cat_id and at and at >= since:
                    return e
            return None
        deadline = time.monotonic() + RECONCILE_WAIT_S
        seen = None
        while time.monotonic() < deadline:
            seen = event()
            if seen:
                break
            time.sleep(0.5)
        it.numbers["recheck_10_reconcile_event"] = seen
        it.check(f"{stage}: the relaunched app synced Quillstream (a sync event after the relaunch)", seen,
                 f"no Quillstream sync event after {since.isoformat(timespec='seconds')} within {RECONCILE_WAIT_S:g} s",
                 passed=f"{seen['action']} {seen['result']} at {seen['at']}" if seen else None)

    def summary(self, it: Item) -> str:
        n = it.numbers
        parts = {
            2: lambda: f"file holds the 3 bullets {n.get('file_seconds_after_last_key')} s after the last keystroke "
                       f"({n.get('file_seconds_after_save')} s after the save); Vendors tree: {n.get('added_files')} added, "
                       f"{n.get('other_changes')} other changes, {n.get('other_changes_after_settle')} after a "
                       f"{n.get('settle_seconds')} s settle",
            3: lambda: f"radar showed it {n.get('radar_seconds')} s after the save; closed in the file "
                       f"{n.get('closed_in_file_seconds')} s after the check-off",
            4: lambda: f"mirror day file {n.get('mirror_day_seconds')} s, library file {n.get('mirror_library_seconds')} s; "
                       f"vendor file without 60k for {n.get('vendor_file_watched_seconds')} s ({n.get('vendor_file_reads')} reads)",
            5: lambda: f"as of {n.get('as_of')}: header {n.get('as_of_open_text')!r} (expected {n.get('as_of_expected_open')} "
                       f"open), {n.get('as_of_open_rows')} open rows, {n.get('as_of_closed_rows')} under Closed that day; "
                       f"now: {n.get('now_rows')} rows; mirror file rewritten {n.get('mirror_rewritten_seconds')} s "
                       f"after the check-off",
            6: lambda: f"keystroke to result median {n.get('keystroke_to_result_ms_median')} ms, max "
                       f"{n.get('keystroke_to_result_ms_max')} ms (input debounce {n.get('input_debounce_ms')} ms included); "
                       f"request median {n.get('request_ms_median')} ms, max {n.get('request_ms_max')} ms",
            7: lambda: f"{n.get('tracker_items_expected')} tracker dates expected, {n.get('tracker_items_matched')} shown; "
                       f"hash and mtime unchanged: {n.get('tracker_unchanged')}",
            8: lambda: f"{n.get('copied_chars')} chars copied, em dashes {n.get('em_dashes_in_copy')}; closed task line "
                       f"{n.get('recap_closed_line')!r}; Quillstream notes {n.get('quillstream_notes_before')} -> "
                       f"{n.get('quillstream_notes_after')}",
            9: lambda: f"paused {n.get('paused_api_seconds')} s (API), banner {n.get('banner_seconds')} s after the save; "
                       f"overwrite restored: {n.get('overwrite_restored')}; file is the app's version: planned "
                       f"{n.get('planned_after_overwrite')!r}, logged hash matches {n.get('logged_hash_matches')}",
            10: lambda: f"port closed {n.get('quit_port_closed_seconds')} s after Quit; API back {n.get('relaunch_api_seconds')} s "
                        f"after relaunch; backup {n.get('backup_size')} bytes, integrity {n.get('backup_integrity')}; "
                        f"titles {n.get('title_before')!r}, {n.get('title_stopped')!r}, {n.get('title_after')!r}",
        }
        try:
            return parts[it.id]()
        except Exception:
            return ""

    # -- item 2 before-listing and prep -----------------------------------------------

    def before_listing(self, it: Item) -> None:
        self.vendors_before = list_tree(self.vendors_root)
        self.save_json(it, "item02_vendors_before.json", {"vendors_root": str(self.vendors_root), "taken": now_text(),
                                                          "entries": self.vendors_before})
        it.numbers["entries_before"] = len(self.vendors_before)

    def do_prep(self) -> None:
        """Oct 28: the Glasswing note. Nov 3: ## Standup with two open tasks, a bullet, and a task typed done
        ("[x] "), which the app closes on Nov 3, the day of its note. (For a run on Nov 4.)"""
        notes = self.prep["notes"]
        self.prep["started"] = now_text()
        try:
            # last week's note
            self.goto_today()
            self.goto_day_by_picker(self.last_week)
            existing = self.block_by_text(self.last_week, GLASSWING_NOTE)
            if existing:
                notes.append(f"{self.last_week} already holds the Glasswing note; not typed again")
            else:
                blocks = self.day_blocks(self.last_week)
                if blocks:
                    last = sorted(blocks, key=lambda b: (b["parent_id"] is not None, b["position"]))[-1]
                    self.new_top_level_after(strip_prefix(last["body"])[:30])
                else:
                    self.edit_empty_day()
                since = len(self.ops)
                self.type(GLASSWING_NOTE)
                self.escape_and_wait_save("Glasswing notice came in", since)
            b = self.block_by_text(self.last_week, GLASSWING_NOTE)
            if not b:
                raise CheckFailed("the Oct 28 note is not on the server")
            self.ids["glasswing"] = b["id"]
            notes.append(f"typed on {self.last_week}: {GLASSWING_NOTE!r} (untagged: {not b['categories']})")

            # yesterday's standup
            self.goto_day_by_picker(self.yesterday)
            if self.block_by_text(self.yesterday, SEB_KASK):
                notes.append(f"{self.yesterday} already holds the Standup; not typed again")
            else:
                if self.day_blocks(self.yesterday):
                    raise CheckFailed(f"{self.yesterday} already has other notes")
                self.edit_empty_day()
                self.type(STANDUP)
                since = len(self.ops)
                for text in STANDUP_KIDS:
                    self.type_new_block(text)
                self.escape_and_wait_save(STANDUP_KIDS[-1], since)
            blocks = self.day_blocks(self.yesterday)
            head = next((b for b in blocks if b["body"] == STANDUP), None)
            if not head:
                raise CheckFailed("the Standup heading is not on the server")
            kids = sorted((b for b in blocks if b["parent_id"] == head["id"]), key=lambda b: b["position"])
            if [k["body"] for k in kids] != STANDUP_KIDS:
                raise CheckFailed(f"the Standup children are {[k['body'] for k in kids]}")
            self.ids["standup"] = head["id"]
            self.ids["seat"] = kids[0]["id"]
            self.ids["po"] = kids[1]["id"]
            self.ids["closed_y"] = kids[3]["id"]
            notes.append(f"typed on {self.yesterday}: {STANDUP} with {len(kids)} indented children; the last one, "
                         f"typed done, is {kids[3]['task']['status'] if kids[3].get('task') else 'not a task'}, "
                         f"closed on {(kids[3].get('task') or {}).get('closed_on')}")
            self.prep["status"] = "done"
        except Exception as exc:
            self.prep["status"] = "failed"
            notes.append(f"{type(exc).__name__}: {str(exc)[:600]}")
        self.prep["finished"] = now_text()
        print(f"PREP  {self.prep['status']}: " + "; ".join(n.splitlines()[0][:160] for n in notes), flush=True)
        try:
            self.goto_today()
        except Exception as exc:
            notes.append(f"back to Today failed: {exc}")

    # -- item 2 ---------------------------------------------------------------------

    def notes_path(self) -> Path:
        folder = Path(self.quillstream["folder_path"])
        if not is_inside(folder, self.vendors_root, allow_same=False):
            raise CheckFailed(f"the Quillstream folder {folder} is not inside the Vendors root")
        never = paths_never_touch(self.args.real_db)
        if never_touch_hit(folder, never):
            raise CheckFailed(f"the Quillstream folder {folder} touches the never-touch list")
        real = real_path(folder)
        if not is_inside(real, real_path(self.root), allow_same=False) or never_touch_hit(real, never):
            raise CheckFailed(f"the Quillstream folder {folder} leads to {real}, outside --root or into the never-touch list")
        return folder / "Quillstream_Notes.md"

    def tree_checks(self, it: Item, ch: Dict[str, Any], rel_notes: str, prefix: str) -> None:
        """Item 2's checks on one after-listing of the Vendors tree (tree_changes against the before-listing)."""
        it.check(prefix + "the only new entry is Quillstream\\Quillstream_Notes.md", ch["added"] == [rel_notes], ch["added"])
        it.check(prefix + "nothing was removed", not ch["removed"], ch["removed"])
        it.check(prefix + "no other file changed (size, modified time, file id)", not ch["changed_files"], ch["changed_files"])
        it.check(prefix + "no folder changed except Quillstream's modified time (a file was added in it)",
                 not ch["other_dirs"], ch["other_dirs"])
        it.check(prefix + "nothing at the Vendors root changed (no entry added, removed or renamed there; the root "
                 "folder itself unchanged)", not ch["at_root"], ch["at_root"])

    def other_vendor_notes(self, it: Item, prefix: str) -> Dict[str, List[str]]:
        others: Dict[str, List[str]] = {}
        for name in ("Kestrelware", "Mossgate (Talmere)"):
            folder = self.vendors_root / name
            found = sorted(p.name for p in folder.glob("*_Notes.md")) if folder.is_dir() else ["(folder missing)"]
            others[name] = found
            it.check(prefix + f"{name} has no notes file", folder.is_dir() and not found, found)
        return others

    def item2(self, it: Item) -> None:
        page = self.page
        it.require("Quillstream is a vendor category", self.quillstream and self.quillstream["kind"] == "vendor", self.quillstream)
        notes = self.notes_path()
        it.require("Quillstream_Notes.md does not exist before typing", not notes.exists(), notes)

        self.goto_today()
        if self.day_blocks(self.today):
            first_top = sorted((b for b in self.day_blocks(self.today) if not b["parent_id"]), key=lambda b: b["position"])[-1]
            it.note("today already had notes; the heading goes after them")
            self.new_top_level_after(strip_prefix(first_top["body"])[:30])
        else:
            self.edit_empty_day()
        self.type(HEADING)
        offered = self.ac_active("category", "Quillstream")
        it.check("typing @Quillstream opens the tag list with Quillstream highlighted", offered == "Quillstream", offered)
        head = self.edit_state()
        since = len(self.ops)
        st = self.enter_new(it)
        it.require("Enter at the end of the heading starts an indented child", st["parent"] == head["id"], st)
        self.type(BULLETS[0])
        for text in BULLETS[1:]:
            st = self.type_new_block(text, it)
            it.require(f"{text!r} is indented under the heading", st["parent"] == head["id"], st)
        t_last_key = self.t_last_typed            # the last keystroke of the third bullet
        save = self.escape_and_wait_save(BULLETS[2], since)
        t_save = save["t"]
        blocks = self.day_blocks(self.today)
        heading = next((b for b in blocks if b["body"] == HEADING), None)
        it.require("the heading is saved as typed", heading, [b["body"] for b in blocks])
        self.ids["heading"] = heading["id"]
        it.require("the heading carries the Quillstream tag",
                   any(int(c["id"]) == int(self.quillstream["id"]) and not c["inherited"] for c in heading["categories"]),
                   heading["categories"])
        kids = sorted((b for b in blocks if b["parent_id"] == heading["id"]), key=lambda b: b["position"])
        it.require("the three bullets are saved under the heading in order", [k["body"] for k in kids] == BULLETS,
                   [k["body"] for k in kids])
        it.check("the bullets inherit Quillstream",
                 all(any(int(c["id"]) == int(self.quillstream["id"]) for c in k["categories"]) for k in kids),
                 [k["categories"] for k in kids])

        # the notes file, polled every 100 ms
        def holds_all() -> Optional[str]:
            text = read_text(notes)
            return text if text and all(b in text for b in BULLETS) else None
        deadline = t_save + 40
        text = None
        while time.monotonic() < deadline:
            text = holds_all()
            if text:
                break
            time.sleep(0.1)
        t_file = time.monotonic()
        secs = t_file - t_save
        secs_key = t_file - t_last_key
        it.require("Quillstream_Notes.md holds the three bullets", text, "not within 40 s of the save")
        mtime_secs = os.stat(notes).st_mtime_ns / 1e9 - save["wall"]
        it.numbers["file_seconds_after_last_key"] = r1(secs_key)
        it.numbers["file_seconds_after_save"] = r1(secs)
        it.numbers["save_seconds_after_last_key"] = r2(t_save - t_last_key)
        it.numbers["file_mtime_seconds_after_save"] = r1(mtime_secs)
        it.check(f"the file holds them within about 10 s of the last keystroke (limit {LIMIT_ITEM2_FILE_S:g} s)",
                 secs_key <= LIMIT_ITEM2_FILE_S,
                 f"{secs_key:.1f} s after the last keystroke ({secs:.1f} s after the save)", passed=f"{secs_key:.1f} s")
        lines = text.splitlines()
        head_line = next((i for i, l in enumerate(lines) if l.startswith("- **Quillstream renewal")), None)
        it.check("the file shows the heading", head_line is not None, "no line starts with '- **Quillstream renewal'")
        if head_line is not None:
            kid_lines = lines[head_line + 1:head_line + 4]
            it.check("the file shows the three bullets indented under the heading",
                     kid_lines == [f"  - {b}" for b in BULLETS], kid_lines)
        self.save_text(it, "item02_Quillstream_Notes.md", text)

        # the Vendors tree right after, then again after a settle (a late stray file shows in the second)
        rel_notes = os.path.relpath(str(notes), str(self.vendors_root))
        after = list_tree(self.vendors_root)
        t_after = time.monotonic()
        self.save_json(it, "item02_vendors_after.json", {"vendors_root": str(self.vendors_root), "taken": now_text(),
                                                         "entries": after})
        first = tree_changes(self.vendors_before, after, rel_notes)
        it.numbers["entries_after"] = len(after)
        it.numbers["added_files"] = len(first["added"])
        it.numbers["other_changes"] = first["other_changes"]
        self.tree_checks(it, first, rel_notes, "")
        others = self.other_vendor_notes(it, "")
        time.sleep(max(0.0, ITEM2_SETTLE_S - (time.monotonic() - t_after)))
        settled = list_tree(self.vendors_root)
        settle_s = time.monotonic() - t_after
        self.save_json(it, "item02_vendors_after_settle.json", {"vendors_root": str(self.vendors_root), "taken": now_text(),
                                                                "seconds_after_first_listing": r1(settle_s),
                                                                "entries": settled})
        second = tree_changes(self.vendors_before, settled, rel_notes)
        between = diff_trees(after, settled)
        it.numbers["settle_seconds"] = r1(settle_s)
        it.numbers["entries_after_settle"] = len(settled)
        it.numbers["other_changes_after_settle"] = second["other_changes"]
        prefix = f"after a {settle_s:.0f} s settle: "
        self.tree_checks(it, second, rel_notes, prefix)
        it.check(prefix + "the tree is exactly as in the first listing after the write (no late file, no late change)",
                 not (between["added"] or between["removed"] or between["changed"]), between)
        others_settled = self.other_vendor_notes(it, prefix)
        parent_rel = os.path.dirname(rel_notes)
        lines_out = [f"Vendors tree: {self.vendors_root}",
                     f"Before: {len(self.vendors_before)} entries. After: {len(after)} entries. "
                     f"After a {settle_s:.1f} s settle: {len(settled)} entries.", ""]
        for title, ch in (("Right after the file held the bullets", first), (f"After a {settle_s:.1f} s settle", second)):
            diff = ch["diff"]
            lines_out += [f"{title}, compared with before:", "Added:"]
            lines_out += [f"  {e['path']} ({e['type']}, {e['size']} bytes)" for e in diff["added"]] or ["  none"]
            lines_out += ["Removed:"] + ([f"  {e['path']}" for e in diff["removed"]] or ["  none"])
            lines_out += ["Changed:"] + ([f"  {c['path']} ({c['type']}): {', '.join(c['changed'])} "
                                          f"{json.dumps(c['before'])} -> {json.dumps(c['after'])}" for c in diff["changed"]]
                                         or ["  none"])
            lines_out.append("")
        lines_out += [f"Between the two listings: {len(between['added'])} added, {len(between['removed'])} removed, "
                      f"{len(between['changed'])} changed.", "",
                      f"Expected: {rel_notes} added; folder {parent_rel} gets a newer modified time because a file "
                      "was created in it; nothing else changes, nothing at the root, and nothing more after the settle.",
                      f"Notes files in Kestrelware: {others['Kestrelware'] or 'none'}; in Mossgate (Talmere): "
                      f"{others['Mossgate (Talmere)'] or 'none'}. After the settle: Kestrelware {others_settled['Kestrelware'] or 'none'}; "
                      f"Mossgate (Talmere) {others_settled['Mossgate (Talmere)'] or 'none'}."]
        self.save_text(it, "item02_diff.txt", "\n".join(lines_out) + "\n")

        # the record page
        self.open_record()
        self.poll(lambda: page.evaluate(JS_RECORD_CHILDREN_OF, "Quillstream renewal"), 10, "the heading on the record")
        kids_shown = page.evaluate(JS_RECORD_CHILDREN_OF, "Quillstream renewal")
        it.check("the Quillstream record shows the three bullets under the heading",
                 kids_shown is not None and all(any(b in k for k in kids_shown) for b in BULLETS), kids_shown)
        self.shot(it, "item02.png", scroll_to=".rec-body section[aria-label='Timeline']")

    # -- item 3 ---------------------------------------------------------------------

    def item3(self, it: Item) -> None:
        page = self.page
        heading_id = self.ids.get("heading")
        it.require("item 2's heading exists", heading_id, "")
        notes = self.notes_path()
        self.goto_today()
        self.edit_row(BULLETS[2])
        st = self.enter_new(it)
        it.require("the new block is indented under the Quillstream heading", st["parent"] == heading_id, st)
        self.type("[ ] send revised form due:fri")
        offered = self.ac_active("due", fmt_short(self.friday))
        it.numbers["due_picker_offered"] = offered
        it.check(f"the due: picker highlights {fmt_short(self.friday)} for due:fri", offered == fmt_short(self.friday), offered)
        self.type(" wait:Caleb")
        person = self.ac_active("wait", "Caleb Nwosu")
        it.require("the wait: list highlights Caleb Nwosu", person == "Caleb Nwosu", person)
        page.keyboard.press("Enter")
        self.wait_js(JS_EDITING_CONTAINS, "wait:[Caleb Nwosu]", 3, "wait:[Caleb Nwosu] in the text")
        typed = self.edit_state()["value"]
        it.numbers["typed_text"] = typed
        it.check("the text typed is the item's text", typed.rstrip() == TASK_TYPED, typed)
        since = len(self.ops)
        save = self.escape_and_wait_save("send revised form", since)
        t_save = save["t"]
        task = self.block_by_text(self.today, TASK_TEXT)
        it.require("the task is saved", task, "")
        self.ids["task"] = task["id"]
        body = task["body"]
        it.numbers["saved_body"] = body
        it.check(f"after blur the body holds due:{self.friday.isoformat()}",
                 f"due:{self.friday.isoformat()}" in body and "due:fri" not in body, body)
        it.check("the body holds wait:[Caleb Nwosu]", "wait:[Caleb Nwosu]" in body, body)
        it.check("the task is indented under the heading", task["parent_id"] == heading_id, task["parent_id"])
        it.check("the task is open with the right due date and person",
                 task["task"] and task["task"]["status"] == "open" and task["task"]["due"] == self.friday.isoformat()
                 and task["task"]["waiting_name"] == "Caleb Nwosu", task["task"])
        rendered = self.poll(lambda: (lambda s: s if s and any(c["text"] == fmt_short(self.friday) for c in s["chips"]) else None)(
            page.evaluate(JS_BLOCK_STATE, task["id"])), 8, "the due chip in the note")
        it.check("the note shows the chips Fri, Nov 6 and Waiting on Caleb Nwosu",
                 any(c["text"] == fmt_short(self.friday) for c in rendered["chips"])
                 and any(c["text"] == "Waiting on Caleb Nwosu" for c in rendered["chips"]), rendered["chips"])

        def waiting_row():
            r = self.radar()
            for g in r["groups"]:
                if g["key"] != "is-waiting":
                    continue
                for person_group in g["people"]:
                    if person_group["name"] == "Caleb Nwosu":
                        for row in person_group["rows"]:
                            if TASK_TEXT in row["text"]:
                                return row
            return None
        row = self.poll(waiting_row, 10, "the task under Waiting on, Caleb Nwosu, in the radar")
        it.numbers["radar_seconds"] = r1(time.monotonic() - t_save)
        it.numbers["radar_due_chip"] = row["due"]
        it.check(f"the radar row shows {fmt_short(self.friday)}", row["due"] == fmt_short(self.friday)
                 and fmt_date(self.friday) in row["dueTitle"], row)
        other_groups = [g["key"] for g in self.radar()["groups"] if g["key"] != "is-waiting"
                        and any(TASK_TEXT in r["text"] for r in g["rows"])]
        it.check("the task shows only under Waiting on", not other_groups, other_groups)
        self.shot(it, "item03_radar.png")

        # the notes file lists it as open first
        def open_in_file():
            text = read_text(notes)
            lines = section(text, "Open tasks") if text else None
            return text if lines and any(TASK_TEXT in l and f"due {fmt_date(self.friday)}" in l and "waiting on Caleb Nwosu" in l
                                         for l in lines) else None
        self.poll(open_in_file, 40, "the open task in Quillstream_Notes.md", interval=0.2)
        it.numbers["open_in_file_seconds"] = r1(time.monotonic() - t_save)

        # check it in the panel
        since = len(self.ops)
        box = page.locator("#radar .radar-group.is-waiting .radar-row", has=page.locator(".radar-text", has_text=TASK_TEXT)).first
        box.locator(".radar-check").click()
        done_save = self.wait_ops("[x] send revised form", since)
        t_done = done_save["t"]
        state = self.poll(lambda: (lambda s: s if s and s["checked"] else None)(page.evaluate(JS_BLOCK_STATE, task["id"])),
                          5, "the box checked in the note")
        it.check("checking it in the panel checks it in the note", state["checked"] and "status-done" in state["cls"], state)
        stored = self.block_by_text(self.today, TASK_TEXT)
        it.check("the saved body is checked ([x])", stored["body"].startswith("[x] "), stored["body"])
        it.check("the task is done, closed today",
                 stored["task"]["status"] == "done" and stored["task"]["closed_on"] == self.today.isoformat(), stored["task"])
        self.poll(lambda: TASK_TEXT not in " ".join(self.radar_texts()), 8, "the task to leave the radar")

        def closed_in_file():
            text = read_text(notes)
            if not text:
                return None
            closed = section(text, "Closed tasks") or []
            opened = section(text, "Open tasks") or []
            ok = any(l.startswith("- [x] ") and TASK_TEXT in l and f"closed {fmt_date(self.today)}" in l for l in closed)
            return text if ok and not any(TASK_TEXT in l for l in opened) else None
        text = self.poll(closed_in_file, 40, "the task in the closed section of Quillstream_Notes.md", interval=0.1)
        secs = time.monotonic() - t_done
        it.numbers["closed_in_file_seconds"] = r1(secs)
        it.check(f"the notes file moves it to Closed within about 10 to 15 s (limit {LIMIT_ITEM3_FILE_S:g} s)",
                 secs <= LIMIT_ITEM3_FILE_S, r1(secs))
        self.save_text(it, "item03_Quillstream_Notes.md", text)

        self.open_record()
        rec = page.evaluate(JS_RECORD)
        it.check("the record lists it under Closed", any(TASK_TEXT in t for t in rec["closedTasks"]), rec["closedTasks"])
        it.check("the record does not list it under Open tasks", not any(TASK_TEXT in t for t in rec["openTasks"]), rec["openTasks"])
        page.click(".rec-body details.rec-closed > summary")
        page.wait_for_function("() => document.querySelector('.rec-body details.rec-closed').open", timeout=3000)
        self.shot(it, "item03.png", scroll_to=".rec-body details.rec-closed")

    # -- item 4 ---------------------------------------------------------------------

    def item4(self, it: Item) -> None:
        page = self.page
        it.require("item 2's bullets exist", self.ids.get("heading"), "")
        notes = self.notes_path()
        self.goto_today()
        st = self.new_top_level_after(BULLETS[2])
        it.require("a new top-level block that is not private yet", st["parent"] is None and not st["private"], st)
        since = len(self.ops)
        self.type(PRIVATE_NOTE)
        page.keyboard.press("Control+Shift+P")
        self.wait_js("() => { const a = document.activeElement; return !!a && a.closest('.ed-block').classList.contains('is-private'); }",
                     None, 3, "the block to turn private")
        it.note("typed the bullet, then pressed Ctrl+Shift+P while still in it, then Escape")
        save = self.escape_and_wait_save("budget ceiling is 60k", since)
        t_save = save["t"]
        op = None
        try:
            for o in json.loads(save["post"]).get("ops") or []:
                if "60k" in ((o.get("block") or {}).get("body") or ""):
                    op = o
        except ValueError:
            pass
        it.check("the save that carried the text sent it private", op and op["block"]["private"] is True, op)
        b = self.block_by_text(self.today, "budget ceiling is 60k")
        it.require("the private bullet is saved", b, "")
        self.ids["private"] = b["id"]
        it.check("saved as typed, top level, private",
                 b["body"] == PRIVATE_NOTE and b["parent_id"] is None and b["private"] is True and b["eff_private"] is True, b)
        it.check("tagged to Quillstream", any(int(c["id"]) == int(self.quillstream["id"]) for c in b["categories"]), b["categories"])

        def locked():          # the lock fades in (CSS transition), so wait for it to be fully shown
            s = page.evaluate(JS_BLOCK_STATE, b["id"])
            return s if s and s["isPrivate"] and s["lockPressed"] == "true" and s["lockOpacity"] == "1" else None
        try:
            state = self.poll(locked, 3, "the lock on the private block")
        except CheckFailed:
            state = page.evaluate(JS_BLOCK_STATE, b["id"])
        it.check("the day view shows it with a lock", state and state["isPrivate"] and state["lockPressed"] == "true"
                 and state["lockOpacity"] == "1", state)
        self.shot(it, "item04.png")

        day_file = self.mirror_root / "Daily" / self.today.strftime("%Y-%m") / f"{self.today.isoformat()}.md"
        lib_file = self.mirror_root / "Library" / "Vendors" / "Quillstream.md"

        def marked(path: Path) -> bool:
            text = read_text(path)
            return bool(text) and any("budget ceiling is 60k" in l and "(private)" in l for l in text.splitlines())
        reads = 0
        seen_day = seen_lib = None
        while True:
            vendor_text = read_text(notes)
            reads += 1
            if vendor_text is not None and "60k" in vendor_text:
                self.save_text(it, "item04_Quillstream_Notes.md", vendor_text)
                it.require("Quillstream_Notes.md never holds 60k", False, f"found {time.monotonic() - t_save:.1f} s after the save")
            elapsed = time.monotonic() - t_save
            if seen_day is None and marked(day_file):
                seen_day = elapsed
            if seen_lib is None and marked(lib_file):
                seen_lib = elapsed
            if elapsed >= PRIVATE_WATCH_S and seen_day is not None and seen_lib is not None:
                break
            if elapsed > 45:
                break
            time.sleep(0.25)
        it.numbers["mirror_day_seconds"] = r1(seen_day)
        it.numbers["mirror_library_seconds"] = r1(seen_lib)
        it.numbers["vendor_file_watched_seconds"] = r1(time.monotonic() - t_save)
        it.numbers["vendor_file_reads"] = reads
        it.check("the mirror day file holds it, marked (private)", seen_day is not None, str(day_file))
        it.check("the mirror's Quillstream library file holds it, marked (private)", seen_lib is not None, str(lib_file))
        final = read_text(notes) or ""
        watched = time.monotonic() - t_save
        it.check(f"Quillstream_Notes.md does not hold 60k {PRIVATE_WATCH_S:g} s or more after the save",
                 watched >= PRIVATE_WATCH_S and "60k" not in final and "budget ceiling" not in final,
                 f"watched {watched:.1f} s; the file holds {[n for n in PRIVATE_NEEDLES if n in final]}",
                 passed=f"watched {watched:.1f} s, {reads} reads")
        hits, files = find_in_tree(self.vendors_root, PRIVATE_NEEDLES)
        it.numbers["vendors_files_read"] = files
        it.check("no file under the Vendors root holds '60k' or 'budget ceiling'", not hits, hits,
                 passed=f"{files} files read")
        self.save_text(it, "item04_Quillstream_Notes.md", final)
        self.save_text(it, "item04_mirror_day.md", read_text(day_file) or "(missing)\n")
        self.save_text(it, "item04_mirror_library_Quillstream.md", read_text(lib_file) or "(missing)\n")

        self.open_record()
        rec = page.evaluate(JS_RECORD)
        line = next((l for l in rec["timelineLines"] if "budget ceiling is 60k" in l["text"]), None)
        it.check("the Quillstream record shows it with a lock", line and line["lock"], line)
        self.shot(it, "item04_record.png", scroll_to=".rec-body section[aria-label='Timeline']")

    # -- item 5 ---------------------------------------------------------------------

    def tasks_open_at_end_of(self, day: dt.date) -> List[Dict[str, Any]]:
        """Task blocks open at the end of day, worked out from the notes of every day with content in the 13
        months up to it (GET /api/history and /api/days), not from the radar answer the panel draws."""
        day_iso = day.isoformat()
        months, y, m = [], day.year, day.month
        for _ in range(13):
            months.append(f"{y:04d}-{m:02d}")
            y, m = (y - 1, 12) if m == 1 else (y, m - 1)
        days = set()
        for month in months:
            for d in self.server.get("/api/history", {"month": month}).get("days") or []:
                if d.get("date") and d["date"] <= day_iso:
                    days.add(d["date"])
        blocks: List[Dict[str, Any]] = []
        for d in sorted(days):
            blocks += self.day_blocks(dt.date.fromisoformat(d))
        return open_at_end_of(blocks, day_iso)

    def item5(self, it: Item) -> None:
        page = self.page
        it.require("the prep notes exist", self.ids.get("po") and self.ids.get("seat") and self.ids.get("closed_y"), self.prep)
        y_iso = self.yesterday.isoformat()
        cy = self.find_block(self.yesterday, lambda b: b["id"] == self.ids["closed_y"])
        it.check(f"the task typed done on {fmt_date(self.yesterday)} is done and closed that day",
                 cy and cy.get("task") and cy["task"]["status"] == "done" and cy["task"]["closed_on"] == y_iso,
                 (cy or {}).get("task"), passed=f"closed_on {y_iso}")
        mirror_day = self.mirror_root / "Daily" / self.yesterday.strftime("%Y-%m") / f"{y_iso}.md"
        try:
            mtime_before: Optional[int] = os.stat(mirror_day).st_mtime_ns
        except OSError:
            mtime_before = None
        it.numbers["mirror_yesterday_mtime_before"] = wall_text(mtime_before / 1e9) if mtime_before else None
        self.goto_today()
        self.poll(lambda: PO_TASK in " ".join(self.radar_texts()), 10, "the PO task in the Now radar")
        row = page.locator("#radar .radar-row", has=page.locator(".radar-text", has_text=PO_TASK)).first
        t_click_wall = time.time()
        t_click = time.monotonic()
        with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith(f"/api/tasks/{self.ids['po']}/status"),
                                  timeout=10000) as info:
            row.locator(".radar-check").click()
        it.require("the check-off is saved", info.value.status == 200, info.value.status)
        self.poll(lambda: PO_TASK not in " ".join(self.radar_texts()), 10, "the PO task to leave the Now radar")
        po = self.find_block(self.yesterday, lambda b: b["id"] == self.ids["po"])
        it.check("the PO task is closed today", po["task"]["status"] == "done" and po["task"]["closed_on"] == self.today.isoformat(),
                 po["task"])

        page.click(".day-page .day-title")
        page.keyboard.press("Alt+ArrowLeft")
        self.wait_day(self.yesterday)
        outline = page.evaluate(JS_DAY_OUTLINE)
        head = next((n for n in outline or [] if n["text"] == "Standup"), None)
        it.check("yesterday shows the Standup heading", head and "kind-heading" in head["cls"], outline)
        kids = [k["text"] for k in head["children"]] if head else []
        it.check("and its four children", kids == [SEB_KASK, PO_TASK, STANDUP_KIDS[2], CLOSED_Y_TASK], kids)
        label = f"As of {fmt_date(self.yesterday)}"
        r0 = self.radar()
        it.check("the radar offers Now and As of yesterday", r0["asof"] and [t["text"] for t in r0["asof"]] == ["Now", label], r0["asof"])
        page.click(f"#radar .radar-asof .tab:text-is('{label}')")

        def asof_ready():
            r = self.radar()
            if not r["asof"] or not any(t["active"] and t["text"] == label for t in r["asof"]):
                return None
            rows = [x for g in r["groups"] for x in g["rows"]]
            return r if any(PO_TASK in x["text"] for x in rows) else None
        r = self.poll(asof_ready, 10, "the radar as of yesterday")
        try:      # "Closed that day" is drawn with the rest; give a slow render a moment before reading it
            r = self.poll(lambda: (lambda x: x if any(g["key"] == "is-closed" for g in x["groups"]) else None)(self.radar()),
                          3, "Closed that day")
        except CheckFailed:
            r = self.radar()
        rows = [x for g in r["groups"] for x in g["rows"] if g["key"] != "is-closed"]
        closed_groups = [g for g in r["groups"] if g["key"] == "is-closed"]
        closed_rows = [x for g in closed_groups for x in g["rows"]]
        texts = [x["text"] for x in rows]
        expected_open = self.tasks_open_at_end_of(self.yesterday)
        n_open = len(expected_open)
        it.numbers["as_of"] = y_iso
        it.numbers["as_of_open_rows"] = len(rows)
        it.numbers["as_of_closed_rows"] = len(closed_rows)
        it.numbers["as_of_header"] = r["counts"]
        it.numbers["as_of_open_text"] = r["openText"]
        it.numbers["as_of_expected_open"] = n_open
        it.numbers["as_of_expected_tasks"] = [strip_prefix(b["body"]) for b in expected_open]
        it.check(f"as of yesterday: the header reads exactly '{n_open} open' (the tasks open at the end of that day, "
                 "worked out from the day notes)", r["openText"] == f"{n_open} open",
                 {"header": r["counts"], "open": r["openText"], "expected": f"{n_open} open"}, passed=r["openText"])
        it.check("as of yesterday: the open groups list exactly those tasks",
                 sorted(x["id"] for x in rows) == sorted(b["id"] for b in expected_open),
                 {"shown": texts, "expected": it.numbers["as_of_expected_tasks"]}, passed=f"{len(rows)} rows")
        cy_closed = [x for x in closed_rows if CLOSED_Y_TASK in x["text"]]
        cy_open = [(g["title"], x["text"]) for g in r["groups"] if g["key"] != "is-closed" for x in g["rows"]
                   if CLOSED_Y_TASK in x["text"]]
        it.check("as of yesterday: the task closed that day shows under 'Closed that day'",
                 len(closed_groups) == 1 and closed_groups[0]["title"].startswith("Closed that day") and len(cy_closed) == 1,
                 {"closed groups": [(g["title"], [x["text"] for x in g["rows"]]) for g in closed_groups]})
        it.check("as of yesterday: and never in the open groups", not cy_open, cy_open)
        it.check("as of yesterday: it shows there as done (box checked)",
                 bool(cy_closed) and cy_closed[0]["checked"] and cy_closed[0]["done"], cy_closed)
        it.check("as of yesterday: 'Closed that day' does not list the PO task (closed later, today)",
                 not any(PO_TASK in x["text"] for x in closed_rows), [x["text"] for x in closed_rows])
        seat_row = next((x for x in rows if SEB_KASK in x["text"]), None)
        it.check("as of yesterday: confirm seat count is listed and shown open",
                 seat_row and not seat_row["done"] and not seat_row["checked"], seat_row)
        po_row = next((x for x in rows if PO_TASK in x["text"]), None)
        it.check("as of yesterday: the PO task (closed today) is listed, since it was open at the end of yesterday",
                 po_row is not None, texts)
        it.check("as of yesterday: the PO task is shown open, as it stood at the end of that day "
                 "(box not checked, not struck through)",
                 po_row and not po_row["done"] and not po_row["checked"] and not po_row["struck"],
                 (f"shown with its state today: box checked {po_row['checked']}, struck through {po_row['struck']}, "
                  f"label {po_row['closedText']!r}; radar header {r['counts']!r}") if po_row else "not listed")
        it.check("as of yesterday: send revised form (created today) is not there", not any(TASK_TEXT in t for t in texts), texts)
        api = self.server.get("/api/radar", {"as_of": y_iso})
        api_texts = [t["text"] for t in api["tasks"]]
        api_closed = api.get("closed") or []
        it.numbers["as_of_api"] = {"counts": api["counts"], "tasks": [(t["text"], t["status"], t["closed_on"]) for t in api["tasks"]],
                                   "closed": [(t["text"], t["status"], t["closed_on"]) for t in api_closed]}
        it.check("the radar answer as of yesterday lists both Standup tasks and not the revised form",
                 any(SEB_KASK in t for t in api_texts) and any(PO_TASK in t for t in api_texts)
                 and not any(TASK_TEXT in t for t in api_texts), api_texts)
        it.check("the radar answer as of yesterday lists the task closed that day under closed, not as open",
                 any(t["id"] == self.ids["closed_y"] and t["closed_on"] == y_iso for t in api_closed)
                 and not any(t["id"] == self.ids["closed_y"] for t in api["tasks"]),
                 it.numbers["as_of_api"])
        it.check(f"the radar answer as of yesterday counts {n_open} open", (api.get("counts") or {}).get("open") == n_open,
                 api.get("counts"))
        self.shot(it, "item05.png")

        # The check-off (a task of yesterday's note, closed today) changes yesterday's file: its notes show the
        # task checked. Read it only once it has been rewritten since the check-off.
        def rewritten() -> Optional[str]:
            try:
                st = os.stat(mirror_day)
            except OSError:
                return None
            if (mtime_before is not None and st.st_mtime_ns <= mtime_before) or st.st_mtime_ns / 1e9 < t_click_wall:
                return None
            text = read_text(mirror_day)
            notes_lines = (section(text, "Notes") or []) if text else []
            return text if any(l.strip().startswith(f"- [x] {PO_TASK}") for l in notes_lines) else None
        try:
            mtext = self.poll(rewritten, MIRROR_REWRITE_S, "yesterday's mirror file to be rewritten", interval=0.2)
            it.numbers["mirror_rewritten_seconds"] = r1(time.monotonic() - t_click)
            it.numbers["mirror_yesterday_mtime_after"] = wall_text(os.stat(mirror_day).st_mtime)
        except CheckFailed:
            mtext = None
        it.check("the mirror's file for yesterday is rewritten after the check-off (newer modified time; its notes "
                 "show the PO task checked)", mtext is not None,
                 f"not within {MIRROR_REWRITE_S:g} s; modified {it.numbers.get('mirror_yesterday_mtime_before')} before the "
                 f"check-off, now {wall_text(os.stat(mirror_day).st_mtime) if mirror_day.is_file() else 'missing'}",
                 passed=f"{it.numbers.get('mirror_rewritten_seconds')} s after the check-off")
        if mtext is not None:
            on_radar = section(mtext, "On radar at end of day") or []
            it.check("the mirror's file for yesterday lists both under On radar at end of day, open ([ ])",
                     any(l.startswith(f"- [ ] {SEB_KASK}") for l in on_radar) and any(l.startswith(f"- [ ] {PO_TASK}") for l in on_radar),
                     [l for l in on_radar if l.startswith("- ")])
            it.check("and not the task closed that day", not any(CLOSED_Y_TASK in l for l in on_radar),
                     [l for l in on_radar if CLOSED_Y_TASK in l])
            closed_lines = section(mtext, "Tasks closed") or []
            it.check("the mirror's file for yesterday lists the task closed that day under Tasks closed, done ([x])",
                     any(l.startswith(f"- [x] {CLOSED_Y_TASK}") for l in closed_lines), closed_lines)
        self.save_text(it, "item05_mirror_yesterday.md", mtext or read_text(mirror_day) or "(missing)\n")

        page.click(".day-page .day-title")
        page.keyboard.press("Alt+ArrowRight")
        self.wait_day(self.today)

        def now_ready():
            r = self.radar()
            texts = [x["text"] for g in r["groups"] for x in g["rows"]]
            return r if r["asof"] is None and any(SEB_KASK in t for t in texts) else None
        r = self.poll(now_ready, 10, "the Now radar on Today")
        texts = [x["text"] for g in r["groups"] for x in g["rows"]]
        it.numbers["now_rows"] = len(texts)
        it.check("back on Today, the Now radar shows confirm seat count", any(SEB_KASK in t for t in texts), texts)
        it.check("and not the PO task", not any(PO_TASK in t for t in texts), texts)
        self.shot(it, "item05_today.png")

    # -- item 6 ---------------------------------------------------------------------

    def item6(self, it: Item) -> None:
        page = self.page
        word = "Glasswing"
        it.require("the Oct 28 note exists", self.ids.get("glasswing"), self.prep)
        source = (APP_DIR / "web" / "js" / "views" / "search.js").read_text(encoding="utf-8")
        m = re.search(r"debounce\(\s*run\s*,\s*(\d+)\s*\)", source)
        debounce_ms = int(m.group(1)) if m else None
        it.numbers["input_debounce_ms"] = debounce_ms
        it.note("input debounce read from web/js/views/search.js: " + (m.group(0) if m else "not found"))
        self.close_overlays()
        self.nav("search")
        page.wait_for_selector(".srch-input", timeout=10000)
        page.evaluate(JS_SEARCH_SETUP)
        runs = []
        for i in range(10):
            page.click(".srch-input")
            page.keyboard.press("Control+A")
            page.keyboard.press("Backspace")
            self.wait_js("() => !document.querySelector('.srch-results a.srch-hit') && !!document.querySelector('.srch-results .empty')",
                         None, 5, "the empty search page")
            page.evaluate(JS_SEARCH_ARM, [self.last_week.isoformat(), word])
            self.type(word)
            self.wait_js("() => window.__acc && window.__acc.rendered > 0", None, 5, f"the result for {word} (run {i + 1})")
            m2 = page.evaluate(JS_SEARCH_READ, word)
            took = re.search(r"in ([\d.]+) ms", m2["status"] or "")
            hit = next((h for h in m2["hits"] if (h["href"] or "").startswith(f"#/day/{self.last_week.isoformat()}")), None)
            runs.append({"run": i + 1, "request_ms": r1(m2["req"]),
                         "keystroke_to_result_ms": r1(m2["rendered"] - m2["lastInput"]) if m2["lastInput"] else None,
                         "server_took_ms": float(took.group(1)) if took else None, "requests": m2["requests"],
                         "found": bool(hit and word in hit["text"]), "hit_date": hit["date"] if hit else None})
        self.save_json(it, "item06_timings.json", {"word": word, "day": self.last_week.isoformat(),
                                                   "input_debounce_ms": debounce_ms, "runs": runs})
        self.shot(it, "item06.png")
        req = [x["request_ms"] for x in runs if x["request_ms"] is not None]
        k2r = [x["keystroke_to_result_ms"] for x in runs if x["keystroke_to_result_ms"] is not None]
        took_list = [x["server_took_ms"] for x in runs if x["server_took_ms"] is not None]
        it.numbers.update({
            "runs": len(runs), "found_runs": sum(1 for x in runs if x["found"]),
            "request_ms_median": r1(statistics.median(req)) if req else None, "request_ms_max": r1(max(req)) if req else None,
            "keystroke_to_result_ms_median": r1(statistics.median(k2r)) if k2r else None,
            "keystroke_to_result_ms_max": r1(max(k2r)) if k2r else None,
            "after_debounce_ms_median": r1(statistics.median(k2r) - debounce_ms) if k2r and debounce_ms is not None else None,
            "after_debounce_ms_max": r1(max(k2r) - debounce_ms) if k2r and debounce_ms is not None else None,
            "server_took_ms_median": r2(statistics.median(took_list)) if took_list else None,
            "server_took_ms_max": r2(max(took_list)) if took_list else None,
        })
        it.check("all 10 searches find the Oct 28 note", all(x["found"] for x in runs) and len(runs) == 10,
                 [x["hit_date"] for x in runs])
        it.check(f"each search request takes under {LIMIT_SEARCH_MS:g} ms (Resource Timing, responseEnd - requestStart)",
                 len(req) == 10 and max(req) < LIMIT_SEARCH_MS, req, passed=f"max {max(req):.1f} ms" if req else None)
        it.check(f"each search shows its result under {LIMIT_SEARCH_MS:g} ms after the last keystroke (the "
                 f"{debounce_ms} ms input debounce included)",
                 len(k2r) == 10 and max(k2r) < LIMIT_SEARCH_MS,
                 {"keystroke_to_result_ms": k2r, "input_debounce_ms": debounce_ms},
                 passed=f"max {max(k2r):.1f} ms" if k2r else None)
        it.check("one search request per run", all(x["requests"] == 1 for x in runs), [x["requests"] for x in runs])

    # -- item 7 ---------------------------------------------------------------------

    def item7(self, it: Item) -> None:
        page = self.page
        src = self.root / "sources" / TRACKER_NAME
        it.require("the test tracker is in sources under --root", src.is_file(), src)
        # required before anything else, Refresh now included: the refresh must read this file and no other
        setting = self.server.get("/api/settings")["settings"].get("tracker_path")
        it.require("the app reads that file (its tracker setting is this file)",
                   bool(setting) and norm_path(setting) == norm_path(src) == norm_path(self.tracker_setting),
                   f"the tracker setting is {setting} (at the start of the run: {self.tracker_setting})")
        before = file_facts(src)
        tmp = Path(tempfile.mkdtemp(prefix="daybook-acceptance-tracker-"))
        try:
            copy = Path(shutil.copy2(str(src), str(tmp / src.name)))
            header, rows = self.read_renewals(copy)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        expected, hidden = self.expected_tracker_items(header, rows)
        it.numbers["tracker_rows"] = len(rows)
        it.numbers["tracker_items_expected"] = len(expected)

        self.goto_today()
        if page.evaluate("() => !!document.querySelector('.coming.is-collapsed')"):
            page.click(".coming .coming-toggle")
            it.note("the Coming up strip was collapsed; expanded it")
        page.wait_for_selector(".coming .coming-row", timeout=10000)
        more = page.locator(".coming .coming-more")
        if more.is_visible() and (more.text_content() or "").startswith("Show"):
            more.click()
            page.wait_for_function("() => (document.querySelector('.coming .coming-more').textContent || '').startsWith('Show fewer')",
                                   timeout=3000)
        shown = page.evaluate(JS_STRIP)
        tracker_rows = [r for r in shown if r["key"].startswith("tracker:")]
        matched, missing = [], []
        for exp in expected:
            hit = next((r for r in tracker_rows if r["label"] == exp["label"] and r["date"] == fmt_date(dt.date.fromisoformat(exp["date"]))
                        and (r["title"].casefold() == exp["title"].casefold()
                             or (not r["title"] and exp["title"].casefold() in [c.casefold() for c in r["chips"]]))
                        and r["pastDue"] == exp["past_due"]), None)
            (matched if hit else missing).append({**exp, "shown": hit})
        extra = [r for r in tracker_rows if not any(m["shown"] is r for m in matched)]
        it.numbers["tracker_items_matched"] = len(matched)
        it.numbers["strip_rows"] = len(shown)
        it.check("the strip shows every tracker end and notice-by date in its window, with title and date",
                 not missing and expected, missing)
        it.check("and no other tracker dates", not extra, extra)
        it.check("a past-due notice-by date is shown in red", all(m["shown"]["pastDue"] for m in matched if m["past_due"]),
                 [m["title"] for m in matched if m["past_due"]])
        wrong_flags = [{"title": m["title"], "label": m["label"], "expected": m["flags"], "shown": m["shown"]["flags"]}
                       for m in matched if sorted(m["flags"]) != sorted(m["shown"]["flags"])]
        it.check("each tracker date shows its flags (PO not issued; Notice date not set when the notice date is "
                 "empty or not a date)", matched and not wrong_flags, wrong_flags,
                 passed=f"{sum(len(m['flags']) for m in matched)} flags on {len(matched)} dates")
        self.shot(it, "item07.png")

        status0 = self.server.get("/api/feed/status")
        it.numbers["feed_tracker_file"] = status0.get("tracker_file")
        self.close_overlays()
        self.nav("settings")
        page.wait_for_selector("#set-feed button:has-text('Refresh now')", timeout=10000)
        setting = self.server.get("/api/settings")["settings"].get("tracker_path")
        it.require("right before Refresh now, the app still reads that file",
                   bool(setting) and norm_path(setting) == norm_path(src), f"the tracker setting is {setting}")
        with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/feed/refresh"), timeout=60000) as info:
            page.click("#set-feed button:has-text('Refresh now')")
        it.require("the refresh answered 200", info.value.status == 200, info.value.status)
        status1 = self.poll(lambda: (lambda s: s if s.get("as_of") and s["as_of"] > (status0.get("as_of") or "") else None)(
            self.server.get("/api/feed/status")), 30, "a newer feed as_of")
        it.numbers["as_of_before"] = status0.get("as_of")
        it.numbers["as_of_after"] = status1.get("as_of")
        page.wait_for_selector(".toast:has-text('Renewal dates refreshed')", timeout=10000)
        after = file_facts(src)
        same = all(before[k] == after[k] for k in ("sha256", "size", "mtime_ns", "ino"))
        it.numbers["tracker_unchanged"] = same
        it.check("the test tracker's SHA-256, size, modified time and file id are unchanged after the refresh", same,
                 {"before": before, "after": after})
        tmp_dir = self.data_dir / "tmp"
        leftovers = sorted(str(p.relative_to(tmp_dir)) for p in tmp_dir.rglob("*") if p.is_file()) if tmp_dir.is_dir() else []
        workbooks = [p for p in leftovers if p.lower().endswith((".xlsx", ".xlsm", ".xls"))]
        it.check("data\\tmp holds no workbook copy", not workbooks, leftovers)
        self.save_json(it, "item07_tracker.json", {
            "tracker": str(src), "before_refresh": before, "after_refresh": after, "unchanged": same,
            "feed_as_of_before": status0.get("as_of"), "feed_as_of_after": status1.get("as_of"),
            "done_statuses": self.done_statuses, "hidden_rows": hidden, "expected": expected,
            "strip_rows": shown, "missing": missing, "extra_tracker_rows": extra,
            "data_tmp_files": leftovers})
        self.shot(it, "item07_settings.png")

    def read_renewals(self, path: Path) -> Tuple[List[str], List[List[Any]]]:
        import openpyxl
        wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
        try:
            ws = wb["Renewals"]
            rows = [list(r) for r in ws.iter_rows(values_only=True)]
        finally:
            wb.close()
        for i, r in enumerate(rows[:40]):
            names = [norm_header(c) for c in r]
            if "title" in names and "end date" in names:
                return names, [x for x in rows[i + 1:] if any(v not in (None, "") for v in x)]
        raise CheckFailed("no header row with Title and End Date on sheet Renewals")

    def expected_tracker_items(self, header: List[str], rows: List[List[Any]]) -> Tuple[List[Dict[str, Any]], List[str]]:
        col = {name: i for i, name in enumerate(header)}

        def get(row, name):
            i = col.get(name)
            return row[i] if i is not None and i < len(row) else None
        done = {s.strip().casefold() for s in self.done_statuses}
        start = self.today - dt.timedelta(days=14)
        end = self.today + dt.timedelta(days=60)
        out, hidden = [], []
        for row in rows:
            title = str(get(row, "title") or "").strip()
            if not title:
                continue
            status = str(get(row, "renewal status") or "").strip()
            if status.casefold() in done:
                hidden.append(f"{title} ({status})")
                continue
            end_iso = cell_iso(get(row, "end date"))
            notice_iso = cell_iso(get(row, "non-renewal notice by"))
            if end_iso and self.today <= dt.date.fromisoformat(end_iso) <= end:
                flags = [] if is_yes(get(row, "po issued?")) else ["PO not issued"]
                # contract 2: notice required, but the notice date is empty or not a date ("TBD")
                if is_yes(get(row, "notice required for non-renewal?")) and not notice_iso:
                    flags.append("Notice date not set")
                out.append({"title": title, "kind": "end", "label": "Term ends", "date": end_iso, "past_due": False,
                            "flags": flags})
            if notice_iso:          # a notice date that is not a date has no place in a dated strip
                d = dt.date.fromisoformat(notice_iso)
                if self.today <= d <= end or start <= d < self.today:
                    out.append({"title": title, "kind": "notice", "label": "Non-renewal notice by", "date": notice_iso,
                                "past_due": d < self.today, "flags": []})
        return sorted(out, key=lambda x: (x["date"], x["title"].casefold())), hidden

    # -- item 8 ---------------------------------------------------------------------

    def item8(self, it: Item) -> None:
        page = self.page
        it.require("item 2's bullets exist", self.ids.get("heading"), "")
        notes = self.notes_path()
        n0, _ = self.recap_quillstream_notes()
        it.numbers["quillstream_notes_before"] = n0
        self.goto_today()
        st = self.new_top_level_after(BULLETS[2])
        it.require("a new top-level block that is not private", st["parent"] is None and not st["private"], st)
        since = len(self.ops)
        self.type(DASH_NOTE)
        st = self.type_new_block(DASH_TASK, it)
        it.require("the task goes on a new top-level block after the note", st["parent"] is None and not st["private"], st)
        self.escape_and_wait_save(DASH_TASK_TEXT, since)
        b = self.block_by_text(self.today, "call went well")
        it.require("the note is saved", b, "")
        self.ids["dash"] = b["id"]
        quillstream_id = int(self.quillstream["id"])
        it.check("the database keeps the note's em dash as typed", b["body"] == DASH_NOTE, b["body"].encode("unicode_escape").decode())
        it.check("the note is top level, not private, tagged Quillstream",
                 b["parent_id"] is None and not b["eff_private"] and any(int(c["id"]) == quillstream_id for c in b["categories"]), b)
        t = self.block_by_text(self.today, DASH_TASK_TEXT)
        it.require("the task with an em dash is saved", t and t.get("task"), t)
        self.ids["dash_task"] = t["id"]
        it.check("the database keeps the task's em dash as typed", t["body"] == DASH_TASK, t["body"].encode("unicode_escape").decode())
        it.check("the task is open, top level, not private, tagged Quillstream",
                 t["task"]["status"] == "open" and t["parent_id"] is None and not t["eff_private"]
                 and any(int(c["id"]) == quillstream_id for c in t["categories"]), t)

        # check it off in the Radar panel, as a user closes a task
        self.poll(lambda: DASH_TASK_TEXT in " ".join(self.radar_texts()), 10, "the task in the Now radar")
        since = len(self.ops)
        row = page.locator("#radar .radar-row", has=page.locator(".radar-text", has_text=DASH_TASK_TEXT)).first
        row.locator(".radar-check").click()
        self.wait_ops("[x] @Quillstream " + DASH_TASK_TEXT, since)
        done = self.find_block(self.today, lambda x: x["id"] == self.ids["dash_task"])
        it.check("checked off in the radar: done, closed today",
                 done and done.get("task") and done["task"]["status"] == "done" and done["task"]["closed_on"] == self.today.isoformat(),
                 (done or {}).get("task"))
        it.check("the database still keeps the task's em dash", bool(done) and done["body"] == DASH_TASK_DONE,
                 (done or {}).get("body", "").encode("unicode_escape").decode())

        self.close_overlays()
        self.nav("recap")
        page.wait_for_selector(".recap-section[data-key='notes']", timeout=10000)
        self.wait_js("() => !document.querySelector('.recap-out[aria-busy=\"true\"]')", None, 10, "the recap")
        page.click("button:has-text('Copy plain text')")
        page.wait_for_selector(".toast:has-text('Copied as plain text.')", timeout=10000)
        copied_raw = page.evaluate("() => navigator.clipboard.readText()")
        self.save_text(it, "item08_recap_copy.txt", copied_raw)
        it.numbers["copy_line_ends"] = "CRLF" if "\r\n" in copied_raw else "LF"
        copied = copied_raw.replace("\r\n", "\n")
        it.numbers["copied_chars"] = len(copied)
        it.numbers["em_dashes_in_copy"] = copied.count(EM_DASH)
        it.check("the copy holds no em dash (U+2014)", EM_DASH not in copied, copied.count(EM_DASH))
        it.check("the copy holds no spaced en dash (U+2013)", not has_spaced_en_dash(copied), "")
        tags = re.findall(r"<[A-Za-z!/][^>]*>", copied)
        it.check("the copy holds no HTML tags", not tags, tags[:5])
        it.check("the copy is the recap for this week",
                 copied.startswith(f"Recap, {fmt_date(self.week_start)} to {fmt_date(self.today)}"), copied[:80])
        sections = recap_sections(copied)
        closed = sections.get("Closed") or {"count": None, "groups": {}}
        it.numbers["recap_closed"] = closed
        line = next((x for x in closed["groups"].get("Quillstream") or [] if DASH_TASK_TEXT in x), None)
        it.numbers["recap_closed_line"] = line
        it.check("the copy's Closed section lists the task with the em dash, under Quillstream", line is not None,
                 {"Closed": closed}, passed=line)
        it.check("its line holds no em dash: the app writes a comma",
                 line is not None and EM_DASH not in line and DASH_TASK_SCRUBBED in line
                 and f"closed {fmt_date(self.today)}" in line, (line or "").encode("unicode_escape").decode())
        m = re.search(r"^- Quillstream: (\d+) notes?\.$", copied, re.M)
        n1 = int(m.group(1)) if m else None
        expected = self.expected_quillstream_notes()
        it.numbers["quillstream_notes_after"] = n1
        it.numbers["quillstream_notes_expected"] = expected
        it.check("the copy counts the call note and the task (Notes logged: two more Quillstream notes)",
                 n1 is not None and n0 is not None and n1 == n0 + 2 and n1 == expected,
                 {"before": n0, "after": n1, "expected_from_the_notes": expected}, passed=f"{n0} -> {n1}")
        it.note("The recap's Notes logged section counts notes by category (SPEC 11) and quotes none, so the call note "
                "and the task show as two more in 'Quillstream: N notes.'; the task's own text reaches the copy in the "
                "Closed section, once it is checked off.")
        self.shot(it, "item08.png")

        day_file = self.mirror_root / "Daily" / self.today.strftime("%Y-%m") / f"{self.today.isoformat()}.md"
        t0 = time.monotonic()

        def files_ready():
            v, d = read_text(notes), read_text(day_file)
            if not (v and d and DASH_NOTE_SCRUBBED in v and DASH_NOTE_SCRUBBED in d and DASH_TASK_SCRUBBED in d):
                return None
            closed_v = section(v, "Closed tasks") or []
            return (v, d) if any(x.startswith("- [x] ") and DASH_TASK_SCRUBBED in x for x in closed_v) else None
        both = self.poll(files_ready, 40, "the call note and the closed task in Quillstream_Notes.md and the mirror day file",
                         interval=0.2)
        it.numbers["files_rewritten_seconds"] = r1(time.monotonic() - t0)
        vendor_text, day_text = both
        it.check("Quillstream_Notes.md has the note and the closed task with a comma and no em dash",
                 EM_DASH not in vendor_text and not has_spaced_en_dash(vendor_text), vendor_text.count(EM_DASH))
        it.check("the mirror day file has them with a comma and no em dash",
                 EM_DASH not in day_text and not has_spaced_en_dash(day_text), day_text.count(EM_DASH))
        self.save_text(it, "item08_Quillstream_Notes.md", vendor_text)
        self.save_text(it, "item08_mirror_day.md", day_text)

    # -- item 9 ---------------------------------------------------------------------

    def item9(self, it: Item) -> None:
        page = self.page
        notes = self.notes_path()
        it.require("Quillstream_Notes.md exists", notes.is_file(), notes)
        raw = notes.read_bytes()
        self.save_bytes(it, "item09_before.md", raw)
        newline = b"\r\n" if b"\r\n" in raw else b"\n"
        addition = (b"" if raw.endswith(b"\n") else newline) + HAND_EDIT.encode("utf-8") + newline
        with open(notes, "ab") as f:          # append one line, as Notepad would save it (same encoding)
            f.write(addition)
            f.flush()
            os.fsync(f.fileno())
        encoding = "UTF-8 with BOM" if raw.startswith(b"\xef\xbb\xbf") else "UTF-8, no BOM"
        line_ends = "CRLF" if newline == b"\r\n" else "LF"
        it.note(f"appended {addition!r} to {notes.name} ({encoding}, {line_ends} line ends kept)")

        self.goto_today()
        self.edit_row(BULLETS[2])
        st = self.enter_new(it)
        it.require("the new bullet is under the Quillstream heading", st["parent"] == self.ids.get("heading"), st)
        since = len(self.ops)
        self.type(W9_NOTE)
        save = self.escape_and_wait_save(W9_NOTE, since)
        t_save = save["t"]
        w9 = self.block_by_text(self.today, W9_NOTE)
        it.require("the W-9 bullet is saved under the heading", w9 and w9["parent_id"] == self.ids.get("heading"), w9)

        self.open_record()
        t_api = t_banner = None
        banner = None
        deadline = t_save + 60
        while time.monotonic() < deadline and (t_api is None or t_banner is None):
            if t_api is None:
                v = self.sync_vendor(self.quillstream["id"])
                if v and v.get("status") == "paused_edited":
                    t_api = time.monotonic() - t_save
            if t_banner is None:
                b = page.evaluate(JS_BANNER)
                if b and "changed outside SAM Daybook" in b["text"]:
                    t_banner = time.monotonic() - t_save
                    banner = b
            page.wait_for_timeout(200)
        it.numbers["paused_api_seconds"] = r1(t_api)
        it.numbers["banner_seconds"] = r1(t_banner)
        it.require("Quillstream is paused: edited outside the app", t_api is not None, "status never became paused_edited in 60 s")
        it.require("the record shows the paused banner", banner is not None, "no banner in 60 s")
        it.check(f"paused with a banner within about 20 s (limit {LIMIT_ITEM9_PAUSE_S:g} s)",
                 max(t_api, t_banner) <= LIMIT_ITEM9_PAUSE_S, {"api": r1(t_api), "banner": r1(t_banner)})
        it.check("the banner names Quillstream and says the file was changed outside SAM Daybook",
                 "Quillstream" in banner["text"] and "changed outside SAM Daybook" in banner["text"], banner["text"])
        it.check("the banner offers Open file, Overwrite with app version, Stop syncing this vendor",
                 banner["buttons"] == ["Open file", "Overwrite with app version", "Stop syncing this vendor"], banner["buttons"])
        held = read_text(notes) or ""
        it.check("the file still holds the hand edit", HAND_EDIT in held and W9_NOTE not in held, "")
        self.save_text(it, "item09_banner.txt", banner["text"].strip() + "\n\nButtons: " + ", ".join(banner["buttons"]) + "\n")
        self.shot(it, "item09.png")

        page.click(".rec-banner button:text-is('Overwrite with app version')")
        page.wait_for_selector(".modal .modal-actions button:text-is('Overwrite file')", timeout=5000)
        it.note("the confirm dialog asked: " + " / ".join(x.strip() for x in (page.inner_text(".modal") or "").splitlines()
                                                           if x.strip())[:300])
        t_overwrite = dt.datetime.now().replace(microsecond=0)
        with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith(f"/api/sync/{self.quillstream['id']}/overwrite"),
                                  timeout=30000) as info:
            page.click(".modal .modal-actions button:text-is('Overwrite file')")
        it.require("Overwrite answered 200", info.value.status == 200, info.value.status)
        self.wait_js("() => !document.querySelector('.rec-banner')", None, 10, "the banner to go")
        raw_after = notes.read_bytes() if notes.is_file() else b""
        after = raw_after.decode("utf-8", "replace")
        sha_after = hashlib.sha256(raw_after).hexdigest()
        restored = HAND_EDIT not in after and W9_NOTE in after
        it.numbers["overwrite_restored"] = restored
        it.numbers["file_sha256_after"] = sha_after
        it.numbers["file_bytes_after"] = len(raw_after)
        it.check("the hand edit is gone and the W-9 bullet is there", restored,
                 {"hand edit present": HAND_EDIT in after, "W-9 present": W9_NOTE in after})

        # the file is the app's own version: what a live sync would write now is byte for byte on disk, and the
        # sync log's record of the overwrite has the file's hash
        planned = self.server.get("/api/sync/planned")
        plan = next((p for p in planned.get("items") or [] if int(p.get("category_id")) == int(self.quillstream["id"])), None)
        it.numbers["planned_after_overwrite"] = (f"{plan.get('action')}: {plan.get('reason')}" if plan else None)
        it.check("in Live mode, Planned writes shows no change for Quillstream (the file equals what the app would write)",
                 planned.get("mode") == "live" and plan is not None and plan.get("action") == "skip"
                 and plan.get("reason") == "No change", {"mode": planned.get("mode"), "plan": plan},
                 passed=it.numbers["planned_after_overwrite"])
        log_path = self.logs_dir / f"sync_{self.today.strftime('%Y-%m')}.log"
        entry = last_write_entry(sync_log_entries(read_text(log_path) or ""), notes)
        logged_at = local_naive(entry["time"]) if entry else None
        matches = bool(entry) and entry["hash"] == sha_after and logged_at is not None and logged_at >= t_overwrite
        it.numbers["logged_write"] = entry
        it.numbers["logged_hash_matches"] = matches
        it.check("the sync log's write for the overwrite has the file's SHA-256", matches,
                 {"logged": entry, "file_sha256": sha_after, "overwrite_clicked": t_overwrite.isoformat()},
                 passed=f"{entry['action']} {entry['result']} at {entry['time']}" if entry else None)
        closed = section(after, "Closed tasks") or []
        present = {
            "the three bullets": all(f"- {b}" in after for b in BULLETS),
            "the W-9 bullet": W9_NOTE in after,
            "the call note with a comma": DASH_NOTE_SCRUBBED in after,
            "the closed task send revised form": any(x.startswith("- [x] ") and TASK_TEXT in x for x in closed),
            "the closed task with the em dash, with a comma": any(x.startswith("- [x] ") and DASH_TASK_SCRUBBED in x for x in closed),
        }
        it.check("after the overwrite the file holds " + ", ".join(present), all(present.values()),
                 {k: v for k, v in present.items() if not v})
        it.check("and no em dash, no hand edit, nothing private",
                 EM_DASH not in after and HAND_EDIT not in after and not any(n in after.lower() for n in PRIVATE_NEEDLES),
                 {"em dashes": after.count(EM_DASH), "hand edit": HAND_EDIT in after,
                  "private": [n for n in PRIVATE_NEEDLES if n in after.lower()]})
        v = self.sync_vendor(self.quillstream["id"])
        it.check("the vendor's sync status is ok", v and v.get("status") == "ok", v)
        rec = page.evaluate(JS_RECORD)
        it.check("the record says Synced", rec["sync"].startswith("Synced"), rec["sync"])
        self.save_text(it, "item09_after.md", after)
        self.save_json(it, "item09_after_overwrite.json", {"file": str(notes), "sha256": sha_after, "bytes": len(raw_after),
                                                           "planned": {"mode": planned.get("mode"), "plan": plan},
                                                           "logged_write": entry, "present": present})
        self.shot(it, "item09_after.png")

    # -- item 10 --------------------------------------------------------------------

    def snapshot(self) -> Dict[str, Any]:
        """What must persist, read through GETs."""
        def day(d):
            return sorted(({k: b.get(k) for k in ("id", "parent_id", "position", "body", "private", "eff_private")}
                           for b in self.day_blocks(d)), key=lambda x: x["id"])

        def tasks(lst):
            return sorted((t["id"], t["status"], t.get("due"), t.get("waiting_name"), t.get("closed_on")) for t in lst)
        rec = self.server.get(f"/api/categories/{self.quillstream['id']}/record") if self.quillstream else {}
        radar = self.server.get("/api/radar")
        return {
            "today": day(self.today), "yesterday": day(self.yesterday), "last_week": day(self.last_week),
            "record": {"open": tasks(rec.get("open_tasks") or []), "closed": tasks(rec.get("closed_tasks") or []),
                       "timeline": [(g["day"], json.dumps(g["entries"], sort_keys=True)) for g in rec.get("timeline") or []]},
            "radar": {"tasks": tasks(radar.get("tasks") or []), "counts": radar.get("counts")},
        }

    def ui_snapshot(self) -> Dict[str, Any]:
        self.goto_today()
        self.poll(lambda: SEB_KASK in " ".join(self.radar_texts()), 10, "the radar")
        radar = self.radar()
        outline = self.page.evaluate(JS_DAY_OUTLINE)
        self.open_record()
        rec = self.page.evaluate(JS_RECORD)
        return {"radar": [(g["key"], g["title"], [(r["text"], r["due"], r["wait"]) for r in g["rows"]]) for g in radar["groups"]],
                "radar_counts": radar["counts"], "today_outline": outline,
                "record": {"open": rec["openTasks"], "closed": rec["closedTasks"], "timeline": rec["timelineText"]}}

    def check_title(self, it: Item, key: str, stopped: bool = False) -> None:
        """Contract 1: the window title names the profile (the scripts find the acceptance window by it)."""
        want = expected_title(self.profile_name, stopped=stopped)
        got = self.page.title()
        it.numbers[key] = got
        it.check(f"the window title is {want!r}" + (" on the stopped screen" if stopped else ""), got == want,
                 {"title": got, "expected": want}, passed=got)

    def item10(self, it: Item) -> None:
        api_before = self.snapshot()
        ui_before = self.ui_snapshot()
        self.check_title(it, "title_before")
        html = self.server.get_text("/")
        m = re.search(r"<title>(.*?)</title>", html, re.S | re.I)
        served = m.group(1).strip() if m else None
        it.numbers["title_served"] = served
        it.check(f"GET / serves <title>{expected_title(self.profile_name)}</title>", served == expected_title(self.profile_name),
                 {"served": served}, passed=served)
        self.quit_from_menu(it)
        windows_before: List[int] = []
        new_windows: List[int] = []
        try:
            windows_before, new_windows = self.relaunch_app(it)
            self.after_relaunch(it, api_before, ui_before)
        finally:
            if self.args.relaunch_shortcut:
                self.close_new_windows(it, windows_before or self.relaunch.get("windows_before") or [],
                                       new_windows or self.relaunch.get("new_windows_seen") or [])
            self.relaunch["server_left_running"] = bool(self.server.ping())

    def quit_from_menu(self, it: Item) -> None:
        page = self.page
        page.click("#nav .nav-foot button[aria-label='More']")
        page.wait_for_selector(".menu .menu-item:has-text('Quit SAM Daybook')", timeout=5000)
        page.click(".menu .menu-item:has-text('Quit SAM Daybook')")
        t_quit = time.monotonic()
        outcome = self.poll(lambda: page.evaluate(JS_STOPPED), 20, "the stopped screen or a question")
        if outcome != "stopped":
            # A finding: Quit asked about unsaved notes. Wait for the saves (Try saving again saves, then quits); never
            # Quit anyway.
            it.check("Quit did not ask about unsaved notes", False,
                     "it asked: " + " / ".join(x.strip() for x in page.inner_text(".modal").splitlines() if x.strip())[:300])
            for _ in range(3):
                page.click(".modal .modal-actions button:text-is('Try saving again')")
                outcome = self.poll(lambda: page.evaluate(JS_STOPPED_AFTER_RETRY), 20, "the saves after Try saving again")
                if outcome == "stopped":
                    break
            if outcome != "stopped":
                page.click(".modal .modal-actions button:text-is('Keep running')")
                raise CheckFailed("notes stayed unsaved after 3 tries; Quit anyway was not clicked")
            t_quit = time.monotonic()
        stopped_text = page.text_content(".shell-screen") or ""
        it.check("the page says SAM Daybook has stopped", "SAM Daybook has stopped" in stopped_text, stopped_text)
        self.check_title(it, "title_stopped", stopped=True)
        self.poll(lambda: not self.server.listening(), QUIT_PORT_S, f"port {self.server.port} to close", interval=0.1)
        it.numbers["quit_port_closed_seconds"] = r1(time.monotonic() - t_quit)
        instance = self.data_dir / "instance.json"
        self.poll(lambda: not instance.exists(), QUIT_PORT_S, "data\\instance.json to go", interval=0.1)
        it.numbers["quit_instance_json_gone_seconds"] = r1(time.monotonic() - t_quit)
        it.check("no listener on the port within 15 s and data\\instance.json is gone", not instance.exists(), str(instance))
        self.shot(it, "item10_stopped.png")

    def relaunch_app(self, it: Item) -> Tuple[List[int], List[int]]:
        windows_before: List[int] = []
        new_windows: List[int] = []
        self.relaunch_wall = dt.datetime.now()
        self.relaunch["started"] = self.relaunch_wall.isoformat(timespec="milliseconds")
        if self.args.relaunch_shortcut:
            windows_before = list_app_windows()
            self.relaunch["windows_before"] = windows_before
            script = "Start-Process -FilePath '" + str(self.args.relaunch_shortcut).replace("'", "''") + "'"
            code, out, err = powershell(script)
            self.relaunch.update({"how": "shortcut", "shortcut": self.args.relaunch_shortcut, "exit": code,
                                  "stderr": err.strip()[:300]})
            it.require("Start-Process on the shortcut worked", code == 0, err.strip()[:300])
        else:
            # CREATE_NO_WINDOW: a hidden console. (DETACHED_PROCESS would make the venv launcher's child open a new,
            # visible console window, and closing that window kills the server.) It outlives this script.
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            log_name = "item10_relaunch_cmd.log"
            with open(self.ev_path(log_name), "wb") as log:
                proc = subprocess.Popen(self.args.relaunch_cmd, cwd=str(APP_DIR), stdin=subprocess.DEVNULL,
                                        stdout=log, stderr=subprocess.STDOUT, creationflags=flags, close_fds=True)
            it.evidence.append(log_name)
            self.relaunch.update({"how": "command", "command": self.args.relaunch_cmd, "pid": proc.pid,
                                  "output": log_name})
        t_launch = time.monotonic()
        try:
            info = self.poll(lambda: self.server.ping(timeout=1.0), 90, "the API to answer after the relaunch", interval=0.1)
            it.numbers["relaunch_api_seconds"] = r1(time.monotonic() - t_launch)
            self.relaunch["ping"] = info
        finally:
            if self.args.relaunch_shortcut:
                end = time.monotonic() + 30
                while time.monotonic() < end and not new_windows:
                    new_windows = [h for h in list_app_windows() if h not in windows_before]
                self.relaunch["new_windows_seen"] = new_windows
                it.check(f"the shortcut opened a window titled {WINDOW_TITLE!r}", new_windows,
                         {"windows with that title before the relaunch": windows_before}, passed=f"{len(new_windows)} new")
        return windows_before, new_windows

    def close_new_windows(self, it: Item, windows_before: List[int], new_windows: List[int]) -> None:
        """Close only the windows the relaunch opened (not in the list taken before it), with WindowPattern.Close."""
        try:
            results = {}
            for h in [h for h in list_app_windows() if h not in windows_before]:
                results[h] = close_app_window(h) if h in new_windows else "left open: it was not seen right after the relaunch"
            self.relaunch["closed_windows"] = {str(k): v for k, v in results.items()}
            remaining = [h for h in list_app_windows() if h in new_windows]
            it.check(f"the new {WINDOW_TITLE!r} window is closed, every other window untouched", new_windows and not remaining,
                     results)
        except Exception as exc:
            it.check(f"the new {WINDOW_TITLE!r} window is closed, every other window untouched", False,
                     f"{type(exc).__name__}: {exc}")

    def after_relaunch(self, it: Item, api_before: Dict[str, Any], ui_before: Dict[str, Any]) -> None:
        settings = self.server.get("/api/settings")
        it.require("the same profile answers", norm_path(settings["settings"]["vendors_root"]) == norm_path(self.vendors_root),
                   settings["settings"]["vendors_root"])
        # a new headless window, as a user opens the app again
        old = self.page
        try:
            self.open_app()
        finally:
            try:
                old.close()
            except Exception:
                pass
        page = self.page
        self.check_title(it, "title_after")
        api_after = self.snapshot()
        for key, label in (("today", "Today's notes"), ("yesterday", "yesterday's notes"), ("last_week", "Oct 28's notes")):
            it.check(f"{label} are unchanged (ids, structure, text, privacy)", api_before[key] == api_after[key],
                     {"before": len(api_before[key]), "after": len(api_after[key])})
        blocks = self.day_blocks(self.today)
        by_body = {b["body"]: b for b in blocks}
        heading = by_body.get(HEADING)
        it.check("Today holds the Quillstream heading", heading, "")
        if heading:
            kids = [b["body"] for b in sorted((b for b in blocks if b["parent_id"] == heading["id"]), key=lambda b: b["position"])]
            it.check("its bullets, the W-9 bullet and the closed task are under it",
                     all(x in kids for x in BULLETS + [W9_NOTE]) and any(k.startswith("[x] " + TASK_TEXT) for k in kids), kids)
        priv = by_body.get(PRIVATE_NOTE)
        it.check("the private block is there and still private", priv and priv["private"] is True, priv)
        it.check("the em dash note and the closed em dash task are there as typed",
                 DASH_NOTE in by_body and DASH_TASK_DONE in by_body,
                 {"note": DASH_NOTE in by_body, "task": DASH_TASK_DONE in by_body})
        flat = self.flatten(page.evaluate(JS_DAY_OUTLINE))
        shown = " | ".join(n["text"] for n in flat)
        it.check("the day view shows them", all(t in shown for t in ["Quillstream renewal"] + BULLETS + [W9_NOTE, TASK_TEXT,
                                                                                                    "budget ceiling is 60k", "call went well"]), shown)
        pnode = next((n for n in flat if "budget ceiling is 60k" in n["text"]), None)
        it.check("the day view shows the private block as private (lock)", pnode and "is-private" in pnode["cls"], pnode)
        self.shot(it, "item10.png")
        page.click(".day-page .day-title")
        page.keyboard.press("Alt+ArrowLeft")
        self.wait_day(self.yesterday)
        y = " | ".join(n["text"] for n in self.flatten(page.evaluate(JS_DAY_OUTLINE)))
        it.check("yesterday shows the Standup notes",
                 all(t in y for t in ["Standup", SEB_KASK, PO_TASK, STANDUP_KIDS[2], CLOSED_Y_TASK]), y)
        self.goto_day_by_picker(self.last_week)
        w = " | ".join(n["text"] for n in self.flatten(page.evaluate(JS_DAY_OUTLINE)))
        it.check("Oct 28 shows the Glasswing note", GLASSWING_NOTE in w, w)
        it.check("the Quillstream record answers as before", api_before["record"] == api_after["record"], "")
        it.check("the radar answers as before", api_before["radar"] == api_after["radar"],
                 {"before": api_before["radar"]["counts"], "after": api_after["radar"]["counts"]})
        ui_after = self.ui_snapshot()
        it.check("the radar panel looks as before", ui_before["radar"] == ui_after["radar"]
                 and ui_before["radar_counts"] == ui_after["radar_counts"], {"before": ui_before["radar"], "after": ui_after["radar"]})
        it.check("the Quillstream record page looks as before", ui_before["record"] == ui_after["record"], "")
        self.shot(it, "item10_record.png", scroll_to=".rec-body section[aria-label='Timeline']")

        self.close_overlays()
        self.nav("search")
        page.wait_for_selector(".srch-input", timeout=10000)
        page.click(".srch-input")
        self.type("Glasswing")
        page.keyboard.press("Enter")
        hits = self.poll(lambda: page.evaluate(JS_SEARCH_HITS), 10, "search results")
        it.check("searching Glasswing still finds the Oct 28 note",
                 any((h["href"] or "").startswith(f"#/day/{self.last_week.isoformat()}") and "Glasswing" in h["text"] for h in hits), hits)
        self.shot(it, "item10_search.png")
        self.check_backup(it)

    def check_backup(self, it: Item) -> None:
        backup = self.mirror_root / "_backups" / f"daybook_{self.today.isoformat()}.db"
        it.require("the dated backup exists", backup.is_file(), str(backup))
        st = os.stat(backup)
        it.numbers["backup_file"] = str(backup)
        it.numbers["backup_size"] = st.st_size
        it.numbers["backup_modified"] = wall_text(st.st_mtime)
        tmp = Path(tempfile.mkdtemp(prefix="daybook-acceptance-backup-"))
        try:
            copy = Path(shutil.copy2(str(backup), str(tmp / backup.name)))
            con = sqlite3.connect(str(copy))
            try:
                integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
                today_blocks = con.execute("SELECT COUNT(*) FROM blocks WHERE day = ?", (self.today.isoformat(),)).fetchone()[0]
            finally:
                con.close()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        it.numbers["backup_integrity"] = integrity
        it.numbers["backup_blocks_dated_today"] = today_blocks
        it.check("PRAGMA integrity_check on a copy is ok", integrity == "ok", integrity)
        first = self.t_first_typed
        made_before = first is not None and st.st_mtime < first
        it.numbers["first_note_typed"] = wall_text(first)
        it.check("the backup was made before any note was typed today (it holds none of today's notes)",
                 made_before and today_blocks == 0, {"backup": wall_text(st.st_mtime), "first_typed": wall_text(first),
                                                     "blocks_dated_today": today_blocks})
        log_line = self.backup_log_line(backup)
        if log_line:
            it.numbers["backup_log_line"] = log_line
        it.note(f"{backup.name} was made at {wall_text(st.st_mtime)}, at the first launch today, before any note "
                f"was typed (first keystroke of this run {wall_text(first)}; the backup holds {today_blocks} blocks dated today).")

    def flatten(self, nodes) -> List[Dict[str, Any]]:
        out = []

        def walk(ns):
            for n in ns or []:
                out.append(n)
                walk(n["children"])
        walk(nodes)
        return out

    def backup_log_line(self, backup: Path) -> Optional[str]:
        log = self.logs_dir / f"sync_{self.today.strftime('%Y-%m')}.log"
        text = read_text(log) or ""
        for line in text.splitlines():
            if "\tbackup\t" in line and backup.name in line:
                return line.replace("\t", " | ")[:400]
        return None


# ---------------------------------------------------------------------------
# Start
# ---------------------------------------------------------------------------

def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="SAM Daybook acceptance run, SPEC section 15 items 2 to 10")
    parser.add_argument("--root", default=str(ACCEPTANCE_ROOT), help="profile folder (default: the acceptance profile)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="port of the running server (default 8766)")
    parser.add_argument("--evidence", default=str(DEFAULT_EVIDENCE), help="output folder (default docs\\acceptance)")
    how = parser.add_mutually_exclusive_group(required=True)
    how.add_argument("--relaunch-shortcut", metavar="PATH",
                     help="item 10 relaunch: Start-Process on this .lnk (acceptance root only; it must run the venv's "
                          "pythonw.exe with --profile acceptance)")
    how.add_argument("--relaunch-cmd", metavar="CMD", help="item 10 relaunch: run this command (development)")
    parser.add_argument("--real-db", metavar="PATH", action="append", default=[],
                        help="a real profile's daybook.db whose stored paths, data and logs folders are never touched "
                             "(repeat for more; the app folder's own is always added, and when the app folder "
                             "has none, at least one is required)")
    return parser.parse_args(argv)


def read_lnk(lnk: Path) -> Dict[str, Any]:
    """The shortcut's target, arguments and working folder (daybook.shortcuts.read_shortcut; nothing is started)."""
    from daybook.shortcuts import read_shortcut
    return read_shortcut(lnk)


def preflight(args: argparse.Namespace) -> Tuple[Server, Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    if args.port in FORBIDDEN_PORTS:
        raise Refuse(f"port {args.port} is not allowed (8765 is kept for another local app, 8770 the real profile)")
    if not 1024 < args.port < 65536:
        raise Refuse(f"port {args.port} is out of range")
    root = Path(args.root)
    is_acceptance = norm_path(root) == norm_path(ACCEPTANCE_ROOT)
    is_scratch = is_inside(root, SCRATCH_ROOT, allow_same=False)
    if not (is_acceptance or is_scratch):
        raise Refuse(f"--root must be {ACCEPTANCE_ROOT} or a folder under {SCRATCH_ROOT}; got {root}")
    real_db = daybook_config.real_profile().db_path
    if not real_db.is_file() and not args.real_db:
        raise Refuse(f"the app folder has no database ({real_db}), so the real profile's folders are not known. "
                     "Run this from the app folder, or name the live database with --real-db PATH")
    evidence = Path(args.evidence)
    never = paths_never_touch(args.real_db)
    for path, what in ((root, "--root"), (evidence, "--evidence")):
        hit = never_touch_hit(path, never)
        if hit:
            raise Refuse(f"{what} {path} touches {hit}")
    if args.relaunch_shortcut:
        if not is_acceptance:
            raise Refuse(f"--relaunch-shortcut is allowed only with the acceptance root {ACCEPTANCE_ROOT} "
                         "(use --relaunch-cmd for any other profile)")
        lnk = Path(args.relaunch_shortcut)
        if lnk.suffix.lower() != ".lnk" or not lnk.is_file():
            raise Refuse(f"--relaunch-shortcut {lnk} is not a .lnk file")
        try:
            info = read_lnk(lnk)
        except Exception as exc:
            raise Refuse(f"--relaunch-shortcut {lnk} could not be read ({type(exc).__name__}: {exc})") from None
        problems = shortcut_problems(info)
        if problems:
            raise Refuse(f"--relaunch-shortcut {lnk} is not the acceptance profile's shortcut: " + "; ".join(problems))
    elif not (args.relaunch_cmd or "").strip():
        raise Refuse("--relaunch-cmd is empty")
    if not root.is_dir():
        raise Refuse(f"--root {root} is not a folder")
    if is_scratch:                          # a link must not lead a scratch --root anywhere else
        resolved = real_path(root)
        if not is_inside(resolved, real_path(SCRATCH_ROOT), allow_same=False):
            raise Refuse(f"--root {root} leads to {resolved}")
    server = Server(args.port)
    ping = server.ping(timeout=5.0)
    if not ping:
        raise Refuse(f"no SAM Daybook server answers on 127.0.0.1:{args.port}")
    if is_acceptance and ping.get("profile") != ACCEPTANCE_PROFILE:
        raise Refuse(f"the server on {args.port} runs profile {ping.get('profile')!r}, not {ACCEPTANCE_PROFILE!r}")
    settings = server.get("/api/settings")
    cats = server.get("/api/categories").get("items") or []
    quillstream = next((c for c in cats if c.get("name") == "Quillstream"), None)
    problems = profile_problems(root, settings, (quillstream or {}).get("folder_path"), evidence, is_acceptance,
                                args.real_db)
    if problems:
        raise Refuse("; ".join(problems))
    boot = server.get("/api/bootstrap")
    return server, ping, settings, boot


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    try:
        server, ping, settings, boot = preflight(args)
    except Refuse as exc:
        print(f"REFUSED: {exc}")
        return 2
    except (OSError, ValueError, urllib.error.URLError) as exc:
        print(f"REFUSED: could not read the server's settings ({exc})")
        return 2
    run = Run(args, server, ping, settings, boot)
    print(f"SAM Daybook acceptance run: root {args.root}, port {args.port}, today {boot['today']}, evidence {args.evidence}",
          flush=True)
    return run.execute()


if __name__ == "__main__":
    sys.exit(main())
