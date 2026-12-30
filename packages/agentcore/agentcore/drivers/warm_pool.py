"""Warm agent processes: one spare for the next task, and one per recent session.

A spare is built from the last task's settings and fits only a task whose
settings hash to the same fingerprint. The shim decides whether the container
has room for one (``set_capacity_check``). A spare left unused for
``SPARE_MAX_AGE_SECONDS`` is stopped and not replaced; the next task starts
cold and builds a new one after it.

``KeptSessions`` covers the turns a spare cannot: a session's later turns,
which continue their own conversation. After a session's turn completes, its
process stays open for ``KEEP_SESSION_SECONDS`` and goes back only to that
session continuing that conversation with the same settings.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

SPARE_MAX_AGE_SECONDS = 3600.0
MAX_BUILD_FAILURES = 3
KEEP_SESSION_SECONDS = 300.0
# Each kept process sits idle holding memory.
MAX_KEPT_SESSIONS = 4


def fingerprint(*parts: Any) -> str:
    """Stable hash of everything that shapes a thread before its first turn."""
    blob = json.dumps(parts, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def files_stamp(workspace: str, names: Iterable[str]) -> dict[str, str | None]:
    """Content hash of each named workspace file, None if missing."""
    stamp: dict[str, str | None] = {}
    for name in names:
        try:
            stamp[name] = hashlib.sha256((Path(workspace) / name).read_bytes()).hexdigest()
        except OSError:
            stamp[name] = None
    return stamp


class Recipe(Protocol):
    @property
    def fingerprint(self) -> str: ...


@dataclass
class Spare:
    client: Any
    thread_id: str
    fingerprint: str


class SparePool(ABC):
    """Holds at most one spare. Built by ``refill``, taken by ``claim``, stopped
    when it expires, when settings change, or for good by ``close``."""

    def __init__(self, *, max_age: float = SPARE_MAX_AGE_SECONDS) -> None:
        self._max_age = max_age
        self._recipe: Recipe | None = None
        self._spare: Spare | None = None
        self._building: asyncio.Task[None] | None = None
        self._building_fingerprint: str | None = None
        self._expiry: asyncio.TimerHandle | None = None
        self._failures = 0
        self._has_capacity: Callable[[], bool] | None = None
        self._closed = False

    def set_capacity_check(self, check: Callable[[], bool]) -> None:
        self._has_capacity = check

    def remember(self, recipe: Recipe | None) -> None:
        """Settings for the next spare. None turns spares off and drops the current one."""
        previous = self._recipe.fingerprint if self._recipe else None
        if self._closed:
            return
        current = recipe.fingerprint if recipe else None
        if current != previous:
            self._failures = 0
        self._recipe = recipe
        if recipe is None:
            self._drop()

    async def claim(self, fp: str) -> tuple[Spare | None, str]:
        """Take the spare if it fits: ``(spare, "hit")``, else ``(None, reason)``."""
        if self._building is not None:
            if self._building_fingerprint != fp:
                self._drop()
                return None, "settings_changed"
            await asyncio.gather(asyncio.shield(self._building), return_exceptions=True)
        spare = self._take()
        if spare is None:
            return None, "warming_failed" if self._failures else "none"
        if spare.fingerprint != fp:
            _discard(spare)
            return None, "settings_changed"
        if not spare.client.alive:
            _discard(spare)
            return None, "dead"
        return spare, "hit"

    def refill(self) -> None:
        """Build a spare if spares are on, none exists, and the container has room."""
        recipe = self._recipe
        if (
            self._closed
            or recipe is None
            or self._spare is not None
            or self._building is not None
            or self._failures >= MAX_BUILD_FAILURES
            or self._has_capacity is None
            or not self._has_capacity()
        ):
            return
        self._building_fingerprint = recipe.fingerprint
        self._building = asyncio.create_task(self._build(recipe))

    async def ready(self) -> None:
        """Wait until no spare is being built."""
        if self._building is not None:
            await asyncio.gather(asyncio.shield(self._building), return_exceptions=True)

    async def close(self) -> None:
        """Stop the spare and any build in progress, and build no more."""
        self._closed = True
        self._recipe = None
        building = self._building
        self._drop()
        if building is not None:
            await asyncio.gather(building, return_exceptions=True)

    def _take(self) -> Spare | None:
        spare, self._spare = self._spare, None
        if self._expiry is not None:
            self._expiry.cancel()
            self._expiry = None
        return spare

    def _drop(self) -> None:
        if self._building is not None:
            self._building.cancel()
            self._building = None
        spare = self._take()
        if spare is not None:
            _discard(spare)

    def _expire(self) -> None:
        self._expiry = None
        self._drop()

    @abstractmethod
    async def open(self, recipe: Any) -> Spare:
        """Start a spare. A failed or cancelled start must leave no process behind."""

    async def _build(self, recipe: Recipe) -> None:
        try:
            spare = await self.open(recipe)
        except Exception:  # noqa: BLE001 - a failed spare only costs the next task its warm start
            self._failures += 1
            return
        finally:
            if self._building is asyncio.current_task():
                self._building = None
        self._failures = 0
        self._spare = spare
        self._expiry = asyncio.get_running_loop().call_later(self._max_age, self._expire)


def _discard(spare: Spare) -> None:
    # Nothing is saved before the first turn, so stopping the process leaves no conversation behind.
    spare.client.abort()


@dataclass
class _Kept:
    client: Any
    thread_id: str
    fingerprint: str
    expiry: asyncio.TimerHandle


class KeptSessions:
    """Processes left open after a session's turn, for that session's next turn.

    Each belongs to one session and one thread. ``take`` removes it, so two
    tasks never share a process, and stops any that does not fit, so a thread
    is never open in two processes. The oldest is stopped when the limit is
    reached."""

    def __init__(
        self, *, keep_for: float = KEEP_SESSION_SECONDS, limit: int = MAX_KEPT_SESSIONS
    ) -> None:
        self._keep_for = keep_for
        self._limit = limit
        self._kept: dict[str, _Kept] = {}
        self._closed = False

    def __len__(self) -> int:
        return len(self._kept)

    def park(self, session_id: str, thread_id: str, fp: str, client: Any) -> bool:
        """Keep ``client`` for the session's next turn. False: not kept, the caller closes it."""
        if self._closed or self._limit <= 0 or not client.alive:
            return False
        self.drop(session_id)
        while len(self._kept) >= self._limit:
            self.drop(next(iter(self._kept)))
        expiry = asyncio.get_running_loop().call_later(self._keep_for, self.drop, session_id)
        self._kept[session_id] = _Kept(client, thread_id, fp, expiry)
        return True

    def take(self, session_id: str, thread_id: str, fp: str) -> tuple[Any | None, str]:
        """The session's process if it holds ``thread_id`` with these settings:
        ``(client, "hit")``, else ``(None, reason)``."""
        kept = self._kept.pop(session_id, None)
        if kept is None:
            return None, "none"
        kept.expiry.cancel()
        if kept.thread_id != thread_id or kept.fingerprint != fp:
            kept.client.abort()
            return None, "settings_changed"
        if not kept.client.alive:
            kept.client.abort()
            return None, "dead"
        kept.client.discard_messages()
        return kept.client, "hit"

    def drop(self, session_id: str) -> None:
        kept = self._kept.pop(session_id, None)
        if kept is not None:
            kept.expiry.cancel()
            kept.client.abort()

    def close(self) -> None:
        """Stop every kept process and keep no more."""
        self._closed = True
        for session_id in list(self._kept):
            self.drop(session_id)
