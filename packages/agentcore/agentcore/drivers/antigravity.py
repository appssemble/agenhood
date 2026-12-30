"""Antigravity driver: shells out to Google's ``agy`` CLI in stream-json mode.

Subscription only. ``agy`` has no token env var, so the driver writes its login
file with the short-lived access token the control plane refreshed. The refresh
token never reaches the container. HOME is redirected under the workspace, which
also holds the system prompt, skills and MCP config ``agy`` reads.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from agentcore import events, sandbox
from agentcore.drivers.base import (
    DriverCapabilities,
    DriverTemplate,
    EmitFn,
    _coerce_token_pair,
    register,
)
from agentcore.drivers.cli_stream import classify_json_line
from agentcore.drivers.mcp_config import render_antigravity_mcp_json
from agentcore.drivers.progress import with_step_instructions
from agentcore.drivers.session_state import read_session_state, write_session_state
from agentcore.drivers.skills_md import write_skills
from agentcore.drivers.warm_cli import CliProcess, CliRecipe, WarmCliDriver
from agentcore.drivers.warm_pool import files_stamp, fingerprint
from agentcore.models import (
    AgentConfig,
    ResolvedLimits,
    ShimMcpServer,
    ShimSkill,
    TaskBody,
    TaskResult,
)
from agentcore.structured_output import native_subset_compatible, run_structured_attempts

_AUTH_ERROR_MARKERS = (
    "invalid authentication credentials",
    "authentication failed",
    "authentication required",
    "not signed in",
)


def model_arg(model: str) -> str:
    return model.removeprefix("antigravity/")


def antigravity_home(workspace: str) -> str:
    """Writable $HOME under the agent-owned .agent-state tree."""
    return str(Path(workspace) / ".agent-state" / "antigravity")


def skills_dir(home: str) -> str:
    return str(Path(home) / ".gemini" / "config" / "skills")


def build_command(
    *, model: str, conversation_id: str | None = None, json_schema: str | None = None
) -> list[str]:
    cmd = [
        "agy",
        "--input-format", "stream-json",
        "--output-format", "stream-json",
        "--model", model,
        "--dangerously-skip-permissions",
    ]
    if conversation_id:
        cmd += ["--conversation", conversation_id]
    if json_schema:
        cmd += ["--json-schema", json_schema]
    return cmd


def build_env(base_env: dict[str, str], *, home: str) -> dict[str, str]:
    return {**base_env, "HOME": home, "AGY_CLI_DISABLE_AUTO_UPDATE": "1"}


def prompt_line(prompt: str) -> bytes:
    """The prompt as the single stdin message ``agy`` runs a turn for."""
    return (json.dumps({"event": "user", "message": {"content": prompt}}) + "\n").encode()


def _write_private(path: Path, text: str) -> None:
    """Replace ``path`` in one step: tasks in the same container share these files."""
    sandbox.makedirs_agent(str(path.parent))
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}")
    tmp.write_text(text)
    os.chmod(tmp, 0o600)
    sandbox.chown_to_agent(str(tmp))
    os.replace(tmp, path)


def write_login(home: str, *, access_token: str, expires_ms: int | None) -> None:
    """Write agy's login file, without a refresh token."""
    expiry = (
        datetime.fromtimestamp(expires_ms / 1000, UTC)
        if expires_ms is not None
        else datetime.now(UTC) + timedelta(hours=1)
    )
    _write_private(
        Path(home) / ".gemini" / "antigravity-cli" / "antigravity-oauth-token",
        json.dumps({
            "token": {
                "access_token": access_token,
                "token_type": "Bearer",
                "expiry": expiry.strftime("%Y-%m-%dT%H:%M:%SZ"),
            },
            "auth_method": "consumer",
        }),
    )


def write_system_prompt(home: str, system_prompt: str) -> None:
    """agy has no system prompt flag; it adds the global GEMINI.md to its own."""
    path = Path(home) / ".gemini" / "GEMINI.md"
    if system_prompt:
        _write_private(path, system_prompt)
    else:
        path.unlink(missing_ok=True)


def write_mcp_config(home: str, servers: list[ShimMcpServer]) -> None:
    path = Path(home) / ".gemini" / "config" / "mcp_config.json"
    if servers:
        _write_private(path, json.dumps(render_antigravity_mcp_json(servers)))
    else:
        path.unlink(missing_ok=True)


