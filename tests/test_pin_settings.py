"""scripts/pin_settings.py: keep a copy's effective settings across an upgrade.

Before the defaults go blank, the pin stores the old defaults of the 5 paths and the name
as settings rows, only where no row exists, so the app reads the same values after the switch. These
tests run it against the ctx fixture's temp database (closed first, as after Quit) and a fake old
checkout shaped like today's daybook/config.py with made-up paths. Nothing here reads or writes the
real profile.
"""
from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
from contextlib import closing, contextmanager
from pathlib import Path

import pytest

from daybook import config
from daybook.__main__ import InstanceLock
from daybook.db import Database, Settings

ROOT = Path(__file__).resolve().parent.parent
QUIT_FIRST = "Quit SAM Daybook first, then run this again."
BLANK = "The old defaults are blank. Point --from-app at the app folder before the change."


def load_pin_settings():
    spec = importlib.util.spec_from_file_location("pin_settings", ROOT / "scripts" / "pin_settings.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pin_settings = load_pin_settings()

OLD_PATHS = {
    "mirror_root": r"D:\Notes\Daybook",
    "vendors_root": r"D:\Vendors",
    "tracker_path": r"D:\Sources\Renewals.xlsx",
    "matrix_path": r"D:\Sources\Matrix.xlsx",
    "people_seed_path": r"D:\Sources\People.md",
}
OLD_NAME = "Robin Hale"

# Shaped like daybook/config.py before its defaults went blank: standard library only, postponed annotations and a
# dataclass, REAL_PATHS merged into DEFAULT_SETTINGS, and real_profile() with no defaults of its own.
CONFIG_TEMPLATE = '''\
"""Profiles and settings defaults (a stand-in for daybook/config.py before the defaults went blank)."""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict

APP_DIR = Path(__file__).resolve().parent.parent

REAL_PATHS: Dict[str, str] = __PATHS__

DEFAULT_SETTINGS: Dict[str, Any] = {
    **REAL_PATHS,
    "port": 8770,
    "sync_mode": "dry_run",
    "hidden_folders": [],
    "start_at_login": False,
    "user_name": __NAME__,
    "theme": "system",
    "servicenow_base_url": __SNOW__,
}


@dataclass(frozen=True)
class Profile:
    name: str
    root: Path
    data_dir: Path
    logs_dir: Path
    defaults: Dict[str, Any] = field(default_factory=dict)

    def default_settings(self) -> Dict[str, Any]:
        merged = copy.deepcopy(DEFAULT_SETTINGS)
        merged.update(copy.deepcopy(self.defaults))
        return merged


def real_profile() -> Profile:
    return Profile("real", APP_DIR, APP_DIR / "data", APP_DIR / "logs", {})
'''


def make_checkout(app_dir: Path, paths=None, name: str = OLD_NAME, snow: str = "https://larkfield.service-now.example") -> Path:
    """Write app_dir/daybook/config.py from the template; returns app_dir. snow is its ServiceNow default, an
    address before the change and blank after it."""
    text = CONFIG_TEMPLATE.replace("__PATHS__", repr(dict(OLD_PATHS if paths is None else paths)))
    (app_dir / "daybook").mkdir(parents=True)
    text = text.replace("__NAME__", repr(name)).replace("__SNOW__", repr(snow))
    (app_dir / "daybook" / "config.py").write_text(text, encoding="utf-8")
    return app_dir


@contextmanager
def held(lock: InstanceLock):
    """Hold the instance lock for the block, as a running SAM Daybook does."""
    assert lock.acquire()
    try:
        yield lock
    finally:
        lock.release()


def rows(db_path: Path) -> dict:
    """The settings table as {key: raw JSON text}."""
    with closing(sqlite3.connect(str(db_path))) as conn:
        return dict(conn.execute("SELECT key, value FROM settings").fetchall())


def stored(db_path: Path, key: str):
    raw = rows(db_path).get(key)
    return None if raw is None else json.loads(raw)


def put_row(db_path: Path, key: str, value) -> None:
    """Store a setting the way Settings.update does."""
    with closing(sqlite3.connect(str(db_path))) as conn, conn:
        conn.execute("INSERT INTO settings(key, value) VALUES(?, ?) "
                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, json.dumps(value)))


