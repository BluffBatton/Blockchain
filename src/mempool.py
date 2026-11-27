from __future__ import annotations

from typing import AbstractSet, Callable, Iterable, Iterator

from src.transaction import Transaction
from src.wallet import derive_address


def _require_strict_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int (not {type(value).__name__})")
    return value


class Mempool:

    def __init__(self) -> None:
        self._transactions: dict[str, Transaction] = {}

    def __len__(self) -> int:
        return len(self._transactions)

    def __iter__(self) -> Iterator[Transaction]:
        return iter(self._transactions.values())

    def contains(self, tx_hash: str) -> bool:
        return tx_hash in self._transactions

    def get_transaction(self, tx_hash: str) -> Transaction | None:
        return self._transactions.get(tx_hash)

    def get_all_transactions(self) -> list[Transaction]:
        return list(self._transactions.values())

    def get_pending_for_sender(self, sender: str) -> list[Transaction]:
        return [tx for tx in self._transactions.values() if tx.sender == sender]

    def get_pending_spend(self, sender: str) -> int:
        total = 0
        for tx in self._transactions.values():
            if tx.sender == sender:
                total += tx.amount + tx.fee
        return total

    def get_next_nonce(self, sender: str, confirmed_nonce: int) -> int:
        _require_strict_int(confirmed_nonce, "confirmed_nonce")
        if confirmed_nonce < 0:
            raise ValueError("confirmed_nonce must be a non-negative integer")

        pending_nonces = {
            tx.nonce for tx in self._transactions.values() if tx.sender == sender
        }
        expected = confirmed_nonce
        while expected in pending_nonces:
            expected += 1
        return expected

    def add_transaction(
        self,
        tx: Transaction,
        *,
        get_balance: Callable[[str], int],
        get_nonce: Callable[[str], int],
        is_tx_in_chain: Callable[[str], bool] | None = None,
        confirmed_tx_hashes: AbstractSet[str] | None = None,
    ) -> tuple[bool, str]:
        if not isinstance(tx, Transaction):
            return False, "Invalid transaction object"

        if tx.is_coinbase:
            return False, "Coinbase transactions cannot be added to the mempool"

        if not tx.verify_signature():
            try:
                if derive_address(tx.sender_pubkey) != tx.sender:
                    return (
                        False,
                        "Invalid signature: sender_pubkey does not match sender address",
                    )
            except ValueError:
                return (
                    False,
                    "Invalid signature: malformed sender_pubkey",
                )
            return False, "Invalid digital signature"

        tx_hash = tx.tx_hash
        if tx_hash in self._transactions:
            return False, f"Duplicate transaction: {tx_hash} is already in the mempool"

        in_confirmed_chain = False
        if confirmed_tx_hashes is not None and tx_hash in confirmed_tx_hashes:
            in_confirmed_chain = True
        elif is_tx_in_chain is not None and is_tx_in_chain(tx_hash):
            in_confirmed_chain = True

        if in_confirmed_chain:
            return (
                False,
                f"Duplicate transaction: {tx_hash} is already confirmed in the blockchain",
            )

        confirmed_balance = _require_strict_int(
            get_balance(tx.sender),
            "confirmed_balance",
        )
        pending_spend = self.get_pending_spend(tx.sender)
        available_balance = confirmed_balance - pending_spend
        required = tx.amount + tx.fee

        if available_balance < required:
            return (
                False,
                (
                    f"Insufficient balance: available {available_balance} "
                    f"(confirmed {confirmed_balance}, pending {pending_spend}), "
                    f"required {required}"
                ),
            )

        confirmed_nonce = _require_strict_int(
            get_nonce(tx.sender),
            "confirmed_nonce",
        )
        expected_nonce = self.get_next_nonce(tx.sender, confirmed_nonce)
        if tx.nonce != expected_nonce:
            return (
                False,
                f"Invalid nonce: expected {expected_nonce}, got {tx.nonce}",
            )

        self._transactions[tx_hash] = tx
        return True, "Transaction accepted"

    def remove_transaction(self, tx_hash: str) -> Transaction | None:
        return self._transactions.pop(tx_hash, None)

    def remove_transactions(self, tx_hashes: Iterable[str]) -> int:
        removed = 0
        for tx_hash in tx_hashes:
            if tx_hash in self._transactions:
                del self._transactions[tx_hash]
                removed += 1
        return removed

    def clear(self) -> None:
        self._transactions.clear()
