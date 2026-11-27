from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path

import pytest

from src.transaction import COINBASE_SENDER, Transaction
from src.wallet import Wallet, derive_address, sign_data, verify_signature


class TestWallet:
    def test_wallet_generation_and_address_derivation(self) -> None:
        wallet_a = Wallet.generate()
        wallet_b = Wallet.generate()

        assert wallet_a.private_key != wallet_b.private_key
        assert wallet_a.public_key != wallet_b.public_key
        assert wallet_a.address != wallet_b.address

        assert len(bytes.fromhex(wallet_a.private_key)) == 32
        assert len(bytes.fromhex(wallet_a.public_key)) == 64
        assert len(wallet_a.address) == 64

        expected_address = hashlib.sha256(bytes.fromhex(wallet_a.public_key)).hexdigest()
        assert wallet_a.address == expected_address
        assert derive_address(wallet_a.public_key) == expected_address

    def test_wallet_restore_from_private_key(self) -> None:
        original = Wallet.generate()
        restored = Wallet.from_private_key(original.private_key)

        assert restored.private_key == original.private_key
        assert restored.public_key == original.public_key
        assert restored.address == original.address

    def test_sign_and_verify_valid_and_invalid(self) -> None:
        alice = Wallet.generate()
        bob = Wallet.generate()
        message = "transfer:alice->bob:100"

        signature = alice.sign(message)
        assert signature == sign_data(alice.private_key, message)

        assert Wallet.verify(alice.public_key, message, signature) is True
        assert verify_signature(alice.public_key, message.encode("utf-8"), signature) is True

        assert Wallet.verify(alice.public_key, "transfer:alice->bob:999", signature) is False

        assert Wallet.verify(bob.public_key, message, signature) is False

        corrupted_sig = ("00" if signature[:2] != "00" else "ff") + signature[2:]
        assert Wallet.verify(alice.public_key, message, corrupted_sig) is False
        assert Wallet.verify(alice.public_key, message, "not-valid-hex") is False
        assert Wallet.verify("not-valid-hex", message, signature) is False
        assert Wallet.verify(alice.public_key, message, "") is False