def delete_row(db_path: Path, key: str) -> None:
    with closing(sqlite3.connect(str(db_path))) as conn, conn:
        conn.execute("DELETE FROM settings WHERE key=?", (key,))


@pytest.fixture
def db(ctx):
    """The ctx fixture's database file, closed first, as the pin finds one after Quit."""
    ctx.close()
    return Path(ctx.profile.db_path)


@pytest.fixture
def values(tmp_path):
    """What old_defaults returns for a checkout shaped like one from before the change."""
    return pin_settings.old_defaults(make_checkout(tmp_path / "old"))


@pytest.fixture
def blank_defaults():
    """config.DEFAULT_SETTINGS with the 5 paths and user_name blank: what the change makes the defaults."""
    return dict(config.DEFAULT_SETTINGS, **{key: "" for key in config.PATH_KEYS + ("user_name",)})


# ---------------------------------------------------------------------------
# pin
# ---------------------------------------------------------------------------

def test_pin_writes_only_missing_keys_and_backs_up_first(db, values):
    put_row(db, "user_name", "Pat")                                   # user_name already stored as "Pat"
    before = rows(db)
    res = pin_settings.pin(db, values, today="2026-11-03")
    assert sorted(res["pinned"]) == sorted(config.PATH_KEYS) and res["already_stored"] == ["user_name"]
    assert (db.parent / "pre_pin_2026-11-03.db").is_file() and stored(db, "user_name") == "Pat"
    # each new row is the JSON text Settings.update writes, and no other row changed
    assert rows(db) == dict(before, **{key: json.dumps(values[key]) for key in config.PATH_KEYS})
    # the backup holds the database as it was before the new rows
    assert res["backup"] == str(db.parent / "pre_pin_2026-11-03.db") and rows(res["backup"]) == before
    # the snapshot holds the effective values: stored rows first, then the old defaults
    assert res["snapshot"] == str(db.parent / "usb_pin_snapshot.json")
    snapshot = json.loads(Path(res["snapshot"]).read_text(encoding="utf-8"))
    assert snapshot == dict(values, user_name="Pat") and list(snapshot) == list(pin_settings.SNAPSHOT_KEYS)


def test_pin_twice_changes_nothing(db, values):
    pin_settings.pin(db, values, today="2026-11-03")
    after_first, backup = rows(db), (db.parent / "pre_pin_2026-11-03.db").read_bytes()
    again = pin_settings.pin(db, values, today="2026-11-03")
    assert again["pinned"] == [] and again["already_stored"] == list(pin_settings.PIN_KEYS)
    assert rows(db) == after_first
    assert (db.parent / "pre_pin_2026-11-03.db").read_bytes() == backup        # the first backup is kept


def test_pin_refuses_while_the_app_holds_the_lock(db, values):
    with held(InstanceLock(db.parent / "instance.lock")), pytest.raises(RuntimeError, match="Quit SAM Daybook"):
        pin_settings.pin(db, values, today="2026-11-03")
    assert stored(db, "vendors_root") is None
    assert not (db.parent / "pre_pin_2026-11-03.db").exists() and not (db.parent / "usb_pin_snapshot.json").exists()


def test_pin_holds_the_lock_until_it_returns(db, values, monkeypatch):
    seen = []
    read_back = pin_settings.effective

    def spy(db_path, defaults):                       # pin reads the effective values back after its insert
        seen.append(pin_settings.stopped(db))
        return read_back(db_path, defaults)

    monkeypatch.setattr(pin_settings, "effective", spy)
    pin_settings.pin(db, values, today="2026-11-03")
    assert seen == [False] and pin_settings.stopped(db) is True


