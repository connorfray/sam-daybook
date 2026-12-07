"""Keep the settings a copy relies on when an upgrade changes the code's defaults.

A stored setting always wins over a code default. So before an upgrade that blanks or changes defaults, the pin
stores the old defaults as settings rows, only where no row exists yet, and the app reads the same values after
the upgrade. Run it with SAM Daybook quit; PY is the app's Python with -B.

Paths and name (the 5 source paths and the user name):

    PY scripts\\pin_settings.py stopped --db <app>\\data\\daybook.db
        prints "stopped" (exit 0) when no SAM Daybook holds that database's instance lock, else exit 1
    PY scripts\\pin_settings.py pin --from-app <app folder before the change> --db <app>\\data\\daybook.db
        copies daybook.db to pre_pin_<date>.db beside it (kept if it exists), adds the missing rows,
        and writes usb_pin_snapshot.json (the effective values) beside it; holds the instance lock
        while it works and refuses a blank value; a second run adds no row
    PY scripts\\pin_settings.py verify --db <app>\\data\\daybook.db
        after the upgrade: prints "unchanged" (exit 0) when the effective values under the running code's
        defaults still match the snapshot, else "No snapshot: run pin first." or the changed keys (exit 1)
    PY scripts\\pin_settings.py pin --from-snapshot <app>\\data\\usb_pin_snapshot.json
                                --db <app>\\data\\daybook.db
        after the upgrade, once a backup made before it is restored over daybook.db (it holds none of
        the pinned rows, and the new defaults are blank): the same pin with the snapshot's values, which
        keeps the snapshot as it was written

Organization (the ServiceNow address, the month the fiscal year starts in, and the organization's name, which a
new install leaves blank, January and blank). VALUES_ORG and EXAMPLE_SERVICENOW below are an example
organization's values: edit them to your own before you run it.

    PY scripts\\pin_settings.py pin-org --from-app <app folder before the change> --db <app>\\data\\daybook.db
        holds the instance lock while it works (refuses while the app runs), refuses a blank value, then, when a row
        is missing, copies daybook.db to pre_pin_org_<date>_<time>.db beside it; adds servicenow_base_url (the old
        code's default, read as pin --from-app reads it; without --from-app, EXAMPLE_SERVICENOW),
        fiscal_year_start_month and organization_name from VALUES_ORG, each only where no row exists; and writes
        usb_pin_snapshot_org.json (the effective values of those three and of the first pin's keys). A second run
        adds no row and makes no backup. The first pin's usb_pin_snapshot.json and pre_pin_<date>.db are never touched.
    PY scripts\\pin_settings.py verify-org --db <app>\\data\\daybook.db
        after the upgrade: prints "unchanged (...)" with the three values (exit 0) when every effective value under
        the running code's defaults matches usb_pin_snapshot_org.json, else "No snapshot: run pin-org first." or the
        changed keys (exit 1)
"""
from __future__ import annotations

import argparse
import copy
import importlib.util
import json
import os
import sqlite3
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

APP_DIR = Path(__file__).resolve().parent.parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from daybook import config  # noqa: E402
from daybook.__main__ import InstanceLock  # noqa: E402

PIN_KEYS = ("mirror_root", "vendors_root", "tracker_path", "matrix_path", "people_seed_path", "user_name")
SNAPSHOT_KEYS = PIN_KEYS + ("port", "sync_mode", "start_at_login")

OLD_MODULE = "old_daybook_config"
LOCK_NAME = "instance.lock"
SNAPSHOT_NAME = "usb_pin_snapshot.json"
SNAPSHOT_MISSING = "snapshot missing"

QUIT_FIRST = "Quit SAM Daybook first, then run this again."
BLANK_DEFAULTS = "The old defaults are blank. Point --from-app at the app folder before the change."
NO_SNAPSHOT = "No snapshot: run pin first."
BLANK_SNAPSHOT = "The snapshot has no value for {keys}. Use the usb_pin_snapshot.json that the pin wrote."

# An example organization's values for the three settings a new install leaves neutral (blank, 1 and blank)
PIN_ORG_KEYS = ("servicenow_base_url", "fiscal_year_start_month", "organization_name")
SNAPSHOT_ORG_KEYS = PIN_ORG_KEYS + SNAPSHOT_KEYS
SNAPSHOT_ORG_NAME = "usb_pin_snapshot_org.json"
BACKUP_ORG = "pre_pin_org_{stamp}.db"                # never a first pin's name (pre_pin_<YYYY-MM-DD>.db)
EXAMPLE_SERVICENOW = "https://larkfield.service-now.example"     # the old default, when no app folder is given
VALUES_ORG = {"fiscal_year_start_month": 7, "organization_name": "Larkfield"}
BAD_ORG = "The value for {key} is blank or not one the app accepts."
NO_SNAPSHOT_ORG = "No snapshot: run pin-org first."


