"""Field encryption for sensitive archive values (ID numbers, phones, salaries ...).

AES-256-GCM; one key per installation. The key comes from ERP_ARCHIVE_KEY_FILE
(Docker secret) or, when unset, a key file created on first use next to the
identity data (mode 0600). Sealed text: "v1:" + base64(nonce || ciphertext).
The record id is bound as associated data, so a sealed value cannot be moved to
another employee's record.
"""
from __future__ import annotations

import base64
import json
import os
import secrets
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

PREFIX = 'v1:'


def load_key(default_path):
    configured = os.environ.get('ERP_ARCHIVE_KEY_FILE', '').strip()
    path = Path(configured) if configured else Path(default_path)
    if path.exists():
        raw = path.read_bytes().strip()
        key = base64.b64decode(raw) if len(raw) != 32 else raw
        if len(key) != 32:
            raise ValueError('archive key must be 32 bytes (or base64 of 32 bytes)')
        return key
    if configured:
        raise ValueError('ERP_ARCHIVE_KEY_FILE does not exist')
    path.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_bytes(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(base64.b64encode(key))
    return key


class ArchiveCipher:
    def __init__(self, key_path):
        self._path = key_path
        self._aead = None

    @property
    def aead(self):
        if self._aead is None:
            self._aead = AESGCM(load_key(self._path))
        return self._aead

    def seal(self, values: dict, bound: str) -> str:
        if not values:
            return ''
        nonce = secrets.token_bytes(12)
        body = self.aead.encrypt(nonce, json.dumps(values, ensure_ascii=False, sort_keys=True).encode(), bound.encode())
        return PREFIX + base64.b64encode(nonce + body).decode()

    def open(self, sealed: str, bound: str) -> dict:
        if not sealed:
            return {}
        if not sealed.startswith(PREFIX):
            raise ValueError('unknown archive cipher version')
        raw = base64.b64decode(sealed[len(PREFIX):])
        return json.loads(self.aead.decrypt(raw[:12], raw[12:], bound.encode()))
