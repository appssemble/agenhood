"""credentials: several subscriptions per provider, in a chosen order

A task uses the first usable credential by ``priority``. Existing tenants keep
the order that was fixed in code: the subscription, then the API key.

Revision ID: 0032_credential_order
Revises: 0031_warm_instance_default
Create Date: 2026-12-31
"""
from __future__ import annotations

from alembic import op

revision = "0032_credential_order"
down_revision = "0031_warm_instance_default"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE credentials "
        "ADD COLUMN IF NOT EXISTS priority INTEGER NOT NULL DEFAULT 0"
    )
    op.execute("ALTER TABLE credentials ADD COLUMN IF NOT EXISTS label TEXT")
    op.execute("ALTER TABLE credentials ADD COLUMN IF NOT EXISTS account_key TEXT")
    op.execute("UPDATE credentials SET priority = 1 WHERE auth_method = 'api_key'")
    op.execute("DROP INDEX IF EXISTS idx_credentials_tenant_provider_method")
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_credentials_one_api_key "
        "ON credentials(tenant_id, provider) WHERE auth_method = 'api_key'"
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_credentials_one_per_account "
        "ON credentials(tenant_id, provider, account_key)"
    )


def downgrade() -> None:
    # The old schema holds one subscription per provider: keep the preferred one.
    op.execute(
        "DELETE FROM credentials c USING credentials better "
        "WHERE c.tenant_id = better.tenant_id AND c.provider = better.provider "
        "AND c.auth_method = better.auth_method "
        "AND (better.priority, better.id) < (c.priority, c.id)"
    )
    op.execute("DROP INDEX IF EXISTS idx_credentials_one_per_account")
    op.execute("DROP INDEX IF EXISTS idx_credentials_one_api_key")
    op.execute(
        "CREATE UNIQUE INDEX idx_credentials_tenant_provider_method "
        "ON credentials(tenant_id, provider, auth_method)"
    )
    op.execute("ALTER TABLE credentials DROP COLUMN account_key")
    op.execute("ALTER TABLE credentials DROP COLUMN label")
    op.execute("ALTER TABLE credentials DROP COLUMN priority")
