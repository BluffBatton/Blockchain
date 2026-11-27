from __future__ import annotations

import copy
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.blockchain import Blockchain, proof_of_work
from src.merkle import compute_merkle_root
from src.transaction import Transaction
from src.wallet import Wallet


def _configure_utf8_stdout() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass


def _print_header(title: str) -> None:
    print("\n" + "=" * 78)
    print(title)
    print("=" * 78)


def main() -> None:
    _configure_utf8_stdout()

    print("Initializing base blockchain (difficulty=2, mining_reward=50)...")
    alice = Wallet.generate()
    bob = Wallet.generate()
    mallory = Wallet.generate()
    miner = Wallet.generate()

    bc = Blockchain(difficulty=2, mining_reward=50)

    bc.mine_block(alice.address, timestamp=1700000100)
    tx_confirmed = Transaction.create_signed(
        alice, bob.address, amount=20, fee=2, nonce=0
    )
    ok, msg = bc.add_transaction(tx_confirmed)
    assert ok, f"Failed to add initial tx: {msg}"
    bc.mine_block(miner.address, timestamp=1700000105)
    bc.mine_block(miner.address, timestamp=1700000110)

    assert bc.is_chain_valid() is True
    print(
        f"Base chain valid: length={len(bc.chain)}, "
        f"Alice balance={bc.get_balance(alice.address)}, "
        f"Bob balance={bc.get_balance(bob.address)}, "
        f"Alice nonce={bc.get_nonce(alice.address)}"
    )

    _print_header("ATTACK 1: Modifying a transaction amount in an old block (block #2)")
    chain_attack_1 = copy.deepcopy(bc.chain)
    old_amount = chain_attack_1[2].transactions[1].amount
    chain_attack_1[2].transactions[1].amount = 45
    print(
        f"Attacker: changes tx amount in block #2 from {old_amount} to 45 "
        "(without recalculating Merkle root or block hash)."
    )
    valid_1, reason_1 = bc.validate_chain(chain_attack_1)
    print(f"System response: is_chain_valid() -> {valid_1} | Reason: {reason_1}")
    assert valid_1 is False
    print("[OK] Attack 1 successfully blocked.")

    _print_header("ATTACK 2: Modifying block #2 data + recomputing merkle_root and PoW hash")
    chain_attack_2 = copy.deepcopy(bc.chain)
    original_hash_b2 = chain_attack_2[2].hash
    chain_attack_2[2].transactions[0].recipient = mallory.address
    chain_attack_2[2].merkle_root = compute_merkle_root(chain_attack_2[2].transactions)
    chain_attack_2[2].nonce = 0
    proof_of_work(chain_attack_2[2])
    print(
        "Attacker: replaces coinbase recipient in block #2 with Mallory's address, "
        "recomputes merkle_root, and re-mines PoW nonce."
    )
    print(f"  Original block #2 hash:        {original_hash_b2}")
    print(f"  Re-mined block #2 hash:        {chain_attack_2[2].hash}")
    print(f"  Block #3 previous_hash:        {chain_attack_2[3].previous_hash}")
    valid_2, reason_2 = bc.validate_chain(chain_attack_2)
    print(f"System response: is_chain_valid() -> {valid_2} | Reason: {reason_2}")
    assert valid_2 is False
    assert "previous_hash" in reason_2.lower()
    print("[OK] Attack 2 successfully blocked (broken previous_hash link to block #3).")

    _print_header("ATTACK 3: Forged signature and sender_pubkey substitution")
    forged_sig_tx = Transaction(
        sender=alice.address,
        sender_pubkey=alice.public_key,
        recipient=mallory.address,
        amount=10,
        fee=1,
        nonce=1,
    )
    forged_sig_tx.signature = mallory.sign(forged_sig_tx.serialize_payload())
    print(
        "Attacker (3a): creates a transfer from Alice to Mallory (amount=10, fee=1) "
        "and signs it with Mallory's private key."
    )
    ok_3a, reason_3a = bc.add_transaction(forged_sig_tx)
    print(f"Mempool response (3a): accepted={ok_3a} | Reason: {reason_3a}")
    assert ok_3a is False

    sub_pubkey_tx = Transaction(
        sender=alice.address,
        sender_pubkey=mallory.public_key,
        recipient=mallory.address,
        amount=10,
        fee=1,
        nonce=1,
    )
    sub_pubkey_tx.signature = mallory.sign(sub_pubkey_tx.serialize_payload())
    print(
        "Attacker (3b): keeps sender=Alice, substitutes sender_pubkey=Mallory, "
        "and attaches a valid signature for Mallory's key."
    )
    ok_3b, reason_3b = bc.add_transaction(sub_pubkey_tx)
    print(f"Mempool response (3b): accepted={ok_3b} | Reason: {reason_3b}")
    assert ok_3b is False
    print("[OK] Attack 3 successfully blocked.")

    _print_header("ATTACK 4: Double spend (two transactions spending full available balance)")
    alice_balance = bc.get_balance(alice.address)
    print(f"Alice confirmed balance: {alice_balance}, expected nonce: 1")

    tx_spend_1 = Transaction.create_signed(
        alice, bob.address, amount=alice_balance - 1, fee=1, nonce=1
    )
    tx_spend_2 = Transaction.create_signed(
        alice, mallory.address, amount=alice_balance - 1, fee=1, nonce=2
    )
    print(
        f"Attacker: submits tx1 (Alice -> Bob, {alice_balance - 1} + fee 1 = {alice_balance}), "
        f"then immediately submits tx2 (Alice -> Mallory, {alice_balance - 1} + fee 1 = {alice_balance})."
    )
    ok_4a, reason_4a = bc.add_transaction(tx_spend_1)
    ok_4b, reason_4b = bc.add_transaction(tx_spend_2)
    print(f"Mempool response to tx1: accepted={ok_4a} | {reason_4a}")
    print(f"Mempool response to tx2: accepted={ok_4b} | Reason: {reason_4b}")
    assert ok_4a is True
    assert ok_4b is False
    assert "balance" in reason_4b.lower()
    bc.mempool.clear()
    print("[OK] Attack 4 successfully blocked (mempool accounts for pending spends).")

    _print_header("ATTACK 5: Replay of an already confirmed transaction")
    print(
        f"Attacker (5a): re-submits exact copy of already confirmed "
        f"tx_confirmed (nonce=0, hash={tx_confirmed.tx_hash[:16]}...)."
    )
    ok_5a, reason_5a = bc.add_transaction(tx_confirmed)
    print(f"Mempool response (5a): accepted={ok_5a} | Reason: {reason_5a}")
    assert ok_5a is False

    tx_replay_nonce = Transaction.create_signed(
        alice, bob.address, amount=20, fee=1, nonce=0
    )
    print(
        "Attacker (5b): replays a transfer reusing confirmed nonce=0 "
        "(with modified fee to bypass duplicate hash check)."
    )
    ok_5b, reason_5b = bc.add_transaction(tx_replay_nonce)
    print(f"Mempool response (5b): accepted={ok_5b} | Reason: {reason_5b}")
    assert ok_5b is False
    assert "nonce" in reason_5b.lower()
    print("[OK] Attack 5 successfully blocked.")

    print("\n" + "=" * 78)
    print("ALL 5 ATTACKS SUCCESSFULLY DEMONSTRATED AND BLOCKED.")
    print("=" * 78)


if __name__ == "__main__":
    main()
