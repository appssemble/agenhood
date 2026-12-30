import asyncio
import json
from pathlib import Path

import pytest

from agentcore.drivers.antigravity import AntigravityDriver
from agentcore.drivers.session_state import read_session_state, write_session_state
from agentcore.models import (
    AgentConfig,
    ResolvedLimits,
    ShimMcpServer,
    ShimSkill,
    TaskBody,
)
from tests.drivers.conformance.fakes import FakeProc, collector

pytestmark = pytest.mark.unit

SCHEMA = {"type": "object", "properties": {"x": {"type": "string"}}, "required": ["x"],
          "additionalProperties": False}


def result_line(*, response="ok", conversation="c1", status="SUCCESS", **extra):
    return json.dumps({"event": "result", "result": {
        "conversation_id": conversation, "status": status, "response": response,
        "usage": {"input_tokens": 999, "output_tokens": 999}, **extra}}) + "\n"


def step_line(tin, tout):
    return json.dumps({"event": "step_update", "step_update": {
        "conversation_id": "c1", "state": "DONE", "step_type": "agent_response",
        "usage": {"input_tokens": tin, "output_tokens": tout}}}) + "\n"


@pytest.fixture
def spawn(monkeypatch):
    """Queue processes to hand out; records each spawn's argv, env and proc."""
    calls = []
    queue = []

    async def fake_spawn(argv, *, cwd, env, **kwargs):
        proc = queue.pop(0)
        calls.append({"argv": argv, "env": env, "proc": proc})
        return proc

    monkeypatch.setattr("agentcore.sandbox.spawn_untrusted", fake_spawn)
    fake_spawn.calls, fake_spawn.queue = calls, queue
    return fake_spawn


async def run(tmp_path, *, events=None, **kwargs):
    recorded, emit = collector()
    defaults = dict(
        task=TaskBody(prompt="hi"),
        config=AgentConfig(driver="antigravity", model="antigravity/gemini-4-neon-low"),
        limits=ResolvedLimits(max_iterations=1, max_tokens=1000, timeout_seconds=30),
        credential="ya29.tok", credential_kind="oauth_subscription",
        credential_meta={"expires_ms": 1_800_000_000_000},
        emit=emit, cancel=asyncio.Event(), workspace=str(tmp_path),
    )
    result = await AntigravityDriver().run(**{**defaults, **kwargs})
    if events is not None:
        events.extend(recorded)
    return result


def gemini(tmp_path) -> Path:
    return tmp_path / ".agent-state" / "antigravity" / ".gemini"


async def test_success_sums_step_tokens_not_the_cumulative_result(spawn, tmp_path):
    spawn.queue.append(FakeProc([step_line(10, 4), step_line(5, 1), result_line(response="done")]))
    events = []
    result = await run(tmp_path, events=events)
    assert result.success and result.output == "done"
    updates = [p for t, p in events if t == "token_update"]
    assert updates[-1] == {"tokens_in": 15, "tokens_out": 5}
    call = spawn.calls[0]
    assert call["argv"][call["argv"].index("--model") + 1] == "gemini-4-neon-low"
    assert json.loads(call["proc"].stdin.data)["message"]["content"] == "hi"


async def test_token_is_only_in_the_login_file(spawn, tmp_path):
    spawn.queue.append(FakeProc([result_line()]))
    await run(tmp_path)
    call = spawn.calls[0]
    assert "ya29.tok" not in json.dumps([call["argv"], call["env"]])
    assert "ya29.tok" in (
        gemini(tmp_path) / "antigravity-cli" / "antigravity-oauth-token").read_text()


async def test_writes_prompt_skills_and_mcp(spawn, tmp_path):
    spawn.queue.append(FakeProc([result_line()]))
    await run(
        tmp_path,
        config=AgentConfig(driver="antigravity", model="m", system_prompt="be brief"),
        skills=[ShimSkill(name="demo", description="d", body="hello")],
        mcp_servers=[ShimMcpServer(name="gh", url="https://x")],
    )
    root = gemini(tmp_path)
    assert (root / "GEMINI.md").read_text() == "be brief"
    assert (root / "config" / "skills" / "demo" / "SKILL.md").exists()
    assert "gh" in json.loads((root / "config" / "mcp_config.json").read_text())["mcpServers"]


async def test_error_status_fails_even_with_exit_zero(spawn, tmp_path):
    spawn.queue.append(FakeProc([result_line(status="ERROR", error="quota exhausted")]))
    events = []
    result = await run(tmp_path, events=events)
    assert not result.success and result.reason == "quota exhausted"
    assert events[-1][1]["error"] == {"code": "antigravity_error", "message": "quota exhausted"}


@pytest.mark.parametrize("rc,code", [(2, "antigravity_nonzero_exit"), (0, "antigravity_error")])
async def test_no_result_event_is_a_failure(spawn, tmp_path, rc, code):
    spawn.queue.append(FakeProc(["Error: bad flag\n"], returncode=rc))
    events = []
    result = await run(tmp_path, events=events)
    assert not result.success
    assert ("antigravity_stdout", {"line": "Error: bad flag"}) in events
    assert events[-1][1]["error"]["code"] == code


async def test_first_session_turn_saves_the_conversation(spawn, tmp_path):
    spawn.queue.append(FakeProc([result_line(conversation="conv-9")]))
    await run(tmp_path, session_id="s1")
    assert read_session_state(str(tmp_path), "antigravity", "s1") == {"conversation_id": "conv-9"}


async def test_next_session_turn_resumes_the_conversation(spawn, tmp_path):
    write_session_state(str(tmp_path), "antigravity", "s1", {"conversation_id": "conv-9"})
    spawn.queue.append(FakeProc([result_line(conversation="conv-9")]))
    await run(tmp_path, session_id="s1", session_is_continuation=True)
    argv = spawn.calls[0]["argv"]
    assert argv[argv.index("--conversation") + 1] == "conv-9"


async def test_missing_session_state_fails_fast(spawn, tmp_path):
    result = await run(tmp_path, session_id="gone", session_is_continuation=True)
    assert result.reason == "session_state_lost" and not spawn.calls


def structured_task():
    return TaskBody(prompt="hi", output={"type": "structured", "schema": SCHEMA})


async def test_structured_uses_the_native_output(spawn, tmp_path):
    spawn.queue.append(FakeProc([result_line(structured_output={"x": "y"})]))
    result = await run(tmp_path, task=structured_task())
    assert result.success and result.output == {"x": "y"}
    argv = spawn.calls[0]["argv"]
    assert json.loads(argv[argv.index("--json-schema") + 1]) == SCHEMA


async def test_structured_retry_resumes_the_conversation(spawn, tmp_path):
    spawn.queue += [FakeProc([result_line(response="not json", conversation="c7")]),
                    FakeProc([result_line(response='{"x": "y"}', conversation="c7")])]
    result = await run(tmp_path, task=structured_task())
    assert result.success and result.output == {"x": "y"}
    argv = spawn.calls[1]["argv"]
    assert argv[argv.index("--conversation") + 1] == "c7"
