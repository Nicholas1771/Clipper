"""Authenticated encryption for per-account platform tokens."""
from __future__ import annotations

import base64
import os
import threading

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

SSM_REGION = "us-east-2"
KEY_PARAMETER = "/clipper/prod/shared/credential-encryption-key"
PREFIX = "v1:"
_key: bytes | None = None
_key_lock = threading.Lock()


def _encryption_key() -> bytes:
    global _key
    with _key_lock:
        if _key is not None:
            return _key
        import boto3

        encoded = boto3.client("ssm", region_name=SSM_REGION).get_parameter(
            Name=KEY_PARAMETER, WithDecryption=True,
        )["Parameter"]["Value"]
        try:
            value = base64.urlsafe_b64decode(encoded.encode() + b"=" * (-len(encoded) % 4))
        except (ValueError, UnicodeEncodeError) as error:
            raise RuntimeError("The SSM credential encryption key is not valid base64.") from error
        if len(value) != 32:
            raise RuntimeError("The SSM credential encryption key must be 32 bytes.")
        _key = value
        return value


def _aad(account_id: str, column: str) -> bytes:
    return f"clipper:{account_id}:{column}".encode()


def encrypt_token(account_id: str, column: str, plaintext: str) -> str:
    nonce = os.urandom(12)
    encrypted = AESGCM(_encryption_key()).encrypt(nonce, plaintext.encode(), _aad(account_id, column))
    return PREFIX + base64.urlsafe_b64encode(nonce + encrypted).decode().rstrip("=")


def decrypt_token(account_id: str, column: str, encrypted: str) -> str:
    if not encrypted.startswith(PREFIX):
        raise RuntimeError(f"{column} is not stored as encrypted credential data.")
    encoded = encrypted[len(PREFIX):]
    try:
        packed = base64.urlsafe_b64decode(encoded.encode() + b"=" * (-len(encoded) % 4))
        if len(packed) <= 28:
            raise ValueError("ciphertext is too short")
        plaintext = AESGCM(_encryption_key()).decrypt(
            packed[:12], packed[12:], _aad(account_id, column),
        )
        return plaintext.decode()
    except Exception as error:
        raise RuntimeError(f"Could not decrypt {column} for account {account_id}.") from error
