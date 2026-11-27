from __future__ import annotations

from pathlib import Path
import socket
import sys
import threading
import time
from typing import Any

import requests
import uvicorn

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.blockchain import Blockchain
from src.node import BlockchainNode, create_app
from src.transaction import Transaction
from src.wallet import Wallet


def _configure_utf8_stdout() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class LiveNodeHandle:

    def __init__(self, name: str, port: int, difficulty: int = 2) -> None:
        self.name = name
        self.port = port
        self.url = f"http://127.0.0.1:{port}"
        self.node = BlockchainNode(
            blockchain=Blockchain(difficulty=difficulty, mining_reward=50),
            node_url=self.url,
        )
        self.app = create_app(self.node)
        config = uvicorn.Config(
            self.app,
            host="127.0.0.1",
            port=port,
            log_level="error",
        )
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(
            target=self.server.run,
            name=f"node-{name}",
            daemon=True,
        )

    def start(self, timeout: float = 10.0) -> None:
        self.thread.start()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                resp = requests.get(f"{self.url}/chain", timeout=0.5)
                if resp.status_code == 200:
                    return
            except requests.RequestException:
                pass
            time.sleep(0.05)
        raise RuntimeError(f"Node {self.name} failed to start on {self.url}")

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=5.0)

    def set_peers(self, peers: list[str]) -> None:
        with self.node.lock:
            self.node.peers = {p.rstrip("/") for p in peers if p.rstrip("/") != self.url}


def _print_cluster_state(
    handles: list[LiveNodeHandle],
    label: str,
    bob_address: str,
) -> None:
    print(f"\n--- {label} ---")
    for h in handles:
        chain_info: dict[str, Any] = requests.get(f"{h.url}/chain", timeout=3).json()
        bal_info: dict[str, Any] = requests.get(
            f"{h.url}/balance/{bob_address}", timeout=3
        ).json()
        tip_hash = chain_info["chain"][-1]["hash"][:16]
        print(
            f"  {h.name} ({h.url}): length={chain_info['length']}, "
            f"work={chain_info['cumulative_work']}, "
            f"tip={tip_hash}..., "
            f"mempool={len(chain_info['mempool'])}, "
            f"Bob balance={bal_info['balance']}"
        )


