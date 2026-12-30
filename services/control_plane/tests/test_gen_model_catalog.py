from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import json  # noqa: E402

from gen_model_catalog import (  # noqa: E402
    newer_models,
    parse_antigravity_models,
    parse_codex_models,
    parse_codex_speeds,
    parse_model_ids,
)


def test_parse_codex_models_keeps_listed_drops_hidden() -> None:
    # Shape of `codex debug models` stdout: {"models": [{slug, visibility, ...}]}.
    text = json.dumps({
        "models": [
            {"slug": "gpt-5.5", "visibility": "list", "supported_in_api": True},
            {"slug": "gpt-5.3-codex-spark", "visibility": "list", "supported_in_api": False},
            {"slug": "codex-auto-review", "visibility": "hide", "supported_in_api": True},
        ]
    })
    assert parse_codex_models(text) == ["gpt-5.5", "gpt-5.3-codex-spark"]


def test_parse_codex_models_accepts_bare_list() -> None:
    text = json.dumps([{"slug": "gpt-5.4", "visibility": "list"}])
    assert parse_codex_models(text) == ["gpt-5.4"]


def test_parse_model_ids_filters_provider_lines() -> None:
    text = """
loading...
opencode/deepseek-v4-flash-free
anthropic/claude-opus-4-8
openai/gpt-5.4
not a model line
INFO something
""".strip()
    assert parse_model_ids(text) == [
        "opencode/deepseek-v4-flash-free",
        "anthropic/claude-opus-4-8",
        "openai/gpt-5.4",
    ]


def _jwt_with_exp(exp: int) -> str:
    import base64

    payload = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).rstrip(b"=")
    return "eyJhbGciOiJub25lIn0." + payload.decode() + ".sig"


def test_opencode_auth_from_converts_codex_format() -> None:
    from gen_model_catalog import _opencode_auth_from

    codex_auth = {
        "OPENAI_API_KEY": None,
        "auth_mode": "chatgpt",
        "tokens": {
            "access_token": _jwt_with_exp(1_800_000_000),
            "refresh_token": "rt-abc",
            "account_id": "acct-1",
            "id_token": "ignored",
        },
        "last_refresh": "2026-07-13T00:00:00Z",
    }
    out = _opencode_auth_from(codex_auth)
    assert out == {
        "openai": {
            "type": "oauth",
            "access": codex_auth["tokens"]["access_token"],
            "refresh": "rt-abc",
            "expires": 1_800_000_000_000,
            "accountId": "acct-1",
        }
    }


def test_opencode_auth_from_passes_opencode_format_through() -> None:
    from gen_model_catalog import _opencode_auth_from

    auth = {"openai": {"type": "oauth", "access": "a", "refresh": "r", "expires": 1}}
    assert _opencode_auth_from(auth) is auth


def test_placeholder_go_auth_configures_opencode_providers() -> None:
    from gen_model_catalog import _PLACEHOLDER_AUTH, _PLACEHOLDER_GO_AUTH

    # The go run must keep the base placeholders AND configure both opencode
    # provider ids so `opencode models` lists opencode-go/* (and paid Zen).
    for provider, entry in _PLACEHOLDER_AUTH.items():
        assert _PLACEHOLDER_GO_AUTH[provider] == entry
    for provider in ("opencode", "opencode-go"):
        assert _PLACEHOLDER_GO_AUTH[provider]["type"] == "api"
        assert _PLACEHOLDER_GO_AUTH[provider]["key"]


def test_parse_codex_speeds_keeps_known_tiers_of_listed_models() -> None:
    text = json.dumps({"models": [
        {"slug": "gpt-6.2-sol", "visibility": "list",
         "additional_speed_tiers": ["fast", "ultrafast"]},
        {"slug": "gpt-6-luna", "visibility": "list", "additional_speed_tiers": ["fast", "warp"]},
        {"slug": "gpt-5.6-luna", "visibility": "list"},
        {"slug": "codex-auto-review", "visibility": "hide", "additional_speed_tiers": ["fast"]},
    ]})
    assert parse_codex_speeds(text) == {
        "gpt-6.2-sol": ["fast", "ultrafast"],
        "gpt-6-luna": ["fast"],
    }


def test_newer_models_adds_only_what_the_claude_and_codex_clis_serve() -> None:
    assert newer_models(
        ["anthropic/claude-old", "openai/gpt-old"],
        ["anthropic/claude-old", "anthropic/claude-new", "openai/gpt-new",
         "openai/gpt-new-healthcare", "opencode/other-free"],
        ["gpt-old", "gpt-new"],
    ) == ["anthropic/claude-new", "openai/gpt-new"]


def test_committed_catalog_has_the_current_cli_models() -> None:
    from control_plane.model_catalog import load_catalog

    by_id = {m.id: m for m in load_catalog()}
    assert by_id["fable"].drivers == ("claude-code",)
    assert "vanilla" in by_id["claude-opus-5-6"].drivers
    assert "codex" in by_id["gpt-6.3-astra"].drivers
    assert set(by_id["gpt-6.3-astra"].credentials) == {"openai_api_key", "openai_subscription"}


def test_parse_antigravity_models_reads_slug_and_label() -> None:
    text = (
        "Fetching available models...\n"
        "gemini-4-neon-high\tGemini Neon (High)\n"
        "claude-opus-5-5-low\tClaude Opus 5.5 (Low)\n"
    )
    assert parse_antigravity_models(text) == [
        ("gemini-4-neon-high", "Gemini Neon (High)"),
        ("claude-opus-5-5-low", "Claude Opus 5.5 (Low)"),
    ]


def test_antigravity_only_leaves_other_entries_alone(tmp_path, monkeypatch) -> None:
    import gen_model_catalog as gen

    other = {"id": "gpt-x", "provider": "openai"}
    stale = {"id": "antigravity/old", "provider": "antigravity"}
    out = tmp_path / "catalog.json"
    out.write_text(json.dumps({"models": [stale, other]}))
    monkeypatch.setattr(gen, "_OUT", out)
    monkeypatch.setattr(gen, "_run_agy_models", lambda path: [("new", "New")])
    monkeypatch.setattr(sys, "argv", ["gen", "--antigravity-only"])

    monkeypatch.setenv("MODELS_CATALOG_ANTIGRAVITY_AUTH", "/login")
    gen.main()
    models = json.loads(out.read_text())["models"]
    assert [m["id"] for m in models] == ["antigravity/new", "gpt-x"]
    assert models[1] == other

    monkeypatch.delenv("MODELS_CATALOG_ANTIGRAVITY_AUTH")
    gen.main()
    assert json.loads(out.read_text())["models"] == models
