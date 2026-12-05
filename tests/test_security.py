"""Unit tests for the local vault, redaction and transaction risk rules."""

from __future__ import annotations

import logging
from decimal import Decimal

import pytest

from phoenix_gui.core.security import (
    MIN_PASSWORD_LENGTH,
    RedactionFilter,
    SecretVault,
    VaultError,
    VaultLocked,
    address_similarity,
    assess_transaction,
    normalize_address,
    redact_text,
    set_capture_exclusion,
)

PASSWORD = "correct horse battery"


def test_vault_roundtrip_and_password_change(tmp_path):
    vault = SecretVault(tmp_path / "secrets.vault")
    assert not vault.configured
    assert vault.is_locked

    vault.create(PASSWORD, {"proxy_password": "hunter2"})
    assert vault.configured
    assert vault.unlocked
    assert vault.get_secret("proxy_password") == "hunter2"

    vault.lock()
    assert vault.is_locked
    with pytest.raises(VaultLocked):
        vault.get_secret("proxy_password")

    assert vault.unlock("wrong password") is False
    assert vault.unlock(PASSWORD) is True
    assert vault.get_secret("proxy_password") == "hunter2"

    vault.set_secret("extra", "value")
    assert vault.change_password(PASSWORD, "another password 42")
    vault.lock()
    assert vault.unlock(PASSWORD) is False
    assert vault.unlock("another password 42") is True
    assert vault.get_secret("extra") == "value"
    assert vault.verify_integrity()

    vault.remove()
    assert not vault.configured


def test_vault_rejects_short_password_and_plaintext_leak(tmp_path):
    vault = SecretVault(tmp_path / "secrets.vault")
    with pytest.raises(VaultError):
        vault.create("short")

    vault.create(PASSWORD, {"proxy_password": "top-secret-value"})
    raw = (tmp_path / "secrets.vault").read_bytes()
    assert b"top-secret-value" not in raw
    assert PASSWORD.encode() not in raw


def test_vault_restore_is_unlocked_only_with_password(tmp_path):
    path = tmp_path / "secrets.vault"
    SecretVault(path).create(PASSWORD, {"token": "abc"})
    restored = SecretVault(path)
    assert restored.is_locked
    assert restored.unlock(PASSWORD)
    assert restored.get_secret("token") == "abc"
    assert restored.updated_at is not None


def test_vault_detects_corrupted_envelope(tmp_path):
    path = tmp_path / "secrets.vault"
    vault = SecretVault(path)
    vault.create(PASSWORD, {"token": "abc"})
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace('"nonce": "', '"nonce": "x'), encoding="utf-8")
    broken = SecretVault(path)
    with pytest.raises(VaultError):
        broken.unlock(PASSWORD)


def test_redact_text_masks_secrets():
    text = (
        'password="hunter2" proxy_password: letmein '
        "authorization: Bearer abc.def token=xyz nvc://vault#fragment"
    )
    cleaned = redact_text(text)
    for secret in ("hunter2", "letmein", "abc.def", "xyz", "fragment"):
        assert secret not in cleaned
    assert "password" in cleaned.lower()


def test_redaction_filter_cleans_log_records():
    record = logging.LogRecord(
        "test",
        logging.INFO,
        __file__,
        1,
        'rpcpassword=%s password=%s',
        ("hunter2", "letmein"),
        None,
    )
    assert RedactionFilter().filter(record) is True
    assert "hunter2" not in record.getMessage()
    assert "letmein" not in record.getMessage()


def test_normalize_address_strips_uri_and_controls():
    assert normalize_address(" nvc:2NAddress\x00 ") == "2NAddress"
    assert normalize_address("\u202eNVC:2NAddr\n") == "2NAddr"
    assert normalize_address(None) == ""


def test_address_similarity_detects_lookalikes():
    known = ["2Nabcdefghijklmnopqrstuvwxyz12345"]
    candidate = "2Nabcdefghijklmnopqrstuvwxyz12346"
    assert address_similarity(candidate, known) == known[0]
    assert address_similarity(known[0], known) == ""
    assert address_similarity("2Nother", known) == ""


def test_assess_transaction_thresholds():
    normal = assess_transaction(Decimal("1"), Decimal("0.0001"), Decimal("10"))
    assert normal.level == "normal" and not normal.requires_ack

    large = assess_transaction(Decimal("1500"), Decimal("0.001"), Decimal("5000"))
    assert large.requires_ack and large.is_large
    assert any("1000" in reason for reason in large.reasons)

    expensive = assess_transaction(Decimal("10"), Decimal("1"), Decimal("10"))
    assert expensive.requires_ack
    assert any("Комиссия" in reason for reason in expensive.reasons)

    half_balance = assess_transaction(Decimal("5"), Decimal("0"), Decimal("10"))
    assert half_balance.requires_ack


def test_capture_exclusion_returns_bool_on_this_platform():
    assert isinstance(set_capture_exclusion(0), bool)
    assert MIN_PASSWORD_LENGTH >= 8

def test_clear_topmost_is_safe_without_a_window():
    from phoenix_gui.core.security import clear_topmost

    assert clear_topmost(0) is False
