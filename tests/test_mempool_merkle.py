from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path

import pytest

from src.block import Block
from src.mempool import Mempool
from src.merkle import compute_merkle_root, compute_merkle_root_from_hashes
from src.transaction import Transaction
from src.wallet import Wallet


def _sha256_pair(left: str, right: str) -> str:
    return hashlib.sha256((left + right).encode("utf-8")).hexdigest()


def _make_signed_txs(count: int) -> list[Transaction]:
    sender = Wallet.generate()
    recipient = Wallet.generate()
    return [
        Transaction.create_signed(
            wallet=sender,
            recipient=recipient.address,
            amount=10 + idx,
            fee=1,
            nonce=idx,
        )
        for idx in range(count)
    ]


class TestMerkleTree:
    def test_merkle_root_empty_and_single_transaction(self) -> None:
        assert compute_merkle_root([]) == hashlib.sha256(b"").hexdigest()

        txs = _make_signed_txs(1)
        assert compute_merkle_root(txs) == txs[0].tx_hash

    def test_merkle_root_even_number_of_transactions(self) -> None:
        txs_2 = _make_signed_txs(2)
        expected_2 = _sha256_pair(txs_2[0].tx_hash, txs_2[1].tx_hash)
        assert compute_merkle_root(txs_2) == expected_2

        txs_4 = _make_signed_txs(4)
        h01 = _sha256_pair(txs_4[0].tx_hash, txs_4[1].tx_hash)
        h23 = _sha256_pair(txs_4[2].tx_hash, txs_4[3].tx_hash)
        expected_4 = _sha256_pair(h01, h23)
        assert compute_merkle_root(txs_4) == expected_4

    def test_merkle_root_odd_number_of_transactions_duplicates_last_at_every_odd_level(
        self,
    ) -> None:
        txs_3 = _make_signed_txs(3)
        h0, h1, h2 = [tx.tx_hash for tx in txs_3]
        l1_0 = _sha256_pair(h0, h1)
        l1_1 = _sha256_pair(h2, h2)
        expected_3 = _sha256_pair(l1_0, l1_1)
        assert compute_merkle_root(txs_3) == expected_3

        txs_5 = _make_signed_txs(5)
        hashes = [tx.tx_hash for tx in txs_5]
        n0 = _sha256_pair(hashes[0], hashes[1])
        n1 = _sha256_pair(hashes[2], hashes[3])
        n2 = _sha256_pair(hashes[4], hashes[4])
        m0 = _sha256_pair(n0, n1)
        m1 = _sha256_pair(n2, n2)
        expected_5 = _sha256_pair(m0, m1)
        assert compute_merkle_root(txs_5) == expected_5
        assert compute_merkle_root_from_hashes(hashes) == expected_5

    def test_merkle_root_changes_on_any_tx_modification(self) -> None:
        txs = _make_signed_txs(3)
        root_before = compute_merkle_root(txs)

        modified_txs = list(txs)
        modified_txs[1] = Transaction.from_dict({**txs[1].to_dict(), "amount": 9999})
        root_after = compute_merkle_root(modified_txs)

        assert root_before != root_after


