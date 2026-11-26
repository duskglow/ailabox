"""Tests that need no database."""

from __future__ import annotations

import pyotp
import pytest

from neutron.auth import crypto
from neutron.auth.ratelimit import LoginThrottle
from neutron.config import Settings
from neutron.configdocs import render


def test_password_roundtrip() -> None:
    h = crypto.hash_password("correct horse battery")
    assert crypto.verify_password(h, "correct horse battery")
    assert not crypto.verify_password(h, "wrong")
    assert not crypto.verify_password(None, "anything")
    assert not crypto.verify_password("not-a-hash", "anything")


def test_password_strength() -> None:
    assert crypto.validate_password_strength("short") is not None
    assert crypto.validate_password_strength("long enough password") is None


def test_api_token_shape() -> None:
    token, prefix, token_hash = crypto.new_api_token()
    assert token.startswith("ntn_")
    assert token.startswith(prefix)
    assert crypto.hash_token(token) == token_hash


def test_totp_accepts_current_and_blocks_replay() -> None:
    secret = crypto.new_totp_secret()
    now = 1_800_000_000.0
    code = pyotp.TOTP(secret).at(now)
    counter = crypto.verify_totp(secret, code, None, now=now)
    assert counter is not None
    assert crypto.verify_totp(secret, code, counter, now=now) is None
    assert crypto.verify_totp(secret, "000000x", None, now=now) is None


def test_totp_allows_one_step_drift() -> None:
    secret = crypto.new_totp_secret()
    now = 1_800_000_000.0
    previous = pyotp.TOTP(secret).at(now - 30)
    assert crypto.verify_totp(secret, previous, None, now=now) is not None
    old = pyotp.TOTP(secret).at(now - 120)
    assert crypto.verify_totp(secret, old, None, now=now) is None


def test_login_throttle_locks_user() -> None:
    t = LoginThrottle(max_failures=3, lockout_seconds=60)
    for _ in range(3):
        assert t.retry_after("alice", "1.2.3.4") == 0
        t.failure("alice", "1.2.3.4")
    assert t.retry_after("alice", "1.2.3.4") > 0
    assert t.retry_after("ALICE", "5.6.7.8") > 0  # user names are case-insensitive
    assert t.retry_after("bob", "1.2.3.4") == 0  # the address allows more attempts


def test_settings_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NEUTRON_DATABASE__URL", "postgresql://u:p@h:5432/d")
    monkeypatch.setenv("NEUTRON_SERVER__PUBLIC_URL", "https://mail.example.com")
    s = Settings()
    assert s.database.url.get_secret_value() == "postgresql+asyncpg://u:p@h:5432/d"
    assert s.server.secure_cookies


def test_settings_toml(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    cfg = tmp_path / "neutron.toml"
    cfg.write_text('[ai]\nembedding_provider = "ollama"\n', encoding="utf-8")
    monkeypatch.setenv("NEUTRON_CONFIG", str(cfg))
    monkeypatch.delenv("NEUTRON_AI__EMBEDDING_PROVIDER", raising=False)
    assert Settings().ai.embedding_provider == "ollama"


def test_config_docs_cover_every_field() -> None:
    text = render()
    for section, field in Settings.model_fields.items():
        for name in field.annotation.model_fields:  # type: ignore[union-attr]
            assert f"`{section}.{name}`" in text


def test_openapi_builds() -> None:
    from neutron.app import create_app

    schema = create_app(Settings()).openapi()
    assert "/api/v1/auth/login" in schema["paths"]
    assert "/api/v1/setup/admin" in schema["paths"]
