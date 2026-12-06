"""Local secret storage, text redaction and transaction safety helpers.

Secrets live in a small encrypted envelope protected with XChaCha20-Poly1305.
The key is derived from the user password with Argon2id (scrypt is used when
argon2-cffi is not installed).  The envelope stores the KDF parameters next to
the ciphertext, so a vault written by an older build still opens.

The module deliberately keeps no module level secrets: the derived key lives
in a bytearray and is overwritten before it is dropped.  Local files are
written atomically, and a failed authentication tag is treated as a corrupted
vault instead of silently returning stale plaintext.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import secrets
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Mapping

try:  # pragma: no cover - import guard for minimal builds
    from nacl.bindings import (
        crypto_aead_xchacha20poly1305_ietf_KEYBYTES,
        crypto_aead_xchacha20poly1305_ietf_NPUBBYTES,
        crypto_aead_xchacha20poly1305_ietf_decrypt,
        crypto_aead_xchacha20poly1305_ietf_encrypt,
    )

    NACL_AVAILABLE = True
except Exception:  # pragma: no cover - exercised only without PyNaCl
    crypto_aead_xchacha20poly1305_ietf_KEYBYTES = 32
    crypto_aead_xchacha20poly1305_ietf_NPUBBYTES = 24
    crypto_aead_xchacha20poly1305_ietf_decrypt = None  # type: ignore[assignment]
    crypto_aead_xchacha20poly1305_ietf_encrypt = None  # type: ignore[assignment]
    NACL_AVAILABLE = False

try:  # pragma: no cover - optional dependency
    from argon2.low_level import Type as Argon2Type
    from argon2.low_level import hash_secret_raw as argon2_hash

    ARGON2_AVAILABLE = True
except Exception:  # pragma: no cover - optional dependency
    Argon2Type = None  # type: ignore[assignment]
    argon2_hash = None  # type: ignore[assignment]
    ARGON2_AVAILABLE = False


VAULT_VERSION = 1
VAULT_AAD = b"phoenix-vault-v1"
MIN_PASSWORD_LENGTH = 8
SCRYPT_N = 2**15
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_MAXMEM = 96 * 1024 * 1024
_ARGON2_TIME_COST = 3
_ARGON2_MEMORY_COST = 64 * 1024
_ARGON2_PARALLELISM = 2


class VaultError(RuntimeError):
    """Raised when a vault cannot be read, written or authenticated."""


class VaultLocked(VaultError):
    """Raised when a secret is requested from a locked vault."""


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"), validate=True)


def _validate_kdf(kdf: Any) -> None:
    """Reject KDF parameters that could exhaust memory or CPU time."""
    if kdf is None:
        return
    if not isinstance(kdf, Mapping):
        raise VaultError("Поврежденные параметры KDF")
    name = str(kdf.get("name", "scrypt")).lower()
    try:
        if name == "argon2id":
            time_cost = int(kdf.get("time_cost", _ARGON2_TIME_COST))
            memory = int(kdf.get("memory_cost", _ARGON2_MEMORY_COST))
            lanes = int(kdf.get("parallelism", _ARGON2_PARALLELISM))
            if not (1 <= time_cost <= 10 and 8192 <= memory <= 262144 and 1 <= lanes <= 8):
                raise VaultError("Параметры Argon2 вне безопасных границ")
        elif name == "scrypt":
            n = int(kdf.get("n", SCRYPT_N))
            r = int(kdf.get("r", SCRYPT_R))
            p = int(kdf.get("p", SCRYPT_P))
            if (
                not (1024 <= n <= 1_048_576 and n & (n - 1) == 0)
                or not (1 <= r <= 16)
                or not (1 <= p <= 8)
                or 128 * n * r > SCRYPT_MAXMEM
            ):
                raise VaultError("Параметры scrypt вне безопасных границ")
        else:
            raise VaultError("Неизвестный алгоритм KDF")
    except (TypeError, ValueError) as exc:
        raise VaultError("Параметры KDF повреждены") from exc


def _hash_password(password: str, salt: bytes, kdf: Mapping[str, Any]) -> bytearray:
    """Derive a 32 byte key from the password using the stored KDF parameters."""
    if not isinstance(password, str):
        raise VaultError("Пароль должен быть строкой")
    secret = password.encode("utf-8")
    name = str(kdf.get("name", "scrypt"))
    if name == "argon2id":
        if not ARGON2_AVAILABLE:
            raise VaultError("Для этого хранилища нужен пакет argon2-cffi")
        raw = argon2_hash(
            secret=secret,
            salt=salt,
            time_cost=int(kdf.get("time_cost", _ARGON2_TIME_COST)),
            memory_cost=int(kdf.get("memory_cost", _ARGON2_MEMORY_COST)),
            parallelism=int(kdf.get("parallelism", _ARGON2_PARALLELISM)),
            hash_len=32,
            type=Argon2Type.ID,
        )
        return bytearray(raw)
    if name != "scrypt":
        raise VaultError(f"Неизвестный алгоритм KDF: {name}")
    raw = hashlib.scrypt(
        secret,
        salt=salt,
        n=int(kdf.get("n", SCRYPT_N)),
        r=int(kdf.get("r", SCRYPT_R)),
        p=int(kdf.get("p", SCRYPT_P)),
        dklen=32,
        maxmem=SCRYPT_MAXMEM,
    )
    return bytearray(raw)


def _default_kdf() -> dict[str, Any]:
    if ARGON2_AVAILABLE:
        return {
            "name": "argon2id",
            "time_cost": _ARGON2_TIME_COST,
            "memory_cost": _ARGON2_MEMORY_COST,
            "parallelism": _ARGON2_PARALLELISM,
        }
    return {"name": "scrypt", "n": SCRYPT_N, "r": SCRYPT_R, "p": SCRYPT_P}


class SecretVault:
    """Encrypted JSON key/value store unlocked with a user password."""

    def __init__(self, path: Path | str) -> None:
        """Bind the vault to a file without touching the disk."""
        self._path = Path(path)
        self._key: bytearray | None = None
        self._secrets: dict[str, str] = {}
        self._failures = 0
        self._kdf: dict[str, Any] | None = None
        self._salt: bytes | None = None
        self._updated: float = 0.0

    @property
    def path(self) -> Path:
        """Return the envelope path."""
        return self._path

    @property
    def exists(self) -> bool:
        """Return whether an envelope is present on disk."""
        return self._path.is_file()

    @property
    def configured(self) -> bool:
        """Return whether a password has been configured."""
        return self.exists

    @property
    def is_locked(self) -> bool:
        """Return whether the key is absent from memory."""
        return self._key is None

    @property
    def unlocked(self) -> bool:
        """Return whether the vault can serve secrets."""
        return self._key is not None

    @property
    def updated_at(self) -> datetime | None:
        """Return the last write time of the envelope."""
        if not self._updated:
            return None
        return datetime.fromtimestamp(self._updated, tz=timezone.utc)

    def create(self, password: str, values: Mapping[str, str] | None = None) -> None:
        """Create a new vault.  Raises if an envelope already exists."""
        if self.exists:
            raise VaultError("Хранилище уже существует")
        if not NACL_AVAILABLE:
            raise VaultError("Для шифрования нужен пакет PyNaCl")
        self._check_password(password)
        self._kdf = _default_kdf()
        self._salt = secrets.token_bytes(16)
        self._key = _hash_password(password, self._salt, self._kdf)
        self._secrets = {str(k): str(v) for k, v in (values or {}).items()}
        self._write()

    def unlock(self, password: str) -> bool:
        """Derive the key and decrypt the envelope.  False means bad password."""
        if not self.exists:
            raise VaultError("Хранилище не настроено")
        payload = self._read_envelope()
        kdf = payload.get("kdf")
        if not isinstance(kdf, dict):
            raise VaultError("Поврежденный заголовок хранилища")
        salt_text = payload.get("salt")
        nonce_text = payload.get("nonce")
        cipher_text = payload.get("ciphertext")
        if not all(isinstance(item, str) for item in (salt_text, nonce_text, cipher_text)):
            raise VaultError("Поврежденный файл хранилища")
        try:
            salt = _unb64(salt_text)
            nonce = _unb64(nonce_text)
            ciphertext = _unb64(cipher_text)
        except (ValueError, TypeError) as exc:
            raise VaultError("Поврежденный файл хранилища") from exc
        if len(nonce) != crypto_aead_xchacha20poly1305_ietf_NPUBBYTES:
            raise VaultError("Поврежденный файл хранилища")
        if self._failures >= 5:
            time.sleep(min(4.0, 0.5 * (self._failures - 4)))
        key = _hash_password(password, salt, kdf)
        try:
            plain = crypto_aead_xchacha20poly1305_ietf_decrypt(
                ciphertext, VAULT_AAD, nonce, bytes(key)
            )
        except Exception:
            self._zero(key)
            self._failures += 1
            return False
        try:
            data = json.loads(plain.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._zero(key)
            raise VaultError("Поврежденное содержимое хранилища") from exc
        if not isinstance(data, dict):
            self._zero(key)
            raise VaultError("Поврежденное содержимое хранилища")
        secrets_map = data.get("secrets", {})
        if not isinstance(secrets_map, dict):
            self._zero(key)
            raise VaultError("Поврежденное содержимое хранилища")
        self._key = key
        self._secrets = {str(k): str(v) for k, v in secrets_map.items()}
        self._kdf = dict(kdf)
        self._salt = salt
        self._updated = float(payload.get("updated", 0.0) or 0.0)
        self._failures = 0
        return True

    def lock(self) -> None:
        """Drop and overwrite the in-memory key and plaintext secrets."""
        if self._key is not None:
            self._zero(self._key)
        self._key = None
        for key in list(self._secrets):
            self._secrets[key] = ""
        self._secrets.clear()

    def get_secret(self, name: str, default: str | None = None) -> str | None:
        """Return a decrypted secret; raises when the vault is locked."""
        self._require_unlocked()
        return self._secrets.get(name, default)

    def set_secret(self, name: str, value: str) -> None:
        """Store or replace one secret and persist the envelope."""
        self._require_unlocked()
        self._secrets[str(name)] = str(value)
        self._write()

    def delete_secret(self, name: str) -> bool:
        """Remove a secret and persist the envelope."""
        self._require_unlocked()
        if name not in self._secrets:
            return False
        del self._secrets[name]
        self._write()
        return True

    def secrets(self) -> dict[str, str]:
        """Return a copy of all decrypted secrets."""
        self._require_unlocked()
        return dict(self._secrets)

    def change_password(self, old_password: str, new_password: str) -> bool:
        """Verify the old password, derive a new key and re-encrypt."""
        self._check_password(new_password)
        if not self.is_locked:
            self.lock()
        if not self.unlock(old_password):
            return False
        assert self._salt is not None
        new_salt = secrets.token_bytes(16)
        self._zero(self._key) if self._key is not None else None
        self._kdf = _default_kdf()
        self._salt = new_salt
        self._key = _hash_password(new_password, new_salt, self._kdf)
        self._write()
        return True

    def remove(self) -> None:
        """Delete the envelope and wipe memory.  Irreversible."""
        self.lock()
        try:
            self._path.unlink()
        except FileNotFoundError:
            pass

    def verify_integrity(self) -> bool:
        """Return True when the envelope is structurally valid.

        A successful AEAD authentication also proves integrity, so when the
        vault is unlocked the ciphertext is re-authenticated without writing.
        """
        if not self.exists:
            return True
        try:
            payload = self._read_envelope()
            if int(payload.get("version", -1)) != VAULT_VERSION:
                return False
            salt = _unb64(str(payload["salt"]))
            nonce = _unb64(str(payload["nonce"]))
            ciphertext = _unb64(str(payload["ciphertext"]))
            if len(salt) < 8 or len(nonce) != crypto_aead_xchacha20poly1305_ietf_NPUBBYTES:
                return False
            if len(ciphertext) < 16:
                return False
            if self._key is not None and self._salt is not None:
                crypto_aead_xchacha20poly1305_ietf_decrypt(
                    ciphertext, VAULT_AAD, nonce, bytes(self._key)
                )
            return True
        except Exception:
            return False

    def _require_unlocked(self) -> None:
        if self._key is None:
            raise VaultLocked("Хранилище заблокировано")

    def _check_password(self, password: str) -> None:
        if not isinstance(password, str) or len(password) < MIN_PASSWORD_LENGTH:
            raise VaultError(
                f"Пароль должен быть не короче {MIN_PASSWORD_LENGTH} символов"
            )

    def _read_envelope(self) -> dict[str, Any]:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise VaultError("Хранилище не найдено") from exc
        except (OSError, json.JSONDecodeError) as exc:
            raise VaultError("Не удалось прочитать хранилище") from exc
        if not isinstance(raw, dict):
            raise VaultError("Поврежденный файл хранилища")
        _validate_kdf(raw.get("kdf"))
        return raw

    def _write(self) -> None:
        if self._key is None or self._salt is None or self._kdf is None:
            raise VaultLocked("Хранилище заблокировано")
        nonce = secrets.token_bytes(crypto_aead_xchacha20poly1305_ietf_NPUBBYTES)
        plain = json.dumps(
            {"version": VAULT_VERSION, "secrets": self._secrets},
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        ciphertext = crypto_aead_xchacha20poly1305_ietf_encrypt(
            plain, VAULT_AAD, nonce, bytes(self._key)
        )
        envelope = {
            "version": VAULT_VERSION,
            "kdf": self._kdf,
            "salt": _b64(self._salt),
            "nonce": _b64(nonce),
            "ciphertext": _b64(ciphertext),
            "updated": time.time(),
        }
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temp = self._path.with_name(self._path.name + ".tmp")
        temp.write_text(
            json.dumps(envelope, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        try:
            os.chmod(temp, 0o600)
        except OSError:  # pragma: no cover - Windows ACLs
            pass
        os.replace(temp, self._path)
        self._updated = float(envelope["updated"])

    @staticmethod
    def _zero(buffer: bytearray) -> None:
        for index in range(len(buffer)):
            buffer[index] = 0


SENSITIVE_PATTERN = re.compile(
    r"(?i)\b(proxy[\s_-]?password|rpcpassword|password|passwd|secret|token|"
    r"private[\s_-]?key|passphrase|api[\s_-]?key|authorization)\b"
    r"(\s*[:=]\s*)(\"[^\"]*\"|'[^']*'|[^\s,;]+)"
)
BEARER_PATTERN = re.compile(
    r"(?i)\b(authorization\s*[:=]\s*bearer\s+)([^\s,;]+)"
)
LINK_PATTERN = re.compile(r"(nvc://[A-Za-z0-9_-]+#)[A-Za-z0-9_-]+")


def redact_text(text: str) -> str:
    """Mask credential-like substrings and capability-link fragments."""
    if not isinstance(text, str) or not text:
        return text
    cleaned = BEARER_PATTERN.sub(r"\1<скрыто>", text)
    cleaned = SENSITIVE_PATTERN.sub(r"\1\2<скрыто>", cleaned)
    return LINK_PATTERN.sub(r"\1<скрыто>", cleaned)


class RedactionFilter(logging.Filter):
    """Logging filter that prevents credentials from reaching handlers."""

    def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003 - logging API
        """Rewrite the formatted message in place."""
        try:
            message = redact_text(record.getMessage())
        except Exception:  # pragma: no cover - never break logging
            return True
        record.msg = message
        record.args = ()
        return True


ZERO_WIDTH = dict.fromkeys(
    map(ord, "\u200b\u200c\u200d\u2060\ufeff\u00ad\u034f\u180e"), None
)
BIDI_CONTROLS = re.compile(r"[\u202a-\u202e\u2066-\u2069]")
URI_PREFIX = re.compile(r"(?i)^(?:novacoin|nvc):")
CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def normalize_address(value: Any) -> str:
    """Normalize a user supplied address before validation and display.

    Handles full-width characters (NFKC), zero-width and bidi controls,
    surrounding whitespace, internal line breaks and the ``novacoin:`` /
    ``nvc:`` URI prefixes.  Base58 remains case sensitive.
    """
    if not isinstance(value, str):
        return ""
    text = unicodedata.normalize("NFKC", value)
    text = text.replace("\u00a0", " ").replace("\u202f", " ")
    text = BIDI_CONTROLS.sub("", text)
    text = text.translate(ZERO_WIDTH)
    text = CONTROL_CHARS.sub("", text)
    text = re.sub(r"\s+", "", text)
    text = URI_PREFIX.sub("", text)
    return text.strip()


def address_similarity(candidate: str, known: list[str] | tuple[str, ...]) -> str:
    """Return a known address that is one or two characters away, else ""."""
    target = normalize_address(candidate)
    if not target:
        return ""
    for item in known:
        other = normalize_address(item)
        if not other or other == target:
            continue
        if len(other) == len(target):
            distance = sum(1 for a, b in zip(target, other) if a != b)
            if 0 < distance <= 2:
                return other
    return ""


LARGE_AMOUNT_NVC = Decimal("1000")
LARGE_BALANCE_SHARE = Decimal("0.5")
HIGH_FEE_RATIO = Decimal("0.05")


@dataclass(frozen=True)
class TransactionRisk:
    """Outcome of the pre-sign transaction assessment."""

    level: str
    reasons: tuple[str, ...]

    @property
    def requires_ack(self) -> bool:
        """Return whether the user must tick an explicit acknowledgement."""
        return bool(self.reasons)

    @property
    def is_large(self) -> bool:
        """Return whether the transaction is considered large."""
        return self.level == "danger"


def assess_transaction(
    amount: Decimal | str | float,
    fee: Decimal | str | float = Decimal("0"),
    available: Decimal | str | float | None = None,
) -> TransactionRisk:
    """Assess amount and fee against the large-transaction thresholds."""
    try:
        amount_value = Decimal(str(amount))
    except (InvalidOperation, ValueError):
        amount_value = Decimal("0")
    try:
        fee_value = Decimal(str(fee))
    except (InvalidOperation, ValueError):
        fee_value = Decimal("0")
    reasons: list[str] = []
    if amount_value >= LARGE_AMOUNT_NVC:
        reasons.append(
            f"Сумма {amount_value.normalize():f} NVC превышает порог "
            f"{LARGE_AMOUNT_NVC.normalize():f} NVC"
        )
    if amount_value > 0 and fee_value > 0:
        if fee_value / amount_value >= HIGH_FEE_RATIO:
            reasons.append("Комиссия превышает 5% суммы перевода")
    if available is not None:
        try:
            balance = Decimal(str(available))
        except (InvalidOperation, ValueError):
            balance = Decimal("0")
        if balance > 0 and amount_value >= balance * LARGE_BALANCE_SHARE:
            reasons.append("Отправляется половина баланса или больше")
    level = "danger" if reasons else "normal"
    return TransactionRisk(level=level, reasons=tuple(reasons))


WDA_NONE = 0x00000000
WDA_MONITOR = 0x00000001
WDA_EXCLUDEFROMCAPTURE = 0x00000011


def _set_display_affinity(handle: int, affinity: int) -> bool:
    """Small ctypes wrapper around ``SetWindowDisplayAffinity``."""
    if os.name != "nt" or not handle:
        return False
    try:
        import ctypes

        user32 = ctypes.windll.user32
        user32.SetWindowDisplayAffinity.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint,
        ]
        user32.SetWindowDisplayAffinity.restype = ctypes.c_bool
        return bool(user32.SetWindowDisplayAffinity(ctypes.c_void_p(int(handle)), affinity))
    except Exception:  # pragma: no cover - depends on the Windows build
        return False


def set_capture_exclusion(handle: int) -> bool:
    """Hide the window contents from screen capture (Electrum-style).

    Electrum's Windows screenshot protection uses ``WDA_MONITOR``: capture
    tools see the window as an opaque black rectangle while the live window
    stays fully interactive.  Windows 10 2004+ ``WDA_EXCLUDEFROMCAPTURE``
    removes the window from the capture entirely; we prefer ``WDA_MONITOR``
    because it makes the protection visible and works on older builds.

    Returns ``False`` on non-Windows systems or when the call is denied, so
    the caller can fall back to an in-app visual guard.
    """
    return _set_display_affinity(handle, WDA_MONITOR)


def clear_capture_exclusion(handle: int) -> bool:
    """Remove an earlier screenshot-protection affinity."""
    return _set_display_affinity(handle, WDA_NONE)


def set_capture_affinity(handle: int, mode: int) -> bool:
    """Set a caller-chosen display affinity (``WDA_*`` constant)."""
    return _set_display_affinity(handle, mode)


HWND_NOTOPMOST = -2
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010


def clear_topmost(handle: int) -> bool:
    """Remove the ``WS_EX_TOPMOST`` flag so the window behaves like a normal app.

    Some window managers (and a few tray "bring to front" helpers) pin a window
    on top; the wallet must not outrank other windows while inactive, so this is
    called before every explicit activation.
    """
    if os.name != "nt" or not handle:
        return False
    try:
        import ctypes

        user32 = ctypes.windll.user32
        user32.SetWindowPos.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
        ]
        user32.SetWindowPos.restype = ctypes.c_bool
        return bool(
            user32.SetWindowPos(
                ctypes.c_void_p(int(handle)),
                ctypes.c_void_p(HWND_NOTOPMOST),
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
            )
        )
    except Exception:  # pragma: no cover - depends on the Windows build
        return False