def _section(event: dict[str, Any], kind: str) -> dict[str, Any]:
    """The payload of an event of this kind, else an empty dict."""
    section = event.get(kind) if event.get("event") == kind else None
    return section if isinstance(section, dict) else {}


class StepNarration:
    """Separates the text written before tool calls from the final answer.

    ``agy`` joins both in its ``result`` event.
    """

    def __init__(self) -> None:
        self._conversation_id: str | None = None
        self._text = ""

    @property
    def answer(self) -> str:
        """The text written since the last tool call."""
        return self._text.strip()

    def feed(self, event: dict[str, Any]) -> str | None:
        """The progress line this event completes, else None."""
        cid = conversation_id(event)
        self._conversation_id = self._conversation_id or cid
        step = _section(event, "step_update")
        if cid != self._conversation_id:
            return None
        if step.get("step_type") == "agent_response":
            self._text += step.get("text_delta") or ""
        elif step.get("step_type") == "tool":
            line, self._text = self.answer, ""
            return line or None
        return None


def step_usage(event: dict[str, Any]) -> tuple[int, int] | None:
    """``(input, output)`` tokens of a finished step.

    The ``result`` event's usage is not used: after a resume it also counts the
    conversation's earlier turns.
    """
    step = _section(event, "step_update")
    usage = step.get("usage")
    if step.get("state") != "DONE" or not isinstance(usage, dict):
        return None
    return _coerce_token_pair(usage.get("input_tokens"), usage.get("output_tokens"))


def conversation_id(event: dict[str, Any]) -> str | None:
    for source in (event, _section(event, "step_update"), _section(event, "result")):
        cid = source.get("conversation_id")
        if isinstance(cid, str) and cid:
            return cid
    return None


def result_error(result: dict[str, Any]) -> str | None:
    status = result.get("status")
    if status == "SUCCESS":
        return None
    error = result.get("error")
    return error if isinstance(error, str) and error else f"agy ended with status {status}"


def error_code(message: str) -> str:
    lowered = message.lower()
    if any(marker in lowered for marker in _AUTH_ERROR_MARKERS):
        return "antigravity_auth_failed"
    return "antigravity_error"


async def _fail(emit: EmitFn, code: str, message: str, *, reason: str | None = None) -> TaskResult:
    await emit(
        "status_change",
        {"from": "running", "to": "failed", "result": None,
         "error": {"code": code, "message": message}},
    )
    return TaskResult(success=False, reason=reason or message)


_ANTIGRAVITY_PROMPT = (
    "You are an autonomous coding agent. Complete the task in the workspace and "
    "report concisely when finished."
)


# Project files agy reads when a conversation starts.
WORKSPACE_INSTRUCTION_FILES = ("GEMINI.md", "AGENTS.md")


