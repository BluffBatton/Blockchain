from __future__ import annotations

import json
from pathlib import Path
import time
from typing import Any

from src.block import Block
from src.mempool import Mempool
from src.merkle import compute_merkle_root
from src.transaction import Transaction

GENESIS_TIMESTAMP = 1700000000
GENESIS_PREVIOUS_HASH = "0" * 64

DEFAULT_DIFFICULTY = 2
DEFAULT_MINING_REWARD = 50
DEFAULT_ADJUSTMENT_INTERVAL = 5
DEFAULT_TARGET_BLOCK_TIME = 5
DEFAULT_MAX_TX_PER_BLOCK = 10
DEFAULT_MIN_DIFFICULTY = 1
DEFAULT_MAX_DIFFICULTY = 8


def _require_strict_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int (not {type(value).__name__})")
    return value


def create_genesis_block() -> Block:
    return Block(
        index=0,
        timestamp=GENESIS_TIMESTAMP,
        previous_hash=GENESIS_PREVIOUS_HASH,
        transactions=[],
        difficulty=0,
        nonce=0,
    )


def proof_of_work(block: Block) -> Block:
    target_prefix = "0" * block.difficulty
    while True:
        candidate_hash = block.calculate_hash()
        if candidate_hash.startswith(target_prefix):
            block.hash = candidate_hash
            return block
        block.nonce += 1


