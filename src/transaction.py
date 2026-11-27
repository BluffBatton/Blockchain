from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from typing import Any

from src.wallet import Wallet, derive_address, verify_signature

COINBASE_SENDER = "COINBASE"


def _require_strict_int(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(
            f"Field '{field_name}' must be an int (not {type(value).__name__})"
        )
    return value


@dataclass
class Transaction:

    sender: str
    sender_pubkey: str
    recipient: str
    amount: int
    fee: int
    nonce: int
    signature: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.sender, str) or not self.sender:
            raise ValueError("Field 'sender' must be a non-empty string")
        if not isinstance(self.sender_pubkey, str):
            raise TypeError("Field 'sender_pubkey' must be a string")
        if not isinstance(self.recipient, str) or not self.recipient:
            raise ValueError("Field 'recipient' must be a non-empty string")
        if not isinstance(self.signature, str):
            raise TypeError("Field 'signature' must be a string")

        _require_strict_int(self.amount, "amount")
        _require_strict_int(self.fee, "fee")
        _require_strict_int(self.nonce, "nonce")

        if self.amount <= 0:
            raise ValueError("Field 'amount' must be a positive integer")
        if self.fee < 0:
            raise ValueError("Field 'fee' must be a non-negative integer")
        if self.nonce < 0:
            raise ValueError("Field 'nonce' must be a non-negative integer")

        if self.is_coinbase:
            if self.sender_pubkey != "":
                raise ValueError("Coinbase transaction must have empty 'sender_pubkey'")
            if self.fee != 0:
                raise ValueError("Coinbase transaction must have fee == 0")

    @property
    def is_coinbase(self) -> bool:
        return self.sender == COINBASE_SENDER

    def payload_dict(self) -> dict[str, Any]:
        return {
            "sender": self.sender,
            "sender_pubkey": self.sender_pubkey,
            "recipient": self.recipient,
            "amount": self.amount,
            "fee": self.fee,
            "nonce": self.nonce,
        }

    def serialize_payload(self) -> str:
        return json.dumps(
            self.payload_dict(),
            sort_keys=True,
            separators=(",", ":"),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "sender": self.sender,
            "sender_pubkey": self.sender_pubkey,
            "recipient": self.recipient,
            "amount": self.amount,
            "fee": self.fee,
            "nonce": self.nonce,
            "signature": self.signature,
        }

    def serialize(self) -> str:
        return json.dumps(
            self.to_dict(),
            sort_keys=True,
            separators=(",", ":"),
        )

    def calculate_hash(self) -> str:
        return hashlib.sha256(self.serialize().encode("utf-8")).hexdigest()

    @property
    def tx_hash(self) -> str:
        return self.calculate_hash()

    def sign(self, wallet: Wallet) -> str:
        if self.is_coinbase:
            raise ValueError("Coinbase transactions cannot be signed")
        if wallet.address != self.sender or wallet.public_key != self.sender_pubkey:
            raise ValueError(
                "Wallet credentials do not match transaction sender/sender_pubkey"
            )
        self.signature = wallet.sign(self.serialize_payload())
        return self.signature

    def verify_signature(self) -> bool:
        try:
            _require_strict_int(self.amount, "amount")
            _require_strict_int(self.fee, "fee")
            _require_strict_int(self.nonce, "nonce")
        except TypeError:
            return False

        if (
            not isinstance(self.sender, str)
            or not self.sender
            or not isinstance(self.sender_pubkey, str)
            or not isinstance(self.recipient, str)
            or not self.recipient
            or not isinstance(self.signature, str)
        ):
            return False

        if self.amount <= 0 or self.fee < 0 or self.nonce < 0:
            return False

        if self.is_coinbase:
            return (
                self.sender_pubkey == ""
                and self.fee == 0
                and self.signature == ""
            )

        if not self.sender_pubkey or not self.signature:
            return False

        try:
            derived_sender = derive_address(self.sender_pubkey)
        except ValueError:
            return False

        if derived_sender != self.sender:
            return False

        return verify_signature(
            self.sender_pubkey,
            self.serialize_payload(),
            self.signature,
        )

    @classmethod
    def create_coinbase(
        cls,
        recipient: str,
        amount: int,
        nonce: int = 0,
    ) -> "Transaction":
        return cls(
            sender=COINBASE_SENDER,
            sender_pubkey="",
            recipient=recipient,
            amount=amount,
            fee=0,
            nonce=nonce,
            signature="",
        )

    @classmethod
    def create_signed(
        cls,
        wallet: Wallet,
        recipient: str,
        amount: int,
        fee: int,
        nonce: int,
    ) -> "Transaction":
        tx = cls(
            sender=wallet.address,
            sender_pubkey=wallet.public_key,
            recipient=recipient,
            amount=amount,
            fee=fee,
            nonce=nonce,
        )
        tx.sign(wallet)
        return tx

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Transaction":
        if not isinstance(data, dict):
            raise TypeError("Transaction data must be a dict")
        required = ("sender", "sender_pubkey", "recipient", "amount", "fee", "nonce")
        missing = [key for key in required if key not in data]
        if missing:
            raise ValueError(f"Missing required transaction fields: {', '.join(missing)}")
        return cls(
            sender=data["sender"],
            sender_pubkey=data["sender_pubkey"],
            recipient=data["recipient"],
            amount=data["amount"],
            fee=data["fee"],
            nonce=data["nonce"],
            signature=data.get("signature", ""),
        )
