from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
import pytest

from src.blockchain import Blockchain
from src.node import (
    BlockchainNode,
    create_app,
    create_node_from_config,
    parse_config,
)
from src.transaction import Transaction
from src.wallet import Wallet, derive_address


class InMemoryPeerNetwork:

    def __init__(self) -> None:
        self.clients: dict[str, TestClient] = {}
        self.nodes: dict[str, BlockchainNode] = {}
        self.blocked_links: set[tuple[str, str]] = set()

    def add_node(
        self,
        url: str,
        *,
        difficulty: int = 1,
        mining_reward: int = 50,
        max_tx_per_block: int = 10,
        storage_path: Path | None = None,
    ) -> tuple[BlockchainNode, TestClient]:
        base_url = url.rstrip("/")

        def _http_get(target_url: str, **kwargs: Any) -> Any:
            return self._dispatch("GET", base_url, target_url, **kwargs)

        def _http_post(target_url: str, **kwargs: Any) -> Any:
            return self._dispatch("POST", base_url, target_url, **kwargs)

        bc = Blockchain(
            difficulty=difficulty,
            mining_reward=mining_reward,
            max_tx_per_block=max_tx_per_block,
            storage_path=storage_path,
        )
        node = BlockchainNode(
            blockchain=bc,
            node_url=base_url,
            http_get=_http_get,
            http_post=_http_post,
        )
        app = create_app(node)
        client = TestClient(app)
        self.nodes[base_url] = node
        self.clients[base_url] = client
        return node, client

    def isolate(self, url_a: str, url_b: str) -> None:
        a, b = url_a.rstrip("/"), url_b.rstrip("/")
        self.blocked_links.add((a, b))
        self.blocked_links.add((b, a))

    def reconnect(self, url_a: str, url_b: str) -> None:
        a, b = url_a.rstrip("/"), url_b.rstrip("/")
        self.blocked_links.discard((a, b))
        self.blocked_links.discard((b, a))

    def _dispatch(
        self,
        method: str,
        sender_url: str,
        target_url: str,
        **kwargs: Any,
    ) -> Any:
        parsed = urlparse(target_url)
        peer_base = f"{parsed.scheme}://{parsed.netloc}"
        if (sender_url, peer_base) in self.blocked_links:
            raise ConnectionError(f"Network partition between {sender_url} and {peer_base}")
        client = self.clients.get(peer_base)
        if client is None:
            raise ConnectionError(f"Unknown peer: {peer_base}")
        path = parsed.path or "/"
        params = kwargs.get("params")
        json_body = kwargs.get("json")
        if method == "GET":
            return client.get(path, params=params)
        return client.post(path, json=json_body, params=params)


class TestNodeAPI:
    def test_all_endpoints_are_synchronous_def(self) -> None:
        app = create_app()
        api_routes = [r for r in app.routes if isinstance(r, APIRoute)]
        assert len(api_routes) >= 8

        for route in api_routes:
            assert not inspect.iscoroutinefunction(route.endpoint), (
                f"Endpoint {route.path} ({route.endpoint.__name__}) must be synchronous `def`"
            )

    def test_wallet_chain_balance_validate_and_strict_int_api(self) -> None:
        node = BlockchainNode(Blockchain(difficulty=1, mining_reward=50))
        client = TestClient(create_app(node))

        w_resp = client.post("/wallet/new")
        assert w_resp.status_code == 200
        wallet_data = w_resp.json()
        assert derive_address(wallet_data["public_key"]) == wallet_data["address"]

        chain_resp = client.get("/chain")
        assert chain_resp.status_code == 200
        assert chain_resp.json()["length"] == 1

        val_resp = client.get("/chain/validate")
        assert val_resp.status_code == 200
        assert val_resp.json()["valid"] is True

        mine_resp = client.post("/mine", json={"miner_address": wallet_data["address"]})
        assert mine_resp.status_code == 200

        bal_resp = client.get(f"/balance/{wallet_data['address']}")
        assert bal_resp.status_code == 200
        assert bal_resp.json()["balance"] == 50
        assert type(bal_resp.json()["balance"]) is int

        alice = Wallet.from_private_key(wallet_data["private_key"])
        bob = Wallet.generate()
        bad_float_resp = client.post(
            "/transactions/new",
            json={
                "sender": alice.address,
                "sender_pubkey": alice.public_key,
                "recipient": bob.address,
                "amount": 10.5,
                "fee": 1,
                "nonce": 0,
                "signature": "00",
            },
        )
        assert bad_float_resp.status_code == 422

        bad_sig_resp = client.post(
            "/transactions/new",
            json={
                "sender": alice.address,
                "sender_pubkey": alice.public_key,
                "recipient": bob.address,
                "amount": 10,
                "fee": 1,
                "nonce": 0,
                "signature": "deadbeef",
            },
        )
        assert bad_sig_resp.status_code == 400