def main() -> None:
    _configure_utf8_stdout()

    ports = [_find_free_port() for _ in range(3)]
    n1 = LiveNodeHandle("Node-1", ports[0], difficulty=2)
    n2 = LiveNodeHandle("Node-2", ports[1], difficulty=2)
    n3 = LiveNodeHandle("Node-3", ports[2], difficulty=2)
    handles = [n1, n2, n3]

    try:
        print("1. Starting 3 blockchain nodes on localhost...")
        for h in handles:
            h.start()
            print(f"   Started {h.name} at {h.url}")

        for h in handles:
            others = [other.url for other in handles if other is not h]
            resp = requests.post(
                f"{h.url}/peers/register",
                json={"peers": others},
                timeout=3,
            )
            assert resp.status_code == 200

        alice = Wallet.generate()
        bob = Wallet.generate()
        miner_main = Wallet.generate()
        miner_iso = Wallet.generate()

        print("\n2. Mining shared funding block (Alice = 50)...")
        r = requests.post(
            f"{n1.url}/mine",
            json={"miner_address": alice.address},
            timeout=10,
        )
        assert r.status_code == 200
        _print_cluster_state(handles, "Synchronized initial state", bob.address)

        for h in handles:
            assert requests.get(f"{h.url}/chain", timeout=3).json()["length"] == 2

        print("\n3. Isolating Node-3 (network partition: {Node-1, Node-2} | {Node-3})...")
        n1.set_peers([n2.url])
        n2.set_peers([n1.url])
        n3.set_peers([])

        print("\n4. Creating diverging branches (fork):")
        tx_orphan = Transaction.create_signed(
            alice, bob.address, amount=25, fee=2, nonce=0
        )
        tx_resp = requests.post(
            f"{n3.url}/transactions/new",
            json=tx_orphan.to_dict(),
            timeout=3,
        )
        assert tx_resp.status_code == 201
        print(
            f"   [Branch B / Node-3] Accepted tx_orphan "
            f"(Alice -> Bob: 25, fee=2, hash={tx_orphan.tx_hash[:16]}...)"
        )

        m3 = requests.post(
            f"{n3.url}/mine",
            json={"miner_address": miner_iso.address},
            timeout=10,
        )
        assert m3.status_code == 200
        print("   [Branch B / Node-3] Mined 1 block (includes tx_orphan).")

        m1 = requests.post(
            f"{n1.url}/mine",
            json={"miner_address": miner_main.address},
            timeout=10,
        )
        assert m1.status_code == 200
        m2 = requests.post(
            f"{n2.url}/mine",
            json={"miner_address": miner_main.address},
            timeout=10,
        )
        assert m2.status_code == 200
        print("   [Branch A / Node-1 + Node-2] Mined 2 blocks (without tx_orphan, higher work).")

        _print_cluster_state(handles, "Fork state before reconnection", bob.address)

        c1_fork = requests.get(f"{n1.url}/chain", timeout=3).json()
        c3_fork = requests.get(f"{n3.url}/chain", timeout=3).json()
        assert c1_fork["cumulative_work"] > c3_fork["cumulative_work"]
        assert c1_fork["chain"][-1]["hash"] != c3_fork["chain"][-1]["hash"]

        print("\n5. Reconnecting network and resolving fork (POST /nodes/resolve)...")
        for h in handles:
            others = [other.url for other in handles if other is not h]
            resp = requests.post(
                f"{h.url}/peers/register",
                json={"peers": others},
                timeout=3,
            )
            assert resp.status_code == 200

        resolve_n3 = requests.post(f"{n3.url}/nodes/resolve", timeout=5).json()
        resolve_n1 = requests.post(f"{n1.url}/nodes/resolve", timeout=5).json()
        print(f"   Node-3 /nodes/resolve response: {resolve_n3}")
        print(f"   Node-1 /nodes/resolve response: {resolve_n1}")

        assert resolve_n3["replaced"] is True
        assert resolve_n1["replaced"] is False
        assert resolve_n3["returned_to_mempool"] == [tx_orphan.tx_hash]

        _print_cluster_state(
            handles,
            "After fork resolution (Node-3 switched to higher-work chain, tx_orphan back in mempool)",
            bob.address,
        )

        mempool_n3 = requests.get(f"{n3.url}/mempool", timeout=3).json()
        assert mempool_n3["count"] == 1
        assert Transaction.from_dict(mempool_n3["transactions"][0]).tx_hash == tx_orphan.tx_hash
        print(
            f"   [OK] Transaction {tx_orphan.tx_hash[:16]}... from the discarded block "
            "was returned to Node-3's mempool (losing branch coinbase discarded)."
        )

        print("\n6. Confirming returned transaction in a new block on the winning chain...")
        m_final = requests.post(
            f"{n3.url}/mine",
            json={"miner_address": miner_main.address},
            timeout=10,
        )
        assert m_final.status_code == 200

        _print_cluster_state(
            handles,
            "Final state (all 3 nodes converged, tx_orphan confirmed)",
            bob.address,
        )

        tip_hashes = set()
        for h in handles:
            ch = requests.get(f"{h.url}/chain", timeout=3).json()
            val = requests.get(f"{h.url}/chain/validate", timeout=3).json()
            bal = requests.get(f"{h.url}/balance/{bob.address}", timeout=3).json()
            assert val["valid"] is True
            assert ch["length"] == 5
            assert len(ch["mempool"]) == 0
            assert bal["balance"] == 25
            tip_hashes.add(ch["chain"][-1]["hash"])
        assert len(tip_hashes) == 1

        print("\n" + "=" * 78)
        print("FORK DEMO COMPLETED: ALL 3 NODES CONVERGED ON THE SAME VALID CHAIN.")
        print("=" * 78)
    finally:
        for h in handles:
            h.stop()


if __name__ == "__main__":
    main()
