from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import time
from typing import Any

from src.merkle import compute_merkle_root
from src.transaction import Transaction


def _require_strict_int(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(
            f"Field '{field_name}' must be an int (not {type(value).__name__})"
        )
    return value


@dataclass
class Block:

    index: int
    previous_hash: str
    transactions: list[Transaction]
    difficulty: int
    nonce: int = 0
    timestamp: int | float = field(default_factory=lambda: int(time.time()))
    merkle_root: str | None = None
    hash: str = ""

    def __post_init__(self) -> None:
        _require_strict_int(self.index, "index")
        _require_strict_int(self.difficulty, "difficulty")
        _require_strict_int(self.nonce, "nonce")

        if self.index < 0:
            raise ValueError("Field 'index' must be a non-negative integer")
        if self.difficulty < 0:
            raise ValueError("Field 'difficulty' must be a non-negative integer")
        if self.nonce < 0:
            raise ValueError("Field 'nonce' must be a non-negative integer")
        if isinstance(self.timestamp, bool) or not isinstance(self.timestamp, (int, float)):
            raise TypeError(
                f"Field 'timestamp' must be int or float (not {type(self.timestamp).__name__})"
            )
        if self.timestamp < 0:
            raise ValueError("Field 'timestamp' must be non-negative")
        if not isinstance(self.previous_hash, str) or not self.previous_hash:
            raise ValueError("Field 'previous_hash' must be a non-empty string")
        if not isinstance(self.transactions, list):
            raise TypeError("Field 'transactions' must be a list of Transaction objects")
        for tx in self.transactions:
            if not isinstance(tx, Transaction):
                raise TypeError(
                    f"All items in 'transactions' must be Transaction, got {type(tx).__name__}"
                )

        if self.merkle_root is None:
            self.merkle_root = compute_merkle_root(self.transactions)
        elif not isinstance(self.merkle_root, str) or not self.merkle_root:
            raise ValueError("Field 'merkle_root' must be a non-empty string")

        if not isinstance(self.hash, str):
            raise TypeError("Field 'hash' must be a string")
        if self.hash == "":
            self.hash = self.calculate_hash()

    def header_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "timestamp": self.timestamp,
            "previous_hash": self.previous_hash,
            "merkle_root": self.merkle_root,
            "difficulty": self.difficulty,
            "nonce": self.nonce,
        }

    def serialize_header(self) -> str:
        return json.dumps(
            self.header_dict(),
            sort_keys=True,
            separators=(",", ":"),
        )

    def calculate_hash(self) -> str:
        return hashlib.sha256(self.serialize_header().encode("utf-8")).hexdigest()

    def has_valid_merkle_root(self) -> bool:
        return self.merkle_root == compute_merkle_root(self.transactions)

    def has_valid_hash(self) -> bool:
        return self.hash == self.calculate_hash()

    def meets_difficulty(self) -> bool:
        return self.calculate_hash().startswith("0" * self.difficulty)

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "timestamp": self.timestamp,
            "previous_hash": self.previous_hash,
            "merkle_root": self.merkle_root,
            "difficulty": self.difficulty,
            "nonce": self.nonce,
            "hash": self.hash,
            "transactions": [tx.to_dict() for tx in self.transactions],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Block":
        if not isinstance(data, dict):
            raise TypeError("Block data must be a dict")
        required = ("index", "timestamp", "previous_hash", "merkle_root", "difficulty", "nonce", "transactions")
        missing = [key for key in required if key not in data]
        if missing:
            raise ValueError(f"Missing required block fields: {', '.join(missing)}")
        if not isinstance(data["transactions"], list):
            raise TypeError("Field 'transactions' must be a list")

        transactions = [Transaction.from_dict(tx_data) for tx_data in data["transactions"]]
        return cls(
            index=data["index"],
            timestamp=data["timestamp"],
            previous_hash=data["previous_hash"],
            merkle_root=data["merkle_root"],
            difficulty=data["difficulty"],
            nonce=data["nonce"],
            transactions=transactions,
            hash=data.get("hash", ""),
        )
