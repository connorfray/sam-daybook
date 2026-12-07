"""SQLite storage (SPEC section 5): schema, migrations, settings.

One shared connection, opened with check_same_thread=False and guarded by a
re-entrant lock: FastAPI's worker threads and the background job thread all go
through Database.tx() (write transaction, BEGIN IMMEDIATE) or Database.read().
Nested tx() calls join the outer transaction.
"""
from __future__ import annotations

import copy
import json
import os
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional

from . import dates
from .config import Profile

SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS meta (
  key   TEXT PRIMARY KEY,
  value TEXT
);

CREATE TABLE IF NOT EXISTS settings (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL                       -- JSON
);

CREATE TABLE IF NOT EXISTS days (
  date       TEXT PRIMARY KEY,              -- 'YYYY-MM-DD'; a row exists while the day has live blocks
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS blocks (
  id          TEXT PRIMARY KEY,             -- UUID made by the client
  day         TEXT NOT NULL,                -- 'YYYY-MM-DD' of the daily note
  parent_id   TEXT,                         -- NULL = top level of the day
  position    REAL NOT NULL,                -- order among siblings, ascending
  kind        TEXT NOT NULL DEFAULT 'bullet', -- bullet | heading | task (derived from body)
  level       INTEGER NOT NULL DEFAULT 0,   -- heading level 1..3, else 0
  body        TEXT NOT NULL DEFAULT '',     -- raw text with prefix and tokens (parse.py)
  private     INTEGER NOT NULL DEFAULT 0,   -- explicit flag set by the user
  eff_private INTEGER NOT NULL DEFAULT 0,   -- computed: private, or an ancestor is, or task_ref's task is
  task_ref    TEXT,                         -- block id of the task this block is an update on
  collapsed   INTEGER NOT NULL DEFAULT 0,
  conflict_of TEXT,                         -- set on 'Conflicting copy' blocks: id of the block it clashed with
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL,
  updated_by  TEXT,                         -- client id of the window that last wrote it, or 'system'
  deleted_at  TEXT
);
CREATE INDEX IF NOT EXISTS ix_blocks_day ON blocks(day);
CREATE INDEX IF NOT EXISTS ix_blocks_parent ON blocks(parent_id);
CREATE INDEX IF NOT EXISTS ix_blocks_task_ref ON blocks(task_ref);
CREATE INDEX IF NOT EXISTS ix_blocks_deleted ON blocks(deleted_at);

CREATE TABLE IF NOT EXISTS categories (
  id             INTEGER PRIMARY KEY,
  name           TEXT NOT NULL,
  kind           TEXT NOT NULL,             -- vendor | topic
  aliases        TEXT NOT NULL DEFAULT '[]',-- JSON list
  folder_path    TEXT,                      -- absolute vendor folder path, or NULL
  folder_name    TEXT,                      -- raw folder name under the Vendors folder
  notes_filename TEXT,                      -- fixed at first write, e.g. 'Quillstream_Notes.md'
  sync_enabled   INTEGER NOT NULL DEFAULT 0,
  color          INTEGER NOT NULL DEFAULT 0,-- 0..9 palette index
  pinned         INTEGER NOT NULL DEFAULT 0,
  hidden         INTEGER NOT NULL DEFAULT 0,
  folder_missing INTEGER NOT NULL DEFAULT 0,
  source         TEXT NOT NULL DEFAULT 'user', -- folder | seed | user
  created_at     TEXT NOT NULL,
  updated_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS category_names (  -- names and aliases, unique case-insensitively
  name_key    TEXT PRIMARY KEY,               -- text.name_key(name)
  category_id INTEGER NOT NULL REFERENCES categories(id) ON DELETE CASCADE,
  is_alias    INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_category_names_cat ON category_names(category_id);

CREATE TABLE IF NOT EXISTS block_categories (
  block_id    TEXT NOT NULL REFERENCES blocks(id) ON DELETE CASCADE,
  category_id INTEGER NOT NULL REFERENCES categories(id) ON DELETE CASCADE,
  inherited   INTEGER NOT NULL,             -- 0 explicit tag on the block, 1 from an ancestor or the referenced task
  PRIMARY KEY (block_id, category_id)
);
CREATE INDEX IF NOT EXISTS ix_block_categories_cat ON block_categories(category_id);

CREATE TABLE IF NOT EXISTS people (
  id                 INTEGER PRIMARY KEY,
  name               TEXT NOT NULL UNIQUE COLLATE NOCASE,
  role               TEXT,
  org                TEXT,
  side               TEXT,                  -- Internal | Vendor | Reseller | NULL (people.SIDES, INTERNAL_ALIAS)
  email              TEXT,
  vendor_category_id INTEGER REFERENCES categories(id) ON DELETE SET NULL,
  active             INTEGER NOT NULL DEFAULT 1,
  notes              TEXT,
  source             TEXT,                  -- core_md | matrix_contacts | manual | inline
  locked_fields      TEXT NOT NULL DEFAULT '[]', -- JSON list of fields edited by hand
  created_at         TEXT NOT NULL,
  updated_at         TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
  block_id      TEXT PRIMARY KEY REFERENCES blocks(id) ON DELETE CASCADE,
  status        TEXT NOT NULL,              -- open | done | dropped
  due           TEXT,                       -- 'YYYY-MM-DD' or NULL
  waiting_on    INTEGER REFERENCES people(id) ON DELETE SET NULL,
  waiting_name  TEXT,                       -- name in the wait token (kept even when no person matches)
  waiting_since TEXT,                       -- date the wait token last changed
  opened_on     TEXT NOT NULL,              -- day of the note the task was written in
  closed_on     TEXT                        -- real date it was closed; NULL while open
);
CREATE INDEX IF NOT EXISTS ix_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS ix_tasks_waiting ON tasks(waiting_on);

CREATE TABLE IF NOT EXISTS feed_rows (
  row_key TEXT PRIMARY KEY,                 -- 'tracker:<title key>#<n>' or 'matrix:<agreement_id>|<type>|<date>'
  source  TEXT NOT NULL,                    -- tracker | matrix
  title   TEXT NOT NULL,                    -- tracker Title, or matrix vendor
  fields  TEXT NOT NULL,                    -- JSON: column -> value (dates as ISO, unparseable as text)
  status  TEXT,                             -- tracker Renewal Status or matrix status
  active  INTEGER NOT NULL DEFAULT 1,       -- 0 once a refresh no longer sees the row
  seen_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS feed_links (
  row_key     TEXT NOT NULL,
  category_id INTEGER NOT NULL REFERENCES categories(id) ON DELETE CASCADE,
  mode        TEXT NOT NULL,                -- auto | link | unlink (manual link and unlink win over auto)
  PRIMARY KEY (row_key, category_id)
);

CREATE TABLE IF NOT EXISTS sync_state (
  category_id        INTEGER PRIMARY KEY REFERENCES categories(id) ON DELETE CASCADE,
  status             TEXT NOT NULL DEFAULT 'none',
  file_path          TEXT,
  written_hash       TEXT,                  -- sha256 of the bytes the app last wrote
  basis_hash         TEXT,                  -- sha256 of the content without the 'As of' line
  content_changed_at TEXT,                  -- the 'As of' time
  last_written_at    TEXT,
  last_error         TEXT,
  attempts           INTEGER NOT NULL DEFAULT 0,
  next_retry_at      TEXT,
  detail             TEXT
);

CREATE TABLE IF NOT EXISTS sync_events (
  id          INTEGER PRIMARY KEY,
  at          TEXT NOT NULL,
  category_id INTEGER,
  path        TEXT,
  action      TEXT,                         -- write | create | skip | pause | error | plan
  result      TEXT,
  bytes       INTEGER,
  hash        TEXT,
  detail      TEXT
);

CREATE TABLE IF NOT EXISTS mirror_state (
  rel_path     TEXT PRIMARY KEY,            -- path relative to the mirror root
  basis_hash   TEXT,
  written_hash TEXT,
  written_at   TEXT
);

CREATE VIRTUAL TABLE IF NOT EXISTS search_fts USING fts5(
  kind UNINDEXED,                           -- block | category | person
  ref UNINDEXED,                            -- block id, category id, or person id (as text)
  day UNINDEXED,                            -- block day, else ''
  text,
  tokenize = 'unicode61 remove_diacritics 2'
);
"""

MIGRATIONS: List[str] = [SCHEMA_V1]

NEWER_DATABASE = ("This database was made by a newer SAM Daybook (version {n}). "
                  "Use that copy, or ask for the newer version.")


class NewerDatabase(RuntimeError):
    """The stored schema version is above len(MIGRATIONS): a newer copy of the app upgraded this database, and this
    copy could misread it or write what the newer one does not expect. The message is the sentence the launcher
    shows."""

    def __init__(self, version: int) -> None:
        super().__init__(NEWER_DATABASE.format(n=version))
        self.version = version


class Database:
    def __init__(self, path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self._depth = 0
        self._install_id: Optional[str] = None
        self.conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None, timeout=10)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.execute("PRAGMA busy_timeout=10000")
        self.conn.execute("PRAGMA synchronous=NORMAL")

    # -- transactions ---------------------------------------------------------
    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """Write transaction. Re-entrant: an inner tx() joins the outer one."""
        with self.lock:
            outer = self._depth == 0
            if outer:
                self.conn.execute("BEGIN IMMEDIATE")
            self._depth += 1
            try:
                yield self.conn
            except BaseException:
                self._depth -= 1
                if outer:
                    self.conn.execute("ROLLBACK")
                raise
            else:
                self._depth -= 1
                if outer:
                    self.conn.execute("COMMIT")

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        with self.lock:
            yield self.conn

    @property
    def in_tx(self) -> bool:
        return self._depth > 0

    # -- helpers --------------------------------------------------------------
    def all(self, sql: str, params: Iterable[Any] = ()) -> List[sqlite3.Row]:
        with self.lock:
            return self.conn.execute(sql, tuple(params)).fetchall()

    def one(self, sql: str, params: Iterable[Any] = ()) -> Optional[sqlite3.Row]:
        with self.lock:
            return self.conn.execute(sql, tuple(params)).fetchone()

    def scalar(self, sql: str, params: Iterable[Any] = ()) -> Any:
        row = self.one(sql, params)
        return None if row is None else row[0]

    def execute(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self.lock:
            return self.conn.execute(sql, tuple(params))

    # -- lifecycle ------------------------------------------------------------
    def migrate(self, backup_dir: Optional[Path] = None) -> int:
        """Bring the schema up to len(MIGRATIONS) and return its version.

        Each pending step runs its script and the schema_version bump in one transaction, so a step that fails
        leaves both as they were, and the next start tries it again. Before the first pending step of a database
        that has a version (not a new one), backup_dir gets a copy of it, pre_v{target}_{YYYY-MM-DD}.db, and no
        step runs without that copy (none is made when backup_dir is None). A stored version above
        len(MIGRATIONS) raises NewerDatabase, and nothing is changed.
        """
        with self.lock:
            self.conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
            row = self.conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            version = int(row[0]) if row else 0
            if version > len(MIGRATIONS):
                raise NewerDatabase(version)
            pending = [(target, script) for target, script in enumerate(MIGRATIONS, start=1) if target > version]
            if pending and version > 0 and backup_dir is not None:
                self._copy_before_upgrade(Path(backup_dir), pending[0][0])
            for target, script in pending:
                self._run_step(target, script)
                version = target
            return version

    def _run_step(self, target: int, script: str) -> None:
        """Run one migration script and set schema_version to target, in one transaction.

        executescript runs the whole text, from BEGIN to COMMIT. A statement that fails stops it with the
        transaction still open, so it is rolled back here: nothing of the step stays, on disk or on this connection.
        """
        bump = (f"INSERT INTO meta(key, value) VALUES('schema_version', '{target:d}') "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value;")
        try:
            self.conn.executescript("BEGIN IMMEDIATE;\n" + script + "\n;\n" + bump + "\nCOMMIT;")
        except BaseException:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise

    def _copy_before_upgrade(self, backup_dir: Path, target: int) -> Path:
        """backup_dir\\pre_v{target}_{YYYY-MM-DD}.db: a copy of the database as it is before step target.

        VACUUM INTO a staging file beside it (pre_v{target}.part), flushed, then moved onto that name: a copy cut
        short never has it, and a second try on the same day (the step failed) replaces the first copy with this
        newer one. VACUUM INTO refuses a file that exists, so a staging file left by a try cut short goes first.
        """
        dest = backup_dir / f"pre_v{target}_{dates.today_iso()}.db"
        staging = backup_dir / f"pre_v{target}.part"
        backup_dir.mkdir(parents=True, exist_ok=True)
        staging.unlink(missing_ok=True)
        self.conn.execute("VACUUM INTO ?", (str(staging),))
        with open(staging, "r+b") as f:     # SQLite does not flush it; Windows flushes only a writable handle
            os.fsync(f.fileno())
        os.replace(staging, dest)
        return dest

    def install_id(self) -> str:
        """This database's install id: 32 hex characters, made the first time it is asked for and kept in meta.

        Another copy of the app on this PC has its own database, so its own id. The launcher opens a window only on
        a server that answers /api/ping with this id, and a window replays only crash journals written for it, so
        two copies never open each other's window or save each other's notes. Call after migrate().
        """
        if self._install_id is None:
            with self.tx() as c:
                c.execute("INSERT OR IGNORE INTO meta(key, value) VALUES('install_id', ?)", (uuid.uuid4().hex,))
                self._install_id = str(c.execute("SELECT value FROM meta WHERE key='install_id'").fetchone()[0])
        return self._install_id

    def vacuum_into(self, dest) -> None:
        """Consistent copy of the live database (used by the daily backup)."""
        with self.lock:
            self.conn.execute("VACUUM INTO ?", (str(dest),))

    def close(self) -> None:
        with self.lock:
            try:
                self.conn.close()
            except sqlite3.Error:
                pass


class Settings:
    """Typed view over the settings table: stored JSON values over profile defaults."""

    def __init__(self, db: Database, profile: Profile):
        self.db = db
        self.profile = profile
        self._defaults = profile.default_settings()

    def defaults(self) -> Dict[str, Any]:
        return copy.deepcopy(self._defaults)

    def get(self, key: str, default: Any = None) -> Any:
        row = self.db.one("SELECT value FROM settings WHERE key=?", (key,))
        if row is not None:
            return json.loads(row["value"])
        if key in self._defaults:
            return copy.deepcopy(self._defaults[key])
        return default

    def is_stored(self, key: str) -> bool:
        return self.db.one("SELECT 1 FROM settings WHERE key=?", (key,)) is not None

    def set(self, key: str, value: Any) -> None:
        self.update({key: value})

    def update(self, values: Dict[str, Any]) -> None:
        with self.db.tx() as c:
            for key, value in values.items():
                c.execute(
                    "INSERT INTO settings(key, value) VALUES(?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (key, json.dumps(value)))

    def delete(self, key: str) -> None:
        with self.db.tx() as c:
            c.execute("DELETE FROM settings WHERE key=?", (key,))

    def all(self) -> Dict[str, Any]:
        merged = self.defaults()
        for row in self.db.all("SELECT key, value FROM settings"):
            merged[row["key"]] = json.loads(row["value"])
        return merged
