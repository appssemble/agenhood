from __future__ import annotations

import os
from dataclasses import dataclass, field


def _parse_kv(raw: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for pair in raw.split(","):
        pair = pair.strip()
        if not pair or "=" not in pair:
            continue
        k, v = pair.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def _agent_extra_env_from_environ() -> dict[str, str]:
    extra = _parse_kv(os.environ.get("AGENT_EXTRA_ENV", ""))
    exa_key = (os.environ.get("EXA_API_KEY") or "").strip()
    if exa_key:
        # Deployment-wide Exa key for the agents' web_search/web_read tools.
        # An explicit AGENT_EXTRA_ENV entry wins.
        extra.setdefault("EXA_API_KEY", exa_key)
    return extra


def _asyncpg_url(url: str) -> str:
    """Coerce any Postgres URL to SQLAlchemy's async (asyncpg) dialect.

    Managed providers (Coolify, Heroku, ...) hand out ``postgres://`` URLs, but
    SQLAlchemy dropped the bare ``postgres`` alias and needs an explicit driver,
    so accept ``postgres://`` / ``postgresql://`` and normalize to asyncpg.
    """
    if url.startswith("postgresql+asyncpg://"):
        return url
    if url.startswith("postgres://"):
        return "postgresql+asyncpg://" + url[len("postgres://") :]
    if url.startswith("postgresql://"):
        return "postgresql+asyncpg://" + url[len("postgresql://") :]
    return url


@dataclass(frozen=True)
class Settings:
    database_url: str
    seed_tenant_id: str
    seed_api_key: str
    seed_llm_api_key: str
    agent_image_tag: str
    internal_network: str
    readyz_timeout_seconds: float
    shim_port: int
    # Registry prefix for the runtime-provisioned agent image. Empty => bare local
    # tag "agent-runtime:<tag>" (single-host, no pull). Set to e.g.
    # "registry.example.com" to provision from a self-hosted registry (Coolify).
    agent_registry: str = ""
    # Credentials the control plane uses to pull the (private) agent image. The
    # runtime pull is initiated by docker-py INSIDE this container, so a host
    # `docker login` is not seen — these env creds are passed as auth_config.
    agent_registry_username: str = ""
    agent_registry_password: str = ""
    # Image pull behavior at provision time. "if-not-present" (default) skips the
    # registry entirely when the tag is already on the daemon; "always" restores
    # the historical unconditional force-pull (moving tags like `dev` refresh on
    # every provision). update_image forces a pull regardless of this policy.
    agent_image_pull_policy: str = "if-not-present"
    # How often the background pre-pull sweep re-checks the default agent image
    # (registry mode only). Startup runs one pass immediately.
    image_prepull_interval_seconds: int = 600
    # SQLAlchemy engine pool sizing. Slow provisions hold DB connections; these
    # defaults (10+20) give more headroom than SQLAlchemy's stock 5+10.
    db_pool_size: int = 10
    db_max_overflow: int = 20
    # Variant-tiered per-container defaults (env-tunable). `full` ships Chromium
    # and needs headroom for browser automation; `slim` doesn't.
    agent_mem_limit_full: str = "4g"
    agent_cpus_full: float = 2.0
    agent_mem_limit_slim: str = "2g"
    agent_cpus_slim: float = 1.0
    # Global bounds an explicit per-container override must fall within
    # (create-time `resource_limits` and the update-resources endpoint).
    agent_mem_limit_min: str = "256m"
    agent_mem_limit_max: str = "8g"
    agent_cpus_min: float = 0.25
    agent_cpus_max: float = 4.0
    agent_pids_limit: int = 512
    agent_extra_env: dict[str, str] = field(default_factory=dict)
    # When True, provision_container binds the shim port to an ephemeral host
    # port so the control plane process (running outside Docker) can reach it.
    # Useful on macOS where container IPs are not routable from the host.
    bind_shim_port_to_host: bool = False
    # Bootstrap break-glass staff key (env ADMIN_API_KEY). Optional.
    admin_api_key: str | None = None
    # Seeded staff (admin) login, created idempotently by the seed when both
    # email + password are set. The intended first-login path (vs. bootstrapping
    # via ADMIN_API_KEY). The seeded user must change the password on first login.
    seed_staff_email: str = ""
    seed_staff_password: str = ""
    seed_staff_name: str = "Admin"
    # Base-64-encoded 32-byte AES key (env CREDENTIAL_ENCRYPTION_KEY). Optional.
    credential_encryption_key: str | None = None
    # Whether the session cookie carries the Secure flag. Must be True in prod
    # (TLS via Traefik); set False for plain-HTTP local dev or browsers drop it.
    session_cookie_secure: bool = True
    # Maximum number of workspaces a regular (non-staff) user may own. Staff are exempt.
    max_owned_tenants_per_user: int = 20
    # Total-bytes cap for one workflow step-to-step file transfer (export
    # manifest pre-check AND import spool both enforce it).
    workflow_transfer_max_bytes: int = 524288000
    # --- ChatGPT subscription (OpenAI device-flow OAuth) ---
    oauth_subscription_kill_switch: bool = False
    oauth_subscription_grace_seconds: int = 300
    oauth_poll_sweep_interval_seconds: int = 5
    oauth_poll_max_interval_seconds: int = 120
    oauth_connection_sweep_interval_seconds: int = 3600
    openai_oauth_client_id: str = "app_EMoamEEZ73f0CkXaXp7hrann"
    openai_oauth_scopes: str = "openid profile email offline_access"
    openai_oauth_device_code_url: str = (
        "https://auth.openai.com/api/accounts/deviceauth/usercode"
    )
    openai_oauth_token_url: str = (
        "https://auth.openai.com/api/accounts/deviceauth/token"
    )
    openai_oauth_refresh_url: str = "https://auth.openai.com/oauth/token"
    # The page where the user enters the device user_code (no URL is returned by
    # the usercode endpoint). Configurable so it can be swapped without a deploy.
    openai_oauth_verification_uri: str = "https://auth.openai.com/codex/device"
    # Redirect URI used when redeeming the device-flow authorization_code at
    # oauth/token (PKCE). The DEVICE flow uses the deviceauth callback (the
    # browser flow would use http://localhost:1455/auth/callback instead).
    openai_oauth_redirect_uri: str = "https://auth.openai.com/deviceauth/callback"
    # --- Claude Code subscription (Anthropic claude.ai OAuth, PKCE) ---
    # UNDOCUMENTED/reverse-engineered; every value overridable. Endpoints are
    # migrating (console.anthropic.com -> platform.claude.com) — change via env.
    anthropic_oauth_client_id: str = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"
    anthropic_oauth_authorize_url: str = "https://claude.ai/oauth/authorize"
    anthropic_oauth_token_url: str = "https://console.anthropic.com/v1/oauth/token"
    anthropic_oauth_redirect_uri: str = (
        "https://console.anthropic.com/oauth/code/callback"
    )
    anthropic_oauth_scopes: str = "user:inference user:profile"
    # --- Antigravity subscription (Google OAuth, PKCE) ---
    # The client and scopes the `agy` CLI signs in with. Google rejects it
    # without its client secret, so the provider is off until one is set.
    antigravity_oauth_client_id: str = (
        "1071006060591-tmhssin2h21lcre235vtolojh4g403ep.apps.googleusercontent.com"
    )
    antigravity_oauth_client_secret: str = ""
    antigravity_oauth_authorize_url: str = "https://accounts.google.com/o/oauth2/auth"
    antigravity_oauth_token_url: str = "https://oauth2.googleapis.com/token"
    antigravity_oauth_redirect_uri: str = "https://antigravity.google/oauth-callback"
    antigravity_oauth_scopes: str = (
        "https://www.googleapis.com/auth/cloud-platform "
        "https://www.googleapis.com/auth/userinfo.email "
        "https://www.googleapis.com/auth/userinfo.profile "
        "https://www.googleapis.com/auth/cclog "
        "https://www.googleapis.com/auth/experimentsandconfigs "
        "https://www.googleapis.com/auth/aicode openid"
    )

    @staticmethod
    def from_env() -> Settings:
        pull_policy = os.environ.get("AGENT_IMAGE_PULL_POLICY", "if-not-present")
        if pull_policy not in ("if-not-present", "always"):
            raise ValueError(
                "AGENT_IMAGE_PULL_POLICY must be 'if-not-present' or 'always', "
                f"got {pull_policy!r}"
            )
        return Settings(
            database_url=_asyncpg_url(
                os.environ.get(
                    "DATABASE_URL",
                    "postgresql+asyncpg://postgres:postgres@localhost:5432/agentruntime",
                )
            ),
            seed_tenant_id=os.environ.get("SEED_TENANT_ID", "ten_seed"),
            # Default empty so running the seed on a real deploy never mints a
            # public/default API key; dev (.env.dev) and tests set this explicitly.
            seed_api_key=os.environ.get("SEED_API_KEY", ""),
            seed_llm_api_key=os.environ.get("SEED_LLM_API_KEY", ""),
            seed_staff_email=os.environ.get("SEED_STAFF_EMAIL", ""),
            seed_staff_password=os.environ.get("SEED_STAFF_PASSWORD", ""),
            seed_staff_name=os.environ.get("SEED_STAFF_NAME", "Admin"),
            agent_image_tag=os.environ.get("AGENT_IMAGE_TAG", "dev"),
            agent_registry=os.environ.get("AGENT_REGISTRY", ""),
            agent_registry_username=os.environ.get("AGENT_REGISTRY_USERNAME", ""),
            agent_registry_password=os.environ.get("AGENT_REGISTRY_PASSWORD", ""),
            agent_mem_limit_full=os.environ.get("AGENT_MEM_LIMIT_FULL", "4g"),
            agent_cpus_full=float(os.environ.get("AGENT_CPUS_FULL", "2")),
            agent_mem_limit_slim=os.environ.get("AGENT_MEM_LIMIT_SLIM", "2g"),
            agent_cpus_slim=float(os.environ.get("AGENT_CPUS_SLIM", "1")),
            agent_mem_limit_min=os.environ.get("AGENT_MEM_LIMIT_MIN", "256m"),
            agent_mem_limit_max=os.environ.get("AGENT_MEM_LIMIT_MAX", "8g"),
            agent_cpus_min=float(os.environ.get("AGENT_CPUS_MIN", "0.25")),
            agent_cpus_max=float(os.environ.get("AGENT_CPUS_MAX", "4")),
            agent_pids_limit=int(os.environ.get("AGENT_PIDS_LIMIT", "512")),
            agent_image_pull_policy=pull_policy,
            image_prepull_interval_seconds=int(
                os.environ.get("IMAGE_PREPULL_INTERVAL_SECONDS", "600")
            ),
            db_pool_size=int(os.environ.get("DB_POOL_SIZE", "10")),
            db_max_overflow=int(os.environ.get("DB_MAX_OVERFLOW", "20")),
            internal_network=os.environ.get("INTERNAL_NETWORK", "agent-runtime-internal"),
            readyz_timeout_seconds=float(os.environ.get("READYZ_TIMEOUT_SECONDS", "30")),
            shim_port=int(os.environ.get("SHIM_PORT", "8080")),
            agent_extra_env=_agent_extra_env_from_environ(),
            bind_shim_port_to_host=os.environ.get("BIND_SHIM_PORT_TO_HOST", "").lower()
                in ("1", "true", "yes"),
            admin_api_key=os.environ.get("ADMIN_API_KEY") or None,
            credential_encryption_key=os.environ.get("CREDENTIAL_ENCRYPTION_KEY") or None,
            session_cookie_secure=os.environ.get("SESSION_COOKIE_SECURE", "true").lower()
                not in ("0", "false", "no"),
            workflow_transfer_max_bytes=int(
                os.environ.get("WORKFLOW_TRANSFER_MAX_BYTES", "524288000")
            ),
            oauth_subscription_kill_switch=os.environ.get(
                "OAUTH_SUBSCRIPTION_KILL_SWITCH", ""
            ).lower() in ("1", "true", "yes"),
            oauth_subscription_grace_seconds=int(
                os.environ.get("OAUTH_SUBSCRIPTION_GRACE_SECONDS", "300")
            ),
            oauth_poll_sweep_interval_seconds=int(
                os.environ.get("OAUTH_POLL_SWEEP_INTERVAL_SECONDS", "5")
            ),
            oauth_poll_max_interval_seconds=int(
                os.environ.get("OAUTH_POLL_MAX_INTERVAL_SECONDS", "120")
            ),
            oauth_connection_sweep_interval_seconds=int(
                os.environ.get("OAUTH_CONNECTION_SWEEP_INTERVAL_SECONDS", "3600")
            ),
            openai_oauth_client_id=os.environ.get(
                "OPENAI_OAUTH_CLIENT_ID", "app_EMoamEEZ73f0CkXaXp7hrann"
            ),
            openai_oauth_scopes=os.environ.get(
                "OPENAI_OAUTH_SCOPES", "openid profile email offline_access"
            ),
            openai_oauth_device_code_url=os.environ.get(
                "OPENAI_OAUTH_DEVICE_CODE_URL",
                "https://auth.openai.com/api/accounts/deviceauth/usercode",
            ),
            openai_oauth_token_url=os.environ.get(
                "OPENAI_OAUTH_TOKEN_URL",
                "https://auth.openai.com/api/accounts/deviceauth/token",
            ),
            openai_oauth_refresh_url=os.environ.get(
                "OPENAI_OAUTH_REFRESH_URL", "https://auth.openai.com/oauth/token"
            ),
            openai_oauth_verification_uri=os.environ.get(
                "OPENAI_OAUTH_VERIFICATION_URI", "https://auth.openai.com/codex/device"
            ),
            openai_oauth_redirect_uri=os.environ.get(
                "OPENAI_OAUTH_REDIRECT_URI", "https://auth.openai.com/deviceauth/callback"
            ),
            anthropic_oauth_client_id=os.environ.get(
                "ANTHROPIC_OAUTH_CLIENT_ID", "9d1c250a-e61b-44d9-88ed-5944d1962f5e"
            ),
            anthropic_oauth_authorize_url=os.environ.get(
                "ANTHROPIC_OAUTH_AUTHORIZE_URL", "https://claude.ai/oauth/authorize"
            ),
            anthropic_oauth_token_url=os.environ.get(
                "ANTHROPIC_OAUTH_TOKEN_URL",
                "https://console.anthropic.com/v1/oauth/token",
            ),
            anthropic_oauth_redirect_uri=os.environ.get(
                "ANTHROPIC_OAUTH_REDIRECT_URI",
                "https://console.anthropic.com/oauth/code/callback",
            ),
            anthropic_oauth_scopes=os.environ.get(
                "ANTHROPIC_OAUTH_SCOPES", "user:inference user:profile"
            ),
            antigravity_oauth_client_id=os.environ.get("ANTIGRAVITY_OAUTH_CLIENT_ID")
                or Settings.antigravity_oauth_client_id,
            antigravity_oauth_client_secret=os.environ.get("ANTIGRAVITY_OAUTH_CLIENT_SECRET")
                or Settings.antigravity_oauth_client_secret,
            antigravity_oauth_authorize_url=os.environ.get("ANTIGRAVITY_OAUTH_AUTHORIZE_URL")
                or Settings.antigravity_oauth_authorize_url,
            antigravity_oauth_token_url=os.environ.get("ANTIGRAVITY_OAUTH_TOKEN_URL")
                or Settings.antigravity_oauth_token_url,
            antigravity_oauth_redirect_uri=os.environ.get("ANTIGRAVITY_OAUTH_REDIRECT_URI")
                or Settings.antigravity_oauth_redirect_uri,
            antigravity_oauth_scopes=os.environ.get("ANTIGRAVITY_OAUTH_SCOPES")
                or Settings.antigravity_oauth_scopes,
        )
