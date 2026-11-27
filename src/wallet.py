from __future__ import annotations

import hashlib
from typing import Union

from ecdsa import BadSignatureError, SECP256k1, SigningKey, VerifyingKey
from ecdsa.keys import MalformedPointError

DataInput = Union[bytes, str]


def _to_bytes(data: DataInput) -> bytes:
    if isinstance(data, bytes):
        return data
    if isinstance(data, str):
        return data.encode("utf-8")
    raise TypeError(f"Expected bytes or str, got {type(data).__name__}")


def derive_address(public_key_hex: str) -> str:
    if not isinstance(public_key_hex, str) or not public_key_hex:
        raise ValueError("public_key_hex must be a non-empty hex string")
    try:
        pubkey_bytes = bytes.fromhex(public_key_hex)
    except ValueError as exc:
        raise ValueError("public_key_hex is not valid hexadecimal") from exc
    if len(pubkey_bytes) != 64:
        raise ValueError(
            f"Invalid secp256k1 public key length: expected 64 bytes, got {len(pubkey_bytes)}"
        )
    return hashlib.sha256(pubkey_bytes).hexdigest()


def sign_data(private_key_hex: str, data: DataInput) -> str:
    if not isinstance(private_key_hex, str) or not private_key_hex:
        raise ValueError("private_key_hex must be a non-empty hex string")
    priv_bytes = bytes.fromhex(private_key_hex)
    if len(priv_bytes) != 32:
        raise ValueError(
            f"Invalid secp256k1 private key length: expected 32 bytes, got {len(priv_bytes)}"
        )
    signing_key = SigningKey.from_string(priv_bytes, curve=SECP256k1)
    signature_bytes = signing_key.sign_deterministic(
        _to_bytes(data),
        hashfunc=hashlib.sha256,
    )
    return signature_bytes.hex()


def verify_signature(public_key_hex: str, data: DataInput, signature_hex: str) -> bool:
    if (
        not isinstance(public_key_hex, str)
        or not isinstance(signature_hex, str)
        or not public_key_hex
        or not signature_hex
    ):
        return False
    try:
        pubkey_bytes = bytes.fromhex(public_key_hex)
        if len(pubkey_bytes) != 64:
            return False
        signature_bytes = bytes.fromhex(signature_hex)
        verifying_key = VerifyingKey.from_string(pubkey_bytes, curve=SECP256k1)
        return bool(
            verifying_key.verify(
                signature_bytes,
                _to_bytes(data),
                hashfunc=hashlib.sha256,
            )
        )
    except (BadSignatureError, MalformedPointError, ValueError, TypeError):
        return False


class Wallet:

    def __init__(self, private_key_hex: str | None = None) -> None:
        if private_key_hex is None:
            self._signing_key = SigningKey.generate(curve=SECP256k1)
        else:
            if not isinstance(private_key_hex, str) or not private_key_hex:
                raise ValueError("private_key_hex must be a non-empty hex string")
            priv_bytes = bytes.fromhex(private_key_hex)
            if len(priv_bytes) != 32:
                raise ValueError(
                    f"Invalid secp256k1 private key length: expected 32 bytes, got {len(priv_bytes)}"
                )
            self._signing_key = SigningKey.from_string(priv_bytes, curve=SECP256k1)

        self._verifying_key = self._signing_key.get_verifying_key()
        self._private_key_hex = self._signing_key.to_string().hex()
        self._public_key_hex = self._verifying_key.to_string().hex()
        self._address = derive_address(self._public_key_hex)

    @classmethod
    def generate(cls) -> "Wallet":
        return cls()

    @classmethod
    def from_private_key(cls, private_key_hex: str) -> "Wallet":
        return cls(private_key_hex=private_key_hex)

    @property
    def private_key(self) -> str:
        return self._private_key_hex

    @property
    def public_key(self) -> str:
        return self._public_key_hex

    @property
    def address(self) -> str:
        return self._address

    def sign(self, data: DataInput) -> str:
        return sign_data(self._private_key_hex, data)

    @staticmethod
    def verify(public_key_hex: str, data: DataInput, signature_hex: str) -> bool:
        return verify_signature(public_key_hex, data, signature_hex)

    def to_dict(self) -> dict[str, str]:
        return {
            "address": self._address,
            "public_key": self._public_key_hex,
            "private_key": self._private_key_hex,
        }