class TestTransaction:
    def test_valid_signed_transaction(self) -> None:
        alice = Wallet.generate()
        bob = Wallet.generate()

        tx = Transaction.create_signed(
            wallet=alice,
            recipient=bob.address,
            amount=100,
            fee=2,
            nonce=0,
        )

        assert tx.is_coinbase is False
        assert tx.sender == alice.address
        assert tx.sender_pubkey == alice.public_key
        assert tx.verify_signature() is True

    def test_invalid_signature_rejected(self) -> None:
        alice = Wallet.generate()
        bob = Wallet.generate()
        mallory = Wallet.generate()

        tx = Transaction(
            sender=alice.address,
            sender_pubkey=alice.public_key,
            recipient=bob.address,
            amount=50,
            fee=1,
            nonce=0,
        )
        tx.signature = mallory.sign(tx.serialize_payload())
        assert tx.verify_signature() is False

        tx.signature = ""
        assert tx.verify_signature() is False

    def test_tampered_fields_invalidate_signature(self) -> None:
        alice = Wallet.generate()
        bob = Wallet.generate()
        mallory = Wallet.generate()

        tx = Transaction.create_signed(alice, bob.address, amount=100, fee=5, nonce=1)
        assert tx.verify_signature() is True

        tampered_amount = Transaction.from_dict({**tx.to_dict(), "amount": 1000})
        assert tampered_amount.verify_signature() is False

        tampered_fee = Transaction.from_dict({**tx.to_dict(), "fee": 0})
        assert tampered_fee.verify_signature() is False

        tampered_recipient = Transaction.from_dict({**tx.to_dict(), "recipient": mallory.address})
        assert tampered_recipient.verify_signature() is False

        tampered_nonce = Transaction.from_dict({**tx.to_dict(), "nonce": 2})
        assert tampered_nonce.verify_signature() is False

    def test_sender_pubkey_substitution_attack_rejected(self) -> None:
        victim = Wallet.generate()
        attacker = Wallet.generate()

        forged_tx = Transaction(
            sender=victim.address,
            sender_pubkey=attacker.public_key,
            recipient=attacker.address,
            amount=500,
            fee=1,
            nonce=0,
        )
        forged_tx.signature = attacker.sign(forged_tx.serialize_payload())

        assert verify_signature(
            attacker.public_key,
            forged_tx.serialize_payload(),
            forged_tx.signature,
        ) is True
        assert forged_tx.verify_signature() is False

        bad_pubkey_tx = Transaction(
            sender=victim.address,
            sender_pubkey="deadbeef",
            recipient=attacker.address,
            amount=10,
            fee=0,
            nonce=0,
            signature=forged_tx.signature,
        )
        assert bad_pubkey_tx.verify_signature() is False

    def test_deterministic_serialization_and_hash_invariance(self) -> None:
        alice = Wallet.generate()
        bob = Wallet.generate()

        tx1 = Transaction.create_signed(alice, bob.address, amount=42, fee=3, nonce=7)

        shuffled_dict = {
            "signature": tx1.signature,
            "nonce": 7,
            "fee": 3,
            "amount": 42,
            "recipient": bob.address,
            "sender_pubkey": alice.public_key,
            "sender": alice.address,
        }
        tx2 = Transaction.from_dict(shuffled_dict)

        expected_payload = json.dumps(
            {
                "amount": 42,
                "fee": 3,
                "nonce": 7,
                "recipient": bob.address,
                "sender": alice.address,
                "sender_pubkey": alice.public_key,
            },
            sort_keys=True,
            separators=(",", ":"),
        )

        assert tx1.serialize_payload() == expected_payload
        assert tx2.serialize_payload() == expected_payload
        assert tx1.serialize() == tx2.serialize()
        assert tx1.tx_hash == tx2.tx_hash
        assert " " not in tx1.serialize_payload()
        assert " " not in tx1.serialize()
        assert tx2.verify_signature() is True

    def test_coinbase_transaction(self) -> None:
        miner = Wallet.generate()
        coinbase = Transaction.create_coinbase(recipient=miner.address, amount=50, nonce=1)

        assert coinbase.is_coinbase is True
        assert coinbase.sender == COINBASE_SENDER
        assert coinbase.sender_pubkey == ""
        assert coinbase.fee == 0
        assert coinbase.signature == ""
        assert coinbase.verify_signature() is True

        with pytest.raises(ValueError):
            coinbase.sign(miner)

        with pytest.raises(ValueError):
            Transaction(
                sender=COINBASE_SENDER,
                sender_pubkey=miner.public_key,
                recipient=miner.address,
                amount=50,
                fee=0,
                nonce=1,
            )

        with pytest.raises(ValueError):
            Transaction(
                sender=COINBASE_SENDER,
                sender_pubkey="",
                recipient=miner.address,
                amount=50,
                fee=5,
                nonce=1,
            )

    def test_strict_integer_amounts_and_validation(self) -> None:
        alice = Wallet.generate()
        bob = Wallet.generate()

        with pytest.raises(TypeError):
            Transaction(alice.address, alice.public_key, bob.address, 10.0, 1, 0)
        with pytest.raises(TypeError):
            Transaction(alice.address, alice.public_key, bob.address, 10, 0.5, 0)
        with pytest.raises(TypeError):
            Transaction(alice.address, alice.public_key, bob.address, 10, 1, 0.0)

        with pytest.raises(TypeError):
            Transaction(alice.address, alice.public_key, bob.address, True, 0, 0)
        with pytest.raises(TypeError):
            Transaction(alice.address, alice.public_key, bob.address, 10, False, 0)

        with pytest.raises(ValueError):
            Transaction(alice.address, alice.public_key, bob.address, 0, 0, 0)
        with pytest.raises(ValueError):
            Transaction(alice.address, alice.public_key, bob.address, -5, 0, 0)
        with pytest.raises(ValueError):
            Transaction(alice.address, alice.public_key, bob.address, 10, -1, 0)
        with pytest.raises(ValueError):
            Transaction(alice.address, alice.public_key, bob.address, 10, 0, -1)

        tx = Transaction.create_signed(alice, bob.address, amount=10, fee=1, nonce=0)
        tx.amount = 10.0
        assert tx.verify_signature() is False

    def test_core_modules_isolated_from_network_libraries(self) -> None:
        forbidden = {"fastapi", "requests", "httpx", "uvicorn"}
        src_dir = Path(__file__).resolve().parent.parent / "src"

        for module_name in ("wallet.py", "transaction.py"):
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