@pytest.mark.parametrize("blank", ["", "   ", None])
def test_pin_refuses_blank_old_defaults(db, values, blank):           # --from-app pointed at the new code
    with pytest.raises(ValueError, match="old defaults are blank"):
        pin_settings.pin(db, dict(values, vendors_root=blank), today="2026-11-03")
    assert not (db.parent / "pre_pin_2026-11-03.db").exists()
    assert stored(db, "mirror_root") is None and not (db.parent / "usb_pin_snapshot.json").exists()


def test_a_blank_old_value_is_not_needed_where_a_row_is_stored(db, values):
    put_row(db, "user_name", "Pat")
    res = pin_settings.pin(db, dict(values, user_name=""), today="2026-11-03")
    assert res["already_stored"] == ["user_name"] and stored(db, "user_name") == "Pat"


def test_the_app_reads_the_pinned_values(db, values, profile):
    pin_settings.pin(db, values, today="2026-11-03")
    database = Database(db)
    try:
        settings = Settings(database, profile)
        assert settings.get("vendors_root") == values["vendors_root"]
        assert {key: settings.get(key) for key in pin_settings.PIN_KEYS} == {
            key: values[key] for key in pin_settings.PIN_KEYS}
    finally:
        database.close()


# ---------------------------------------------------------------------------
# stopped, old_defaults, effective, verify
# ---------------------------------------------------------------------------

def test_stopped_reports_a_running_app(db):
    assert pin_settings.stopped(db) is True
    with held(InstanceLock(db.parent / "instance.lock")):                # held() fails if stopped kept it
        assert pin_settings.stopped(db) is False


def test_old_defaults_reads_another_checkout(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "dont_write_bytecode", False)               # as if -B were left off
    old = make_checkout(tmp_path / "old")
    assert pin_settings.old_defaults(tmp_path / "old")["vendors_root"] == r"D:\Vendors"
    assert pin_settings.old_defaults(old) == dict(OLD_PATHS, user_name=OLD_NAME, port=8770,
                                                  sync_mode="dry_run", start_at_login=False)
    assert [p.name for p in (old / "daybook").iterdir()] == ["config.py"]     # no __pycache__ left there
    assert sys.dont_write_bytecode is False


def test_effective_reads_stored_values_over_defaults_without_writing(db, values, tmp_path):
    put_row(db, "port", 8771)
    assert pin_settings.effective(db, values) == dict(values, port=8771)
    missing = tmp_path / "missing.db"
    with pytest.raises(sqlite3.OperationalError):
        pin_settings.effective(missing, values)
    assert not missing.exists()                                          # mode=ro never creates a file


def test_verify_reports_a_changed_effective_value(db, values, blank_defaults):
    pin_settings.pin(db, values, today="2026-11-03")
    assert pin_settings.verify(db, blank_defaults) == []
    delete_row(db, "vendors_root")
    assert pin_settings.verify(db, blank_defaults) == ["vendors_root"]
    put_row(db, "port", 8771)
    assert pin_settings.verify(db, blank_defaults) == ["vendors_root", "port"]


def test_verify_without_a_snapshot_fails(db, blank_defaults):           # the pin was skipped
    assert pin_settings.verify(db, blank_defaults) == ["snapshot missing"]


# ---------------------------------------------------------------------------
# The command line an upgrade runs
# ---------------------------------------------------------------------------

def test_the_upgrade_commands(db, tmp_path, monkeypatch, capsys):
    def run(*argv):
        code = pin_settings.main(list(argv))
        return code, capsys.readouterr().out.strip()

    assert run("stopped", "--db", str(db)) == (0, "stopped")
    with held(InstanceLock(db.parent / "instance.lock")):
        assert run("stopped", "--db", str(db)) == (1, QUIT_FIRST)
    # verify reads the running code's real profile defaults; here a stand-in with no folders
    real = config.Profile("real", tmp_path, tmp_path / "real-data", tmp_path / "real-logs", {})
    monkeypatch.setattr(config, "real_profile", lambda: real)
    assert run("verify", "--db", str(db)) == (1, "No snapshot: run pin first.")

    new = make_checkout(tmp_path / "new", paths={key: "" for key in OLD_PATHS}, name="")
    assert run("pin", "--from-app", str(new), "--db", str(db)) == (1, BLANK)
    code, out = run("pin", "--from-app", str(make_checkout(tmp_path / "old")), "--db", str(db))
    assert code == 0 and "Pinned: " + ", ".join(pin_settings.PIN_KEYS) in out
    assert run("verify", "--db", str(db)) == (0, "unchanged")
    delete_row(db, "vendors_root")
    assert run("verify", "--db", str(db)) == (1, "Changed: vendors_root")

    missing = tmp_path / "nowhere" / "daybook.db"
    assert run("stopped", "--db", str(missing)) == (1, f"No database at {missing}.")
    assert not missing.parent.exists()                                   # no folder or lock file made


