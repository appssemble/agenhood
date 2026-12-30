"""Progress lines for CLIs that narrate in plain text between tool calls."""
import asyncio
import json

import pytest

from agentcore.drivers.claude_code import ClaudeCodeDriver, build_command
from agentcore.drivers.progress import STEP_INSTRUCTIONS, with_step_instructions
from agentcore.models import AgentConfig, TaskBody
from tests.drivers.test_claude_code_loop import LIMITS, FakeProc, collector, patch_proc

pytestmark = pytest.mark.unit


def text(value, msg="m1", parent=None):
    return _assistant({"type": "text", "text": value}, msg, parent)


def tool(name="Read", msg="m1", parent=None):
    return _assistant({"type": "tool_use", "id": "t", "name": name, "input": {}}, msg, parent)


def _assistant(block, msg, parent):
    return {"type": "assistant", "parent_tool_use_id": parent,
            "message": {"id": msg, "content": [block]}}


def done(value, **extra):
    return {"type": "result", "subtype": "success", "is_error": False, "result": value, **extra}


async def run_claude(monkeypatch, tmp_path, lines, *, on=True, task=None):
    patch_proc(monkeypatch, FakeProc([json.dumps(line) + "\n" for line in lines]))
    events, emit = collector()
    result = await ClaudeCodeDriver().run(
        task=task or TaskBody(prompt="olá"),
        config=AgentConfig(driver="claude-code", model="sonnet", progress_updates=on),
        limits=LIMITS, credential="k", emit=emit, cancel=asyncio.Event(),
        workspace=str(tmp_path),
    )
    return result, events


def progress(events):
    return [p["text"] for t, p in events if t == "progress"]


def test_instructions_follow_the_configured_prompt():
    assert with_step_instructions("Be brief.") == f"Be brief.\n\n{STEP_INSTRUCTIONS}"
    assert with_step_instructions("") == STEP_INSTRUCTIONS


def test_claude_command_carries_the_instructions_only_when_on():
    on = build_command(workspace="/w", model="opus", system_prompt="Be brief.",
                       progress_updates=True)
    assert on[on.index("--append-system-prompt") + 1] == with_step_instructions("Be brief.")
    off = build_command(workspace="/w", model="opus", system_prompt="Be brief.")
    assert off[off.index("--append-system-prompt") + 1] == "Be brief."


def test_replace_mode_without_a_prompt_keeps_claudes_own_prompt():
    cmd = build_command(workspace="/w", model="opus", system_prompt_mode="replace",
                        progress_updates=True)
    assert "--system-prompt" not in cmd
    assert cmd[cmd.index("--append-system-prompt") + 1] == STEP_INSTRUCTIONS


@pytest.mark.asyncio
async def test_text_before_a_tool_call_is_progress_and_the_answer_is_not(monkeypatch, tmp_path):
    result, events = await run_claude(monkeypatch, tmp_path, [
        text("Vou ler o ficheiro.\n"), tool(), text("Feito.", "m2"), done("Feito."),
    ])
    assert progress(events) == ["Vou ler o ficheiro."]
    assert result.output == "Feito."


@pytest.mark.asyncio
async def test_progress_is_emitted_before_its_tool_call_and_once_per_message(monkeypatch, tmp_path):
    _, events = await run_claude(monkeypatch, tmp_path, [
        text("Vou ler."), tool("Read"), tool("Grep"), done("ok"),
    ])
    kinds = [p["raw"]["message"]["content"][0].get("name", "text")
             if t == "claude_event" and p["raw"]["type"] == "assistant" else t
             for t, p in events if t in ("claude_event", "progress")]
    assert kinds[:4] == ["text", "progress", "Read", "Grep"]
    assert progress(events) == ["Vou ler."]


@pytest.mark.asyncio
async def test_text_from_an_earlier_message_is_not_progress(monkeypatch, tmp_path):
    _, events = await run_claude(monkeypatch, tmp_path, [
        text("Parcial.", "m1"), tool(msg="m2"), done("ok"),
    ])
    assert progress(events) == []


@pytest.mark.asyncio
async def test_subagent_text_is_not_progress(monkeypatch, tmp_path):
    _, events = await run_claude(monkeypatch, tmp_path, [
        text("inner", parent="toolu_1"), tool(parent="toolu_1"), done("ok"),
    ])
    assert progress(events) == []


@pytest.mark.asyncio
async def test_text_before_the_structured_answer_is_not_progress(monkeypatch, tmp_path):
    schema = {"type": "object", "properties": {"n": {"type": "integer"}},
              "required": ["n"], "additionalProperties": False}
    result, events = await run_claude(monkeypatch, tmp_path, [
        text("A calcular."), tool("Bash"),
        text("Aqui está.", "m2"), tool("StructuredOutput", "m2"),
        done('{"n":1}', structured_output={"n": 1}),
    ], task=TaskBody(prompt="p", output={"type": "structured", "schema": schema}))
    assert progress(events) == ["A calcular."]
    assert result.output == {"n": 1}


@pytest.mark.asyncio
async def test_no_progress_events_when_off(monkeypatch, tmp_path):
    _, events = await run_claude(monkeypatch, tmp_path, [text("Vou ler."), tool(), done("ok")],
                                 on=False)
    assert progress(events) == []
