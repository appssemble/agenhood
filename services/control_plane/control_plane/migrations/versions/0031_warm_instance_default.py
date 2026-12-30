"""warm instance: off for drivers that ignored the saved value

``hot_spare`` was saved as true on every container while only codex used it.
claude-code and antigravity now use it too, and it costs memory, so there it
starts off until someone turns it on.

Revision ID: 0031_warm_instance_default
Revises: 0030_retire_models
Create Date: 2026-12-30
"""
from __future__ import annotations

from alembic import op

revision = "0031_warm_instance_default"
down_revision = "0030_retire_models"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "UPDATE containers SET config = jsonb_set(config, '{hot_spare}', 'false'::jsonb) "
        "WHERE config->>'driver' IN ('claude-code', 'antigravity') "
        "AND config->'hot_spare' = 'true'::jsonb"
    )


def downgrade() -> None:
    """Older code ignores the value on these drivers."""
