"""Integration test: 0031 turns off the warm instance saved on drivers that ignored it."""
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
async def test_only_claude_and_antigravity_lose_the_saved_value(migrated_db: str) -> None:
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

    def _container(cid: str, config: str) -> str:
        return (f"('{cid}', 'ten_m31', '{cid}', 'd_{cid}', 'v_{cid}', 't', 'test', "
                f"'{config}'::jsonb, 'running')")

    engine = create_async_engine(migrated_db)
    _alembic("downgrade", "0030_retire_models")
    try:
        async with engine.begin() as conn:
            await conn.execute(text(
                "INSERT INTO tenants (id, name, limits, status) "
                "VALUES ('ten_m31', 'M31', '{}'::jsonb, 'active') ON CONFLICT (id) DO NOTHING"))
            rows = [
                _container("m31_claude", '{"driver":"claude-code","model":"m","hot_spare": true}'),
                _container("m31_agy", '{"driver":"antigravity","model":"m","hot_spare": true}'),
                _container("m31_old", '{"driver":"claude-code","model":"m"}'),
                _container("m31_codex", '{"driver":"codex","model":"m","hot_spare": true}'),
            ]
            await conn.execute(text(
                "INSERT INTO containers (id, tenant_id, name, docker_name, volume_name, "
                "shim_token, image_tag, config, status) VALUES " + ", ".join(rows)
            ))
        _alembic("upgrade", "head")
        async with engine.begin() as conn:
            saved = dict((await conn.execute(text(
                "SELECT id, config->'hot_spare' FROM containers WHERE tenant_id = 'ten_m31'"
            ))).tuples().all())
        assert saved == {"m31_claude": False, "m31_agy": False, "m31_old": None,
                         "m31_codex": True}
    finally:
        _alembic("upgrade", "head")
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM containers WHERE tenant_id = 'ten_m31'"))
            await conn.execute(text("DELETE FROM tenants WHERE id = 'ten_m31'"))
        await engine.dispose()
