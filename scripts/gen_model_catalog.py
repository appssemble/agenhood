#!/usr/bin/env python3
"""Generate services/control_plane/control_plane/model_catalog.json.

Runs `opencode models` inside the agent image with placeholder API keys (to list
the full Anthropic + OpenAI + Zen catalogs), again with placeholder opencode
Zen/Go keys (to list the opencode-go plan models), and, if
MODELS_CATALOG_CODEX_AUTH is set to a path of a real ChatGPT oauth auth.json
(opencode format, or codex format e.g. ~/.codex/auth.json — converted
automatically), again with that credential to list the OpenAI Codex
subscription models.

opencode bundles its model list at release time, so models newer than that are
added from `opencode models --refresh`: Anthropic ones, and the OpenAI ones Codex
lists. Only additions are taken from it, never removals.

Codex-driver membership comes from Codex itself: if MODELS_CATALOG_CODEX_DEBUG_AUTH
points to a real ChatGPT auth.json (codex format — auth_mode/tokens), runs
`codex debug models` in the image to get the authoritative, per-account list of
models Codex can actually run (visibility == "list"). Without it, codex membership
falls back to the legacy `*codex*` substring heuristic (wrong in both directions —
see control_plane.model_catalog._codex_can_run).

Antigravity models come from `agy models`, which needs a signed-in account: set
MODELS_CATALOG_ANTIGRAVITY_AUTH to agy's login file. Without it the committed
Antigravity entries are kept. `--antigravity-only` refreshes just those entries.

Classifies via the shared control_plane.model_catalog.build_catalog_entries and
writes the artifact.

Run on agent-image / opencode / codex bumps:  make models-catalog
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_REPO / "services" / "control_plane"))
from control_plane.model_catalog import (  # noqa: E402
    antigravity_entries,
    build_catalog_entries,
)

_IMAGE = os.environ.get("AGENT_IMAGE", "agent-runtime:v0.2.0")
_OUT = _REPO / "services/control_plane/control_plane/model_catalog.json"
_MODEL_LINE = re.compile(r"^[a-z0-9._-]+/[A-Za-z0-9._:-]+$")
_FALLBACK_CODEX = ["openai/gpt-6.1-sol", "openai/gpt-6-astra", "openai/gpt-6-luna"]

_PLACEHOLDER_AUTH = {
    "openai": {"type": "api", "key": "sk-placeholder-not-real"},
    "anthropic": {"type": "api", "key": "sk-ant-placeholder-not-real"},
}

# The base run must NOT configure opencode: free-vs-keyed Zen listings are only
# distinguishable by which run a model id appears in. The go run adds the
# opencode key placeholders so `opencode models` lists opencode-go/* and any
# key-gated Zen models (opencode lists a configured provider's models without
# calling the API).
_PLACEHOLDER_GO_AUTH = {
    **_PLACEHOLDER_AUTH,
    "opencode": {"type": "api", "key": "oc-placeholder-not-real"},
    "opencode-go": {"type": "api", "key": "oc-placeholder-not-real"},
}


def parse_model_ids(text: str) -> list[str]:
    """Extract `provider/model` ids from `opencode models` stdout."""
    return [ln.strip() for ln in text.splitlines() if _MODEL_LINE.match(ln.strip())]


def parse_codex_models(text: str) -> list[str]:
    """Authoritative Codex-runnable slugs from `codex debug models` JSON stdout.

    Keeps only models the picker should offer (visibility == "list"); drops
    internal/hidden entries such as ``codex-auto-review``.
    """
    data = json.loads(text)
    models = data if isinstance(data, list) else data.get("models", [])
    return [m["slug"] for m in models if m.get("visibility") == "list"]


_SPEED_TIERS = ("fast", "ultrafast")


def parse_codex_speeds(text: str) -> dict[str, list[str]]:
    """Speed tiers per listed model from `codex debug models` JSON stdout."""
    data = json.loads(text)
    models = data if isinstance(data, list) else data.get("models", [])
    speeds = {}
    for m in models:
        tiers = [t for t in m.get("additional_speed_tiers") or [] if t in _SPEED_TIERS]
        if m.get("visibility") == "list" and tiers:
            speeds[m["slug"]] = tiers
    return speeds


def newer_models(bundled: list[str], refreshed: list[str], codex_ids: list[str]) -> list[str]:
    """Refreshed ids missing from the bundled list that the claude or codex CLI serves."""
    codex = {f"openai/{slug}" for slug in codex_ids}
    return [
        m for m in refreshed
        if m not in bundled and (m.startswith("anthropic/") or m in codex)
    ]


def _run_opencode_models(auth: dict, *, refresh: bool = False) -> list[str]:  # type: ignore[type-arg]
    with tempfile.TemporaryDirectory() as d:
        Path(d, "auth.json").write_text(json.dumps(auth))
        cmd = [
            "docker", "run", "--rm", "-v", f"{d}/auth.json:/seed/auth.json:ro",
            "--entrypoint", "sh", _IMAGE, "-c",
            "mkdir -p /home/agent/opencode && cp /seed/auth.json /home/agent/opencode/auth.json && "
            "HOME=/home/agent XDG_DATA_HOME=/home/agent XDG_CONFIG_HOME=/home/agent/.config "
            f"XDG_CACHE_HOME=/home/agent/.cache opencode models{' --refresh' if refresh else ''}",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=180, check=True)
    return parse_model_ids(res.stdout)


def _run_codex_debug_models(auth_path: str) -> str:
    """Run `codex debug models` in the agent image with a codex-format auth.json.

    Returns its JSON stdout: the authoritative Codex-runnable models for that
    account, with their speed tiers. Codex fetches
    the set from its backend per-account, so the result reflects whatever ChatGPT
    plan ``auth_path`` holds (same build-time-snapshot caveat as the opencode runs).
    """
    auth = Path(auth_path).read_text()
    with tempfile.TemporaryDirectory() as d:
        Path(d, "auth.json").write_text(auth)
        cmd = [
            "docker", "run", "--rm", "-v", f"{d}/auth.json:/seed/auth.json:ro",
            "--entrypoint", "sh", _IMAGE, "-c",
            "mkdir -p /home/agent/.codex && cp /seed/auth.json /home/agent/.codex/auth.json && "
            "HOME=/home/agent CODEX_HOME=/home/agent/.codex codex debug models",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=180, check=True)
    return res.stdout


def parse_antigravity_models(text: str) -> list[tuple[str, str]]:
    """``(slug, label)`` pairs from `agy models` stdout (tab-separated lines)."""
    rows = (ln.split("\t") for ln in text.splitlines())
    return [(r[0].strip(), r[1].strip()) for r in rows if len(r) == 2 and r[0].strip()]


def _run_agy_models(auth_path: str) -> list[tuple[str, str]]:
    with tempfile.TemporaryDirectory() as d:
        Path(d, "login").write_text(Path(auth_path).read_text())
        cmd = [
            "docker", "run", "--rm", "-v", f"{d}/login:/seed/login:ro",
            "--entrypoint", "sh", _IMAGE, "-c",
            "mkdir -p /home/agent/.gemini/antigravity-cli && "
            "cp /seed/login /home/agent/.gemini/antigravity-cli/antigravity-oauth-token && "
            "HOME=/home/agent AGY_CLI_DISABLE_AUTO_UPDATE=1 agy models",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=180, check=True)
    models = parse_antigravity_models(res.stdout)
    if not models:
        raise RuntimeError("agy models listed nothing; is the login still valid?")
    return models


def _antigravity_catalog(committed: list[dict]) -> list[dict]:  # type: ignore[type-arg]
    auth_path = os.environ.get("MODELS_CATALOG_ANTIGRAVITY_AUTH")
    if auth_path:
        return antigravity_entries(_run_agy_models(auth_path))
    print(
        "MODELS_CATALOG_ANTIGRAVITY_AUTH not set: keeping the committed Antigravity entries",
        file=sys.stderr,
    )
    return [m for m in committed if m["provider"] == "antigravity"]


def _write_catalog(entries: list[dict]) -> None:  # type: ignore[type-arg]
    entries.sort(key=lambda m: m["id"])
    _OUT.write_text(json.dumps({"models": entries}, indent=2) + "\n")
    print(f"wrote {_OUT} ({len(entries)} models)")


def _opencode_auth_from(auth: dict) -> dict:  # type: ignore[type-arg]
    """Accept MODELS_CATALOG_CODEX_AUTH in either opencode or codex format.

    A codex-format auth.json (``auth_mode``/``tokens``, e.g. ``~/.codex/auth.json``
    from a local `codex login`) is converted to the opencode oauth entry shape
    (see agentcore.drivers.opencode.write_auth_json). ``expires`` comes from the
    access-token JWT ``exp`` claim so opencode does not rotate the refresh token
    while it is still valid. Opencode-format input is passed through unchanged.
    """
    if "tokens" not in auth:
        return auth
    tokens = auth["tokens"]
    payload = tokens["access_token"].split(".")[1]
    payload += "=" * (-len(payload) % 4)
    exp_ms = json.loads(base64.urlsafe_b64decode(payload))["exp"] * 1000
    entry = {
        "type": "oauth",
        "access": tokens["access_token"],
        "refresh": tokens["refresh_token"],
        "expires": exp_ms,
    }
    if tokens.get("account_id"):
        entry["accountId"] = tokens["account_id"]
    return {"openai": entry}


def main() -> None:
    committed = json.loads(_OUT.read_text())["models"] if _OUT.exists() else []
    antigravity = _antigravity_catalog(committed)
    if "--antigravity-only" in sys.argv[1:]:
        others = [m for m in committed if m["provider"] != "antigravity"]
        _write_catalog(others + antigravity)
        return
    base = _run_opencode_models(_PLACEHOLDER_AUTH)
    go = _run_opencode_models(_PLACEHOLDER_GO_AUTH)
    go_only = [m for m in go if m not in base]
    print(f"opencode go run: {len(go_only)} additional model ids", file=sys.stderr)
    codex_auth_path = os.environ.get("MODELS_CATALOG_CODEX_AUTH")
    if codex_auth_path:
        sub = _run_opencode_models(
            _opencode_auth_from(json.loads(Path(codex_auth_path).read_text()))
        )
    else:
        print("MODELS_CATALOG_CODEX_AUTH not set — using fallback Codex list", file=sys.stderr)
        sub = list(_FALLBACK_CODEX)

    codex_debug_auth = os.environ.get("MODELS_CATALOG_CODEX_DEBUG_AUTH")
    if codex_debug_auth:
        codex_models = _run_codex_debug_models(codex_debug_auth)
        codex_ids = parse_codex_models(codex_models)
        codex_speeds = parse_codex_speeds(codex_models)
        print(f"codex debug models: {len(codex_ids)} runnable slugs", file=sys.stderr)
    else:
        print(
            "MODELS_CATALOG_CODEX_DEBUG_AUTH not set — codex drivers via substring fallback",
            file=sys.stderr,
        )
        codex_ids = None
        codex_speeds = None
    newer = newer_models(
        base, _run_opencode_models(_PLACEHOLDER_AUTH, refresh=True), codex_ids or []
    )
    print(f"newer than opencode's bundled list: {', '.join(newer) or 'none'}", file=sys.stderr)
    base += newer
    # Codex listed these for a ChatGPT account, so the subscription runs them too.
    sub += [m for m in newer if m.startswith("openai/")]
    entries = build_catalog_entries(
        base, sub, codex_ids=codex_ids, go_ids=go, codex_speeds=codex_speeds
    )
    _write_catalog(entries + antigravity)


if __name__ == "__main__":
    main()
