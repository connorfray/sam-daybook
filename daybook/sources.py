"""Where each source stands: not set up, found, will be created, not found, or not reachable.

A source is one of the five paths in Settings, Paths. A blank path means "not set up": the feed, the people
seed, the vendor rescan and the mirror then read nothing, warn about nothing and log nothing for it, and
every view can ask for the states ("sources" in GET /api/bootstrap and GET or PATCH /api/settings). A
source that is set but missing keeps its warning where it is read.

    mirror       mirror_root       the folder Claude reads; created on the first write when its parent exists
    vendors      vendors_root      the Vendors folder, one subfolder per vendor
    tracker      tracker_path      the renewals tracker (.xlsx)
    matrix       matrix_path       the contract matrix (.xlsx)
    people_seed  people_seed_path  the people file (.md)

state_of looks at one path with os.path.isfile and os.path.isdir only, so it never opens a file.
source_states checks each set path in a thread of its own and waits 1 s for all of them together: a check
that has not answered by then (a network share that does not respond) reads "not_reachable", so a share
never holds up a page (SPEC 4: Today in under 2 s). The threads are daemon threads, so a check still
waiting on a share never delays Quit.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

log = logging.getLogger("daybook.sources")

NAMES = ("mirror", "vendors", "tracker", "matrix", "people_seed")
KEYS: Dict[str, str] = {"mirror": "mirror_root", "vendors": "vendors_root", "tracker": "tracker_path",
                        "matrix": "matrix_path", "people_seed": "people_seed_path"}
FOLDERS = ("mirror", "vendors")          # the other sources are files

NOT_SET_UP = "not_set_up"
FOUND = "found"
WILL_BE_CREATED = "will_be_created"
NOT_FOUND = "not_found"
NOT_REACHABLE = "not_reachable"

DEADLINE_S = 1.0                         # for every check together


def state_of(name: str, path: str) -> str:
    """not_set_up (blank), found, will_be_created (the mirror only: missing, with an existing parent
    folder), or not_found. A folder source must be a folder and a file source a file."""
    if name not in KEYS:
        raise ValueError(f"Unknown source: {name}")
    text = str(path or "").strip()
    if not text:
        return NOT_SET_UP
    if name not in FOLDERS:
        return FOUND if os.path.isfile(text) else NOT_FOUND
    if os.path.isdir(text):
        return FOUND
    # the mirror makes its folder on the first write when the folder above exists (Mirror._ensure_parent)
    if name == "mirror" and not os.path.isfile(text) and os.path.isdir(Path(os.path.abspath(text)).parent):
        return WILL_BE_CREATED
    return NOT_FOUND


class _Check(threading.Thread):
    """state_of(source, path) in a daemon thread; state stays None until it answers."""

    def __init__(self, source: str, path: str) -> None:
        super().__init__(name=f"daybook-source-{source}", daemon=True)
        self.source = source
        self.path = path
        self.state: Optional[str] = None

    def run(self) -> None:
        try:
            # through the module, so a test can replace state_of
            self.state = state_of(self.source, self.path)
        except Exception:
            log.warning("could not check the %s path %s", self.source, self.path, exc_info=True)
            self.state = NOT_REACHABLE


def source_states(ctx) -> Dict[str, Dict[str, Any]]:
    """{name: {"state", "path"}} for the sources in NAMES order. The mirror entry also has
    "last_written_at": the newest mirror_state.written_at, or None before the first write."""
    paths = {name: str(ctx.settings.get(KEYS[name]) or "").strip() for name in NAMES}
    last_written_at = ctx.db.scalar("SELECT MAX(written_at) FROM mirror_state")
    checks: Dict[str, _Check] = {name: _Check(name, path) for name, path in paths.items() if path}
    for check in checks.values():
        check.start()
    deadline = time.monotonic() + DEADLINE_S
    for check in checks.values():
        check.join(max(0.0, deadline - time.monotonic()))
    answers = {name: check.state for name, check in checks.items()}     # read once: a late answer is ignored
    late: List[str] = [name for name, state in answers.items() if state is None]
    if late:
        log.info("no answer within %g s for the %s path", DEADLINE_S, ", ".join(late))
    out: Dict[str, Dict[str, Any]] = {}
    for name, path in paths.items():
        state = (answers[name] or NOT_REACHABLE) if name in answers else NOT_SET_UP
        out[name] = {"state": state, "path": path}
    out["mirror"]["last_written_at"] = last_written_at
    return out