# ---------------------------------------------------------------------------
# After the upgrade: a backup from before it holds none of the pinned rows
# ---------------------------------------------------------------------------

def test_pin_from_the_snapshot_repairs_a_backup_from_before_the_upgrade(db, values, blank_defaults, capsys):
    first = pin_settings.pin(db, values, today="2026-11-03")
    snapshot = Path(first["snapshot"])
    written = snapshot.read_bytes()
    db.write_bytes(Path(first["backup"]).read_bytes())                # restore the copy from before the pin
    assert all(stored(db, key) is None for key in pin_settings.PIN_KEYS)
    code = pin_settings.main(["pin", "--from-snapshot", str(snapshot), "--db", str(db)])
    out = capsys.readouterr().out
    assert code == 0 and "Pinned: " + ", ".join(pin_settings.PIN_KEYS) in out
    assert {key: stored(db, key) for key in pin_settings.PIN_KEYS} == {key: values[key] for key in pin_settings.PIN_KEYS}
    assert snapshot.read_bytes() == written                              # the first snapshot is kept as it was
    assert pin_settings.verify(db, blank_defaults) == []
    assert pin_settings.main(["pin", "--from-snapshot", str(snapshot), "--db", str(db)]) == 0     # twice: no change
    assert "Pinned: none" in capsys.readouterr().out


def test_pin_from_a_snapshot_refuses_a_blank_value(db, tmp_path, capsys):
    snap = tmp_path / "snapshot.json"
    snap.write_text(json.dumps(dict(dict.fromkeys(pin_settings.SNAPSHOT_KEYS, r"D:\x"), user_name="")), encoding="utf-8")
    assert pin_settings.main(["pin", "--from-snapshot", str(snap), "--db", str(db)]) == 1
    assert capsys.readouterr().out.strip() == (
        "The snapshot has no value for user_name. Use the usb_pin_snapshot.json that the pin wrote.")
    assert stored(db, "vendors_root") is None and not list(db.parent.glob("pre_pin_*"))
    assert not (db.parent / "usb_pin_snapshot.json").exists()
    with pytest.raises(SystemExit):                                       # one source of values, not both
        pin_settings.main(["pin", "--from-snapshot", str(snap), "--from-app", str(tmp_path), "--db", str(db)])
    with pytest.raises(SystemExit):
        pin_settings.main(["pin", "--db", str(db)])


# ---------------------------------------------------------------------------
# The three organization settings, stored with an example organization's values before the upgrade
# ---------------------------------------------------------------------------

ORG_VALUES = {"servicenow_base_url": "https://larkfield.service-now.example", "fiscal_year_start_month": 7,
              "organization_name": "Larkfield"}
STAMP = "2026-11-17_160501"
BACKUP_ORG = "pre_pin_org_2026-11-17_160501.db"
SNAPSHOT_ORG = "usb_pin_snapshot_org.json"


@pytest.fixture
def first_pin(db, values):
    """A database as the first pin left it: the 6 rows pinned, its backup and its snapshot beside it."""
    pin_settings.pin(db, values, today="2026-11-07")
    files = {name: (db.parent / name).read_bytes() for name in ("pre_pin_2026-11-07.db", "usb_pin_snapshot.json")}
    return files


