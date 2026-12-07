"""Change notifications from the store to background jobs (vendor sync, mirror).

The store publishes one Change after each committed write, and the renewal dates
feed one after each refresh and each link set by hand. Jobs subscribe and debounce file writes (10 seconds,
coalesced per vendor and per mirror file).
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from typing import Callable, List, Set

log = logging.getLogger("daybook.events")


@dataclass
class Change:
    days: Set[str] = field(default_factory=set)          # days whose blocks or tasks changed
    category_ids: Set[int] = field(default_factory=set)  # categories whose content may have changed (before and after)
    tasks: bool = False                                  # any task row changed (open tasks file, radar)
    history_days: Set[str] = field(default_factory=set)  # past days whose 'on radar at end of day' may have changed
    people: bool = False                                 # people added, renamed, or edited
    categories_meta: bool = False                        # category names, aliases, folders, or sync flags changed
    feed: bool = False                                   # the renewal dates feed was read again (Coming_Up.md)
    # categories whose key dates may have changed (a feed refresh, or a link set on a record page): library files
    feed_categories: Set[int] = field(default_factory=set)

    def merge(self, other: "Change") -> "Change":
        self.days |= other.days
        self.category_ids |= other.category_ids
        self.tasks = self.tasks or other.tasks
        self.history_days |= other.history_days
        self.people = self.people or other.people
        self.categories_meta = self.categories_meta or other.categories_meta
        self.feed = self.feed or other.feed
        self.feed_categories |= other.feed_categories
        return self

    def empty(self) -> bool:
        return not (self.days or self.category_ids or self.tasks or self.history_days
                    or self.people or self.categories_meta or self.feed or self.feed_categories)


class EventBus:
    def __init__(self) -> None:
        self._subs: List[Callable[[Change], None]] = []
        self._lock = threading.Lock()

    def subscribe(self, fn: Callable[[Change], None]) -> None:
        with self._lock:
            self._subs.append(fn)

    def publish(self, change: Change) -> None:
        if change is None or change.empty():
            return
        with self._lock:
            subs = list(self._subs)
        for fn in subs:
            try:
                fn(change)
            except Exception:  # a subscriber must never break a save
                log.exception("change subscriber failed")
