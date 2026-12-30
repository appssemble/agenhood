"""Claude Code driver — shells out to Anthropic's official ``claude`` CLI (``-p``).

Near-twin of the codex driver (spec §3.5.2 best-effort semantics): only
``timeout_seconds`` + cancellation bound it. Runs ``claude -p --output-format
stream-json`` with the prompt on stdin, forwards the JSONL events, and extracts
the final ``result`` text as the task result. Self-registers via register().

Auth: ``ANTHROPIC_API_KEY`` for the api-key path; ``CLAUDE_CODE_OAUTH_TOKEN`` for
``oauth_subscription`` (a long-lived ``claude setup-token`` value, or a
control-plane-refreshed access token — both injected identically). HOME is
redirected under the writable workspace (the container $HOME is not writable by
the dropped child — the same constraint codex solves with CODEX_HOME).
"""

from __future__ import annotations

import asyncio
import json
import os
import time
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
from agentcore.drivers.cli_stream import classify_json_line, log_payload
from agentcore.drivers.mcp_config import render_claude_mcp_json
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
from agentcore.structured_output import (
    native_subset_compatible,
    run_structured_attempts,
)


def model_arg(model: str) -> str:
    """The ``--model`` argument claude expects (a bare Anthropic model id)."""
    if model.startswith("anthropic/"):
        return model.split("/", 1)[1]
    return model


def claude_home(workspace: str) -> str:
    """Writable $HOME under the agent-owned .agent-state tree."""
    return str(Path(workspace) / ".agent-state" / "claude-code")


def skills_dir(workspace: str) -> str:
    """Claude's skill discovery dir: ``$HOME/.claude/skills`` (HOME redirected)."""
    return str(Path(claude_home(workspace)) / ".claude" / "skills")


def mcp_config_path(workspace: str) -> str:
    """Per-task hermetic MCP config under the redirected $HOME/.claude."""
    return str(Path(claude_home(workspace)) / ".claude" / "mcp.json")


# The newest Opus with fast mode. On anything newer, `claude` ignores fastMode
# without a warning.
FAST_OPUS_MODEL = "claude-opus-5-5"


def build_command(
    *,
    workspace: str,
    model: str,
    mcp_config: str | None = None,
    resume_session_id: str | None = None,
    effort: str | None = None,
    system_prompt: str | None = None,
    system_prompt_mode: str = "augment",
    json_schema: str | None = None,
    fast: bool = False,
    progress_updates: bool = False,
    stream_input: bool = False,
) -> list[str]:
    """Build the ``claude -p`` invocation. The prompt is fed on stdin: as plain text, or
    with ``stream_input`` as one ``prompt_line`` per turn."""
    cmd = [
        "claude",
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--model",
        FAST_OPUS_MODEL if fast and model == "opus" else model,
        "--dangerously-skip-permissions",
    ]
    if stream_input:
        cmd += ["--input-format", "stream-json"]
    if progress_updates:
        if not system_prompt:
            system_prompt_mode = "augment"
        system_prompt = with_step_instructions(system_prompt or "")
    if system_prompt:
        # The container's configured system prompt (spec §3.7 layer 1).
        # augment keeps the CLI's own harness prompt; replace overrides it.
        flag = (
            "--system-prompt" if system_prompt_mode == "replace"
            else "--append-system-prompt"
        )
        cmd += [flag, system_prompt]
    if json_schema:
        # Native structured output (claude >= 2.1.205; verified on 2.1.212 that
        # this works with --output-format stream-json — the result event then
        # carries a schema-conforming `structured_output` field).
        cmd += ["--json-schema", json_schema]
    if effort:
        cmd += ["--effort", effort]
    if fast:
        cmd += ["--settings", json.dumps({"fastMode": True})]
    if resume_session_id:
        cmd += ["-r", resume_session_id]
    if mcp_config:
        cmd += ["--strict-mcp-config", "--mcp-config", mcp_config]
    return cmd


def prompt_line(prompt: str) -> bytes:
    message = {"type": "user", "message": {"role": "user", "content": prompt}}
    return (json.dumps(message) + "\n").encode()


