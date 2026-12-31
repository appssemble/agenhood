"""The per-provider order of preference: placement, reordering, renaming, tenancy."""
from __future__ import annotations

import os
from datetime import UTC, datetime

import pytest
from httpx import ASGITransport, AsyncClient

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not (bool(os.environ.get("DOCKER_HOST")) or os.path.exists("/var/run/docker.sock")),
        reason="needs docker for testcontainers postgres",
    ),
]

_KEY = b"A" * 32


class Tenant:
    def __init__(self, app, client: AsyncClient, tenant_id: str) -> None:
        self.app, self.client, self.id = app, client, tenant_id

    async def connect(self, account: str | None, *, key: str | None = None,
                      access: str = "acc") -> str:
        from control_plane.oauth_service import _store_oauth_credential

        async with self.app.state.session_factory() as s:
            cid = await _store_oauth_credential(
                s, tenant_id=self.id, provider="anthropic", master_key=_KEY,
                now=datetime.now(UTC),
                tokens={"access_token": access, "refresh_token": "ref", "expires_in": 3600,
                        "account_id": account, "account_key": key},
            )
            await s.commit()
            return cid

    async def add_key(self, api_key: str = "sk-ant-1234") -> str:
        r = await self.client.post("/v1/credentials",
                                   json={"provider": "anthropic", "api_key": api_key})
        assert r.status_code == 201, r.text
        return r.json()["id"]

    async def rows(self) -> list[dict]:
        r = await self.client.get("/v1/credentials")
        assert r.status_code == 200, r.text
        return r.json()["credentials"]

    async def order(self) -> list[str]:
        return [c["id"] for c in await self.rows() if c["provider"] == "anthropic"]

    async def set_order(self, ids: list[str]):
        return await self.client.put("/v1/credentials/order",
                                     json={"provider": "anthropic", "credential_ids": ids})


async def _tenant(app, client: AsyncClient, name: str) -> Tenant:
    email = f"order-{name}@acme.example.com"
    r = await client.post(
        "/admin/v1/tenants", headers={"Authorization": "Bearer boot-test-key"},
        json={"name": f"Order-{name}", "limits": {},
              "owner": {"email": email, "name": "O", "password": "pw"}},
    )
    assert r.status_code == 201, r.text
    login = await client.post("/v1/auth/login", json={"email": email, "password": "pw"})
    assert login.status_code == 200, login.text
    return Tenant(app, client, r.json()["id"])


def _client(app) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="https://test")


async def test_new_credentials_keep_subscriptions_before_the_key(app_with_admin_key) -> None:
    async with _client(app_with_admin_key) as c:
        t = await _tenant(app_with_admin_key, c, "place")
        key = await t.add_key()
        first = await t.connect("a1")
        second = await t.connect("a2")
        assert await t.order() == [first, second, key]


async def test_a_new_subscription_follows_the_others_after_a_reorder(app_with_admin_key) -> None:
    async with _client(app_with_admin_key) as c:
        t = await _tenant(app_with_admin_key, c, "follow")
        first, key = await t.connect("a1"), await t.add_key()
        r = await t.set_order([key, first])
        assert r.status_code == 200, r.text
        assert [x["id"] for x in r.json()["credentials"]] == [key, first]
        second = await t.connect("a2")
        assert await t.order() == [key, first, second]


async def test_replacing_the_api_key_keeps_its_place(app_with_admin_key) -> None:
    async with _client(app_with_admin_key) as c:
        t = await _tenant(app_with_admin_key, c, "replace")
        sub, key = await t.connect("a1"), await t.add_key()
        await t.set_order([key, sub])
        new_key = await t.add_key("sk-ant-9999")
        assert await t.order() == [new_key, sub]


async def test_reconnecting_an_account_updates_it_in_place(app_with_admin_key) -> None:
    async with _client(app_with_admin_key) as c:
        t = await _tenant(app_with_admin_key, c, "again")
        first, second = await t.connect("a1", key="a1:x"), await t.connect("a2", key="a2:x")
        await c.patch(f"/v1/credentials/{first}", json={"label": "Team plan"})
        await t.set_order([second, first])
        assert await t.connect("a1", key="a1:x", access="new") == first
        assert await t.order() == [second, first]
        assert (await t.rows())[1]["label"] == "Team plan"


async def test_two_plans_of_one_login_are_separate(app_with_admin_key) -> None:
    async with _client(app_with_admin_key) as c:
        t = await _tenant(app_with_admin_key, c, "plans")
        ids = [await t.connect("me", key="me:personal"), await t.connect("me", key="me:team")]
        assert await t.order() == ids


async def test_a_subscription_saved_before_keys_existed_is_recognised(app_with_admin_key) -> None:
    async with _client(app_with_admin_key) as c:
        t = await _tenant(app_with_admin_key, c, "legacy")
        old = await t.connect("me")
        assert await t.connect("me", key="me:team") == old
        assert await t.order() == [old]


async def test_order_must_list_exactly_the_providers_credentials(app_with_admin_key) -> None:
    async with _client(app_with_admin_key) as c:
        t = await _tenant(app_with_admin_key, c, "strict")
        sub, key = await t.connect("a1"), await t.add_key()
        for ids in ([sub], [sub, key, key], [sub, "cred_other"]):
            r = await t.set_order(ids)
            assert r.status_code == 409, r.text
            assert r.json()["error"]["code"] == "credentials_changed"
        assert await t.order() == [sub, key]


async def test_rename_and_clear_a_label(app_with_admin_key) -> None:
    async with _client(app_with_admin_key) as c:
        t = await _tenant(app_with_admin_key, c, "rename")
        cid = await t.connect("a1")
        r = await c.patch(f"/v1/credentials/{cid}", json={"label": "  Team plan "})
        assert r.status_code == 200 and r.json()["label"] == "Team plan"
        cleared = await c.patch(f"/v1/credentials/{cid}", json={"label": " "})
        assert cleared.json()["label"] is None
        too_long = await c.patch(f"/v1/credentials/{cid}", json={"label": "x" * 61})
        assert too_long.status_code in (400, 422)


async def test_another_tenants_credentials_are_out_of_reach(app_with_admin_key) -> None:
    async with _client(app_with_admin_key) as c1, _client(app_with_admin_key) as c2:
        mine = await _tenant(app_with_admin_key, c1, "mine")
        theirs = await _tenant(app_with_admin_key, c2, "theirs")
        cid = await mine.connect("a1")
        assert (await c2.patch(f"/v1/credentials/{cid}", json={"label": "x"})).status_code == 404
        assert (await theirs.set_order([cid])).status_code == 409
