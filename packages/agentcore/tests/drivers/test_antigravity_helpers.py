import json
import os
from datetime import UTC, datetime, timedelta

import pytest

from agentcore.drivers import antigravity as ag
from agentcore.models import ShimMcpServer

pytestmark = pytest.mark.unit


def _step(**fields):
    return {"event": "step_update", "step_update": fields}


def _result(**fields):
    return {"event": "result", "result": fields}


def test_event_types_registered():
    from agentcore import events

    assert {"antigravity_event", "antigravity_stdout"} <= set(events.EVENT_TYPES)
    assert events.antigravity_event({"a": 1}) == {"raw": {"a": 1}}
    assert events.antigravity_stdout("x") == {"line": "x"}


def test_model_arg_strips_the_provider_prefix():
    assert ag.model_arg("antigravity/gemini-4-neon-high") == "gemini-4-neon-high"
    assert ag.model_arg("gemini-4-neon-high") == "gemini-4-neon-high"


def test_build_command_minimal():
    assert ag.build_command(model="m") == [
        "agy", "--input-format", "stream-json", "--output-format", "stream-json",
        "--model", "m", "--dangerously-skip-permissions",
    ]


def test_build_command_resume_and_schema():
    cmd = ag.build_command(model="m", conversation_id="c1", json_schema='{"type":"object"}')
    assert cmd[cmd.index("--conversation") + 1] == "c1"
    assert cmd[cmd.index("--json-schema") + 1] == '{"type":"object"}'


def test_build_env_redirects_home_and_stops_self_update():
    env = ag.build_env({"PATH": "/bin", "HOME": "/root"}, home="/h")
    assert env == {"PATH": "/bin", "HOME": "/h", "AGY_CLI_DISABLE_AUTO_UPDATE": "1"}


def test_prompt_line_is_one_user_message():
    line = ag.prompt_line("two\nlines")
    assert line.endswith(b"\n") and line.count(b"\n") == 1
    assert json.loads(line) == {"event": "user", "message": {"content": "two\nlines"}}


def test_write_login_has_no_refresh_token(tmp_path):
    ag.write_login(str(tmp_path), access_token="ya29.x", expires_ms=1_800_000_000_000)
    path = tmp_path / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
    assert json.loads(path.read_text()) == {
        "token": {"access_token": "ya29.x", "token_type": "Bearer",
                  "expiry": "2027-01-15T08:00:00Z"},
        "auth_method": "consumer",
    }
    assert os.stat(path).st_mode & 0o777 == 0o600
    assert [p.name for p in path.parent.iterdir()] == ["antigravity-oauth-token"]


def test_write_login_without_expiry_assumes_a_one_hour_token(tmp_path):
    ag.write_login(str(tmp_path), access_token="a", expires_ms=None)
    path = tmp_path / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
    expiry = datetime.fromisoformat(json.loads(path.read_text())["token"]["expiry"])
    assert timedelta(minutes=55) < expiry - datetime.now(UTC) <= timedelta(hours=1)


def test_system_prompt_is_written_then_removed(tmp_path):
    path = tmp_path / ".gemini" / "GEMINI.md"
    ag.write_system_prompt(str(tmp_path), "be brief")
    assert path.read_text() == "be brief"
    ag.write_system_prompt(str(tmp_path), "")
    assert not path.exists()


def test_mcp_config_is_written_then_removed(tmp_path):
    path = tmp_path / ".gemini" / "config" / "mcp_config.json"
    ag.write_mcp_config(str(tmp_path), [
        ShimMcpServer(name="gh", url="https://x/mcp", auth_type="bearer", secret="s"),
        ShimMcpServer(name="open", url="https://y/mcp"),
    ])
    assert json.loads(path.read_text()) == {"mcpServers": {
        "gh": {"serverUrl": "https://x/mcp", "headers": {"Authorization": "Bearer s"}},
        "open": {"serverUrl": "https://y/mcp"},
    }}
    assert os.stat(path).st_mode & 0o777 == 0o600
    ag.write_mcp_config(str(tmp_path), [])
    assert not path.exists()


def test_step_usage_counts_finished_steps_only():
    usage = {"input_tokens": 10, "output_tokens": 4, "thinking_tokens": 3}
    assert ag.step_usage(_step(state="DONE", usage=usage)) == (10, 4)
    assert ag.step_usage(_step(state="ACTIVE", usage=usage)) is None
    assert ag.step_usage(_step(state="DONE")) is None
    assert ag.step_usage(_result(status="SUCCESS", usage=usage)) is None


def test_conversation_id_from_each_event_kind():
    assert ag.conversation_id({"event": "init", "conversation_id": "a", "init": {}}) == "a"
    assert ag.conversation_id(_step(conversation_id="b")) == "b"
    assert ag.conversation_id(_result(conversation_id="c")) == "c"
    assert ag.conversation_id(_result(conversation_id="")) is None


def test_result_error():
    assert ag.result_error({"status": "SUCCESS"}) is None
    assert ag.result_error({"status": "ERROR", "error": "boom"}) == "boom"
    assert ag.result_error({"status": "CANCELED"}) == "agy ended with status CANCELED"


@pytest.mark.parametrize("message,code", [
    ("Request had invalid authentication credentials. Expected OAuth 2 access token",
     "antigravity_auth_failed"),
    ("authentication failed or timed out", "antigravity_auth_failed"),
    ("quota exhausted", "antigravity_error"),
])
def test_error_code(message, code):
    assert ag.error_code(message) == code
