"""AgentConfig.hot_spare: codex is warm by default, other drivers opt in."""
import pytest

from agentcore.models import AgentConfig


@pytest.mark.parametrize(("driver", "expected"), [
    ("codex", True), ("claude-code", False), ("antigravity", False),
])
@pytest.mark.parametrize("given", [{}, {"hot_spare": None}])
def test_hot_spare_default_depends_on_the_driver(driver, expected, given):
    cfg = AgentConfig(driver=driver, model="m", **given)
    assert cfg.model_dump()["hot_spare"] is expected


@pytest.mark.parametrize("driver", ["codex", "claude-code"])
@pytest.mark.parametrize("value", [True, False])
def test_an_explicit_choice_wins(driver, value):
    assert AgentConfig(driver=driver, model="m", hot_spare=value).hot_spare is value
