"""Warm instances for the CLIs that take prompts on stdin (claude-code, antigravity)."""
import asyncio
import json

import pytest

from agentcore.drivers.antigravity import AntigravityDriver
from agentcore.drivers.claude_code import ClaudeCodeDriver
from agentcore.drivers.warm_cli import MAX_KEPT_SESSIONS
from agentcore.models import AgentConfig, ResolvedLimits, TaskBody
from tests.drivers.conformance.fakes import collector

pytestmark = pytest.mark.unit

SCHEMA = {"type": "object", "properties": {"x": {"type": "string"}}, "required": ["x"],
          "additionalProperties": False}


class WarmProc:
    """A CLI process that answers each prompt on stdin with one ``result`` event."""

    def __init__(self, driver, number):
        self.driver, self.conversation = driver, f"conv_{number}"
        self.prompts, self.lines = [], asyncio.Queue()
        self.returncode, self.stdin, self.stdout = None, self, self
        self.stdin_closed = self.broken_pipe = self.silent = False
        self.error, self.structured = None, []

    def write(self, data):
        if self.broken_pipe:
            raise BrokenPipeError
        self.prompts.append(data.decode())
        if self.silent:
            return
        answer = f"answer {len(self.prompts)}"
        structured = self.structured.pop(0) if self.structured else None
        if self.driver == "claude-code":
            self.say({"type": "result", "subtype": "success", "session_id": self.conversation,
                      "is_error": self.error is not None, "result": self.error or answer,
                      "structured_output": structured})
        else:
            self.say({"event": "result", "result": {
                "conversation_id": self.conversation, "response": answer,
                "status": "ERROR" if self.error else "SUCCESS", "error": self.error,
                "structured_output": structured}})

    def say(self, event):
        self.lines.put_nowait(json.dumps(event).encode() + b"\n")

    async def drain(self):
        pass

    def close(self):
        self.stdin_closed = True
        self._exit(0)

    def terminate(self):
        self._exit(-15)

    def _exit(self, code):
        if self.returncode is None:
            self.returncode = code
            self.lines.put_nowait(b"")

    async def readline(self):
        return await self.lines.get()

    async def wait(self):
        return self.returncode


class Host:
    """One driver in one container; records every process it starts."""

    def __init__(self, name, workspace, monkeypatch):
        self.name, self.workspace, self.procs, self.argvs = name, str(workspace), [], []
        self.driver = {"claude-code": ClaudeCodeDriver, "antigravity": AntigravityDriver}[name]()
        self.driver.set_capacity_check(lambda: True)
        self.prepare = lambda proc: None

        async def spawn(argv, *, cwd, env, **kwargs):
            proc = WarmProc(name, len(self.procs))
            self.prepare(proc)
            self.procs.append(proc)
            self.argvs.append(argv)
            return proc

        monkeypatch.setattr("agentcore.sandbox.spawn_untrusted", spawn)

    async def run(self, prompt="hi", *, warm=True, session=None, resume=False, cancel=None,
                  output=None, **overrides):
        self.events, emit = collector()
        config = {"driver": self.name, "model": "m", "hot_spare": warm}
        config |= {k: overrides.pop(k) for k in ("system_prompt",) if k in overrides}
        kwargs = {"credential": "tok", "credential_kind": "oauth_subscription", **overrides}
        return await self.driver.run(
            task=TaskBody(prompt=prompt, **({"output": output} if output else {})),
            config=AgentConfig(**config),
            limits=ResolvedLimits(max_iterations=1, max_tokens=1000, timeout_seconds=30),
            emit=emit, cancel=cancel or asyncio.Event(), workspace=self.workspace,
            session_id=session, session_is_continuation=resume, **kwargs,
        )

    async def refill(self):
        self.driver.refill_spare()
        await self.driver._spares.ready()

    def warm_logs(self):
        return [p["data"] for t, p in self.events if t == "log" and p.get("op") == "warm_instance"]

    def resumed(self, index):
        return bool({"-r", "--conversation"} & set(self.argvs[index]))


@pytest.fixture(params=["claude-code", "antigravity"])
def host(request, tmp_path, monkeypatch):
    return Host(request.param, tmp_path, monkeypatch)


async def test_off_starts_one_process_per_task_and_keeps_nothing(host):
    for _ in range(2):
        result = await host.run(warm=False)
        await host.refill()
        assert result.output == "answer 1"
        assert host.warm_logs() == []
    assert len(host.procs) == 2
    assert all(p.stdin_closed for p in host.procs)


