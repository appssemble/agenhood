from __future__ import annotations

import pytest

from control_plane.config_validation import validate_prompt_mode_for_driver
from control_plane.errors import APIError

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("driver,mode", [
    ("antigravity", "augment"), ("antigravity", None), ("codex", "replace"),
])
def test_allowed(driver: str, mode: str | None) -> None:
    validate_prompt_mode_for_driver(driver, mode)


def test_antigravity_cannot_replace_the_prompt() -> None:
    with pytest.raises(APIError) as exc:
        validate_prompt_mode_for_driver("antigravity", "replace")
    assert exc.value.field == "system_prompt_mode"
