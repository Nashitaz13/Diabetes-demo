"""Authenticated local encryption for sensitive settings stored in SQLite.

Uses Python standard library primitives only (secrets, hashlib, hmac) so the
standalone demo app requires no native cryptography extensions.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
from pathlib import Path

PREFIX = "enc:v1:"
_NONCE_LEN = 16
_TAG_LEN = 32


def key_path_for(db_path: Path | str) -> Path:
    return Path(f"{db_path}.key")


def load_or_create_key(db_path: Path | str) -> bytes:
    path = key_path_for(db_path)
    if path.is_file():
        raw = path.read_bytes().strip()
        try:
            decoded = base64.urlsafe_b64decode(raw)
            if len(decoded) == 32:
                return decoded
        except Exception:
            pass
    key = secrets.token_bytes(32)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(base64.urlsafe_b64encode(key))
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return key


def _subkeys(master: bytes) -> tuple[bytes, bytes]:
    enc_key = hashlib.sha256(master + b":enc:v1").digest()
    mac_key = hashlib.sha256(master + b":mac:v1").digest()
    return enc_key, mac_key


def _keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    chunks = bytearray()
    counter = 0
    while len(chunks) < length:
        block = hashlib.sha256(enc_key + nonce + counter.to_bytes(4, "big")).digest()
        chunks.extend(block)
        counter += 1
    return bytes(chunks[:length])


def encrypt_secret(master: bytes, plaintext: str) -> str:
    if not plaintext:
        return ""
    data = plaintext.encode("utf-8")
    enc_key, mac_key = _subkeys(master)
    nonce = secrets.token_bytes(_NONCE_LEN)
    stream = _keystream(enc_key, nonce, len(data))
    ciphertext = bytes(a ^ b for a, b in zip(data, stream))
    tag = hmac.new(mac_key, b"v1" + nonce + ciphertext, hashlib.sha256).digest()
    token = base64.urlsafe_b64encode(nonce + tag + ciphertext).decode("ascii")
    return f"{PREFIX}{token}"


def decrypt_secret(master: bytes, token: str) -> str:
    if not token:
        return ""
    if not token.startswith(PREFIX):
        return token
    try:
        blob = base64.urlsafe_b64decode(token[len(PREFIX):].encode("ascii"))
        if len(blob) < _NONCE_LEN + _TAG_LEN:
            return ""
        nonce = blob[:_NONCE_LEN]
        tag = blob[_NONCE_LEN:_NONCE_LEN + _TAG_LEN]
        ciphertext = blob[_NONCE_LEN + _TAG_LEN:]
        enc_key, mac_key = _subkeys(master)
        expected = hmac.new(mac_key, b"v1" + nonce + ciphertext, hashlib.sha256).digest()
        if not hmac.compare_digest(tag, expected):
            return ""
        stream = _keystream(enc_key, nonce, len(ciphertext))
        plaintext = bytes(a ^ b for a, b in zip(ciphertext, stream))
        return plaintext.decode("utf-8")
    except Exception:
        return ""