def build_env(
    base_env: dict[str, str],
    *,
    credential: str,
    credential_kind: str,
    home: str,
) -> dict[str, str]:
    """Redirect HOME; inject the right credential env var per auth path.

    api_key            -> ANTHROPIC_API_KEY
    oauth_subscription -> CLAUDE_CODE_OAUTH_TOKEN

    An unrecognized ``credential_kind`` raises ValueError: claude-code routes
    both auth paths through this function, so a silent no-op would surface later
    as a confusing CLI auth failure.
    """
    env = dict(base_env)
    env["HOME"] = home
    if credential_kind == "api_key":
        env["ANTHROPIC_API_KEY"] = credential
    elif credential_kind == "oauth_subscription":
        env["CLAUDE_CODE_OAUTH_TOKEN"] = credential
    else:
        raise ValueError(f"unknown credential_kind: {credential_kind!r}")
    return env


def parse_claude_line(line: str) -> tuple[str, object | None]:
    """Classify one line of claude stream-json output.

    Returns ('event', dict) for JSON lines, ('stdout', str) for plain text,
    ('ignore', None) for blank lines.
    """
    return classify_json_line(line)


class StepNarration:
    """Finds the text the main agent writes right before a tool call."""

    def __init__(self) -> None:
        self._message_id: str | None = None
        self._text = ""

    def feed(self, event: dict[str, Any]) -> str | None:
        """The progress line this event completes, else None."""
        message = event.get("message")
        if (
            event.get("type") != "assistant"
            or event.get("parent_tool_use_id")
            or not isinstance(message, dict)
        ):
            return None
        if message.get("id") != self._message_id:
            self._message_id, self._text = message.get("id"), ""
        content = message.get("content")
        for block in content if isinstance(content, list) else []:
            if block.get("type") == "text":
                self._text += block.get("text") or ""
            elif block.get("type") == "tool_use":
                line, self._text = self._text.strip(), ""
                # The CLI delivers a --json-schema answer through this tool.
                if line and block.get("name") != "StructuredOutput":
                    return line
        return None


def result_text(event: dict[str, Any]) -> str | None:
    """Final assistant text from a successful ``result`` event, else None."""
    if event.get("type") == "result" and event.get("subtype") == "success":
        r = event.get("result")
        if isinstance(r, str):
            return r
    return None


def result_usage(event: dict[str, Any]) -> tuple[int, int] | None:
    """``(input, output)`` token counts from a ``result`` event's usage.

    Maps input_tokens/output_tokens to tokens_in/tokens_out; cache tokens are
    dropped (parity with codex/opencode/vanilla).
    """
    if event.get("type") != "result":
        return None
    usage = event.get("usage")
    if not isinstance(usage, dict):
        return None
    return _coerce_token_pair(usage.get("input_tokens"), usage.get("output_tokens"))


def result_speed(event: dict[str, Any]) -> str | None:
    """Speed the API actually served (``standard`` or ``fast``) from a ``result`` event."""
    if event.get("type") != "result":
        return None
    usage = event.get("usage")
    speed = usage.get("speed") if isinstance(usage, dict) else None
    return speed if isinstance(speed, str) else None


def result_error(event: dict[str, Any]) -> str | None:
    """Error message from a failed ``result`` event, else None."""
    if event.get("type") == "result" and event.get("is_error"):
        for key in ("error", "result"):
            v = event.get(key)
            if isinstance(v, str) and v:
                return v
        return "claude reported an error"
    return None


def result_structured_output(event: dict[str, Any]) -> Any | None:
    """Parsed object from a successful ``result`` event's ``structured_output``.

    Present when the CLI ran with ``--json-schema`` (verified live on 2.1.212).
    Still validated by the caller — never trusted as the guarantee.
    """
    if event.get("type") == "result" and not event.get("is_error"):
        return event.get("structured_output")
    return None


def event_session_id(event: dict[str, Any]) -> str | None:
    """The claude session id carried on every stream-json event line, else None.

    Verified against the locally installed claude CLI: every event type
    (system/init, assistant, result, rate_limit_event, ...) carries a
    top-level ``session_id`` string.
    """
    sid = event.get("session_id")
    return sid if isinstance(sid, str) and sid else None


_CLAUDE_PROMPT = (
    "You are Claude Code, an autonomous coding agent. Complete the task in the "
    "workspace and report concisely when finished."
)


# Project files claude reads when a conversation starts.
WORKSPACE_INSTRUCTION_FILES = (
    "CLAUDE.md", "CLAUDE.local.md", ".claude/CLAUDE.md", ".claude/settings.json",
)


