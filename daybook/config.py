"""Profiles and settings defaults (SPEC section 3).

A profile decides where the live database and logs live and supplies default
settings (source paths, port, sync mode). Every path the app touches comes
from settings, so a profile can never reach another profile's files unless a
user types that path into Settings.

    real        data in <app>\\data and logs in <app>\\logs when <app>\\data exists (a copy from before
                installs), else both in %LOCALAPPDATA%\\SAM Daybook (places.data_dirs); no source paths, name
                or seed topics until the user sets them (a stored setting wins over a default), Dry run first
    acceptance  everything under <app>\\_acceptance (fake Vendors root, test copies), a made-up user name,
                six seed topics, example alias groups, Live sync
    demo        everything under <app>\\_demo, filled by scripts\\seed_demo.py with about three weeks of
                made-up notes for a made-up company (scripts\\demo\\company.json), Live sync
    tests       custom_profile(name, tmp_path) puts everything under a temp folder

Selection: --profile NAME on the command line, else SAM_DAYBOOK_PROFILE, else "real".
"""
from __future__ import annotations

import copy
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Optional, Sequence, Tuple

from daybook import places     # absolute, so scripts/pin_settings.py can load this file by its path


def app_dir_from(file: str) -> Path:
    """The app folder two levels above file, as it was started: no resolve(), so a subst or mapped
    drive letter and a UNC path stay as they are."""
    return Path(os.path.abspath(file)).parent.parent


APP_DIR = app_dir_from(__file__)
WEB_DIR = APP_DIR / "web"
ACCEPTANCE_ROOT = APP_DIR / "_acceptance"
DEMO_ROOT = APP_DIR / "_demo"
ENV_PROFILE = "SAM_DAYBOOK_PROFILE"

PATH_KEYS = ("mirror_root", "vendors_root", "tracker_path", "matrix_path", "people_seed_path")
# the acceptance profile's user name, made up, so its Today opens on the note and not on the first-run card
ACCEPTANCE_USER_NAME = "Acceptance Tester"

# Topics the acceptance, demo and test profiles seed on a new database (categories.first_run). A real profile
# seeds none, so a new user starts with only the vendors of their own Vendors folder.
ACCEPTANCE_SEED_TOPICS: Tuple[str, ...] = ("Cloud suite rollout", "AI tools intake", "Helpdesk",
                                           "Receipts and purchasing card", "Tooling and trackers", "Team check-ins")
# Alias groups the same profiles seed (categories.seed_aliases): when exactly one category matches a name in a
# group, the group's other names become its aliases (another spelling, a former name, a product). All made up;
# a real profile seeds none, and a user adds aliases on a vendor's page or in Settings, Categories.
ACCEPTANCE_ALIAS_GROUPS: Tuple[Tuple[str, ...], ...] = (
    ("Runehall", "RuneHall"), ("DriftLine", "Driftline"), ("CinderPath", "Cinderpath"), ("Cobaltine", "CobalTine"),
    ("Talmere", "Mossgate"), ("Feldspar", "Feldspar Legal", "Feldspar Vault"), ("Bellwether", "Bellwether Stats"),
    ("Peregrine", "Peregrine Tax"), ("Quillstream", "Osprey"), ("Aldertree", "Clover"))
# the demo profile's source files, which scripts/seed_demo.py writes (it also stores the demo's user name,
# organization and fiscal year as settings, so no made-up name sits in the app's own files)
DEMO_TRACKER_FILE = "Renewals_Tracker_DEMO.xlsx"
DEMO_MATRIX_FILE = "Contract_Matrix_DEMO.xlsx"
DEMO_PEOPLE_FILE = "People_File_DEMO.md"

# A new database starts with no source paths and no name: each user sets their own in Settings, and a
# stored setting always wins over these defaults. Nor does it assume an organization: no ServiceNow address, a fiscal
# year that starts in January, and no organization name (an app folder from before has them as stored rows, written
# once by scripts/pin_settings.py pin-org).
DEFAULT_SETTINGS: Dict[str, Any] = {
    **dict.fromkeys(PATH_KEYS, ""),
    "port": 8770,
    "sync_mode": "dry_run",            # live | dry_run | off
    "hidden_folders": [],              # vendor folder names skipped by Rescan
    "feed_tracker_enabled": True,
    "feed_matrix_enabled": True,
    "feed_refresh_minutes": 60,
    "feed_done_statuses": ["PO Issued"],
    "theme": "system",                 # system | light | dark
    # how the window is drawn: Classic, or one of the looks of web/css/looks.css; Theme picks the day or
    # night version of each
    "look": "classic",                 # classic | paper | vivid | editorial | blueprint | pixel
    # blank: a ServiceNow number is a chip that copies and links nowhere until an address is set in Settings
    "servicenow_base_url": "",
    "fiscal_year_start_month": 1,      # 1 to 12: the fiscal year and quarter on each day (dates.fy_quarter)
    "organization_name": "",           # the name People shows for the internal side; blank shows Internal
    "start_at_login": False,
    "day_template": "",
    "user_name": "",
    "radar_collapsed": False,
    "radar_mode": "date",              # date | category | task (the Radar's tabs)
    "nav_collapsed": False,
    "coming_up_collapsed": False,
    # the folder Claude reads shows private lines, marked (private); off, its files
    # leave them out (mirror.private_included)
    "claude_include_private": True,
}


