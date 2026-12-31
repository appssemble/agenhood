from __future__ import annotations

import base64
from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

import control_plane.tables as t
from agentcore.llm.router import OPENAI_MODEL_PREFIXES
from control_plane.auth.crypto import decrypt_secret, encrypt_secret
from control_plane.ids_compat import new_id

# Map a bare configured model id to its credential provider. The OpenAI
# prefixes come from agentcore's LLM router so credential resolution and the
# vanilla driver's wire routing cannot drift (spec §4.4: fully-qualified
# ``provider/model`` ids take their provider from the prefix instead).
_MODEL_PREFIX_PROVIDER = (
    ("claude", "anthropic"),
    *((p, "openai") for p in OPENAI_MODEL_PREFIXES),
)

# Model-catalog providers whose credential is stored under a different provider
# id. The single "opencode" API key (from the Zen console) unlocks both paid
# opencode Zen models and the opencode-go plan's models.
_CREDENTIAL_PROVIDER_ALIASES = {"opencode-go": "opencode"}


def credential_provider_for(provider: str) -> str:
    """The provider id credential rows are stored under for ``provider``."""
    return _CREDENTIAL_PROVIDER_ALIASES.get(provider, provider)


def model_is_keyless(model: str) -> bool:
    """True if this model may run with no stored credential.

    Only opencode's built-in free Zen models (``opencode/*-free``) are keyless.
    Paid Zen models and opencode-go models require the tenant's opencode API
    key. This is the same rule model_catalog's classification uses, so the
    submit path and the catalog cannot drift.
    """
    return model.startswith("opencode/") and model.endswith("-free")


# claude-code's model catalog offers only these bare family aliases (see
# model_catalog._CLAUDE_CODE_ALIASES) — none start with "claude", so they need
# an explicit exact-match entry alongside the prefix table above.
_CLAUDE_CODE_ALIAS_PROVIDER = dict.fromkeys(("fable", "opus", "sonnet", "haiku"), "anthropic")


def provider_for_model(model: str) -> str:
    """Resolve the credential provider for a model id.

    A fully-qualified ``provider/model`` id (e.g. ``opencode/deepseek-v4-flash-free``
    or ``anthropic/claude-...``) takes its provider from the prefix; a bare id
    (``claude-...``, ``gpt-...``) is matched against the known prefixes, and
    claude-code's bare family aliases (``fable``/``opus``/``sonnet``/``haiku``)
    against the exact-match table above.
    """
    if "/" in model:
        return model.split("/", 1)[0].lower()
    m = model.lower()
    if m in _CLAUDE_CODE_ALIAS_PROVIDER:
        return _CLAUDE_CODE_ALIAS_PROVIDER[m]
    for prefix, provider in _MODEL_PREFIX_PROVIDER:
        if m.startswith(prefix):
            return provider
    raise ValueError(f"No known provider for model {model!r}")


def last4(api_key: str) -> str:
    return api_key[-4:]


def build_credential_row(
    *,
    tenant_id: str,
    provider: str,
    api_key: str,
    created_by: str | None,
    master_key: bytes,
) -> dict:  # type: ignore[type-arg]
    now = datetime.now(UTC)
    return {
        "id": new_id("cred"),
        "tenant_id": tenant_id,
        "provider": provider,
        "auth_method": "api_key",
        "status": "active",
        "key_ciphertext": encrypt_secret(api_key, master_key),
        "key_last4": last4(api_key),
        "created_by": created_by,
        "created_at": now,
        "updated_at": now,
    }


def decrypt_row(row: dict, master_key: bytes) -> str:  # type: ignore[type-arg]
    return decrypt_secret(row["key_ciphertext"], master_key)


def oauth_metadata_blob(
    *, account_id: str | None, id_token: str | None, master_key: bytes
) -> dict:  # type: ignore[type-arg]
    """Build the oauth_metadata JSONB blob.

    ``account_id`` is stored in the clear (already derived from the public JWT).
    ``id_token`` is a credential the codex driver needs in its ``auth.json``, so
    it is encrypted (AES-GCM) and stored base64-encoded under ``id_token_ct`` —
    only present when an id_token was captured (codex needs it; opencode ignores
    it). No DB migration is required: the column already exists.
    """
    blob: dict = {"account_id": account_id}  # type: ignore[type-arg]
    if id_token:
        ct = encrypt_secret(id_token, master_key)
        blob["id_token_ct"] = base64.b64encode(ct).decode("ascii")
    return blob