class AntigravityDriver(WarmCliDriver):
    """Driver that shells out to the ``agy`` binary."""

    name = "antigravity"
    capabilities = DriverCapabilities(
        supports_tools=False,
        supports_structured_output=True,
        supports_cancel=True,
        requires_image_feature=None,
        supports_mcp=True,
        supports_skills=True,
    )
    default_template = DriverTemplate(
        driver="antigravity",
        default_system_prompt=_ANTIGRAVITY_PROMPT,
        available_tools=[],  # agy owns its tools
        tools_user_editable=False,
        supports_context=False,
    )

    async def run(
        self,
        *,
        task: TaskBody,
        config: AgentConfig,
        limits: ResolvedLimits,
        credential: str,
        emit: EmitFn,
        cancel: asyncio.Event,
        credential_kind: str = "oauth_subscription",
        credential_meta: dict[str, Any] | None = None,
        workspace: str = "/workspace",
        skills: list[ShimSkill] | None = None,
        mcp_servers: list[ShimMcpServer] | None = None,
        session_id: str | None = None,
        session_is_continuation: bool = False,
        env: dict[str, str] | None = None,
    ) -> TaskResult:
        latest_id: dict[str, str | None] = {"id": None}
        if session_id is not None and session_is_continuation:
            state = read_session_state(workspace, self.name, session_id)
            if state is None:
                return await _fail(emit, "session_state_lost", "session state file missing",
                                   reason="session_state_lost")
            latest_id["id"] = state.get("conversation_id")

        async def attempt(
            prompt: str, resume_id: str | None, timeout_seconds: int, emit_running: bool,
            schema: dict[str, Any] | None = None,
        ) -> TaskResult:
            if emit_running:
                await emit(
                    "status_change",
                    {"from": "pending", "to": "running", "result": None, "error": None},
                )
            home = antigravity_home(workspace)
            await self._prepare_home(
                home, config=config, credential=credential,
                credential_meta=credential_meta or {}, skills=skills or [],
                mcp_servers=mcp_servers or [], emit=emit,
            )
            native_schema = (
                json.dumps(schema) if schema and native_subset_compatible(schema) else None
            )
            child_env = build_env(sandbox.build_child_env(env), home=home)

            def command(resume: str | None) -> list[str]:
                return build_command(model=model_arg(config.model), conversation_id=resume,
                                     json_schema=native_schema)

            recipe = None
            if config.hot_spare:
                recipe = CliRecipe(
                    cmd=command(None), cwd=workspace, env=child_env,
                    fingerprint=fingerprint(
                        command(None), workspace, child_env, credential, credential_meta or {},
                        config.system_prompt, config.progress_updates,
                        [s.model_dump() for s in skills or []],
                        [m.model_dump() for m in mcp_servers or []],
                        files_stamp(workspace, WORKSPACE_INSTRUCTION_FILES),
                    ),
                )
            else:
                self._warm_off(session_id)
            return await self._run_agy(
                recipe=recipe, cmd=command(resume_id), env=child_env,
                session_id=session_id, resume_id=resume_id,
                workspace=workspace, prompt=prompt, timeout_seconds=timeout_seconds,
                structured=schema is not None, latest_id=latest_id, emit=emit, cancel=cancel,
                narration=StepNarration() if config.progress_updates else None,
            )

        schema = task.output.json_schema if task.output.type == "structured" else None
        if schema is None:
            result = await attempt(task.prompt, latest_id["id"], limits.timeout_seconds, True)
        else:
            async def structured_attempt(
                prompt: str, resume_id: str | None, timeout_seconds: int, emit_running: bool
            ) -> TaskResult:
                return await attempt(prompt, resume_id, timeout_seconds, emit_running, schema)

            result = await run_structured_attempts(
                schema=schema, task_prompt=task.prompt,
                timeout_seconds=limits.timeout_seconds, emit=emit,
                latest_id=latest_id, run_attempt=structured_attempt,
            )
        if session_id is not None and latest_id["id"]:
            write_session_state(
                workspace, self.name, session_id, {"conversation_id": latest_id["id"]}
            )
        return result

    async def _prepare_home(
        self,
        home: str,
        *,
        config: AgentConfig,
        credential: str,
        credential_meta: dict[str, Any],
        skills: list[ShimSkill],
        mcp_servers: list[ShimMcpServer],
        emit: EmitFn,
    ) -> None:
        sandbox.makedirs_agent(home, mode=0o700)
        write_login(home, access_token=credential, expires_ms=credential_meta.get("expires_ms"))
        write_system_prompt(
            home,
            with_step_instructions(config.system_prompt)
            if config.progress_updates else config.system_prompt,
        )
        # Skills and MCP are extras: a failure must not change the task outcome.
        try:
            sandbox.makedirs_agent(skills_dir(home))
            names = await write_skills(skills_dir(home), skills)
            if names:
                await emit("log", {"level": "info", "message": "skills_materialized",
                                   "data": {"count": len(names), "names": names}})
        except Exception as exc:  # noqa: BLE001
            await emit("log", {"level": "warn", "message": "skills_error",
                               "data": {"error": str(exc)}})
        try:
            write_mcp_config(home, mcp_servers)
            if mcp_servers:
                await emit("log", {"level": "info", "message": "mcp_materialized",
                                   "data": {"count": len(mcp_servers),
                                            "names": [s.name for s in mcp_servers]}})
        except Exception as exc:  # noqa: BLE001
            await emit("log", {"level": "warn", "message": "mcp_error",
                               "data": {"error": str(exc)}})

    async def _run_agy(
        self,
        *,
        recipe: CliRecipe | None,
        cmd: list[str],
        env: dict[str, str],
        session_id: str | None,
        resume_id: str | None,
        workspace: str,
        prompt: str,
        timeout_seconds: int,
        structured: bool,
        latest_id: dict[str, str | None],
        emit: EmitFn,
        cancel: asyncio.Event,
        narration: StepNarration | None = None,
    ) -> TaskResult:
        try:
            if recipe is None:
                process = await CliProcess.start(cmd, cwd=workspace, env=env)
            else:
                process = await self._start_warm_turn(
                    recipe, prompt_line(prompt), resume_cmd=cmd if resume_id else None,
                    session_id=session_id, conversation_id=resume_id, emit=emit,
                )
        except FileNotFoundError:
            return await _fail(emit, "antigravity_unavailable", "agy binary not found",
                               reason="antigravity_unavailable")
        except OSError as exc:
            return await _fail(emit, "antigravity_error", str(exc), reason="antigravity_error")

        try:
            return await self._drive_turn(
                process, recipe=recipe, prompt=prompt, timeout_seconds=timeout_seconds,
                structured=structured, session_id=session_id, latest_id=latest_id,
                emit=emit, cancel=cancel, narration=narration,
            )
        finally:
            if recipe is not None and not process.released:
                process.abort()

    async def _drive_turn(
        self,
        process: CliProcess,
        *,
        recipe: CliRecipe | None,
        prompt: str,
        timeout_seconds: int,
        structured: bool,
        session_id: str | None,
        latest_id: dict[str, str | None],
        emit: EmitFn,
        cancel: asyncio.Event,
        narration: StepNarration | None,
    ) -> TaskResult:
        proc = process.proc
        start = time.monotonic()
        result: dict[str, Any] | None = None
        tokens_in = tokens_out = 0
        try:
            assert proc.stdin is not None and proc.stdout is not None
            if recipe is None:
                await process.send(prompt_line(prompt))
                proc.stdin.close()

            while True:
                if cancel.is_set():
                    sandbox.terminate(proc)
                    await emit(
                        "status_change",
                        {"from": "running", "to": "cancelled", "result": None, "error": None},
                    )
                    return TaskResult(success=False, reason="cancelled")
                if time.monotonic() - start >= timeout_seconds:
                    sandbox.terminate(proc)
                    await emit(
                        "log", {"level": "warn", "message": "wall-clock timeout", "data": {}}
                    )
                    await emit(
                        "status_change",
                        {"from": "running", "to": "timed_out", "result": None,
                         "error": {"code": "timeout", "message": "wall-clock timeout"}},
                    )
                    return TaskResult(success=False, reason="timeout")
                try:
                    raw = await asyncio.wait_for(proc.stdout.readline(), timeout=1.0)
                except TimeoutError:
                    if proc.returncode is not None:
                        break
                    continue
                if not raw:
                    break

                kind, value = classify_json_line(raw.decode("utf-8", "replace"))
                if kind == "stdout":
                    await emit("antigravity_stdout", {"line": value})
                if kind != "event" or not isinstance(value, dict):
                    continue
                step = narration.feed(value) if narration else None
                if step:
                    await emit("progress", events.progress(step))
                await emit("antigravity_event", {"raw": value})
                latest_id["id"] = conversation_id(value) or latest_id["id"]
                usage = step_usage(value)
                if usage is not None:
                    tokens_in += usage[0]
                    tokens_out += usage[1]
                    await emit("token_update", {"tokens_in": tokens_in, "tokens_out": tokens_out})
                result = _section(value, "result") or result
                if recipe is not None and result is not None:
                    break

            turn_ended = recipe is not None and result is not None
            rc = 0 if turn_ended else await asyncio.wait_for(proc.wait(), timeout=10)
        except Exception as exc:  # defensive: also catches a startup BrokenPipeError
            sandbox.terminate(proc)
            return await _fail(emit, "antigravity_error", str(exc), reason="antigravity_error")

        error = result_error(result) if result is not None else None
        if error is not None:
            return await _fail(emit, error_code(error), error)
        if rc != 0:
            return await _fail(emit, "antigravity_nonzero_exit", f"agy exited {rc}")
        if result is None:
            return await _fail(emit, "antigravity_error", "agy ended without a result")

        if recipe is not None:
            await self._finish_warm_turn(
                process, recipe, session_id=session_id,
                conversation_id=latest_id["id"], may_resume=structured,
            )

        output: Any = (narration.answer if narration else "") or result.get("response") or ""
        if structured:
            # run_structured_attempts validates this and emits the terminal event.
            native = result.get("structured_output")
            return TaskResult(success=True, output=output if native is None else native)
        await emit(
            "status_change",
            {"from": "running", "to": "completed",
             "result": {"success": True, "output": output}, "error": None},
        )
        return TaskResult(success=True, output=output)


register(AntigravityDriver())
