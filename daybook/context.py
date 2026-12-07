"""The application context: one object that wires the modules together.

    ctx = build_context(profile)            # tests, scripts
    ctx = build_context(profile, with_jobs=True)  # the launcher

Modules receive ctx and reach each other through it (ctx.store, ctx.feed, ...).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Optional

from .config import Profile
from .db import Database, Settings
from .events import EventBus


@dataclass
class AppContext:
    profile: Profile
    db: Database
    settings: Settings
    events: EventBus
    store: Any = None            # store.Store
    feed: Any = None             # feed.Feed
    sync: Any = None             # vendor_sync.VendorSync
    mirror: Any = None           # mirror.Mirror
    backups: Any = None          # backups.Backups (daily copy on this PC, plus the one in the mirror)
    jobs: Any = None             # jobs.Jobs (None in tests unless asked for)
    port: Optional[int] = None   # port the server actually listens on (set by the launcher)
    shutdown: Optional[Callable[[], None]] = None   # set by the launcher; POST /api/quit calls it

    @property
    def listen_port(self) -> int:
        return int(self.port or self.settings.get("port"))

    def close(self) -> None:
        if self.jobs is not None:
            try:
                self.jobs.stop(flush=True)
            except Exception:
                pass
        self.db.close()


def build_context(profile: Profile, *, with_jobs: bool = False) -> AppContext:
    profile.ensure_dirs()
    db = Database(profile.db_path)
    try:
        db.migrate(profile.data_dir / "backups")    # before an upgrade, a copy beside the daily backups
        db.install_id()     # made once per database: /api/ping and the crash journal tell copies apart by it
    except BaseException:
        db.close()          # a refused or failed upgrade leaves no connection holding the file
        raise
    ctx = AppContext(profile=profile, db=db, settings=Settings(db, profile), events=EventBus())

    from .store import Store
    ctx.store = Store(ctx)
    from .feed import Feed
    ctx.feed = Feed(ctx)
    from .vendor_sync import VendorSync
    ctx.sync = VendorSync(ctx)
    from .mirror import Mirror
    ctx.mirror = Mirror(ctx)
    from .backups import Backups
    ctx.backups = Backups(ctx)
    if with_jobs:
        from .jobs import Jobs
        ctx.jobs = Jobs(ctx)
    return ctx
