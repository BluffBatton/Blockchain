from __future__ import annotations

import hashlib
from typing import Sequence, Union

from src.transaction import Transaction

MerkleInput = Union[Transaction, str]


def _hash_pair(left: str, right: str) -> str:
    return hashlib.sha256((left + right).encode("utf-8")).hexdigest()


def compute_merkle_root_from_hashes(hashes: Sequence[str]) -> str:
    if not hashes:
        return hashlib.sha256(b"").hexdigest()

    level: list[str] = []
    for item in hashes:
        if not isinstance(item, str) or not item:
            raise ValueError("All Merkle leaf hashes must be non-empty strings")
        level.append(item)

    while len(level) > 1:
        if len(level) % 2 == 1:
            level.append(level[-1])

        next_level: list[str] = []
        for idx in range(0, len(level), 2):
            next_level.append(_hash_pair(level[idx], level[idx + 1]))
        level = next_level

    return level[0]


def compute_merkle_root(transactions: Sequence[MerkleInput]) -> str:
    if not transactions:
        return hashlib.sha256(b"").hexdigest()

    leaf_hashes: list[str] = []
    for item in transactions:
        if isinstance(item, Transaction):
            leaf_hashes.append(item.tx_hash)
        elif isinstance(item, str):
            leaf_hashes.append(item)
        else:
            raise TypeError(
                f"Merkle tree expects Transaction or str, got {type(item).__name__}"
            )

    return compute_merkle_root_from_hashes(leaf_hashes)