async def test_a_task_uses_the_spare_started_after_the_previous_one(host):
    await host.run()
    assert host.warm_logs() == [{"outcome": "miss", "reason": "none"}]
    await host.refill()
    assert len(host.procs) == 2
    result = await host.run("second")
    assert host.warm_logs() == [{"outcome": "hit"}]
    assert result.output == "answer 1"
    assert len(host.procs) == 2
    assert "second" in host.procs[1].prompts[0]


async def test_a_one_off_process_is_closed_after_its_task(host):
    await host.run()
    await asyncio.sleep(0)
    assert host.procs[0].returncode is not None


async def test_a_sessions_next_turn_goes_to_the_same_process(host):
    await host.run("one", session="s")
    result = await host.run("two", session="s", resume=True)
    assert result.output == "answer 2"
    assert host.warm_logs() == [{"outcome": "hit", "reason": "session"}]
    assert len(host.procs) == 1


@pytest.mark.parametrize("change", [{"system_prompt": "other"}, {"credential": "new"}])
async def test_changed_settings_stop_the_kept_process_and_resume_cold(host, change):
    await host.run(session="s")
    await host.run(session="s", resume=True, **change)
    assert host.warm_logs() == [{"outcome": "miss", "reason": "settings_changed"}]
    assert host.procs[0].returncode == -15
    assert host.resumed(1)


async def test_changed_project_instructions_are_not_served_by_an_old_process(host, tmp_path):
    await host.run(session="s")
    name = "CLAUDE.md" if host.name == "claude-code" else "GEMINI.md"
    (tmp_path / name).write_text("new rules")
    await host.run(session="s", resume=True)
    assert len(host.procs) == 2


async def test_output_written_while_idle_makes_the_process_unusable(host):
    await host.run(session="s")
    host.procs[0].say({"type": "system"})
    result = await host.run(session="s", resume=True)
    assert result.output == "answer 1"
    assert host.warm_logs() == [{"outcome": "miss", "reason": "busy"}]
    assert host.procs[0].returncode == -15


async def test_a_dead_process_is_replaced(host):
    await host.run(session="s")
    host.procs[0].broken_pipe = True
    result = await host.run(session="s", resume=True)
    assert result.success
    assert host.warm_logs()[-1] == {"outcome": "miss", "reason": "dead"}
    assert host.resumed(1)


async def test_a_failed_turn_does_not_keep_its_process(host):
    host.prepare = lambda proc: setattr(proc, "error", "boom")
    result = await host.run(session="s")
    assert not result.success and "boom" in result.reason
    assert host.procs[0].returncode is not None


async def test_cancelling_stops_the_process(host):
    host.prepare = lambda proc: setattr(proc, "silent", True)
    cancel = asyncio.Event()
    task = asyncio.create_task(host.run(session="s", cancel=cancel))
    await asyncio.sleep(0.05)
    cancel.set()
    assert (await task).reason == "cancelled"
    assert host.procs[0].returncode == -15


async def test_an_interrupted_run_leaves_no_process_behind(host):
    host.prepare = lambda proc: setattr(proc, "silent", True)
    task = asyncio.create_task(host.run(session="s"))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert host.procs[0].returncode == -15


async def test_only_the_newest_sessions_are_kept(host):
    for n in range(MAX_KEPT_SESSIONS + 1):
        await host.run(session=f"s{n}")
    alive = [p.returncode is None for p in host.procs]
    assert alive == [False] + [True] * MAX_KEPT_SESSIONS


async def test_turning_it_off_stops_the_kept_process_before_resuming(host):
    await host.run(session="s")
    await host.run(session="s", resume=True, warm=False)
    assert host.procs[0].returncode == -15
    assert host.resumed(1)


async def test_close_stops_the_spare_and_kept_sessions(host):
    await host.run(session="s")
    await host.refill()
    await host.driver.close_spare()
    assert all(p.returncode is not None for p in host.procs)


async def test_a_structured_retry_in_a_session_stays_in_the_same_process(host):
    host.prepare = lambda proc: setattr(proc, "structured", [{"x": 1}, {"x": "ok"}])
    result = await host.run(session="s", output={"type": "structured", "schema": SCHEMA})
    assert result.output == {"x": "ok"}
    assert len(host.procs) == 1 and len(host.procs[0].prompts) == 2
