"""Speed tiers in the catalog: codex models from `codex debug models`, the
claude-code `fable` and `opus` aliases for fast mode."""
from __future__ import annotations

import json

import pytest

from control_plane.model_catalog import (
    annotate,
    build_catalog_entries,
    load_catalog,
    supports_speed,
)

pytestmark = pytest.mark.unit


def _by_id(entries):
    return {e["id"]: e for e in entries}


def test_codex_models_carry_their_speed_tiers():
    entries = build_catalog_entries(
        ["openai/gpt-6.1-sol"], [],
        codex_ids=["gpt-6.1-sol", "gpt-6.2-sol"],
        codex_speeds={"gpt-6.1-sol": ["fast"], "gpt-6.2-sol": ["fast", "ultrafast"]},
    )
    by_id = _by_id(entries)
    assert by_id["gpt-6.1-sol"]["speeds"] == ["fast"]
    assert by_id["gpt-6.2-sol"]["speeds"] == ["fast", "ultrafast"]


def test_models_codex_cannot_run_carry_no_speeds():
    entries = build_catalog_entries(
        ["openai/gpt-4o"], [], codex_ids=["gpt-6.1-sol"],
        codex_speeds={"gpt-4o": ["fast"]},
    )
    assert "speeds" not in _by_id(entries)["gpt-4o"]


def test_only_fable_and_opus_offer_claude_code_fast_mode():
    by_id = _by_id(build_catalog_entries([], []))
    assert by_id["fable"]["speeds"] == by_id["opus"]["speeds"] == ["fast"]
    assert "speeds" not in by_id["sonnet"]
    assert "speeds" not in by_id["haiku"]


def _catalog(tmp_path):
    p = tmp_path / "cat.json"
    p.write_text(json.dumps({"models": [
        {"id": "gpt-6.2-sol", "provider": "openai", "label": "gpt-6.2-sol",
         "category": "subscription", "credentials": ["openai_subscription"],
         "drivers": ["codex"], "speeds": ["fast", "ultrafast"]},
        {"id": "gpt-6-luna", "provider": "openai", "label": "gpt-6-luna",
         "category": "api_key", "credentials": ["openai_api_key"],
         "drivers": ["opencode", "codex"]},
    ]}))
    return load_catalog(p)


def test_load_catalog_reads_speeds(tmp_path):
    by_id = {e.id: e for e in _catalog(tmp_path)}
    assert by_id["gpt-6.2-sol"].speeds == ("fast", "ultrafast")
    assert by_id["gpt-6-luna"].speeds == ()


def test_supports_speed(tmp_path):
    cat = _catalog(tmp_path)
    assert supports_speed(cat, "gpt-6.2-sol", "ultrafast") is True
    assert supports_speed(cat, "gpt-6-luna", "fast") is False
    assert supports_speed(cat, "unknown", "fast") is False
    # No catalog: don't block saves on a missing build artifact.
    assert supports_speed([], "anything", "fast") is True


def test_annotate_lists_speeds(tmp_path):
    rows = {m["id"]: m for m in annotate(_catalog(tmp_path), "codex", {"keyless"})}
    assert rows["gpt-6.2-sol"]["speeds"] == ["fast", "ultrafast"]
    assert rows["gpt-6-luna"]["speeds"] == []
