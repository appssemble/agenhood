"""ConfigPatch.hot_spare round-trips into AgentConfig and defaults per driver."""
import pytest

from control_plane.schemas import ConfigPatch


@pytest.mark.parametrize(("driver", "expected"), [("codex", True), ("claude-code", False)])
def test_patch_without_hot_spare_uses_the_drivers_default(driver, expected):
    assert ConfigPatch(driver=driver, model="m").to_agent_config().hot_spare is expected


def test_patch_hot_spare_off_flows_into_agent_config():
    patch = ConfigPatch(driver="codex", model="gpt-5.4", hot_spare=False)
    assert patch.to_agent_config().hot_spare is False


def test_hot_spare_on_is_valid_for_any_driver():
    from agentcore.models import AgentConfig
    from control_plane.config_validation import validate_config

    validate_config(AgentConfig(driver="vanilla", model="claude-opus-4-7"),
                    {"allowed_drivers": ["vanilla"]})