class ClaudeCodeDriver(WarmCliDriver):
    """Driver that shells out to the ``claude`` binary in ``-p`` mode (spec §3)."""

    name = "claude-code"
    capabilities = DriverCapabilities(
        supports_tools=False,
        supports_structured_output=True,
        supports_cancel=True,
        requires_image_feature=None,
        supports_mcp=True,
        supports_skills=True,
    )
    default_template = DriverTemplate(
        driver="claude-code",
        default_system_prompt=_CLAUDE_PROMPT,
        available_tools=[],  # claude owns its tools; list is empty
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
        credential_kind: str = "api_key",
        credential_meta: dict[str, Any] | None = None,
        workspace: str = "/workspace",
        skills: list[ShimSkill] | None = None,
        mcp_servers: list[ShimMcpServer] | None = None,
        session_id: str | None = None,
        session_is_continuation: bool = False,
        env: dict[str, str] | None = None,
    ) -> TaskResult:
        resume_session_id: str | None = None
        if session_id is not None and session_is_continuation:
            state = read_session_state(workspace, self.name, session_id)
            if state is None:
                await emit(
                    "status_change",
                    {"from": "running", "to": "failed", "result": None,
                     "error": {"code": "session_state_lost",
                               "message": "session state file missing"}},
                )
                return TaskResult(success=False, reason="session_state_lost")
            resume_session_id = state.get("claude_session_id")

        latest_session_id: dict[str, str | None] = {"id": resume_session_id}

        schema = (
            task.output.json_schema
            if task.output.type == "structured" and task.output.json_schema is not None
            else None
        )

        if schema is None:
            result = await self._run_claude(
                task=task, config=config, limits=limits, credential=credential, emit=emit,
                cancel=cancel, credential_kind=credential_kind, credential_meta=credential_meta,
                workspace=workspace, skills=skills, mcp_servers=mcp_servers,
                resume_session_id=resume_session_id, latest_session_id=latest_session_id,
                session_id=session_id,
                env=env, prompt=task.prompt, structured=False, emit_running=True,
            )
        else:
            async def attempt(
                prompt: str, resume_id: str | None,
                timeout_seconds: int, emit_running: bool,
            ) -> TaskResult:
                return await self._run_claude(
                    task=task, config=config,
                    limits=limits.model_copy(
                        update={"timeout_seconds": timeout_seconds}
                    ),
                    credential=credential, emit=emit, cancel=cancel,
                    credential_kind=credential_kind, credential_meta=credential_meta,
                    workspace=workspace, skills=skills, mcp_servers=mcp_servers,
                    resume_session_id=resume_id, latest_session_id=latest_session_id,
                    session_id=session_id,
                    env=env, prompt=prompt, structured=True, emit_running=emit_running,
                )

            result = await run_structured_attempts(
                schema=schema, task_prompt=task.prompt,
                timeout_seconds=limits.timeout_seconds, emit=emit,
                latest_id=latest_session_id, run_attempt=attempt,
            )
        if session_id is not None and latest_session_id["id"]:
            write_session_state(
                workspace, self.name, session_id,
                {"claude_session_id": latest_session_id["id"]},
            )
        return result

    async def _run_claude(
        self,
        *,
        task: TaskBody,
        config: AgentConfig,
        limits: ResolvedLimits,
        credential: str,
        emit: EmitFn,
        cancel: asyncio.Event,
        credential_kind: str,
        credential_meta: dict[str, Any] | None,
        workspace: str,
        skills: list[ShimSkill] | None,
        mcp_servers: list[ShimMcpServer] | None,
        resume_session_id: str | None,
        latest_session_id: dict[str, str | None],
        session_id: str | None,
        env: dict[str, str] | None = None,
        prompt: str,
        structured: bool = False,
        emit_running: bool = True,
    ) -> TaskResult:
        Path(workspace).mkdir(parents=True, exist_ok=True)

        if emit_running:
            await emit(
                "status_change",
                {"from": "pending", "to": "running", "result": None, "error": None},
            )

        home = claude_home(workspace)
        sandbox.ensure_agent_dir(home)

        # Materialize skills into the discovery dir (best-effort: a failure must
        # never change the task outcome — skills are an enhancement). Uses
        # makedirs_agent, not ensure_agent_dir: this is the first thing to create
        # `.claude/skills`, so `.claude` itself is a brand-new intermediate — only
        # makedirs_agent chowns every newly-created directory in the path, not
        # just the leaf. Left as ensure_agent_dir, `.claude` stays root-owned and
        # claude's own transcript writes under `.claude/projects/` (needed to
        # resume a session) fail silently.
        try:
            sandbox.makedirs_agent(skills_dir(workspace))
            names = await write_skills(skills_dir(workspace), skills or [])
            if names:
                await emit("log", {"level": "info", "message": "skills_materialized",
                                   "data": {"count": len(names), "names": names}})
        except Exception as exc:  # noqa: BLE001 — skills are best-effort
            await emit("log", {"level": "warn", "message": "skills_error",
                               "data": {"error": str(exc)}})

        # Materialize MCP config (best-effort). Only pass --mcp-config when servers
        # are present, so a no-MCP run stays a clean invocation.
        mcp_path: str | None = None
        if mcp_servers:
            try:
                path = Path(mcp_config_path(workspace))
                sandbox.ensure_agent_dir(str(path.parent))
                path.unlink(missing_ok=True)
                path.write_text(json.dumps(render_claude_mcp_json(mcp_servers)))
                os.chmod(path, 0o600)
                sandbox.chown_to_agent(str(path))
                mcp_path = str(path)
                await emit("log", {"level": "info", "message": "mcp_materialized",
                                   "data": {"count": len(mcp_servers),
                                            "names": [s.name for s in mcp_servers]}})
            except Exception as exc:  # noqa: BLE001 — MCP is best-effort
                await emit("log", {"level": "warn", "message": "mcp_error",
                                   "data": {"error": str(exc)}})

        json_schema_arg: str | None = None
        if (
            structured
            and task.output.json_schema is not None
            and native_subset_compatible(task.output.json_schema)
        ):
            json_schema_arg = json.dumps(task.output.json_schema)

        def command(resume: str | None) -> list[str]:
            return build_command(
                workspace=workspace, model=model_arg(config.model), mcp_config=mcp_path,
                resume_session_id=resume, effort=config.effort,
                system_prompt=config.system_prompt or None,
                system_prompt_mode=config.system_prompt_mode,
                json_schema=json_schema_arg, fast=config.speed == "fast",
                progress_updates=config.progress_updates, stream_input=config.hot_spare,
            )

        child_env = build_env(
            sandbox.build_child_env(env),
            credential=credential,
            credential_kind=credential_kind,
            home=home,
        )

        recipe = None
        if config.hot_spare:
            cmd = command(None)
            recipe = CliRecipe(
                cmd=cmd, cwd=workspace, env=child_env,
                fingerprint=fingerprint(
                    cmd, workspace, child_env,
                    [s.model_dump() for s in skills or []],
                    [m.model_dump() for m in mcp_servers or []],
                    files_stamp(workspace, WORKSPACE_INSTRUCTION_FILES),
                ),
            )
        else:
            self._warm_off(session_id)

        try:
            if recipe is None:
                process = await CliProcess.start(
                    command(resume_session_id), cwd=workspace, env=child_env
                )
            else:
                process = await self._start_warm_turn(
                    recipe, prompt_line(prompt),
                    resume_cmd=command(resume_session_id) if resume_session_id else None,
                    session_id=session_id, conversation_id=resume_session_id, emit=emit,
                )
        except FileNotFoundError:
            await emit(
                "status_change",
                {
                    "from": "running",
                    "to": "failed",
                    "result": None,
                    "error": {
                        "code": "claude_code_unavailable",
                        "message": "claude binary not found",
                    },
                },
            )
            return TaskResult(success=False, reason="claude_code_unavailable")
        except OSError as exc:
            await emit(
                "status_change",
                {"from": "running", "to": "failed", "result": None,
                 "error": {"code": "claude_code_error", "message": str(exc)}},
            )
            return TaskResult(success=False, reason="claude_code_error")

        try:
            return await self._drive_turn(
                process, recipe=recipe, prompt=prompt, config=config, limits=limits,
                structured=structured, session_id=session_id,
                latest_session_id=latest_session_id, emit=emit, cancel=cancel,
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
        config: AgentConfig,
        limits: ResolvedLimits,
        structured: bool,
        session_id: str | None,
        latest_session_id: dict[str, str | None],
        emit: EmitFn,
        cancel: asyncio.Event,
    ) -> TaskResult:
        proc = process.proc
        turn_ended = False
        start = time.monotonic()
        last_text: str | None = None
        last_structured: Any = None
        error_msg: str | None = None
        served_speed: str | None = None
        narration = StepNarration() if config.progress_updates else None
        tokens_in = 0
        tokens_out = 0
        try:
            if recipe is None and proc.stdin is not None:
                proc.stdin.write(prompt.encode("utf-8"))
                await proc.stdin.drain()
                proc.stdin.close()

            assert proc.stdout is not None
            while True:
                if cancel.is_set():
                    sandbox.terminate(proc)
                    await emit(
                        "status_change",
                        {"from": "running", "to": "cancelled", "result": None, "error": None},
                    )
                    return TaskResult(success=False, reason="cancelled")

                if time.monotonic() - start >= limits.timeout_seconds:
                    sandbox.terminate(proc)
                    await emit(
                        "log", {"level": "warn", "message": "wall-clock timeout", "data": {}}
                    )
                    await emit(
                        "status_change",
                        {
                            "from": "running",
                            "to": "timed_out",
                            "result": None,
                            "error": {"code": "timeout", "message": "wall-clock timeout"},
                        },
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

                line = raw.decode("utf-8", "replace").rstrip("\n")
                kind, value = parse_claude_line(line)
                if kind == "event":
                    assert isinstance(value, dict)
                    step = narration.feed(value) if narration else None
                    if step:
                        await emit("progress", events.progress(step))
                    await emit("claude_event", {"raw": value})
                    sid = event_session_id(value)
                    if sid:
                        latest_session_id["id"] = sid
                    text = result_text(value)
                    if text is not None:
                        last_text = text
                    so = result_structured_output(value)
                    if so is not None:
                        last_structured = so
                    err = result_error(value)
                    if err is not None:
                        error_msg = err
                    served_speed = result_speed(value) or served_speed
                    usage = result_usage(value)
                    if usage is not None:
                        tokens_in += usage[0]
                        tokens_out += usage[1]
                        await emit(
                            "token_update",
                            {"tokens_in": tokens_in, "tokens_out": tokens_out},
                        )
                    if recipe is not None and value.get("type") == "result":
                        turn_ended = True
                        break
                elif kind == "stdout":
                    assert isinstance(value, str)
                    await emit("claude_stdout", {"line": value})

            rc = 0 if turn_ended else await asyncio.wait_for(proc.wait(), timeout=10)
        except Exception as exc:  # defensive: also catches a startup BrokenPipeError
            sandbox.terminate(proc)
            await emit(
                "status_change",
                {
                    "from": "running",
                    "to": "failed",
                    "result": None,
                    "error": {"code": "claude_code_error", "message": str(exc)},
                },
            )
            return TaskResult(success=False, reason="claude_code_error")

        if config.speed and served_speed and served_speed != config.speed:
            await emit("log", log_payload(
                "speed_not_granted", level="warn",
                message=f"{config.speed} mode was requested but the task ran at "
                        f"{served_speed} speed",
                data={"requested": config.speed, "served": served_speed},
            ))

        if rc == 0 and error_msg is None:
            if recipe is not None:
                await self._finish_warm_turn(
                    process, recipe, session_id=session_id,
                    conversation_id=latest_session_id["id"], may_resume=structured,
                )
            if structured:
                # run()'s structured loop validates and emits the terminal event.
                out: Any = last_structured if last_structured is not None else (last_text or "")
                return TaskResult(success=True, output=out)
            result = {"success": True, "output": last_text or ""}
            await emit(
                "status_change",
                {"from": "running", "to": "completed", "result": result, "error": None},
            )
            return TaskResult(success=True, output=last_text or "")

        message = error_msg or f"claude exited {rc}"
        await emit(
            "status_change",
            {
                "from": "running",
                "to": "failed",
                "result": None,
                "error": {
                    "code": "claude_code_error" if error_msg else "claude_code_nonzero_exit",
                    "message": message,
                },
            },
        )
        return TaskResult(success=False, reason=message)


register(ClaudeCodeDriver())
