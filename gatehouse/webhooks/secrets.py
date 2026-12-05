"""Webhook signing secrets: generated once, shown once and stored only as AES-GCM ciphertext."""

import secrets

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

SECRET_PREFIX = "whsec_"


def new_secret() -> str:
    return SECRET_PREFIX + secrets.token_urlsafe(32)


class SecretBox:
    """Encrypts secrets with a subkey derived from the mounted 32-byte application key.

    HKDF with a distinct label separates this key from the pagination cursor key. The
    subscription ID is authenticated data, so a ciphertext cannot be moved to another row.
    """

    def __init__(self, root_key: bytes) -> None:
        key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
                   info=b"gatehouse-webhook-secret-v1").derive(root_key)
        self._cipher = AESGCM(key)

    def encrypt(self, subscription_id: str, secret: str) -> bytes:
        nonce = secrets.token_bytes(12)
        return nonce + self._cipher.encrypt(nonce, secret.encode(), subscription_id.encode())

    def decrypt(self, subscription_id: str, ciphertext: bytes) -> str:
        data = bytes(ciphertext)
        return self._cipher.decrypt(data[:12], data[12:], subscription_id.encode()).decode()