def old_defaults(app_dir: Path, keys: Sequence[str] = SNAPSHOT_KEYS) -> Dict[str, Any]:
    """keys (SNAPSHOT_KEYS unless given) from real_profile().default_settings() in <app_dir>\\daybook\\config.py;
    a key that code does not have is None.

    The file is loaded by path as its own module, so the running code's daybook.config stays as it is,
    and no bytecode is written into the other folder, even without -B.
    """
    path = Path(app_dir) / "daybook" / "config.py"
    spec = importlib.util.spec_from_file_location(OLD_MODULE, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[OLD_MODULE] = module            # a dataclass looks its module up while it is made
    no_bytecode = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
        defaults = module.real_profile().default_settings()
    finally:
        sys.dont_write_bytecode = no_bytecode
        sys.modules.pop(OLD_MODULE, None)
    return {key: copy.deepcopy(defaults.get(key)) for key in keys}


def effective(db_path: Path, defaults: Dict[str, Any], keys: Sequence[str] = SNAPSHOT_KEYS) -> Dict[str, Any]:
    """For each of keys (SNAPSHOT_KEYS unless given) the stored value (JSON, as Settings.get reads it), else the
    default.

    Read-only: the database is opened with a mode=ro URI, so this never writes or creates it.
    """
    keys = tuple(keys)
    uri = Path(os.path.abspath(db_path)).as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        marks = ", ".join("?" * len(keys))
        found = dict(conn.execute(f"SELECT key, value FROM settings WHERE key IN ({marks})", keys).fetchall())
    finally:
        conn.close()
    return {key: json.loads(found[key]) if key in found else copy.deepcopy(defaults.get(key)) for key in keys}


def snapshot_values(path: Path) -> Dict[str, Any]:
    """SNAPSHOT_KEYS from a snapshot the pin wrote (usb_pin_snapshot.json); ValueError (BLANK_SNAPSHOT)
    when one of PIN_KEYS is missing or blank, before anything is written."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(BLANK_SNAPSHOT.format(keys=", ".join(PIN_KEYS)))
    blank = [key for key in PIN_KEYS if _blank(data.get(key))]
    if blank:
        raise ValueError(BLANK_SNAPSHOT.format(keys=", ".join(blank)))
    return {key: copy.deepcopy(data.get(key)) for key in SNAPSHOT_KEYS}


def _blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _backup(conn: sqlite3.Connection, dest: Path) -> None:
    """VACUUM INTO a staging name beside dest, flush it to disk, then rename it to dest.

    A run stopped part way leaves only the staging file, which the next run replaces, so a
    half-written copy is never kept as the backup.
    """
    staging = dest.with_name(dest.name + ".partial")
    if staging.exists():
        staging.unlink()
    try:
        conn.execute("VACUUM INTO ?", (str(staging),))
        with open(staging, "r+b") as fh:
            os.fsync(fh.fileno())
        os.rename(staging, dest)                 # never replaces an existing backup
    except BaseException:
        try:
            staging.unlink()
        except OSError:
            pass
        raise


def _write_json(path: Path, data: Dict[str, Any]) -> None:
    staging = path.with_name(path.name + ".partial")
    staging.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(staging, path)


def pin(db_path: Path, values: Dict[str, Any], today: str, *, replace_snapshot: bool = True) -> Dict[str, Any]:
    """Store values[key] for each of PIN_KEYS that has no settings row; see the module docstring.

    replace_snapshot=False (pin --from-snapshot) keeps a usb_pin_snapshot.json that is already there and
    writes one only when none is. Returns {"pinned": [...], "already_stored": [...], "backup": str,
    "snapshot": str, "snapshot_written": bool}.
    """
    db_path = Path(db_path)
    if not db_path.is_file():
        raise FileNotFoundError(f"No database at {db_path}.")
    lock = InstanceLock(db_path.parent / LOCK_NAME)
    if not lock.acquire():
        raise RuntimeError(QUIT_FIRST)
    try:
        backup = db_path.parent / f"pre_pin_{today}.db"
        conn = sqlite3.connect(str(db_path), isolation_level=None, timeout=10)
        try:
            marks = ", ".join("?" * len(PIN_KEYS))
            have = {row[0] for row in conn.execute(f"SELECT key FROM settings WHERE key IN ({marks})", PIN_KEYS)}
            missing = [key for key in PIN_KEYS if key not in have]
            if any(_blank(values.get(key)) for key in missing):
                raise ValueError(BLANK_DEFAULTS)
            if not backup.exists():
                _backup(conn, backup)
            pinned: List[str] = []
            conn.execute("BEGIN IMMEDIATE")
            try:
                for key in missing:
                    added = conn.execute("INSERT INTO settings(key, value) VALUES(?, ?) "
                                         "ON CONFLICT(key) DO NOTHING", (key, json.dumps(values[key])))
                    if added.rowcount == 1:
                        pinned.append(key)
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")
            snapshot = effective(db_path, values)
        finally:
            conn.close()                         # last to close, so SQLite removes the -wal and -shm files
        snapshot_path = db_path.parent / SNAPSHOT_NAME
        snapshot_written = replace_snapshot or not snapshot_path.exists()
        if snapshot_written:
            _write_json(snapshot_path, snapshot)
    finally:
        lock.release()
    return {"pinned": pinned, "already_stored": [key for key in PIN_KEYS if key not in pinned],
            "backup": str(backup), "snapshot": str(snapshot_path), "snapshot_written": snapshot_written}


def verify(db_path: Path, defaults: Dict[str, Any]) -> List[str]:
    """Keys whose effective value differs from the snapshot; [] means unchanged."""
    snapshot_path = Path(db_path).parent / SNAPSHOT_NAME
    if not snapshot_path.is_file():
        return [SNAPSHOT_MISSING]
    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
    now = effective(db_path, defaults)

    def same(key: str) -> bool:                  # as JSON text, so false and 0 differ
        return key in snapshot and json.dumps(now[key], sort_keys=True) == json.dumps(snapshot[key], sort_keys=True)

    return [key for key in SNAPSHOT_KEYS if not same(key)]


def stopped(db_path: Path) -> bool:
    """True when no SAM Daybook holds the database's instance lock (taken and released at once)."""
    lock = InstanceLock(Path(db_path).parent / LOCK_NAME)
    if not lock.acquire():
        return False
    lock.release()
    return True


# ---------------------------------------------------------------------------
# The three organization settings
# ---------------------------------------------------------------------------

def values_org(app_dir: Optional[Path]) -> Dict[str, Any]:
    """PIN_ORG_KEYS with the example organization's values: the ServiceNow address the code in app_dir defaults to (read as pin
    --from-app reads it; EXAMPLE_SERVICENOW when app_dir is None), and VALUES_ORG."""
    url = EXAMPLE_SERVICENOW if app_dir is None else old_defaults(app_dir, ("servicenow_base_url",))["servicenow_base_url"]
    return {"servicenow_base_url": url, **VALUES_ORG}


def _bad_org(key: str, value: Any) -> Optional[str]:
    """Why a value cannot be stored for key, or None."""
    if key == "fiscal_year_start_month":
        ok = isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 12
        return None if ok else BAD_ORG.format(key=key)
    if not isinstance(value, str) or _blank(value):
        return BLANK_DEFAULTS if key == "servicenow_base_url" else BAD_ORG.format(key=key)
    return None


def pin_org(db_path: Path, values: Dict[str, Any], defaults: Dict[str, Any], stamp: str) -> Dict[str, Any]:
    """Store values[key] for each of PIN_ORG_KEYS that has no settings row; see the module docstring.

    defaults: the code's defaults for the first pin's keys that have no row (the snapshot's effective values). stamp:
    the date and time in the backup's name, like 2026-11-17_160501. Holds the instance lock until it returns, and
    checks every value it would write before it writes anything. Returns {"pinned": [...], "already_stored":
    [...], "backup": str or None (nothing to add), "snapshot": str}.
    """
    db_path = Path(db_path)
    if not db_path.is_file():
        raise FileNotFoundError(f"No database at {db_path}.")
    lock = InstanceLock(db_path.parent / LOCK_NAME)
    if not lock.acquire():
        raise RuntimeError(QUIT_FIRST)
    try:
        conn = sqlite3.connect(str(db_path), isolation_level=None, timeout=10)
        try:
            marks = ", ".join("?" * len(PIN_ORG_KEYS))
            have = {row[0] for row in conn.execute(f"SELECT key FROM settings WHERE key IN ({marks})", PIN_ORG_KEYS)}
            missing = [key for key in PIN_ORG_KEYS if key not in have]
            for key in missing:
                problem = _bad_org(key, values.get(key))
                if problem:
                    raise ValueError(problem)
            backup = None
            pinned: List[str] = []
            if missing:
                backup = db_path.parent / BACKUP_ORG.format(stamp=stamp)
                _backup(conn, backup)                # refuses to replace a file of that name
                conn.execute("BEGIN IMMEDIATE")
                try:
                    for key in missing:
                        added = conn.execute("INSERT INTO settings(key, value) VALUES(?, ?) "
                                             "ON CONFLICT(key) DO NOTHING", (key, json.dumps(values[key])))
                        if added.rowcount == 1:
                            pinned.append(key)
                except BaseException:
                    conn.execute("ROLLBACK")
                    raise
                conn.execute("COMMIT")
            snapshot = effective(db_path, {**defaults, **values}, SNAPSHOT_ORG_KEYS)
        finally:
            conn.close()                             # last to close, so SQLite removes the -wal and -shm files
        snapshot_path = db_path.parent / SNAPSHOT_ORG_NAME
        _write_json(snapshot_path, snapshot)
    finally:
        lock.release()
    return {"pinned": pinned, "already_stored": [key for key in PIN_ORG_KEYS if key not in pinned],
            "backup": None if backup is None else str(backup), "snapshot": str(snapshot_path)}


def verify_org(db_path: Path, defaults: Dict[str, Any]) -> List[str]:
    """Keys of SNAPSHOT_ORG_KEYS whose effective value under defaults differs from usb_pin_snapshot_org.json; []
    means unchanged; ["snapshot missing"] when pin-org never ran on this database."""
    snapshot_path = Path(db_path).parent / SNAPSHOT_ORG_NAME
    if not snapshot_path.is_file():
        return [SNAPSHOT_MISSING]
    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
    now = effective(db_path, defaults, SNAPSHOT_ORG_KEYS)

    def same(key: str) -> bool:                  # as JSON text, so false and 0 differ
        return key in snapshot and json.dumps(now[key], sort_keys=True) == json.dumps(snapshot[key], sort_keys=True)

    return [key for key in SNAPSHOT_ORG_KEYS if not same(key)]


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Pin SAM Daybook's effective settings into its database once, and check them.")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (("stopped", "exit 0 when SAM Daybook is not running on this database"),
                       ("pin", "store the old defaults of the 5 paths and the name where no row exists"),
                       ("verify", "compare the effective values with the snapshot the pin wrote"),
                       ("pin-org", "store the ServiceNow address, fiscal year start and organization where no row exists"),
                       ("verify-org", "compare the effective values with the snapshot pin-org wrote")):
        command = commands.add_parser(name, help=text)
        if name == "pin":
            source = command.add_mutually_exclusive_group(required=True)
            source.add_argument("--from-app", type=Path, help="the app folder before the change")
            source.add_argument("--from-snapshot", type=Path,
                                help="usb_pin_snapshot.json, after a backup from before the upgrade is restored")
        if name == "pin-org":
            command.add_argument("--from-app", type=Path, default=None,
                                 help="the app folder before the change (without it: EXAMPLE_SERVICENOW)")
        command.add_argument("--db", required=True, type=Path, help="path of daybook.db")
    args = parser.parse_args(argv)

    if not args.db.is_file():
        print(f"No database at {args.db}.")
        return 1
    if args.command == "stopped":
        if stopped(args.db):
            print("stopped")
            return 0
        print(QUIT_FIRST)
        return 1
    if args.command == "pin-org":
        try:
            if args.from_app is not None:
                defaults = old_defaults(args.from_app, SNAPSHOT_ORG_KEYS)
            else:
                defaults = config.real_profile().default_settings()
            result = pin_org(args.db, values_org(args.from_app), defaults,
                             stamp=datetime.now().strftime("%Y-%m-%d_%H%M%S"))
        except (RuntimeError, ValueError, OSError) as exc:
            print(exc)
            return 1
        print("Pinned: " + (", ".join(result["pinned"]) or "none"))
        print("Already stored: " + (", ".join(result["already_stored"]) or "none"))
        print("Backup: " + (result["backup"] or "none (no row to add)"))
        print("Snapshot: " + result["snapshot"])
        return 0
    if args.command == "verify-org":
        changed = verify_org(args.db, config.real_profile().default_settings())
        if not changed:
            now = effective(args.db, config.real_profile().default_settings(), PIN_ORG_KEYS)
            print("unchanged (" + ", ".join(f"{key} {now[key]}" for key in PIN_ORG_KEYS) + ")")
            return 0
        print(NO_SNAPSHOT_ORG if changed == [SNAPSHOT_MISSING] else "Changed: " + ", ".join(changed))
        return 1
    if args.command == "pin":
        try:
            if args.from_snapshot is not None:
                result = pin(args.db, snapshot_values(args.from_snapshot), today=date.today().isoformat(),
                             replace_snapshot=False)
            else:
                result = pin(args.db, old_defaults(args.from_app), today=date.today().isoformat())
        except (RuntimeError, ValueError, OSError) as exc:
            print(exc)
            return 1
        print("Pinned: " + (", ".join(result["pinned"]) or "none"))
        print("Already stored: " + (", ".join(result["already_stored"]) or "none"))
        print("Backup: " + result["backup"])
        print("Snapshot: " + result["snapshot"] + ("" if result["snapshot_written"] else " (kept as it was)"))
        return 0
    changed = verify(args.db, config.real_profile().default_settings())
    if not changed:
        print("unchanged")
        return 0
    print(NO_SNAPSHOT if changed == [SNAPSHOT_MISSING] else "Changed: " + ", ".join(changed))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
