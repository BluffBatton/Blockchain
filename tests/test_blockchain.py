from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from src.block import Block
from src.blockchain import Blockchain, create_genesis_block, proof_of_work
from src.merkle import compute_merkle_root
from src.transaction import Transaction
from src.wallet import Wallet


class TestBlockchainCore:
    def test_fixed_genesis_block_identical_across_nodes(self) -> None:
        bc_a = Blockchain(difficulty=2)
        bc_b = Blockchain(difficulty=4)

        assert len(bc_a.chain) == 1
        assert bc_a.chain[0].to_dict() == bc_b.chain[0].to_dict()
        assert bc_a.chain[0].hash == create_genesis_block().hash
        assert bc_a.is_chain_valid() is True
        assert bc_b.is_chain_valid() is True

    def test_mining_pow_coinbase_fees_balances_and_nonces(self) -> None:
        miner = Wallet.generate()
        alice = Wallet.generate()
        bob = Wallet.generate()

        bc = Blockchain(difficulty=2, mining_reward=50)

        block1 = bc.mine_block(alice.address, timestamp=1700000100)
        assert block1.index == 1
        assert block1.previous_hash == bc.chain[0].hash
        assert block1.hash.startswith("00")
        assert block1.transactions[0].is_coinbase is True
        assert block1.transactions[0].amount == 50
        assert bc.get_balance(alice.address) == 50
        assert type(bc.get_balance(alice.address)) is int
        assert bc.get_nonce(alice.address) == 0

        tx0 = Transaction.create_signed(alice, bob.address, amount=20, fee=3, nonce=0)
        tx1 = Transaction.create_signed(alice, bob.address, amount=10, fee=2, nonce=1)
        assert bc.add_transaction(tx0)[0] is True
        assert bc.add_transaction(tx1)[0] is True
        assert len(bc.mempool) == 2

        block2 = bc.mine_block(miner.address, timestamp=1700000105)
        assert block2.index == 2
        assert block2.previous_hash == block1.hash
        assert block2.hash.startswith("00")
        assert block2.transactions[0].is_coinbase is True
        assert block2.transactions[0].recipient == miner.address
        assert block2.transactions[0].amount == 55
        assert len(block2.transactions) == 3
        assert len(bc.mempool) == 0

        assert bc.get_balance(miner.address) == 55
        assert bc.get_balance(alice.address) == 50 - (20 + 3) - (10 + 2)
        assert bc.get_balance(bob.address) == 30
        assert bc.get_nonce(alice.address) == 2
        assert bc.get_nonce(bob.address) == 0
        assert bc.is_chain_valid() is True


class TestDifficultyAdjustment:
    def test_difficulty_increases_when_blocks_mined_too_fast(self) -> None:
        miner = Wallet.generate()
        bc = Blockchain(
            difficulty=1,
            adjustment_interval=5,
            target_block_time=10,
            min_difficulty=1,
            max_difficulty=4,
        )

        base_ts = 1700001000
        for i in range(5):
            block = bc.mine_block(miner.address, timestamp=base_ts + i)
            assert block.difficulty == 1

        assert bc.get_next_difficulty() == 2
        block6 = bc.mine_block(miner.address, timestamp=base_ts + 5)
        assert block6.difficulty == 2
        assert block6.hash.startswith("00")
        assert bc.is_chain_valid() is True

    def test_difficulty_decreases_when_blocks_mined_too_slow(self) -> None:
        miner = Wallet.generate()
        bc = Blockchain(
            difficulty=2,
            adjustment_interval=5,
            target_block_time=10,
            min_difficulty=1,
            max_difficulty=4,
        )

        base_ts = 1700001000
        for i in range(5):
            block = bc.mine_block(miner.address, timestamp=base_ts + i * 30)
            assert block.difficulty == 2

        assert bc.get_next_difficulty() == 1
        block6 = bc.mine_block(miner.address, timestamp=base_ts + 150)
        assert block6.difficulty == 1
        assert bc.is_chain_valid() is True

    def test_difficulty_remains_stable_near_target_time(self) -> None:
        miner = Wallet.generate()
        bc = Blockchain(
            difficulty=2,
            adjustment_interval=5,
            target_block_time=10,
            min_difficulty=1,
            max_difficulty=4,
        )

        base_ts = 1700001000
        for i in range(5):
            bc.mine_block(miner.address, timestamp=base_ts + i * 10)

        assert bc.get_next_difficulty() == 2


