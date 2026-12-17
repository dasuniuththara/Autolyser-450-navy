"""
Security Module for Dialab Autolyser 250 / 450 - Navy Hospital HHIMS Bridge.
Provides:
  - Windows DPAPI (CRYPTPROTECT_LOCAL_MACHINE) + portable HMAC-authenticated secret encryption
  - PBKDF2-HMAC-SHA256 Admin PIN hashing & constant-time verification
  - Ephemeral HMAC-signed Admin Session tokens
"""

import os
import sys
import hmac
import time
import base64
import ctypes
import hashlib
import secrets
from ctypes import wintypes

DEFAULT_ADMIN_PIN = "250450"
_DPAPI_PREFIX = "ENC:DPAPI:"
_PORTABLE_PREFIX = "ENC:V1:"
_PBKDF2_PREFIX = "PBKDF2$"
_APP_KEY_SEED = b"DUWorks|DialabAutolyserNavy|HHIMS|BridgeSecretKey|2026"


def _derive_portable_key() -> bytes:
    return hashlib.sha256(_APP_KEY_SEED).digest()


def _keystream(key: bytes, nonce: bytes, length: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < length:
        block = hmac.new(key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest()
        out.extend(block)
        counter += 1
    return bytes(out[:length])


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _dpapi_protect(plaintext: str) -> str:
    if sys.platform != "win32":
        raise RuntimeError("DPAPI only available on Windows")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    raw = plaintext.encode("utf-8")
    buf = ctypes.create_string_buffer(raw, len(raw))
    blob_in = _DATA_BLOB(len(raw), buf)
    blob_out = _DATA_BLOB()
    # 0x04 = CRYPTPROTECT_LOCAL_MACHINE (accessible to service or any local user on this host)
    ok = crypt32.CryptProtectData(
        ctypes.byref(blob_in),
        "DialabAutolyserNavySecret",
        None,
        None,
        None,
        0x04,
        ctypes.byref(blob_out),
    )
    if not ok:
        raise ctypes.WinError()
    try:
        encrypted = ctypes.string_at(blob_out.pbData, blob_out.cbData)
        return _DPAPI_PREFIX + base64.b64encode(encrypted).decode("ascii")
    finally:
        kernel32.LocalFree(blob_out.pbData)


def _dpapi_unprotect(token: str) -> str:
    if sys.platform != "win32":
        raise RuntimeError("DPAPI only available on Windows")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    raw = base64.b64decode(token[len(_DPAPI_PREFIX):])
    buf = ctypes.create_string_buffer(raw, len(raw))
    blob_in = _DATA_BLOB(len(raw), buf)
    blob_out = _DATA_BLOB()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(blob_in),
        None,
        None,
        None,
        None,
        0,
        ctypes.byref(blob_out),
    )
    if not ok:
        raise ctypes.WinError()
    try:
        decrypted = ctypes.string_at(blob_out.pbData, blob_out.cbData)
        return decrypted.decode("utf-8")
    finally:
        kernel32.LocalFree(blob_out.pbData)


def _portable_encrypt(plaintext: str) -> str:
    raw = plaintext.encode("utf-8")
    key = _derive_portable_key()
    nonce = secrets.token_bytes(16)
    stream = _keystream(key, nonce, len(raw))
    cipher = bytes(a ^ b for a, b in zip(raw, stream))
    tag = hmac.new(key, b"V1|" + nonce + cipher, hashlib.sha256).digest()[:16]
    return _PORTABLE_PREFIX + base64.b64encode(nonce + cipher + tag).decode("ascii")


def _portable_decrypt(token: str) -> str:
    blob = base64.b64decode(token[len(_PORTABLE_PREFIX):])
    if len(blob) < 32:
        raise ValueError("Corrupt encrypted secret")
    nonce, cipher, tag = blob[:16], blob[16:-16], blob[-16:]
    key = _derive_portable_key()
    expected_tag = hmac.new(key, b"V1|" + nonce + cipher, hashlib.sha256).digest()[:16]
    if not hmac.compare_digest(tag, expected_tag):
        raise ValueError("Encrypted secret MAC mismatch")
    stream = _keystream(key, nonce, len(cipher))
    plain = bytes(a ^ b for a, b in zip(cipher, stream))
    return plain.decode("utf-8")


def encrypt_secret(plaintext: str, portable: bool = False) -> str:
    """Encrypts a credential string for config storage."""
    if not plaintext:
        return ""
    s = str(plaintext)
    if s.startswith(_DPAPI_PREFIX) or s.startswith(_PORTABLE_PREFIX):
        return s
    if not portable and sys.platform == "win32":
        try:
            return _dpapi_protect(s)
        except Exception:
            pass
    return _portable_encrypt(s)


def decrypt_secret(value: str) -> str:
    """Decrypts DPAPI, portable V1, or passes through legacy plaintext secrets."""
    if not value:
        return ""
    s = str(value)
    if s.startswith(_DPAPI_PREFIX):
        try:
            return _dpapi_unprotect(s)
        except Exception:
            return ""
    if s.startswith(_PORTABLE_PREFIX):
        try:
            return _portable_decrypt(s)
        except Exception:
            return ""
    return s


def hash_pin(pin: str) -> str:
    """Hashes an Admin PIN using PBKDF2-HMAC-SHA256 (120,000 iterations)."""
    clean = str(pin or "").strip()
    if len(clean) < 4:
        raise ValueError("PIN must be at least 4 characters")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", clean.encode("utf-8"), salt, 120_000)
    return f"{_PBKDF2_PREFIX}{salt.hex()}${digest.hex()}"


def verify_pin(pin: str, stored_hash: str) -> bool:
    """Verifies candidate PIN against stored PBKDF2 hash (or DEFAULT_ADMIN_PIN if unset)."""
    candidate = str(pin or "").strip()
    if not candidate:
        return False
    stored = str(stored_hash or "").strip()
    if not stored:
        return hmac.compare_digest(candidate, DEFAULT_ADMIN_PIN)
    if not stored.startswith(_PBKDF2_PREFIX):
        return hmac.compare_digest(candidate, stored)
    parts = stored.split("$")
    if len(parts) != 3:
        return False
    try:
        salt = bytes.fromhex(parts[1])
        expected = bytes.fromhex(parts[2])
        actual = hashlib.pbkdf2_hmac("sha256", candidate.encode("utf-8"), salt, 120_000)
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


class AdminSessionManager:
    """Per-process ephemeral HMAC-signed token manager for Admin UI write endpoints."""

    def __init__(self):
        self._signing_key = secrets.token_bytes(32)

    def issue_token(self, ttl_seconds: int = 1800) -> str:
        exp = int(time.time()) + max(60, int(ttl_seconds))
        nonce = secrets.token_hex(12)
        payload = f"{exp}.{nonce}"
        sig = hmac.new(self._signing_key, payload.encode("ascii"), hashlib.sha256).hexdigest()
        return f"{payload}.{sig}"

    def verify_token(self, token: str) -> bool:
        if not token or not isinstance(token, str):
            return False
        parts = token.strip().split(".")
        if len(parts) != 3:
            return False
        exp_str, nonce, sig = parts
        try:
            exp = int(exp_str)
        except ValueError:
            return False
        if time.time() >= exp:
            return False
        payload = f"{exp_str}.{nonce}"
        expected_sig = hmac.new(self._signing_key, payload.encode("ascii"), hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig, expected_sig)

    def revoke_all(self):
        self._signing_key = secrets.token_bytes(32)
