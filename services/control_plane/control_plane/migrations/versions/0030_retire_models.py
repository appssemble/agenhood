"""retired models: move saved configs to their successors

Configs naming a model the catalog no longer offers for their driver fail
validation on the next task. This covers every model any committed catalog
offered that the opencode 1.19.6 / codex 0.174.0 catalog no longer does for
that driver. Each one moves to the newest model of the same family and size
that still accepts the same credentials, so free models stay free and codex
setups on an API key keep working.

Revision ID: 0030_retire_models
Revises: 0029_codex_default_tools
Create Date: 2026-12-04
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0030_retire_models"
down_revision = "0029_codex_default_tools"
branch_labels = None
depends_on = None

CODEX = ("codex",)
API = ("api",)
NOT_CODEX = ("api", "opencode", "vanilla")

# (retired model, successor, drivers it applies to; None = every driver).
# Order matters: a driver-scoped rule must run before an unscoped rule for the
# same model, so codex gets its own lineup.
RULES: list[tuple[str, str, tuple[str, ...] | None]] = [
    # codex: only the 6.x lineup is left. 6.2 is subscription-only, so 6.1.
    ("gpt-5.5", "gpt-6.1-sol", CODEX),
    ("gpt-5.6-sol", "gpt-6.1-sol", CODEX),
    ("gpt-5.6-terra", "gpt-6.1-terra", CODEX),
    ("gpt-5.4", "gpt-6.1-sol", CODEX),
    ("gpt-5.4-mini", "gpt-6-luna", CODEX),
    ("gpt-5.3-codex", "gpt-6.1-sol", CODEX),
    ("gpt-5.3-codex-spark", "gpt-6-luna", CODEX),
    ("gpt-5.2-codex", "gpt-6.1-sol", CODEX),
    ("gpt-5.1-codex", "gpt-6.1-sol", CODEX),
    ("gpt-5.1-codex-max", "gpt-6-astra", CODEX),
    ("gpt-5.1-codex-mini", "gpt-6-luna", CODEX),
    ("gpt-5-codex", "gpt-6.1-sol", CODEX),
    # api: claude-code's family aliases are no longer offered here.
    ("opus", "claude-opus-5-5", API),
    ("sonnet", "claude-sonnet-5-5", API),
    ("haiku", "claude-haiku-5-5", API),
    ("gpt-5.3-codex", "gpt-6.1-sol", API),
    ("gpt-5.3-codex-spark", "gpt-6-luna", API),
    # anthropic
    ("claude-3-haiku-20240307", "claude-haiku-5-5", None),
    ("claude-3-5-haiku-20241022", "claude-haiku-5-5", None),
    ("claude-3-5-haiku-latest", "claude-haiku-5-5", None),
    ("claude-3-sonnet-20240229", "claude-sonnet-5-5", None),
    ("claude-3-5-sonnet-20240620", "claude-sonnet-5-5", None),
    ("claude-3-5-sonnet-20241022", "claude-sonnet-5-5", None),
    ("claude-3-7-sonnet-20250219", "claude-sonnet-5-5", None),
    ("claude-sonnet-4-0", "claude-sonnet-5-5", None),
    ("claude-sonnet-4-20250514", "claude-sonnet-5-5", None),
    ("claude-sonnet-4-5", "claude-sonnet-5-5", None),
    ("claude-sonnet-4-5-20250929", "claude-sonnet-5-5", None),
    ("claude-3-opus-20240229", "claude-opus-5-5", None),
    ("claude-opus-4-0", "claude-opus-5-5", None),
    ("claude-opus-4-20250514", "claude-opus-5-5", None),
    ("claude-opus-4-1", "claude-opus-5-5", None),
    ("claude-opus-4-1-20250805", "claude-opus-5-5", None),
    ("claude-opus-4-6-fast", "claude-opus-5-5-fast", None),
    ("claude-opus-4-7-fast", "claude-opus-5-5-fast", None),
    # openai
    ("gpt-3.5-turbo", "gpt-6-luna", None),
    ("gpt-4.1-nano", "gpt-6-luna", None),
    ("o1-mini", "gpt-6-luna", None),
    ("o3-mini", "gpt-6-luna", None),
    ("o4-mini", "gpt-6-luna", None),
    ("gpt-5.1-codex-mini", "gpt-6-luna", NOT_CODEX),
    ("gpt-4", "gpt-6.1-sol", None),
    ("gpt-4-turbo", "gpt-6.1-sol", None),
    ("gpt-4o-2024-05-13", "gpt-6.1-sol", None),
    ("gpt-5.1-chat-latest", "gpt-6.1-sol", None),
    ("gpt-5.2-chat-latest", "gpt-6.1-sol", None),
    ("gpt-5.3-chat-latest", "gpt-6.1-sol", None),
    ("gpt-5-codex", "gpt-6.1-sol", NOT_CODEX),
    ("gpt-5.1-codex", "gpt-6.1-sol", NOT_CODEX),
    ("gpt-5.2-codex", "gpt-6.1-sol", NOT_CODEX),
    ("o1", "gpt-6-astra", None),
    ("o1-preview", "gpt-6-astra", None),
    ("o1-pro", "gpt-6-astra", None),
    ("o3-deep-research", "gpt-6-astra", None),
    ("o4-mini-deep-research", "gpt-6-astra", None),
    ("gpt-5.1-codex-max", "gpt-6-astra", NOT_CODEX),
    # opencode Zen
    ("opencode/claude-sonnet-4", "opencode/claude-sonnet-5-5", None),
    ("opencode/claude-opus-4-1", "opencode/claude-opus-5-5", None),
    ("opencode/deepseek-v4-flash", "opencode/deepseek-v4.1-flash", None),
    ("opencode/deepseek-v4-flash-vision-exp", "opencode/deepseek-v4.1-flash", None),
    ("opencode/deepseek-v4-flash-free", "opencode/deepseek-v4.1-flash-free", None),
    ("opencode/hy3-free", "opencode/hy4-flash-free", None),
    ("opencode/mimo-v2.5-free", "opencode/mimo-v2.6-flash-free", None),
    ("opencode/nemotron-3-super-free", "opencode/nemotron-3.5-super-vl-free", None),
    ("opencode/nemotron-3-ultra-free", "opencode/nemotron-3.5-super-vl-free", None),
    ("opencode/ling-3.0-flash-fin-free", "opencode/mimo-v2.6-flash-free", None),
    ("opencode/muse-spark-1.2-contributor-free", "opencode/mimo-v2.6-flash-free", None),
    ("opencode/muse-spark-1.3-contributor-free", "opencode/mimo-v2.6-flash-free", None),
    ("opencode/north-mini-code-free", "opencode/mimo-v2.6-flash-free", None),
    # opencode Go
    ("opencode-go/deepseek-v4-flash", "opencode-go/deepseek-v4.1-flash", None),
    ("opencode-go/deepseek-v4-flash-vision-exp", "opencode-go/deepseek-v4.1-flash", None),
    ("opencode-go/glm-5.1", "opencode-go/glm-5.3", None),
    ("opencode-go/grok-4.6", "opencode-go/grok-4.7", None),
    ("opencode-go/kimi-k2.6", "opencode-go/kimi-k3", None),
    ("opencode-go/minimax-m2.7", "opencode-go/minimax-m3", None),
    ("opencode-go/qwen3.6-plus", "opencode-go/qwen3.7-plus", None),
    ("opencode-go/qwen3.7-max", "opencode-go/qwen4-max", None),
]


def _move(old: str, new: str, drivers: tuple[str, ...] | None) -> None:
    params: dict[str, object] = {"old": old, "new": new}
    template_filter = container_filter = ""
    if drivers is not None:
        params["drivers"] = list(drivers)
        template_filter = " AND driver = ANY(:drivers)"
        container_filter = " AND config->>'driver' = ANY(:drivers)"
    op.execute(
        sa.text(f"UPDATE templates SET model = :new WHERE model = :old{template_filter}")
        .bindparams(**params)
    )
    op.execute(
        sa.text(
            "UPDATE containers "
            "SET config = jsonb_set(config, '{model}', to_jsonb(CAST(:new AS text))) "
            f"WHERE config->>'model' = :old{container_filter}"
        ).bindparams(**params)
    )


def upgrade() -> None:
    for old, new, drivers in RULES:
        _move(old, new, drivers)


def downgrade() -> None:
    # Several old models share one successor, so the original choice is lost.
    pass