class TestFeeSelectionAndBlockLimit:
    def test_fee_priority_respects_max_tx_per_block_and_nonce_order(self) -> None:
        alice = Wallet.generate()
        bob = Wallet.generate()
        charlie = Wallet.generate()
        dave = Wallet.generate()
        miner = Wallet.generate()

        bc = Blockchain(difficulty=1, mining_reward=100, max_tx_per_block=2)

        bc.mine_block(alice.address, timestamp=1700002000)
        bc.mine_block(bob.address, timestamp=1700002005)
        bc.mine_block(charlie.address, timestamp=1700002010)

        tx_alice_0 = Transaction.create_signed(alice, dave.address, amount=10, fee=1, nonce=0)
        tx_alice_1 = Transaction.create_signed(alice, dave.address, amount=10, fee=50, nonce=1)
        tx_bob_0 = Transaction.create_signed(bob, dave.address, amount=10, fee=15, nonce=0)
        tx_charlie_0 = Transaction.create_signed(charlie, dave.address, amount=10, fee=5, nonce=0)

        for tx in (tx_alice_0, tx_alice_1, tx_bob_0, tx_charlie_0):
            ok, reason = bc.add_transaction(tx)
            assert ok is True, reason

        block_a = bc.mine_block(miner.address, timestamp=1700002015)
        user_txs_a = block_a.transactions[1:]
        assert [tx.tx_hash for tx in user_txs_a] == [tx_bob_0.tx_hash, tx_charlie_0.tx_hash]
        assert block_a.transactions[0].amount == 100 + 15 + 5
        assert len(bc.mempool) == 2

        block_b = bc.mine_block(miner.address, timestamp=1700002020)
        user_txs_b = block_b.transactions[1:]
        assert [tx.tx_hash for tx in user_txs_b] == [tx_alice_0.tx_hash, tx_alice_1.tx_hash]
        assert block_b.transactions[0].amount == 100 + 1 + 50
        assert len(bc.mempool) == 0
        assert bc.is_chain_valid() is True

    def test_fee_priority_unlocks_high_fee_followup_nonce_in_same_block(self) -> None:
        alice = Wallet.generate()
        bob = Wallet.generate()
        dave = Wallet.generate()
        miner = Wallet.generate()

        bc = Blockchain(difficulty=1, mining_reward=100, max_tx_per_block=2)
        bc.mine_block(alice.address, timestamp=1700002100)
        bc.mine_block(bob.address, timestamp=1700002105)

        tx_alice_0 = Transaction.create_signed(alice, dave.address, amount=10, fee=20, nonce=0)
        tx_alice_1 = Transaction.create_signed(alice, dave.address, amount=10, fee=30, nonce=1)
        tx_bob_0 = Transaction.create_signed(bob, dave.address, amount=10, fee=10, nonce=0)

        for tx in (tx_alice_0, tx_alice_1, tx_bob_0):
            assert bc.add_transaction(tx)[0] is True

        block = bc.mine_block(miner.address, timestamp=1700002110)
        assert [tx.tx_hash for tx in block.transactions[1:]] == [
            tx_alice_0.tx_hash,
            tx_alice_1.tx_hash,
        ]
        assert bc.is_chain_valid() is True