class TestBlock:
    def test_block_header_deterministic_hash_and_serialization(self) -> None:
        txs = _make_signed_txs(2)
        block = Block(
            index=1,
            timestamp=1700000000,
            previous_hash="0" * 64,
            transactions=txs,
            difficulty=2,
            nonce=42,
        )

        expected_merkle = compute_merkle_root(txs)
        assert block.merkle_root == expected_merkle

        expected_header_json = json.dumps(
            {
                "difficulty": 2,
                "index": 1,
                "merkle_root": expected_merkle,
                "nonce": 42,
                "previous_hash": "0" * 64,
                "timestamp": 1700000000,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        assert block.serialize_header() == expected_header_json
        assert " " not in block.serialize_header()

        expected_hash = hashlib.sha256(expected_header_json.encode("utf-8")).hexdigest()
        assert block.calculate_hash() == expected_hash
        assert block.hash == expected_hash
        assert block.has_valid_hash() is True
        assert block.has_valid_merkle_root() is True

        restored = Block.from_dict(block.to_dict())
        assert restored.hash == block.hash
        assert restored.merkle_root == block.merkle_root
        assert restored.has_valid_hash() is True
        assert restored.has_valid_merkle_root() is True

    def test_block_detects_tampering_in_body_and_header(self) -> None:
        txs = _make_signed_txs(2)
        block = Block(
            index=1,
            timestamp=1700000000,
            previous_hash="a" * 64,
            transactions=txs,
            difficulty=0,
            nonce=0,
        )
        assert block.has_valid_merkle_root() is True
        assert block.has_valid_hash() is True
        assert block.meets_difficulty() is True

        block.transactions[0].amount += 1
        assert block.has_valid_merkle_root() is False

        block.nonce = 999
        assert block.has_valid_hash() is False


class TestMempool:
    def test_mempool_accepts_valid_sequential_transactions(self) -> None:
        alice = Wallet.generate()
        bob = Wallet.generate()
        balances = {alice.address: 100}
        nonces = {alice.address: 0}

        mempool = Mempool()
        tx0 = Transaction.create_signed(alice, bob.address, amount=40, fee=5, nonce=0)
        tx1 = Transaction.create_signed(alice, bob.address, amount=50, fee=5, nonce=1)

        ok0, msg0 = mempool.add_transaction(
            tx0,
            get_balance=lambda addr: balances.get(addr, 0),
            get_nonce=lambda addr: nonces.get(addr, 0),
        )
        assert ok0 is True, msg0
        assert mempool.get_pending_spend(alice.address) == 45
        assert mempool.get_next_nonce(alice.address, 0) == 1

        ok1, msg1 = mempool.add_transaction(
            tx1,
            get_balance=lambda addr: balances.get(addr, 0),
            get_nonce=lambda addr: nonces.get(addr, 0),
        )
        assert ok1 is True, msg1
        assert len(mempool) == 2
        assert mempool.get_pending_spend(alice.address) == 100
        assert mempool.get_next_nonce(alice.address, 0) == 2

    def test_mempool_rejects_check_1_invalid_signature_and_pubkey_mismatch(self) -> None:
        alice = Wallet.generate()
        bob = Wallet.generate()
        mallory = Wallet.generate()
        mempool = Mempool()

        forged_tx = Transaction(
            sender=alice.address,
            sender_pubkey=alice.public_key,
            recipient=bob.address,
            amount=10,
            fee=1,
            nonce=0,
        )
        forged_tx.signature = mallory.sign(forged_tx.serialize_payload())

        ok, reason = mempool.add_transaction(
            forged_tx,
            get_balance=lambda _: 1000,
            get_nonce=lambda _: 0,
        )
        assert ok is False
        assert "signature" in reason.lower()

        sub_pubkey_tx = Transaction(
            sender=alice.address,
            sender_pubkey=mallory.public_key,
            recipient=mallory.address,
            amount=10,
            fee=1,
            nonce=0,
        )
        sub_pubkey_tx.signature = mallory.sign(sub_pubkey_tx.serialize_payload())

        ok_sub, reason_sub = mempool.add_transaction(
            sub_pubkey_tx,
            get_balance=lambda _: 1000,
            get_nonce=lambda _: 0,
        )
        assert ok_sub is False
        assert "sender_pubkey" in reason_sub.lower() or "signature" in reason_sub.lower()

        coinbase = Transaction.create_coinbase(bob.address, amount=50, nonce=1)
        ok_cb, reason_cb = mempool.add_transaction(
            coinbase,
            get_balance=lambda _: 1000,
            get_nonce=lambda _: 0,
        )
        assert ok_cb is False
        assert "coinbase" in reason_cb.lower()
        assert len(mempool) == 0

    def test_mempool_rejects_check_2_insufficient_balance_including_pending(self) -> None:
        alice = Wallet.generate()
        bob = Wallet.generate()
        charlie = Wallet.generate()
        balances = {alice.address: 100}
        mempool = Mempool()

        too_expensive = Transaction.create_signed(
            alice, bob.address, amount=95, fee=6, nonce=0
        )
        ok_exp, reason_exp = mempool.add_transaction(
            too_expensive,
            get_balance=lambda addr: balances.get(addr, 0),
            get_nonce=lambda _: 0,
        )
        assert ok_exp is False
        assert "balance" in reason_exp.lower()

        tx0 = Transaction.create_signed(alice, bob.address, amount=70, fee=5, nonce=0)
        ok0, _ = mempool.add_transaction(
            tx0,
            get_balance=lambda addr: balances.get(addr, 0),
            get_nonce=lambda _: 0,
        )
        assert ok0 is True

        tx1 = Transaction.create_signed(alice, charlie.address, amount=25, fee=1, nonce=1)
        ok1, reason1 = mempool.add_transaction(
            tx1,
            get_balance=lambda addr: balances.get(addr, 0),
            get_nonce=lambda _: 0,
        )
        assert ok1 is False
        assert "balance" in reason1.lower()
        assert len(mempool) == 1

    def test_mempool_rejects_check_3_invalid_nonce(self) -> None:
        alice = Wallet.generate()
        bob = Wallet.generate()
        charlie = Wallet.generate()
        mempool = Mempool()

        tx_too_low = Transaction.create_signed(alice, bob.address, amount=10, fee=1, nonce=1)
        ok_low, reason_low = mempool.add_transaction(
            tx_too_low,
            get_balance=lambda _: 500,
            get_nonce=lambda _: 2,
        )
        assert ok_low is False
        assert "nonce" in reason_low.lower()

        tx_too_high = Transaction.create_signed(alice, bob.address, amount=10, fee=1, nonce=3)
        ok_high, reason_high = mempool.add_transaction(
            tx_too_high,
            get_balance=lambda _: 500,
            get_nonce=lambda _: 2,
        )
        assert ok_high is False
        assert "nonce" in reason_high.lower()

        tx_ok = Transaction.create_signed(alice, bob.address, amount=10, fee=1, nonce=2)
        ok2, _ = mempool.add_transaction(
            tx_ok,
            get_balance=lambda _: 500,
            get_nonce=lambda _: 2,
        )
        assert ok2 is True

        tx_reuse = Transaction.create_signed(alice, charlie.address, amount=10, fee=1, nonce=2)
        ok_reuse, reason_reuse = mempool.add_transaction(
            tx_reuse,
            get_balance=lambda _: 500,
            get_nonce=lambda _: 2,
        )
        assert ok_reuse is False
        assert "nonce" in reason_reuse.lower()

    def test_mempool_rejects_check_4_duplicate_in_mempool_and_chain(self) -> None:
        alice = Wallet.generate()
        bob = Wallet.generate()
        mempool = Mempool()

        tx = Transaction.create_signed(alice, bob.address, amount=20, fee=2, nonce=0)
        ok_first, _ = mempool.add_transaction(
            tx,
            get_balance=lambda _: 500,
            get_nonce=lambda _: 0,
        )
        assert ok_first is True

        ok_dup_pool, reason_pool = mempool.add_transaction(
            tx,
            get_balance=lambda _: 500,
            get_nonce=lambda _: 0,
        )
        assert ok_dup_pool is False
        assert "duplicate" in reason_pool.lower()

        confirmed_tx = Transaction.create_signed(alice, bob.address, amount=15, fee=1, nonce=1)

        ok_dup_cb, reason_cb = mempool.add_transaction(
            confirmed_tx,
            get_balance=lambda _: 500,
            get_nonce=lambda _: 0,
            is_tx_in_chain=lambda h: h == confirmed_tx.tx_hash,
        )
        assert ok_dup_cb is False
        assert "duplicate" in reason_cb.lower()

        ok_dup_set, reason_set = mempool.add_transaction(
            confirmed_tx,
            get_balance=lambda _: 500,
            get_nonce=lambda _: 0,
            confirmed_tx_hashes={confirmed_tx.tx_hash},
        )
        assert ok_dup_set is False
        assert "duplicate" in reason_set.lower()

    def test_merkle_block_mempool_isolated_from_network_libraries(self) -> None:
        forbidden = {"fastapi", "requests", "httpx", "uvicorn"}
        src_dir = Path(__file__).resolve().parent.parent / "src"

        for module_name in ("merkle.py", "block.py", "mempool.py"):
            tree = ast.parse((src_dir / module_name).read_text(encoding="utf-8"))
            imported: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        imported.add(alias.name.split(".")[0])
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported.add(node.module.split(".")[0])
            assert imported.isdisjoint(forbidden), (
                f"{module_name} must not import network libraries: {imported & forbidden}"
            )