def first_pin_left_as_it_was(db, files) -> bool:
    return {name: (db.parent / name).read_bytes() for name in files} == files


def test_pin_org_adds_only_the_missing_rows_after_a_backup(db, values, first_pin):
    put_row(db, "servicenow_base_url", "https://acme.service-now.com")       # set by hand in Settings once
    before = rows(db)
    res = pin_settings.pin_org(db, ORG_VALUES, values, stamp=STAMP)
    assert res["pinned"] == ["fiscal_year_start_month", "organization_name"]
    assert res["already_stored"] == ["servicenow_base_url"]
    assert rows(db) == dict(before, fiscal_year_start_month="7", organization_name='"Larkfield"')   # as Settings.update writes
    assert res["backup"] == str(db.parent / BACKUP_ORG) and rows(res["backup"]) == before
    assert res["snapshot"] == str(db.parent / SNAPSHOT_ORG)
    snapshot = json.loads((db.parent / SNAPSHOT_ORG).read_text(encoding="utf-8"))
    assert list(snapshot) == list(pin_settings.SNAPSHOT_ORG_KEYS)
    assert snapshot == dict(pin_settings.effective(db, values), servicenow_base_url="https://acme.service-now.com",
                            fiscal_year_start_month=7, organization_name="Larkfield")
    assert first_pin_left_as_it_was(db, first_pin) and sorted(p.name for p in db.parent.glob("pre_pin_*")) == [
        "pre_pin_2026-11-07.db", BACKUP_ORG]


def test_pin_org_twice_adds_nothing(db, values, first_pin):
    first = pin_settings.pin_org(db, ORG_VALUES, values, stamp=STAMP)
    assert first["pinned"] == list(pin_settings.PIN_ORG_KEYS) and first["already_stored"] == []
    after_first, snapshot = rows(db), (db.parent / SNAPSHOT_ORG).read_bytes()
    again = pin_settings.pin_org(db, ORG_VALUES, values, stamp="2026-11-17_170000")
    assert (again["pinned"], again["already_stored"], again["backup"]) == ([], list(pin_settings.PIN_ORG_KEYS), None)
    assert rows(db) == after_first and (db.parent / SNAPSHOT_ORG).read_bytes() == snapshot
    assert [p.name for p in db.parent.glob("pre_pin_org_*")] == [BACKUP_ORG] and first_pin_left_as_it_was(db, first_pin)


def test_pin_org_refuses_while_the_app_holds_the_lock(db, values):
    with held(InstanceLock(db.parent / "instance.lock")), pytest.raises(RuntimeError, match="^Quit SAM Daybook"):
        pin_settings.pin_org(db, ORG_VALUES, values, stamp=STAMP)
    assert not any(stored(db, key) is not None for key in pin_settings.PIN_ORG_KEYS)
    assert not list(db.parent.glob("pre_pin_*")) and not (db.parent / SNAPSHOT_ORG).exists()


@pytest.mark.parametrize("key,blank", [("servicenow_base_url", ""), ("servicenow_base_url", "  "),
                                       ("servicenow_base_url", None), ("organization_name", ""),
                                       ("fiscal_year_start_month", None), ("fiscal_year_start_month", 0),
                                       ("fiscal_year_start_month", "7")])
def test_pin_org_refuses_a_blank_or_wrong_value_before_writing(db, values, key, blank):
    """A blank address is what --from-app reads from the new code (pointed at the folder after the upgrade)."""
    with pytest.raises(ValueError) as refused:
        pin_settings.pin_org(db, dict(ORG_VALUES, **{key: blank}), values, stamp=STAMP)
    assert str(refused.value) == (BLANK if key == "servicenow_base_url" else pin_settings.BAD_ORG.format(key=key))
    assert not any(stored(db, k) is not None for k in pin_settings.PIN_ORG_KEYS)
    assert not list(db.parent.glob("pre_pin_*")) and not (db.parent / SNAPSHOT_ORG).exists()
    put_row(db, key, ORG_VALUES[key])                     # a value that is stored already is not needed
    assert key in pin_settings.pin_org(db, dict(ORG_VALUES, **{key: blank}), values, stamp=STAMP)["already_stored"]