class TestPersistenceAndValidation:
    def test_save_and_load_json_persistence(self, tmp_path: Path) -> None:
        alice = Wallet.generate()
        bob = Wallet.generate()
        storage_file = tmp_path / "chain_data.json"

        bc = Blockchain(
            difficulty=2,
            mining_reward=50,
            max_tx_per_block=5,
            storage_path=storage_file,
        )
        bc.mine_block(alice.address, timestamp=1700003000)
        tx = Transaction.create_signed(alice, bob.address, amount=15, fee=2, nonce=0)
        assert bc.add_transaction(tx)[0] is True
        bc.mine_block(alice.address, timestamp=1700003005)

        assert storage_file.exists()

        loaded = Blockchain.load_from_file(storage_file)
        assert len(loaded.chain) == len(bc.chain)
        assert [b.hash for b in loaded.chain] == [b.hash for b in bc.chain]
        assert loaded.get_balance(alice.address) == bc.get_balance(alice.address)
        assert loaded.get_balance(bob.address) == 15
        assert loaded.get_nonce(alice.address) == 1
        assert loaded.is_chain_valid() is True

        restarted = Blockchain(
            difficulty=2,
            mining_reward=50,
            max_tx_per_block=5,
            storage_path=storage_file,
        )
        assert len(restarted.chain) == 3
        assert restarted.get_balance(bob.address) == 15
        assert restarted.is_chain_valid() is True

        raw = json.loads(storage_file.read_text(encoding="utf-8"))
        raw["chain"][2]["transactions"][1]["amount"] = 9999
        storage_file.write_text(json.dumps(raw), encoding="utf-8")
        with pytest.raises(ValueError, match="invalid"):
            Blockchain.load_from_file(storage_file)

    def test_detect_tampered_amount_in_old_block(self) -> None:
        alice = Wallet.generate()
        bob = Wallet.generate()
        miner = Wallet.generate()

        bc = Blockchain(difficulty=2, mining_reward=50)
        bc.mine_block(alice.address, timestamp=1700004000)

        tx = Transaction.create_signed(alice, bob.address, amount=10, fee=1, nonce=0)
        assert bc.add_transaction(tx)[0] is True
        bc.mine_block(miner.address, timestamp=1700004005)
        bc.mine_block(miner.address, timestamp=1700004010)

        assert bc.is_chain_valid() is True

        bc.chain[2].transactions[1].amount = 11
        valid, reason = bc.validate_chain()
        assert valid is False
        assert "merkle_root" in reason.lower()

        bc.chain[2].merkle_root = compute_merkle_root(bc.chain[2].transactions)
        bc.chain[2].nonce = 0
        proof_of_work(bc.chain[2])
        valid_after_remine, reason_after_remine = bc.validate_chain()
        assert valid_after_remine is False
        assert (
            "signature" in reason_after_remine.lower()
            or "previous_hash" in reason_after_remine.lower()
        )

    def test_validate_chain_rejects_inflated_coinbase_overspend_and_bad_nonce(self) -> None:
        alice = Wallet.generate()
        bob = Wallet.generate()
        miner = Wallet.generate()

        bc = Blockchain(difficulty=1, mining_reward=50)
        bc.mine_block(alice.address, timestamp=1700005000)

        inflated_cb = Transaction.create_coinbase(miner.address, amount=500, nonce=2)
        bad_cb_block = proof_of_work(
            Block(
                index=2,
                timestamp=1700005005,
                previous_hash=bc.last_block.hash,
                transactions=[inflated_cb],
                difficulty=1,
                nonce=0,
            )
        )
        ok_cb, reason_cb = bc.validate_chain(bc.chain + [bad_cb_block])
        assert ok_cb is False
        assert "coinbase" in reason_cb.lower()

        overspend_tx = Transaction.create_signed(alice, bob.address, amount=60, fee=0, nonce=0)
        valid_cb = Transaction.create_coinbase(miner.address, amount=50, nonce=2)
        overspend_block = proof_of_work(
            Block(
                index=2,
                timestamp=1700005005,
                previous_hash=bc.last_block.hash,
                transactions=[valid_cb, overspend_tx],
                difficulty=1,
                nonce=0,
            )
        )
        ok_ov, reason_ov = bc.validate_chain(bc.chain + [overspend_block])
        assert ok_ov is False
        assert "overspends" in reason_ov.lower()

        bad_nonce_tx = Transaction.create_signed(alice, bob.address, amount=10, fee=0, nonce=1)
        bad_nonce_block = proof_of_work(
            Block(
                index=2,
                timestamp=1700005005,
                previous_hash=bc.last_block.hash,
                transactions=[valid_cb, bad_nonce_tx],
                difficulty=1,
                nonce=0,
            )
        )
        ok_nonce, reason_nonce = bc.validate_chain(bc.chain + [bad_nonce_block])
        assert ok_nonce is False
        assert "nonce" in reason_nonce.lower()

        bad_pow_block = Block(
            index=2,
            timestamp=1700005005,
            previous_hash=bc.last_block.hash,
            transactions=[valid_cb],
            difficulty=4,
            nonce=0,
        )
        if not bad_pow_block.hash.startswith("0000"):
            ok_pow, reason_pow = bc.validate_chain(bc.chain + [bad_pow_block])
            assert ok_pow is False
            assert "difficulty" in reason_pow.lower()

    def test_blockchain_module_isolated_from_network_libraries(self) -> None:
        forbidden = {"fastapi", "requests", "httpx", "uvicorn"}
        src_path = Path(__file__).resolve().parent.parent / "src" / "blockchain.py"
        tree = ast.parse(src_path.read_text(encoding="utf-8"))

        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])

        assert imported.isdisjoint(forbidden), (
            f"blockchain.py must not import network libraries: {imported & forbidden}"
        )