class TestP2PBroadcastAndConsensus:
    def test_transaction_and_block_broadcast_across_three_nodes(self) -> None:
        net = InMemoryPeerNetwork()
        _, c1 = net.add_node("http://node1:5000", difficulty=1, mining_reward=50)
        _, c2 = net.add_node("http://node2:5000", difficulty=1, mining_reward=50)
        _, c3 = net.add_node("http://node3:5000", difficulty=1, mining_reward=50)

        assert c1.post("/peers/register", json={"peers": ["http://node2:5000"]}).status_code == 200
        assert (
            c2.post(
                "/peers/register",
                json={"peers": ["http://node1:5000", "http://node3:5000"]},
            ).status_code
            == 200
        )
        assert c3.post("/peers/register", json={"peers": ["http://node2:5000"]}).status_code == 200

        alice = Wallet.generate()
        bob = Wallet.generate()
        miner = Wallet.generate()

        mine1 = c1.post("/mine", json={"miner_address": alice.address})
        assert mine1.status_code == 200

        for client in (c1, c2, c3):
            assert client.get("/chain").json()["length"] == 2
            assert client.get(f"/balance/{alice.address}").json()["balance"] == 50

        tx = Transaction.create_signed(alice, bob.address, amount=20, fee=3, nonce=0)
        tx_resp = c1.post("/transactions/new", json=tx.to_dict())
        assert tx_resp.status_code == 201

        for client in (c1, c2, c3):
            mempool_txs = client.get("/mempool").json()["transactions"]
            assert [t["sender"] for t in mempool_txs] == [alice.address]
            assert len(mempool_txs) == 1

        mine2 = c3.post("/mine", json={"miner_address": miner.address})
        assert mine2.status_code == 200

        hashes = set()
        for client in (c1, c2, c3):
            chain_data = client.get("/chain").json()
            assert chain_data["length"] == 3
            hashes.add(chain_data["chain"][-1]["hash"])
            assert client.get("/mempool").json()["count"] == 0
            assert client.get(f"/balance/{alice.address}").json()["balance"] == 27
            assert client.get(f"/balance/{bob.address}").json()["balance"] == 20
            assert client.get(f"/balance/{miner.address}").json()["balance"] == 53
            assert client.get("/chain/validate").json()["valid"] is True
        assert len(hashes) == 1

    def test_fork_resolution_selects_chain_with_highest_cumulative_work_not_length(
        self,
    ) -> None:
        net = InMemoryPeerNetwork()
        _, c_long_weak = net.add_node("http://weak:5000", difficulty=1)
        _, c_short_strong = net.add_node("http://strong:5000", difficulty=3)

        miner_weak = Wallet.generate()
        miner_strong = Wallet.generate()

        for _ in range(4):
            assert c_long_weak.post("/mine", json={"miner_address": miner_weak.address}).status_code == 200

        assert c_short_strong.post("/mine", json={"miner_address": miner_strong.address}).status_code == 200

        weak_chain = c_long_weak.get("/chain").json()
        strong_chain = c_short_strong.get("/chain").json()
        assert weak_chain["length"] == 5
        assert strong_chain["length"] == 2
        assert weak_chain["cumulative_work"] == 1 + 4 * (16**1)
        assert strong_chain["cumulative_work"] == 1 + (16**3)
        assert strong_chain["cumulative_work"] > weak_chain["cumulative_work"]

        c_long_weak.post("/peers/register", json={"peer": "http://strong:5000"})
        c_short_strong.post("/peers/register", json={"peer": "http://weak:5000"})

        res_weak = c_long_weak.post("/nodes/resolve").json()
        assert res_weak["replaced"] is True
        assert res_weak["length"] == 2
        assert res_weak["cumulative_work"] == strong_chain["cumulative_work"]

        res_strong = c_short_strong.post("/nodes/resolve").json()
        assert res_strong["replaced"] is False
        assert res_strong["length"] == 2
        assert res_strong["cumulative_work"] == strong_chain["cumulative_work"]

    def test_fork_resolution_returns_orphaned_transactions_to_mempool(self) -> None:
        net = InMemoryPeerNetwork()
        _, c_a = net.add_node("http://nodeA:5000", difficulty=1, mining_reward=50)
        _, c_b = net.add_node("http://nodeB:5000", difficulty=2, mining_reward=50)

        c_a.post("/peers/register", json={"peer": "http://nodeB:5000"})
        c_b.post("/peers/register", json={"peer": "http://nodeA:5000"})

        alice = Wallet.generate()
        bob = Wallet.generate()
        charlie = Wallet.generate()
        miner_a = Wallet.generate()
        miner_b = Wallet.generate()

        assert c_a.post("/mine", json={"miner_address": alice.address}).status_code == 200
        assert c_a.post("/mine", json={"miner_address": charlie.address}).status_code == 200
        assert c_b.get("/chain").json()["length"] == 3

        net.isolate("http://nodeA:5000", "http://nodeB:5000")

        tx_shared = Transaction.create_signed(charlie, bob.address, amount=10, fee=1, nonce=0)
        tx_orphan = Transaction.create_signed(alice, bob.address, amount=25, fee=2, nonce=0)

        assert c_a.post("/transactions/new", json=tx_shared.to_dict()).status_code == 201
        assert c_a.post("/transactions/new", json=tx_orphan.to_dict()).status_code == 201
        assert c_a.post("/mine", json={"miner_address": miner_a.address}).status_code == 200
        assert c_a.get("/mempool").json()["count"] == 0

        assert c_b.post("/transactions/new", json=tx_shared.to_dict()).status_code == 201
        assert c_b.post("/mine", json={"miner_address": miner_b.address}).status_code == 200
        assert c_b.post("/mine", json={"miner_address": miner_b.address}).status_code == 200

        net.reconnect("http://nodeA:5000", "http://nodeB:5000")
        resolve = c_a.post("/nodes/resolve").json()

        assert resolve["replaced"] is True
        assert resolve["returned_to_mempool"] == [tx_orphan.tx_hash]

        mempool_a = c_a.get("/mempool").json()
        assert mempool_a["count"] == 1
        returned_tx = Transaction.from_dict(mempool_a["transactions"][0])
        assert returned_tx.tx_hash == tx_orphan.tx_hash
        assert returned_tx.is_coinbase is False

        assert c_a.post("/mine", json={"miner_address": miner_a.address}).status_code == 200
        assert c_a.get("/mempool").json()["count"] == 0
        assert c_a.get(f"/balance/{bob.address}").json()["balance"] == 10 + 25
        assert c_a.get("/chain/validate").json()["valid"] is True


