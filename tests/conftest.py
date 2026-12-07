"""Shared fixtures. Every test runs against a temp profile; real paths are blocked.

Fixtures
    clock    pins daybook.dates to Tue Nov 3, 2026, 3:42 PM; clock.set(dt) / clock.advance(days=1)
    profile  temp profile with fake Vendors root and synthetic tracker, matrix, and people seed, the
             user name Dana Whitlock and the six seed topics (config.ACCEPTANCE_SEED_TOPICS)
    ctx      build_context(profile) (no background jobs)
    store    ctx.store
    client   FastAPI TestClient with the Host and write headers the app requires
    fresh_profile, fresh_ctx, fresh_client
             the same for a recipient's first launch: every source path "", no name, no seed topics
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from daybook import config, dates  # noqa: E402
from tests import builders  # noqa: E402

FIXED_NOW = datetime(2026, 11, 3, 15, 42, 0)   # Tuesday


class Clock:
    def __init__(self, now: datetime):
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def set(self, dt: datetime) -> None:
        self.now = dt

    def advance(self, **kwargs) -> None:
        self.now = self.now + timedelta(**kwargs)

    @property
    def today(self):
        return self.now.date()


@pytest.fixture(autouse=True)
def _guard_real_paths(monkeypatch, tmp_path):
    """No test may reach the real profile, a real source path through a default, or the real LOCALAPPDATA.

    The 5 source path defaults are blank (a new database has none), so a default can lead nowhere; the
    guard checks they stay blank. LOCALAPPDATA points at tmp_path / "LocalAppData" (not created) for the
    test and every child process it starts, so a new install's folders (places.data_dirs) are never made
    in the real one.
    """
    set_by_default = {key: config.DEFAULT_SETTINGS[key] for key in config.PATH_KEYS if config.DEFAULT_SETTINGS[key]}
    assert not set_by_default, f"source paths must default to blank: {set_by_default}"

    def _blocked():
        raise AssertionError("tests must not use the real profile")
    monkeypatch.setattr(config, "real_profile", _blocked)
    monkeypatch.delenv(config.ENV_PROFILE, raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "LocalAppData"))


@pytest.fixture
def clock():
    c = Clock(FIXED_NOW)
    dates.set_clock(c)
    yield c
    dates.set_clock(None)


@pytest.fixture
def profile(tmp_path, clock):
    root = tmp_path / "profile"
    builders.build_profile_sources(root, today=clock.today)
    # a set-up profile, as the tests were written for: a name and the six seed topics
    return config.custom_profile("test", root, user_name="Dana Whitlock", seed_topics=config.ACCEPTANCE_SEED_TOPICS)


@pytest.fixture
def ctx(profile):
    from daybook.context import build_context
    c = build_context(profile)
    yield c
    c.close()


@pytest.fixture
def store(ctx):
    return ctx.store


def _test_client(ctx):
    from fastapi.testclient import TestClient
    from daybook.app import create_app
    app = create_app(ctx)
    tc = TestClient(app, base_url=f"http://127.0.0.1:{ctx.listen_port}")
    tc.headers.update({"X-Daybook": "1", "X-Daybook-Client": "test-client"})
    return tc


@pytest.fixture
def client(ctx):
    return _test_client(ctx)


@pytest.fixture
def fresh_profile(tmp_path, clock):
    """A recipient's first launch: no source paths, no name (the defaults), no seed topics, Dry run."""
    return config.custom_profile("fresh", tmp_path / "fresh", sync_mode="dry_run",
                                 **dict.fromkeys(config.PATH_KEYS, ""))


@pytest.fixture
def fresh_ctx(fresh_profile):
    from daybook.context import build_context
    c = build_context(fresh_profile)
    yield c
    c.close()


@pytest.fixture
def fresh_client(fresh_ctx):
    return _test_client(fresh_ctx)