def test_values_org_read_the_old_codes_servicenow_address(tmp_path):
    assert pin_settings.values_org(make_checkout(tmp_path / "old")) == ORG_VALUES
    assert pin_settings.values_org(None) == ORG_VALUES                     # the example address, as the old default
    custom = make_checkout(tmp_path / "custom", snow="https://acme.service-now.com")
    assert pin_settings.values_org(custom)["servicenow_base_url"] == "https://acme.service-now.com"
    assert pin_settings.values_org(make_checkout(tmp_path / "new", snow=""))["servicenow_base_url"] == ""


def test_verify_org_after_the_upgrade(db, values, blank_defaults, first_pin):
    """Under the new code's defaults (blank address, January, no organization) the effective values are still the
    three pinned ones, and the first pin's keys did not move; the app reads them too."""
    assert pin_settings.verify_org(db, blank_defaults) == ["snapshot missing"]
    pin_settings.pin_org(db, ORG_VALUES, values, stamp=STAMP)
    assert pin_settings.verify_org(db, blank_defaults) == []
    database = Database(db)
    try:
        settings = Settings(database, config.custom_profile("real", db.parent.parent))
        assert {key: settings.get(key) for key in pin_settings.PIN_ORG_KEYS} == ORG_VALUES
    finally:
        database.close()
    delete_row(db, "organization_name")
    put_row(db, "port", 8771)
    assert pin_settings.verify_org(db, blank_defaults) == ["organization_name", "port"]


def test_the_upgrade_commands_for_org(db, tmp_path, monkeypatch, capsys):
    """What an upgrade runs: stopped, then pin-org before the upgrade (it reads the old
    code's address from the app folder), then verify-org after it (the new code's defaults)."""
    def run(*argv):
        code = pin_settings.main(list(argv))
        return code, capsys.readouterr().out.strip()

    old, new = make_checkout(tmp_path / "old"), make_checkout(tmp_path / "new", snow="")
    real = config.Profile("real", tmp_path, tmp_path / "real-data", tmp_path / "real-logs", {})
    monkeypatch.setattr(config, "real_profile", lambda: real)            # the running code's defaults (new)
    assert run("pin", "--from-app", str(old), "--db", str(db))[0] == 0  # the first pin
    assert run("verify-org", "--db", str(db)) == (1, "No snapshot: run pin-org first.")
    with held(InstanceLock(db.parent / "instance.lock")):
        assert run("pin-org", "--from-app", str(old), "--db", str(db)) == (1, QUIT_FIRST)
    assert run("pin-org", "--from-app", str(new), "--db", str(db)) == (1, BLANK)
    code, out = run("pin-org", "--from-app", str(old), "--db", str(db))
    lines = out.splitlines()
    assert code == 0 and lines[:2] == ["Pinned: servicenow_base_url, fiscal_year_start_month, organization_name",
                                       "Already stored: none"], out
    backup = next(db.parent.glob("pre_pin_org_*.db"))
    assert lines[2:] == [f"Backup: {backup}", f"Snapshot: {db.parent / SNAPSHOT_ORG}"], out
    assert run("verify-org", "--db", str(db)) == (0, "unchanged (servicenow_base_url https://larkfield.service-now.example, "
                                                     "fiscal_year_start_month 7, organization_name Larkfield)")
    assert run("pin-org", "--from-app", str(old), "--db", str(db)) == (0, "\n".join([
        "Pinned: none", "Already stored: servicenow_base_url, fiscal_year_start_month, organization_name",
        "Backup: none (no row to add)", f"Snapshot: {db.parent / SNAPSHOT_ORG}"]))
    assert run("verify", "--db", str(db)) == (0, "unchanged")           # the first pin's own check still passes
    delete_row(db, "fiscal_year_start_month")
    assert run("verify-org", "--db", str(db)) == (1, "Changed: fiscal_year_start_month")