def build_oauth_credential_row(
    *,
    tenant_id: str,
    provider: str,
    access_token: str,
    refresh_token: str,
    token_expires_at: datetime,
    account_id: str | None,
    created_by: str | None,
    master_key: bytes,
    id_token: str | None = None,
    account_key: str | None = None,
) -> dict:  # type: ignore[type-arg]
    now = datetime.now(UTC)
    return {
        "id": new_id("cred"),
        "tenant_id": tenant_id,
        "provider": provider,
        "auth_method": "oauth_subscription",
        "key_ciphertext": None,
        "key_last4": None,
        "access_token_ciphertext": encrypt_secret(access_token, master_key),
        "refresh_token_ciphertext": encrypt_secret(refresh_token, master_key),
        "token_expires_at": token_expires_at,
        "oauth_metadata": oauth_metadata_blob(
            account_id=account_id, id_token=id_token, master_key=master_key
        ),
        "account_key": account_key,
        "status": "active",
        "created_by": created_by,
        "created_at": now,
        "updated_at": now,
    }


def decrypt_oauth_row(row: dict, master_key: bytes) -> dict:  # type: ignore[type-arg]
    meta = row.get("oauth_metadata") or {}
    id_token_ct = meta.get("id_token_ct")
    id_token = (
        decrypt_secret(base64.b64decode(id_token_ct), master_key) if id_token_ct else None
    )
    return {
        "access_token": decrypt_secret(row["access_token_ciphertext"], master_key),
        "refresh_token": decrypt_secret(row["refresh_token_ciphertext"], master_key),
        "account_id": meta.get("account_id"),
        "id_token": id_token,
        "token_expires_at": row["token_expires_at"],
    }


async def ordered_credentials(
    db: AsyncSession, tenant_id: str, provider: str
) -> list[dict]:  # type: ignore[type-arg]
    """The provider's credentials, preferred first."""
    c = t.credentials.c
    rows = await db.execute(
        sa.select(t.credentials)
        .where(c.tenant_id == tenant_id, c.provider == provider)
        .order_by(c.priority, c.created_at)
    )
    return [dict(r) for r in rows.mappings().all()]


async def save_order(db: AsyncSession, credential_ids: list[str]) -> None:
    for priority, cid in enumerate(credential_ids):
        await db.execute(
            sa.update(t.credentials).where(t.credentials.c.id == cid).values(priority=priority)
        )


async def store_api_key(db: AsyncSession, row: dict) -> None:  # type: ignore[type-arg]
    """Replace the provider's API key in its place, or add it last."""
    existing = await ordered_credentials(db, row["tenant_id"], row["provider"])
    old = next((r for r in existing if r["auth_method"] == "api_key"), None)
    if old is not None:
        await db.execute(sa.delete(t.credentials).where(t.credentials.c.id == old["id"]))
        row = {**row, "label": old["label"]}
    await db.execute(sa.insert(t.credentials).values(**row))
    ids = [r["id"] for r in existing]
    if old is None:
        ids.append(row["id"])
    else:
        ids[ids.index(old["id"])] = row["id"]
    await save_order(db, ids)


async def store_subscription(db: AsyncSession, row: dict) -> str:  # type: ignore[type-arg]
    """Update the account's subscription in place, or add it after the others.

    Returns the stored credential's id. A first subscription goes before the API key.
    """
    existing = await ordered_credentials(db, row["tenant_id"], row["provider"])
    subs = [r for r in existing if r["auth_method"] == "oauth_subscription"]
    known = _same_account(subs, row)
    if known is not None:
        kept = {"id", "created_by", "created_at"}
        values = {k: v for k, v in row.items() if k not in kept}
        values["account_key"] = row["account_key"] or known["account_key"]
        await db.execute(
            sa.update(t.credentials).where(t.credentials.c.id == known["id"]).values(**values)
        )
        return str(known["id"])
    await db.execute(sa.insert(t.credentials).values(**row))
    ids = [r["id"] for r in existing]
    ids.insert(ids.index(subs[-1]["id"]) + 1 if subs else 0, row["id"])
    await save_order(db, ids)
    return str(row["id"])


def _same_account(subs: list[dict], row: dict) -> dict | None:  # type: ignore[type-arg]
    key = row["account_key"]
    if key is not None:
        exact = next((r for r in subs if r["account_key"] == key), None)
        if exact is not None:
            return exact
        # Rows stored without a key can only be compared by account id.
        subs = [r for r in subs if r["account_key"] is None]

    def account_id(r: dict) -> str | None:  # type: ignore[type-arg]
        return (r["oauth_metadata"] or {}).get("account_id")

    return next((r for r in subs if account_id(r) == account_id(row)), None)
