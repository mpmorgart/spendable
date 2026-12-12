"""Field-level encryption for everything stored in the database.

Every user-supplied value is encrypted with AES-256-GCM before it is written.
Ciphertext format:  v1:<key_id>:<base64(nonce || ciphertext || tag)>

* The master key comes from FT_ENCRYPTION_KEY and never touches the database.
* Separate sub-keys for encryption and blind indexing are derived with HKDF.
* The column name is bound as associated data, so a ciphertext copied from one
  column into another will fail to decrypt.
* Old keys listed in FT_OLD_ENCRYPTION_KEYS can still decrypt, which makes key
  rotation possible (see `python -m app.cli rotate-key`).
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import os
from decimal import Decimal

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy.types import LargeBinary, Text, TypeDecorator

from .config import get_settings

_VERSION = "v1"


class CryptoError(Exception):
    pass


def generate_key() -> str:
    return base64.b64encode(os.urandom(32)).decode()


def _decode_master(key_b64: str) -> bytes:
    try:
        raw = base64.b64decode(key_b64.strip(), validate=True)
    except Exception as exc:  # noqa: BLE001
        raise CryptoError("Encryption key is not valid base64") from exc
    if len(raw) != 32:
        raise CryptoError("Encryption key must decode to exactly 32 bytes")
    return raw


def _derive(master: bytes, info: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(master)


class _Key:
    def __init__(self, master: bytes):
        # These labels keep the app's original name on purpose: changing them would derive different
        # keys and make every encrypted value unreadable.
        self.enc = _derive(master, b"finance-tracker/field-encryption")
        self.bidx = _derive(master, b"finance-tracker/blind-index")
        self.id = hashlib.sha256(self.enc).hexdigest()[:8]
        self.aead = AESGCM(self.enc)


class KeyRing:
    def __init__(self, current_b64: str, old_b64: list[str] | None = None):
        if not current_b64:
            raise CryptoError(
                "FT_ENCRYPTION_KEY is not set. Generate one with: python -m app.cli genkey"
            )
        self.current = _Key(_decode_master(current_b64))
        self.keys = {self.current.id: self.current}
        for k in old_b64 or []:
            if k.strip():
                key = _Key(_decode_master(k))
                self.keys.setdefault(key.id, key)

    def encrypt(self, plaintext: str, context: str) -> str:
        nonce = os.urandom(12)
        ct = self.current.aead.encrypt(nonce, plaintext.encode("utf-8"), context.encode())
        return f"{_VERSION}:{self.current.id}:{base64.b64encode(nonce + ct).decode()}"

    def decrypt(self, token: str, context: str) -> str:
        try:
            version, key_id, payload = token.split(":", 2)
        except ValueError as exc:
            raise CryptoError("Malformed ciphertext") from exc
        if version != _VERSION:
            raise CryptoError(f"Unsupported ciphertext version {version}")
        key = self.keys.get(key_id)
        if key is None:
            raise CryptoError(f"No key available for key id {key_id}")
        blob = base64.b64decode(payload)
        try:
            return key.aead.decrypt(blob[:12], blob[12:], context.encode()).decode("utf-8")
        except Exception as exc:  # noqa: BLE001
            raise CryptoError("Decryption failed (wrong key or tampered data)") from exc

    def encrypt_bytes(self, data: bytes, context: str) -> bytes:
        """Binary variant for files (receipts): b"v1:<key id>:" + nonce + ciphertext, no base64."""
        nonce = os.urandom(12)
        ct = self.current.aead.encrypt(nonce, data, context.encode())
        return f"{_VERSION}:{self.current.id}:".encode() + nonce + ct

    def decrypt_bytes(self, blob: bytes, context: str) -> bytes:
        try:
            version, key_id, payload = bytes(blob).split(b":", 2)
        except ValueError as exc:
            raise CryptoError("Malformed ciphertext") from exc
        if version.decode() != _VERSION:
            raise CryptoError(f"Unsupported ciphertext version {version!r}")
        key = self.keys.get(key_id.decode())
        if key is None:
            raise CryptoError(f"No key available for key id {key_id!r}")
        try:
            return key.aead.decrypt(payload[:12], payload[12:], context.encode())
        except Exception as exc:  # noqa: BLE001
            raise CryptoError("Decryption failed (wrong key or tampered data)") from exc

    def blob_needs_rotation(self, blob: bytes) -> bool:
        return bytes(blob).split(b":", 2)[1].decode() != self.current.id

    def needs_rotation(self, token: str) -> bool:
        return token.split(":", 2)[1] != self.current.id

    def blind_index(self, value: str, context: str) -> str:
        """Deterministic keyed hash, used to look up encrypted values (e.g. email)."""
        msg = f"{context}:{value}".encode()
        return hmac.new(self.current.bidx, msg, hashlib.sha256).hexdigest()


_keyring: KeyRing | None = None


def keyring() -> KeyRing:
    global _keyring
    if _keyring is None:
        s = get_settings()
        _keyring = KeyRing(s.encryption_key, s.old_encryption_keys.split(","))
    return _keyring


def reset_keyring() -> None:
    global _keyring
    _keyring = None


def email_index(email: str) -> str:
    return keyring().blind_index(email.strip().lower(), "user.email")


# --------------------------------------------------------------------------
# SQLAlchemy column types
# --------------------------------------------------------------------------
class _Encrypted(TypeDecorator):
    """Base type: serializes a Python value to text and encrypts it."""

    impl = Text
    cache_ok = True

    def __init__(self, context: str, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.context = context

    def to_text(self, value) -> str:
        return str(value)

    def from_text(self, text: str):
        return text

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        return keyring().encrypt(self.to_text(value), self.context)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return self.from_text(keyring().decrypt(value, self.context))


class EncryptedBlob(TypeDecorator):
    """Encrypted binary data (receipt files), stored as raw bytes."""

    impl = LargeBinary
    cache_ok = True

    def __init__(self, context: str, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.context = context

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        return keyring().encrypt_bytes(bytes(value), self.context)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return keyring().decrypt_bytes(value, self.context)


class EncryptedString(_Encrypted):
    cache_ok = True


class EncryptedDecimal(_Encrypted):
    cache_ok = True

    def to_text(self, value) -> str:
        return str(Decimal(value))

    def from_text(self, text: str):
        return Decimal(text)


class EncryptedDate(_Encrypted):
    cache_ok = True

    def to_text(self, value) -> str:
        return value.isoformat()

    def from_text(self, text: str):
        return dt.date.fromisoformat(text)


class EncryptedInt(_Encrypted):
    cache_ok = True

    def from_text(self, text: str):
        return int(text)


class EncryptedBool(_Encrypted):
    cache_ok = True

    def to_text(self, value) -> str:
        return "1" if value else "0"

    def from_text(self, text: str):
        return text == "1"