class Blockchain:

    def __init__(
        self,
        *,
        difficulty: int = DEFAULT_DIFFICULTY,
        mining_reward: int = DEFAULT_MINING_REWARD,
        adjustment_interval: int = DEFAULT_ADJUSTMENT_INTERVAL,
        target_block_time: int | float = DEFAULT_TARGET_BLOCK_TIME,
        max_tx_per_block: int = DEFAULT_MAX_TX_PER_BLOCK,
        min_difficulty: int | None = None,
        max_difficulty: int = DEFAULT_MAX_DIFFICULTY,
        storage_path: str | Path | None = None,
    ) -> None:
        _require_strict_int(difficulty, "difficulty")
        _require_strict_int(mining_reward, "mining_reward")
        _require_strict_int(adjustment_interval, "adjustment_interval")
        _require_strict_int(max_tx_per_block, "max_tx_per_block")
        _require_strict_int(max_difficulty, "max_difficulty")

        if difficulty < 0:
            raise ValueError("difficulty must be a non-negative integer")
        if mining_reward <= 0:
            raise ValueError("mining_reward must be a positive integer")
        if adjustment_interval < 2:
            raise ValueError("adjustment_interval must be an integer >= 2")
        if isinstance(target_block_time, bool) or not isinstance(
            target_block_time, (int, float)
        ):
            raise TypeError("target_block_time must be an int or float")
        if target_block_time <= 0:
            raise ValueError("target_block_time must be positive")
        if max_tx_per_block < 0:
            raise ValueError("max_tx_per_block must be a non-negative integer")

        resolved_min_difficulty = (
            min(DEFAULT_MIN_DIFFICULTY, difficulty)
            if min_difficulty is None
            else _require_strict_int(min_difficulty, "min_difficulty")
        )
        if resolved_min_difficulty < 0:
            raise ValueError("min_difficulty must be a non-negative integer")
        if max_difficulty < max(resolved_min_difficulty, difficulty):
            raise ValueError("max_difficulty must be >= difficulty and min_difficulty")

        self.initial_difficulty = difficulty
        self.mining_reward = mining_reward
        self.adjustment_interval = adjustment_interval
        self.target_block_time = target_block_time
        self.max_tx_per_block = max_tx_per_block
        self.min_difficulty = resolved_min_difficulty
        self.max_difficulty = max_difficulty
        self.storage_path: Path | None = (
            Path(storage_path) if storage_path is not None else None
        )

        self.mempool = Mempool()
        self.chain: list[Block] = [create_genesis_block()]

        if self.storage_path is not None and self.storage_path.exists():
            self._load_chain_from_path(self.storage_path)

    @property
    def last_block(self) -> Block:
        return self.chain[-1]

    @property
    def current_difficulty(self) -> int:
        return self.get_next_difficulty()

    def get_next_difficulty(self, chain: list[Block] | None = None) -> int:
        target_chain = self.chain if chain is None else chain
        next_index = len(target_chain)

        if next_index <= 1:
            return self.initial_difficulty

        prev_difficulty = target_chain[-1].difficulty
        k = self.adjustment_interval

        if next_index > k and (next_index - 1) % k == 0:
            last_idx = next_index - 1
            start_idx = max(1, last_idx - k)
            intervals = last_idx - start_idx
            if intervals > 0:
                actual_time = (
                    target_chain[last_idx].timestamp - target_chain[start_idx].timestamp
                )
                expected_time = intervals * self.target_block_time
                if actual_time < expected_time / 2:
                    return min(prev_difficulty + 1, self.max_difficulty)
                if actual_time > expected_time * 2:
                    return max(prev_difficulty - 1, self.min_difficulty)

        return prev_difficulty

    def get_balance(self, address: str, chain: list[Block] | None = None) -> int:
        target_chain = self.chain if chain is None else chain
        balance = 0
        for block in target_chain:
            for tx in block.transactions:
                if tx.recipient == address:
                    balance += tx.amount
                if not tx.is_coinbase and tx.sender == address:
                    balance -= tx.amount + tx.fee
        return balance

    def get_nonce(self, address: str, chain: list[Block] | None = None) -> int:
        target_chain = self.chain if chain is None else chain
        nonce = 0
        for block in target_chain:
            for tx in block.transactions:
                if not tx.is_coinbase and tx.sender == address:
                    nonce += 1
        return nonce

    def get_confirmed_tx_hashes(self, chain: list[Block] | None = None) -> set[str]:
        target_chain = self.chain if chain is None else chain
        return {
            tx.tx_hash
            for block in target_chain
            for tx in block.transactions
        }

    def has_transaction(self, tx_hash: str, chain: list[Block] | None = None) -> bool:
        target_chain = self.chain if chain is None else chain
        for block in target_chain:
            for tx in block.transactions:
                if tx.tx_hash == tx_hash:
                    return True
        return False

    def calculate_cumulative_work(self, chain: list[Block] | None = None) -> int:
        target_chain = self.chain if chain is None else chain
        return sum(16 ** block.difficulty for block in target_chain)

    def add_transaction(self, tx: Transaction) -> tuple[bool, str]:
        return self.mempool.add_transaction(
            tx,
            get_balance=self.get_balance,
            get_nonce=self.get_nonce,
            is_tx_in_chain=self.has_transaction,
        )

    def select_transactions_for_block(
        self,
        max_tx: int | None = None,
    ) -> list[Transaction]:
        limit = self.max_tx_per_block if max_tx is None else _require_strict_int(max_tx, "max_tx")
        if limit <= 0:
            return []

        pending = self.mempool.get_all_transactions()
        if not pending:
            return []

        by_sender: dict[str, dict[int, tuple[int, Transaction]]] = {}
        for order_idx, tx in enumerate(pending):
            by_sender.setdefault(tx.sender, {})[tx.nonce] = (order_idx, tx)

        next_nonce: dict[str, int] = {
            sender: self.get_nonce(sender) for sender in by_sender
        }
        running_balances: dict[str, int] = {}

        def _bal(addr: str) -> int:
            if addr not in running_balances:
                running_balances[addr] = self.get_balance(addr)
            return running_balances[addr]

        selected: list[Transaction] = []
        while len(selected) < limit:
            best_candidate: tuple[int, int, Transaction] | None = None
            for sender, sender_txs in by_sender.items():
                expected = next_nonce[sender]
                entry = sender_txs.get(expected)
                if entry is None:
                    continue
                order_idx, tx = entry
                if _bal(sender) < tx.amount + tx.fee:
                    continue
                if best_candidate is None or (
                    tx.fee > best_candidate[0]
                    or (tx.fee == best_candidate[0] and order_idx < best_candidate[1])
                ):
                    best_candidate = (tx.fee, order_idx, tx)

            if best_candidate is None:
                break

            _, _, chosen = best_candidate
            selected.append(chosen)
            running_balances[chosen.sender] = _bal(chosen.sender) - (
                chosen.amount + chosen.fee
            )
            running_balances[chosen.recipient] = _bal(chosen.recipient) + chosen.amount
            next_nonce[chosen.sender] += 1

        return selected

    def mine_block(
        self,
        miner_address: str,
        *,
        timestamp: int | float | None = None,
        difficulty: int | None = None,
    ) -> Block:
        if not isinstance(miner_address, str) or not miner_address:
            raise ValueError("miner_address must be a non-empty string")

        selected_txs = self.select_transactions_for_block()
        total_fees = sum(tx.fee for tx in selected_txs)
        new_index = len(self.chain)

        coinbase_tx = Transaction.create_coinbase(
            recipient=miner_address,
            amount=self.mining_reward + total_fees,
            nonce=new_index,
        )

        block_difficulty = (
            self.get_next_difficulty()
            if difficulty is None
            else _require_strict_int(difficulty, "difficulty")
        )
        block_timestamp = int(time.time()) if timestamp is None else timestamp

        block = Block(
            index=new_index,
            timestamp=block_timestamp,
            previous_hash=self.last_block.hash,
            transactions=[coinbase_tx, *selected_txs],
            difficulty=block_difficulty,
            nonce=0,
        )
        proof_of_work(block)

        self.chain.append(block)
        self.mempool.remove_transactions(tx.tx_hash for tx in selected_txs)

        if self.storage_path is not None:
            self.save_to_file(self.storage_path)

        return block

    def add_block(self, block: Block) -> tuple[bool, str]:
        if not isinstance(block, Block):
            return False, "Invalid block object"

        if block.hash == self.last_block.hash:
            return False, "Block already exists at chain tip"

        if block.index != self.last_block.index + 1:
            return (
                False,
                f"Block index mismatch: expected {self.last_block.index + 1}, got {block.index}",
            )

        if block.previous_hash != self.last_block.hash:
            return False, "Block previous_hash does not match current tip"

        valid, reason = self.validate_chain(self.chain + [block])
        if not valid:
            return False, f"Invalid block: {reason}"

        self.chain.append(block)
        self.mempool.remove_transactions(tx.tx_hash for tx in block.transactions)

        if self.storage_path is not None:
            self.save_to_file(self.storage_path)

        return True, "Block accepted"

    def replace_chain(
        self,
        candidate_chain: list[Block],
    ) -> tuple[bool, str, list[Transaction]]:
        valid, reason = self.validate_chain(candidate_chain)
        if not valid:
            return False, f"Candidate chain is invalid: {reason}", []

        current_work = self.calculate_cumulative_work(self.chain)
        candidate_work = self.calculate_cumulative_work(candidate_chain)
        if candidate_work <= current_work:
            return (
                False,
                (
                    f"Candidate chain work ({candidate_work}) does not exceed "
                    f"current work ({current_work})"
                ),
                [],
            )

        common_len = 0
        min_len = min(len(self.chain), len(candidate_chain))
        while (
            common_len < min_len
            and self.chain[common_len].hash == candidate_chain[common_len].hash
        ):
            common_len += 1

        discarded_txs: list[Transaction] = []
        for discarded_block in self.chain[common_len:]:
            for tx in discarded_block.transactions:
                if not tx.is_coinbase:
                    discarded_txs.append(tx)

        existing_mempool_txs = self.mempool.get_all_transactions()

        self.chain = list(candidate_chain)
        new_confirmed_hashes = self.get_confirmed_tx_hashes(self.chain)

        self.mempool.clear()
        discarded_hashes = {tx.tx_hash for tx in discarded_txs}
        candidates_by_hash: dict[str, Transaction] = {}
        for tx in (*discarded_txs, *existing_mempool_txs):
            if tx.is_coinbase:
                continue
            if tx.tx_hash in new_confirmed_hashes:
                continue
            candidates_by_hash.setdefault(tx.tx_hash, tx)

        ordered_candidates = sorted(
            candidates_by_hash.values(),
            key=lambda t: (t.sender, t.nonce, t.tx_hash),
        )

        returned_from_fork: list[Transaction] = []
        for tx in ordered_candidates:
            accepted, _ = self.add_transaction(tx)
            if accepted and tx.tx_hash in discarded_hashes:
                returned_from_fork.append(tx)

        if self.storage_path is not None:
            self.save_to_file(self.storage_path)

        return (
            True,
            f"Chain replaced (cumulative work {current_work} -> {candidate_work})",
            returned_from_fork,
        )

    def validate_chain(self, chain: list[Block] | None = None) -> tuple[bool, str]:
        target_chain = self.chain if chain is None else chain
        if not target_chain:
            return False, "Chain is empty"

        expected_genesis = create_genesis_block()
        genesis = target_chain[0]
        if not isinstance(genesis, Block):
            return False, "Genesis block is not a Block instance"
        if not genesis.has_valid_hash():
            return False, "Genesis block hash is invalid"
        if not genesis.has_valid_merkle_root():
            return False, "Genesis block merkle_root is invalid"
        if genesis.to_dict() != expected_genesis.to_dict():
            return False, "Genesis block does not match expected fixed genesis block"

        balances: dict[str, int] = {}
        nonces: dict[str, int] = {}
        seen_tx_hashes: set[str] = set()

        for idx in range(1, len(target_chain)):
            block = target_chain[idx]
            prev_block = target_chain[idx - 1]

            if not isinstance(block, Block):
                return False, f"Block at position {idx} is not a Block instance"

            if block.index != idx:
                return (
                    False,
                    f"Invalid block index at position {idx}: expected {idx}, got {block.index}",
                )

            if block.previous_hash != prev_block.hash:
                return (
                    False,
                    f"Broken chain link at block {idx}: previous_hash does not match block {idx - 1} hash",
                )

            recomputed_hash = block.calculate_hash()
            if block.hash != recomputed_hash:
                return (
                    False,
                    f"Invalid block hash at block {idx}: header does not match stored hash",
                )

            if block.difficulty < self.min_difficulty:
                return (
                    False,
                    f"Block {idx} difficulty {block.difficulty} is below minimum {self.min_difficulty}",
                )

            if not recomputed_hash.startswith("0" * block.difficulty):
                return (
                    False,
                    f"Block {idx} hash does not satisfy difficulty {block.difficulty}",
                )

            recomputed_merkle = compute_merkle_root(block.transactions)
            if block.merkle_root != recomputed_merkle:
                return (
                    False,
                    f"Invalid merkle_root at block {idx}: transactions were tampered with",
                )

            if not block.transactions:
                return False, f"Block {idx} has no transactions (missing coinbase)"

            coinbase_tx = block.transactions[0]
            if not coinbase_tx.is_coinbase:
                return False, f"Block {idx} first transaction must be a coinbase transaction"

            if not coinbase_tx.verify_signature():
                return False, f"Block {idx} has malformed coinbase transaction"

            if coinbase_tx.tx_hash in seen_tx_hashes:
                return False, f"Block {idx} contains duplicate coinbase transaction"

            user_txs = block.transactions[1:]
            if len(user_txs) > self.max_tx_per_block:
                return (
                    False,
                    f"Block {idx} exceeds max_tx_per_block ({len(user_txs)} > {self.max_tx_per_block})",
                )

            block_fees = 0
            for tx_idx, tx in enumerate(user_txs, start=1):
                if tx.is_coinbase:
                    return (
                        False,
                        f"Block {idx} contains an extra coinbase transaction at position {tx_idx}",
                    )

                if not tx.verify_signature():
                    return (
                        False,
                        f"Block {idx} transaction {tx_idx} has an invalid signature or sender_pubkey mismatch",
                    )

                tx_hash = tx.tx_hash
                if tx_hash in seen_tx_hashes:
                    return (
                        False,
                        f"Block {idx} transaction {tx_idx} is a duplicate transaction",
                    )

                expected_nonce = nonces.get(tx.sender, 0)
                if tx.nonce != expected_nonce:
                    return (
                        False,
                        (
                            f"Block {idx} transaction {tx_idx} has invalid nonce for {tx.sender}: "
                            f"expected {expected_nonce}, got {tx.nonce}"
                        ),
                    )

                sender_balance = balances.get(tx.sender, 0)
                total_cost = tx.amount + tx.fee
                if sender_balance < total_cost:
                    return (
                        False,
                        (
                            f"Block {idx} transaction {tx_idx} overspends balance for {tx.sender}: "
                            f"balance {sender_balance}, required {total_cost}"
                        ),
                    )

                balances[tx.sender] = sender_balance - total_cost
                balances[tx.recipient] = balances.get(tx.recipient, 0) + tx.amount
                nonces[tx.sender] = expected_nonce + 1
                seen_tx_hashes.add(tx_hash)
                block_fees += tx.fee

            max_allowed_reward = self.mining_reward + block_fees
            if coinbase_tx.amount > max_allowed_reward:
                return (
                    False,
                    (
                        f"Block {idx} coinbase reward {coinbase_tx.amount} exceeds "
                        f"maximum allowed {max_allowed_reward}"
                    ),
                )

            balances[coinbase_tx.recipient] = (
                balances.get(coinbase_tx.recipient, 0) + coinbase_tx.amount
            )
            seen_tx_hashes.add(coinbase_tx.tx_hash)

        return True, "Chain is valid"

    def is_chain_valid(self, chain: list[Block] | None = None) -> bool:
        valid, _ = self.validate_chain(chain)
        return valid

    def to_dict(self) -> dict[str, Any]:
        return {
            "config": {
                "initial_difficulty": self.initial_difficulty,
                "mining_reward": self.mining_reward,
                "adjustment_interval": self.adjustment_interval,
                "target_block_time": self.target_block_time,
                "max_tx_per_block": self.max_tx_per_block,
                "min_difficulty": self.min_difficulty,
                "max_difficulty": self.max_difficulty,
            },
            "chain": [block.to_dict() for block in self.chain],
        }

    def save_to_file(self, filepath: str | Path | None = None) -> Path:
        target = Path(filepath) if filepath is not None else self.storage_path
        if target is None:
            raise ValueError("No storage filepath specified")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(self.to_dict(), indent=2, sort_keys=True),
            encoding="utf-8",
        )
        return target

    def _load_chain_from_path(self, filepath: Path) -> None:
        raw = json.loads(filepath.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or "chain" not in raw:
            raise ValueError("Invalid blockchain JSON file format")
        loaded_chain = [Block.from_dict(b) for b in raw["chain"]]
        valid, reason = self.validate_chain(loaded_chain)
        if not valid:
            raise ValueError(f"Loaded blockchain is invalid: {reason}")
        self.chain = loaded_chain

    @classmethod
    def load_from_file(cls, filepath: str | Path) -> "Blockchain":
        path = Path(filepath)
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or "chain" not in raw:
            raise ValueError("Invalid blockchain JSON file format")

        config = raw.get("config", {})
        bc = cls(
            difficulty=config.get("initial_difficulty", DEFAULT_DIFFICULTY),
            mining_reward=config.get("mining_reward", DEFAULT_MINING_REWARD),
            adjustment_interval=config.get(
                "adjustment_interval", DEFAULT_ADJUSTMENT_INTERVAL
            ),
            target_block_time=config.get(
                "target_block_time", DEFAULT_TARGET_BLOCK_TIME
            ),
            max_tx_per_block=config.get("max_tx_per_block", DEFAULT_MAX_TX_PER_BLOCK),
            min_difficulty=config.get("min_difficulty"),
            max_difficulty=config.get("max_difficulty", DEFAULT_MAX_DIFFICULTY),
            storage_path=None,
        )
        bc.storage_path = path
        loaded_chain = [Block.from_dict(b) for b in raw["chain"]]
        valid, reason = bc.validate_chain(loaded_chain)
        if not valid:
            raise ValueError(f"Loaded blockchain is invalid: {reason}")
        bc.chain = loaded_chain
        return bc
