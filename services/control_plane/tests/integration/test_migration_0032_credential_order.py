"""Integration test: 0032 keeps today's order and survives a downgrade."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys

import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not (bool(os.environ.get("DOCKER_HOST")) or os.path.exists("/var/run/docker.sock")),
        reason="needs docker for testcontainers postgres",
    ),
]


@pytest.mark.asyncio
async def test_subscriptions_start_before_api_keys(migrated_db: str) -> None:
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    cp_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    alembic_bin = os.path.join(os.path.dirname(sys.executable), "alembic")
    if not os.path.exists(alembic_bin):
        alembic_bin = shutil.which("alembic") or alembic_bin
    env = {**os.environ, "DATABASE_URL": migrated_db, "PYTHONPATH": cp_dir}

    def _alembic(*args: str) -> None:
        subprocess.run([alembic_bin, "-c", os.path.join(cp_dir, "alembic.ini"), *args],
                       check=True, env=env, cwd=cp_dir)

    engine = create_async_engine(migrated_db)

    async def _ids() -> list[str]:
        async with engine.begin() as conn:
            return list((await conn.execute(text(
                "SELECT id FROM credentials WHERE tenant_id = 'ten_m32' ORDER BY id"
            ))).scalars())

    _alembic("downgrade", "0031_warm_instance_default")
    try:
        async with engine.begin() as conn:
            await conn.execute(text(
                "INSERT INTO tenants (id, name, limits, status) "
                "VALUES ('ten_m32', 'M32', '{}'::jsonb, 'active')"))
            await conn.execute(text(
                "INSERT INTO credentials (id, tenant_id, provider, auth_method) VALUES "
                "('m32_key', 'ten_m32', 'openai', 'api_key'), "
                "('m32_sub', 'ten_m32', 'openai', 'oauth_subscription')"))
        _alembic("upgrade", "head")
        async with engine.begin() as conn:
            order = list((await conn.execute(text(
                "SELECT id FROM credentials WHERE tenant_id = 'ten_m32' ORDER BY priority"
            ))).scalars())
            assert order == ["m32_sub", "m32_key"]
            await conn.execute(text(
                "INSERT INTO credentials (id, tenant_id, provider, auth_method, priority) "
                "VALUES ('m32_sub2', 'ten_m32', 'openai', 'oauth_subscription', 2)"))
        _alembic("downgrade", "0031_warm_instance_default")
        assert await _ids() == ["m32_key", "m32_sub"]
    finally:
        _alembic("upgrade", "head")
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM credentials WHERE tenant_id = 'ten_m32'"))
            await conn.execute(text("DELETE FROM tenants WHERE id = 'ten_m32'"))
        await engine.dispose()
