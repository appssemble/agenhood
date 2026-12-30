"""Warm instances for CLIs that read prompts from stdin as stream-json lines.

Such a CLI does its startup work before the first prompt and answers any number
of prompts in one process, each ending with a ``result`` event.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from agentcore import sandbox
from agentcore.drivers.base import EmitFn
from agentcore.drivers.cli_stream import log_payload
from agentcore.drivers.warm_pool import KeptSessions, Spare, SparePool

# An idle process holds about 150 MB (claude-code) or 300 MB (antigravity).
MAX_KEPT_SESSIONS = 2
_IDLE_OUTPUT_CHECK_SECONDS = 0.01
_EXIT_TIMEOUT_SECONDS = 10


@dataclass(frozen=True)
class CliRecipe:
    """How to start a process that has no conversation yet."""

    cmd: list[str]
    cwd: str
    env: dict[str, str]
    fingerprint: str


class CliProcess:
    def __init__(self, proc: Any) -> None:
        self.proc = proc
        # Set once the turn is over and someone else owns the process.
        self.released = False

    @classmethod
    async def start(cls, cmd: list[str], *, cwd: str, env: dict[str, str]) -> CliProcess:
        return cls(await sandbox.spawn_untrusted(
            cmd, cwd=cwd, env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        ))

    @property
    def alive(self) -> bool:
        return self.proc.returncode is None

    async def send(self, line: bytes) -> None:
        self.released = False
        self.proc.stdin.write(line)
        await self.proc.stdin.drain()

    async def wrote_while_idle(self) -> bool:
        """Whether a turn nobody asked for ran, whose output would mix with the next one."""
        try:
            await asyncio.wait_for(self.proc.stdout.readline(), _IDLE_OUTPUT_CHECK_SECONDS)
        except TimeoutError:
            return False
        return True

    async def close(self) -> None:
        """Let the CLI save its conversation and exit."""
        self.proc.stdin.close()
        try:
            await asyncio.wait_for(self.proc.wait(), _EXIT_TIMEOUT_SECONDS)
        except TimeoutError:
            self.abort()

    def abort(self) -> None:
        sandbox.terminate(self.proc)

    def discard_messages(self) -> None:
        """Nothing is buffered here; ``wrote_while_idle`` checks for leftovers."""


class _CliSparePool(SparePool):
    async def open(self, recipe: CliRecipe) -> Spare:
        process = await CliProcess.start(recipe.cmd, cwd=recipe.cwd, env=recipe.env)
        return Spare(client=process, thread_id="", fingerprint=recipe.fingerprint)


class WarmCliDriver:
    """The warm-instance half of a driver: the shim's hooks and the process hand-over."""

    def __init__(self) -> None:
        self._spares = _CliSparePool()
        self._sessions = KeptSessions(limit=MAX_KEPT_SESSIONS)
        self._closing: set[asyncio.Task[None]] = set()

    def set_capacity_check(self, check: Callable[[], bool]) -> None:
        self._spares.set_capacity_check(check)

    def refill_spare(self) -> None:
        self._spares.refill()

    async def close_spare(self) -> None:
        """Stop the spare and every kept session process."""
        self._sessions.close()
        await self._spares.close()

    def _warm_off(self, session_id: str | None) -> None:
        """Forget the spare, and free the session's conversation for a new process."""
        self._spares.remember(None)
        if session_id is not None:
            self._sessions.drop(session_id)

    async def _start_warm_turn(
        self,
        recipe: CliRecipe,
        prompt: bytes,
        *,
        resume_cmd: list[str] | None,
        session_id: str | None,
        conversation_id: str | None,
        emit: EmitFn,
    ) -> CliProcess:
        """Send ``prompt`` to a warm process if one fits, else to a new one."""
        self._spares.remember(recipe)
        process, outcome = await self._claim(recipe, session_id, conversation_id)
        if process is not None:
            try:
                await process.send(prompt)
            except OSError:
                process.abort()
                process, outcome = None, {"outcome": "miss", "reason": "dead"}
        await emit("log", log_payload("warm_instance", data=outcome))
        if process is not None:
            return process
        process = await CliProcess.start(resume_cmd or recipe.cmd, cwd=recipe.cwd, env=recipe.env)
        try:
            await process.send(prompt)
        except BaseException:
            process.abort()
            raise
        return process

    async def _claim(
        self, recipe: CliRecipe, session_id: str | None, conversation_id: str | None
    ) -> tuple[CliProcess | None, dict[str, str]]:
        if conversation_id is None:
            spare, reason = await self._spares.claim(recipe.fingerprint)
            if spare is not None:
                return spare.client, {"outcome": "hit"}
            return None, {"outcome": "miss", "reason": reason}
        if session_id is None:
            return None, {"outcome": "miss", "reason": "resume"}
        kept, reason = self._sessions.take(session_id, conversation_id, recipe.fingerprint)
        if kept is None:
            return None, {"outcome": "miss", "reason": reason}
        if await kept.wrote_while_idle():
            kept.abort()
            return None, {"outcome": "miss", "reason": "busy"}
        return kept, {"outcome": "hit", "reason": "session"}

    async def _finish_warm_turn(
        self,
        process: CliProcess,
        recipe: CliRecipe,
        *,
        session_id: str | None,
        conversation_id: str | None,
        may_resume: bool,
    ) -> None:
        """Keep the process for its session's next turn, else close it.

        ``may_resume``: a new process may continue this conversation right away,
        so wait until this one has saved it.
        """
        process.released = True
        if session_id is not None and conversation_id is not None and self._sessions.park(
            session_id, conversation_id, recipe.fingerprint, process
        ):
            return
        if may_resume:
            await process.close()
            return
        closing = asyncio.create_task(process.close())
        self._closing.add(closing)
        closing.add_done_callback(self._closing.discard)