class TestNodeConfiguration:
    def test_cli_and_env_config_and_self_peer_exclusion(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        storage_env = str(tmp_path / "env_chain.json")
        storage_cli = str(tmp_path / "cli_chain.json")

        monkeypatch.setenv("NODE_PORT", "5001")
        monkeypatch.setenv("STORAGE_PATH", storage_env)
        monkeypatch.setenv("PEERS", "http://node1:5001,http://node2:5002")
        monkeypatch.setenv("NODE_URL", "http://node1:5001")
        monkeypatch.setenv("DIFFICULTY", "3")
        monkeypatch.setenv("MAX_TX_PER_BLOCK", "7")

        env_cfg = parse_config([])
        assert env_cfg.port == 5001
        assert env_cfg.storage_path == storage_env
        assert env_cfg.peers == ("http://node1:5001", "http://node2:5002")
        assert env_cfg.difficulty == 3
        assert env_cfg.max_tx_per_block == 7

        node = create_node_from_config(env_cfg)
        assert node.get_peers_snapshot() == ["http://node2:5002"]

        cli_cfg = parse_config(
            [
                "--port",
                "6000",
                "--storage",
                storage_cli,
                "--peers",
                "http://peerA:6001,http://peerB:6002",
                "--difficulty",
                "1",
            ]
        )
        assert cli_cfg.port == 6000
        assert cli_cfg.storage_path == storage_cli
        assert cli_cfg.peers == ("http://peerA:6001", "http://peerB:6002")
        assert cli_cfg.difficulty == 1
