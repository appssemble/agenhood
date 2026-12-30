"""Codex's hot spare: an ``app-server`` with a thread already open.

Opening a thread makes codex open and warm its connection to OpenAI, which takes
about a second, so a task that claims a spare only sends its turn.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from agentcore.drivers.warm_pool import SPARE_MAX_AGE_SECONDS, Spare, SparePool

THREAD_START_TIMEOUT_SECONDS = 60.0

StartFn = Callable[..., Awaitable[Any]]


@dataclass(frozen=True)
class SpareRecipe:
    cmd: list[str]
    cwd: str
    env: dict[str, str]
    thread_params: dict[str, Any]
    fingerprint: str


class CodexSparePool(SparePool):
    def __init__(self, start: StartFn, *, max_age: float = SPARE_MAX_AGE_SECONDS) -> None:
        super().__init__(max_age=max_age)
        self._start = start

    async def open(self, recipe: SpareRecipe) -> Spare:
        client = await self._start(recipe.cmd, cwd=recipe.cwd, env=recipe.env)
        try:
            started = await client.request(
                "thread/start", recipe.thread_params, timeout=THREAD_START_TIMEOUT_SECONDS
            )
            return Spare(client=client, thread_id=started["thread"]["id"],
                         fingerprint=recipe.fingerprint)
        except BaseException:
            client.abort()
            raise
