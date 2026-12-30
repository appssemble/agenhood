import asyncio
import json
from pathlib import Path

import pytest

from agentcore.drivers.antigravity import AntigravityDriver
from agentcore.drivers.progress import with_step_instructions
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


def reply_line(step, text, state="ACTIVE", conversation="c1"):
    return json.dumps({"event": "step_update", "step_update": {
        "conversation_id": conversation, "step_index": step, "state": state,
        "step_type": "agent_response", "text_delta": text}}) + "\n"


def tool_line(step, state="ACTIVE", conversation="c1"):
    return json.dumps({"event": "step_update", "step_update": {
        "conversation_id": conversation, "step_index": step, "state": state,
        "step_type": "tool", "tool_name": "read_file"}}) + "\n"


NARRATED = [
    reply_line(1, "Citesc a"), reply_line(1, " doua listă."), reply_line(1, "\n", "DONE"),
    tool_line(2), tool_line(2, "DONE"),
    reply_line(3, "Totalul este 17."), reply_line(3, "\n", "DONE"),
    result_line(response="Citesc a doua listă.\nTotalul este 17.\n"),
]


def progress_cfg(on=True, prompt="be brief"):
    return AgentConfig(driver="antigravity", model="m", system_prompt=prompt, progress_updates=on)


def progress(events):
    return [p["text"] for t, p in events if t == "progress"]


async def test_text_before_a_tool_is_progress_and_left_out_of_the_answer(spawn, tmp_path):
    spawn.queue.append(FakeProc(NARRATED))
    events = []
    result = await run(tmp_path, events=events, config=progress_cfg())
    assert progress(events) == ["Citesc a doua listă."]
    assert result.output == "Totalul este 17."
    completed = [p for t, p in events if t == "status_change" and p["to"] == "completed"]
    assert completed[0]["result"]["output"] == "Totalul este 17."


async def test_step_instructions_follow_the_system_prompt_only_when_on(spawn, tmp_path):
    for on in (True, False):
        spawn.queue.append(FakeProc([result_line()]))
        await run(tmp_path, config=progress_cfg(on))
        expected = with_step_instructions("be brief") if on else "be brief"
        assert (gemini(tmp_path) / "GEMINI.md").read_text() == expected


async def test_progress_off_keeps_agys_own_answer(spawn, tmp_path):
    spawn.queue.append(FakeProc(NARRATED))
    events = []
    result = await run(tmp_path, events=events, config=progress_cfg(False))
    assert progress(events) == []
    assert result.output == "Citesc a doua listă.\nTotalul este 17.\n"


async def test_another_conversations_steps_are_not_progress_or_answer(spawn, tmp_path):
    spawn.queue.append(FakeProc([
        json.dumps({"event": "init", "conversation_id": "c1", "init": {}}) + "\n",
        reply_line(1, "inner", conversation="c2"), tool_line(2, conversation="c2"),
        reply_line(1, "Feito."), result_line(response="Feito."),
    ]))
    events = []
    result = await run(tmp_path, events=events, config=progress_cfg())
    assert progress(events) == []
    assert result.output == "Feito."


async def test_answer_falls_back_to_the_result_when_nothing_follows_the_last_tool(spawn, tmp_path):
    spawn.queue.append(FakeProc([
        reply_line(1, "A ler."), tool_line(2), tool_line(2, "DONE"), result_line(response="A ler."),
    ]))
    assert (await run(tmp_path, config=progress_cfg())).output == "A ler."


async def test_text_attached_to_the_structured_answer_is_not_progress(spawn, tmp_path):
    spawn.queue.append(FakeProc([
        reply_line(1, "A ler."), tool_line(2), tool_line(2, "DONE"),
        reply_line(3, 'A terminar.{"x":"y"}', "DONE"),
        result_line(response='A ler.\nA terminar.{"x":"y"}', structured_output={"x": "y"}),
    ]))
    events = []
    result = await run(tmp_path, events=events, config=progress_cfg(),
                       task=TaskBody(prompt="p", output={"type": "structured", "schema": SCHEMA}))
    assert progress(events) == ["A ler."]
    assert result.output == {"x": "y"}
