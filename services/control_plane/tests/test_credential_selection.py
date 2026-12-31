from __future__ import annotations

from control_plane.routers.tasks import usable_credentials


def _row(auth_method: str, status: str = "active", cid: str | None = None):
    return {"id": cid or auth_method, "auth_method": auth_method, "status": status}


def _ids(rows, **kwargs):
    return [r["id"] for r in usable_credentials(rows, **{"kill_switch": False, **kwargs})]


KEY, SUB = _row("api_key"), _row("oauth_subscription")


def test_keeps_the_tenants_order() -> None:
    assert _ids([SUB, KEY]) == ["oauth_subscription", "api_key"]
    assert _ids([KEY, SUB]) == ["api_key", "oauth_subscription"]


def test_skips_a_subscription_that_needs_a_new_sign_in() -> None:
    stale = _row("oauth_subscription", status="reauth_required", cid="stale")
    assert _ids([stale, SUB, KEY]) == ["oauth_subscription", "api_key"]


def test_kill_switch_skips_every_subscription() -> None:
    assert _ids([SUB, KEY], kill_switch=True) == ["api_key"]
    assert _ids([SUB], kill_switch=True) == []


def test_skips_subscriptions_the_driver_cannot_use() -> None:
    assert _ids([SUB, KEY], subscription_usable=False) == ["api_key"]
    assert _ids([SUB], subscription_usable=False) == []
