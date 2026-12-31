"""Google OAuth client for the Antigravity subscription: HTTP + PKCE only.

No DB access. It signs in as the client the ``agy`` CLI uses, which Google does
not document for this purpose, so every value comes from Settings. Google
requires a client secret for this client; without one the provider is off.
Permanent failures raise ``DeviceFlowError``, as in ``anthropic_oauth``.
"""
from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from control_plane._oauth_http import TIMEOUT, log, safe_json
from control_plane.config import Settings
from control_plane.openai_oauth import DeviceFlowError, _decode_jwt_payload


def is_configured(settings: Settings) -> bool:
    return bool(settings.antigravity_oauth_client_secret)


def build_authorize_url(settings: Settings, *, state: str, code_challenge: str) -> str:
    params = {
        "response_type": "code",
        "client_id": settings.antigravity_oauth_client_id,
        "redirect_uri": settings.antigravity_oauth_redirect_uri,
        "scope": settings.antigravity_oauth_scopes,
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        # Google returns a refresh token only with both of these.
        "access_type": "offline",
        "prompt": "consent",
    }
    return f"{settings.antigravity_oauth_authorize_url}?{urlencode(params)}"


def split_pasted_code(pasted: str) -> tuple[str, str]:
    """``(code, state)`` from a bare code, ``code#state`` or the full callback URL."""
    pasted = pasted.strip()
    if pasted.startswith(("https://", "http://")):
        query = parse_qs(urlparse(pasted).query)
        return query.get("code", [""])[0], query.get("state", [""])[0]
    code, _, state = pasted.partition("#")
    return code, state


async def exchange_code(settings: Settings, *, code: str, code_verifier: str) -> dict[str, Any]:
    """Exchange an authorization code.

    Returns ``{access_token, refresh_token, id_token, account_id, expires_in}``.
    """
    resp = await _post(settings, {
        "grant_type": "authorization_code",
        "code": code,
        "code_verifier": code_verifier,
        "redirect_uri": settings.antigravity_oauth_redirect_uri,
    })
    return _tokens(resp, "exchange")


async def refresh_access_token(settings: Settings, refresh_token: str) -> dict[str, Any]:
    """Refresh tokens. Google usually omits the refresh token; the old one stays valid."""
    resp = await _post(settings, {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
    })
    if resp.status_code >= 500:
        resp.raise_for_status()
    return _tokens(resp, "refresh", fallback_refresh=refresh_token)


async def _post(settings: Settings, form: dict[str, str]) -> httpx.Response:
    if not is_configured(settings):
        raise DeviceFlowError("oauth_not_configured")
    async with httpx.AsyncClient(timeout=TIMEOUT) as http:
        return await http.post(
            settings.antigravity_oauth_token_url,
            data={
                "client_id": settings.antigravity_oauth_client_id,
                "client_secret": settings.antigravity_oauth_client_secret,
                **form,
            },
        )


def _tokens(resp: httpx.Response, op: str, *, fallback_refresh: str = "") -> dict[str, Any]:
    body = safe_json(resp)
    if resp.status_code >= 400:
        err = str(body.get("error", ""))
        log.warning("antigravity oauth %s failed: status=%s err=%s", op, resp.status_code, err)
        raise DeviceFlowError(err or f"http_{resp.status_code}")
    access = body.get("access_token")
    refresh = body.get("refresh_token") or fallback_refresh
    if not isinstance(access, str) or not access or not isinstance(refresh, str) or not refresh:
        raise DeviceFlowError("malformed_token_response")
    account_id = _decode_jwt_payload(str(body.get("id_token", ""))).get("sub")
    return {
        "access_token": access,
        "refresh_token": refresh,
        # The driver does not need the id_token, so it is not stored.
        "id_token": "",
        "account_id": account_id if isinstance(account_id, str) else None,
        "account_key": account_id if isinstance(account_id, str) else None,
        "expires_in": int(body.get("expires_in", 3600)),
    }