@dataclass(frozen=True)
class Profile:
    name: str
    root: Path                          # profile root folder
    data_dir: Path                      # daybook.db, instance.lock, temp files
    logs_dir: Path                      # app.log, sync_YYYY-MM.log
    defaults: Dict[str, Any] = field(default_factory=dict)
    seed_topics: Tuple[str, ...] = ()   # topics categories.first_run adds to a new database
    alias_groups: Tuple[Tuple[str, ...], ...] = ()   # alias groups categories.seed_aliases applies

    @property
    def db_path(self) -> Path:
        return self.data_dir / "daybook.db"

    @property
    def lock_path(self) -> Path:
        return self.data_dir / "instance.lock"

    @property
    def tmp_dir(self) -> Path:
        """Scratch space for workbook copies and backup staging (never OneDrive)."""
        return self.data_dir / "tmp"

    def default_settings(self) -> Dict[str, Any]:
        merged = copy.deepcopy(DEFAULT_SETTINGS)
        merged.update(copy.deepcopy(self.defaults))
        return merged

    def ensure_dirs(self) -> None:
        for p in (self.data_dir, self.logs_dir, self.tmp_dir):
            p.mkdir(parents=True, exist_ok=True)


def real_profile() -> Profile:
    data_dir, logs_dir = places.data_dirs(APP_DIR)
    return Profile("real", APP_DIR, data_dir, logs_dir, {})


def acceptance_profile() -> Profile:
    root = ACCEPTANCE_ROOT
    return Profile("acceptance", root, root / "data", root / "logs", {
        "mirror_root": str(root / "Daybook"),
        "vendors_root": str(root / "Vendors"),
        "tracker_path": str(root / "sources" / "Renewals_Tracker_TEST.xlsx"),
        "matrix_path": str(root / "sources" / "Contract_Matrix_TEST.xlsx"),
        "people_seed_path": str(root / "sources" / "People_File_TEST.md"),
        "port": 8766,
        "sync_mode": "live",
        "user_name": ACCEPTANCE_USER_NAME,
    }, ACCEPTANCE_SEED_TOPICS, ACCEPTANCE_ALIAS_GROUPS)


def demo_profile() -> Profile:
    """The demo: its own database, folders and sources under <app>\\_demo, which scripts\\seed_demo.py fills. It
    shares no file with the real profile."""
    root = DEMO_ROOT
    return Profile("demo", root, root / "data", root / "logs", {
        "mirror_root": str(root / "Daybook"),
        "vendors_root": str(root / "Vendors"),
        "tracker_path": str(root / "sources" / DEMO_TRACKER_FILE),
        "matrix_path": str(root / "sources" / DEMO_MATRIX_FILE),
        "people_seed_path": str(root / "sources" / DEMO_PEOPLE_FILE),
        "port": 8791,
        "sync_mode": "live",
    })


def custom_profile(name: str, root, *, seed_topics: Sequence[str] = (),
                   alias_groups: Sequence[Sequence[str]] = ACCEPTANCE_ALIAS_GROUPS, **overrides) -> Profile:
    """Profile with every path under root (tests and throwaway runs). overrides replace default
    settings, for example user_name or a path set to "" (not set up); seed_topics and alias_groups go to a
    new database."""
    root = Path(root)
    defaults: Dict[str, Any] = {
        "mirror_root": str(root / "Daybook"),
        "vendors_root": str(root / "Vendors"),
        "tracker_path": str(root / "sources" / "Renewals_Tracker_TEST.xlsx"),
        "matrix_path": str(root / "sources" / "Contract_Matrix_TEST.xlsx"),
        "people_seed_path": str(root / "sources" / "People_File_TEST.md"),
        "port": 8799,
        "sync_mode": "live",
    }
    defaults.update(overrides)
    return Profile(name, root, root / "data", root / "logs", defaults, tuple(seed_topics),
                   tuple(tuple(g) for g in alias_groups))


def resolve_profile(name: Optional[str] = None) -> Profile:
    """--profile flag > SAM_DAYBOOK_PROFILE > 'real'."""
    chosen = (name or os.environ.get(ENV_PROFILE) or "real").strip().lower()
    if chosen == "real":
        return real_profile()
    if chosen == "acceptance":
        return acceptance_profile()
    if chosen == "demo":
        return demo_profile()
    raise ValueError(f"Unknown profile {chosen!r}. Use real, demo or acceptance.")
