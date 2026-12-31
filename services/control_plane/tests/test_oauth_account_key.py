"""account_key tells apart two plans that share an account id."""
from __future__ import annotations

import base64
import json

import httpx

from control_plane import anthropic_oauth, antigravity_oauth, openai_oauth


def _jwt(claims: dict) -> str:
    seg = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    return f"h.{seg}.s"


def test_anthropic_key_separates_plans_of_one_login() -> None:
    def key(org: str) -> str:
        body = {"access_token": "a", "account": {"uuid": "me"}, "organization": {"uuid": org}}
        return anthropic_oauth._tokens(httpx.Response(200, json=body), "exchange")["account_key"]

    assert key("personal") != key("team")
    assert key("team") == key("team")


def test_anthropic_key_is_none_without_any_id() -> None:
    resp = httpx.Response(200, json={"access_token": "a"})
    assert anthropic_oauth._tokens(resp, "exchange")["account_key"] is None


def test_openai_key_separates_people_in_one_workspace() -> None:
    def key(sub: str) -> str | None:
        return openai_oauth.extract_account_key(_jwt({"chatgpt_account_id": "ws", "sub": sub}))

    assert key("ana") != key("bo")
    assert openai_oauth.extract_account_key(_jwt({"sub": "ana"})) is None


def test_antigravity_key_is_the_google_user() -> None:
    body = {"access_token": "a", "refresh_token": "r", "id_token": _jwt({"sub": "g1"})}
    resp = httpx.Response(200, json=body)
    assert antigravity_oauth._tokens(resp, "exchange")["account_key"] == "g1"
