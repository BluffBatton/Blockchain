from __future__ import annotations

import argparse
from dataclasses import dataclass
import os
from pathlib import Path
import threading
from typing import Any, Callable
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field, StrictInt
import requests
import uvicorn

from src.block import Block
from src.blockchain import (
    DEFAULT_ADJUSTMENT_INTERVAL,
    DEFAULT_DIFFICULTY,
    DEFAULT_MAX_TX_PER_BLOCK,
    DEFAULT_MINING_REWARD,
    DEFAULT_TARGET_BLOCK_TIME,
    Blockchain,
)
from src.transaction import Transaction
from src.wallet import Wallet


def normalize_peer_url(url: str) -> str:
    cleaned = url.strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Invalid peer URL: {url!r}")
    return f"{parsed.scheme}://{parsed.netloc}"


class TransactionPayload(BaseModel):
    sender: str = Field(..., min_length=1)
    sender_pubkey: str
    recipient: str = Field(..., min_length=1)
    amount: StrictInt
    fee: StrictInt
    nonce: StrictInt
    signature: str


class MinePayload(BaseModel):
    miner_address: str | None = None


class PeersRegisterPayload(BaseModel):
    peers: list[str] | None = None
    peer: str | None = None


@dataclass
class NodeConfig:
    host: str = "0.0.0.0"
    port: int = 5000
    storage_path: str | None = None
    peers: tuple[str, ...] = ()
    difficulty: int = DEFAULT_DIFFICULTY
    mining_reward: int = DEFAULT_MINING_REWARD
    max_tx_per_block: int = DEFAULT_MAX_TX_PER_BLOCK
    adjustment_interval: int = DEFAULT_ADJUSTMENT_INTERVAL
    target_block_time: int | float = DEFAULT_TARGET_BLOCK_TIME
    node_url: str | None = None


class BlockchainNode:

    def __init__(
        self,
        blockchain: Blockchain | None = None,
        *,
        peers: list[str] | tuple[str, ...] | None = None,
        node_url: str | None = None,
        http_get: Callable[..., Any] | None = None,
        http_post: Callable[..., Any] | None = None,
        request_timeout: float = 3.0,
    ) -> None:
        self.blockchain = blockchain if blockchain is not None else Blockchain()
        self.lock = threading.Lock()
        self.default_wallet = Wallet.generate()
        self.node_url: str | None = (
            normalize_peer_url(node_url) if node_url else None
        )
        self.peers: set[str] = set()
        self._http_get = http_get if http_get is not None else requests.get
        self._http_post = http_post if http_post is not None else requests.post
        self.request_timeout = request_timeout

        if peers:
            self.register_peers(peers)

    def register_peers(self, peer_urls: list[str] | tuple[str, ...]) -> list[str]:
        normalized: list[str] = []
        for raw_url in peer_urls:
            if not raw_url or not raw_url.strip():
                continue
            url = normalize_peer_url(raw_url)
            if self.node_url and url == self.node_url:
                continue
            normalized.append(url)

        with self.lock:
            self.peers.update(normalized)
            return sorted(self.peers)

    def get_peers_snapshot(self) -> list[str]:
        with self.lock:
            return sorted(self.peers)

    def broadcast_transaction(self, tx: Transaction) -> None:
        peers = self.get_peers_snapshot()
        payload = tx.to_dict()
        for peer in peers:
            try:
                self._http_post(
                    f"{peer}/transactions/new",
                    json=payload,
                    params={"broadcast": "true"},
                    timeout=self.request_timeout,
                )
            except Exception:
                continue

    def broadcast_block(self, block: Block) -> None:
        peers = self.get_peers_snapshot()
        payload = block.to_dict()
        for peer in peers:
            try:
                self._http_post(
                    f"{peer}/blocks/receive",
                    json=payload,
                    timeout=self.request_timeout,
                )
            except Exception:
                continue

    def resolve_conflicts(self) -> dict[str, Any]:
        peers = self.get_peers_snapshot()
        fetched_chains: list[tuple[str, list[Block]]] = []

        for peer in peers:
            try:
                response = self._http_get(
                    f"{peer}/chain",
                    timeout=self.request_timeout,
                )
                if response.status_code != 200:
                    continue
                data = response.json()
                raw_chain = data.get("chain")
                if not isinstance(raw_chain, list) or not raw_chain:
                    continue
                candidate = [Block.from_dict(b) for b in raw_chain]
                fetched_chains.append((peer, candidate))
            except Exception:
                continue

        with self.lock:
            best_chain: list[Block] | None = None
            best_work = self.blockchain.calculate_cumulative_work()

            for _peer, candidate in fetched_chains:
                if not self.blockchain.is_chain_valid(candidate):
                    continue
                candidate_work = self.blockchain.calculate_cumulative_work(candidate)
                if candidate_work > best_work:
                    best_work = candidate_work
                    best_chain = candidate

            if best_chain is None:
                return {
                    "replaced": False,
                    "message": "Current chain has the highest cumulative work",
                    "length": len(self.blockchain.chain),
                    "cumulative_work": self.blockchain.calculate_cumulative_work(),
                    "returned_to_mempool": [],
                }

            replaced, reason, returned_txs = self.blockchain.replace_chain(best_chain)
            return {
                "replaced": replaced,
                "message": reason,
                "length": len(self.blockchain.chain),
                "cumulative_work": self.blockchain.calculate_cumulative_work(),
                "returned_to_mempool": [tx.tx_hash for tx in returned_txs],
            }


def create_app(node: BlockchainNode | None = None) -> FastAPI:
    active_node = node if node is not None else BlockchainNode()
    app = FastAPI(title="Python Blockchain Node", version="1.0.0")
    app.state.node = active_node

    @app.post("/wallet/new")
    def create_wallet() -> dict[str, str]:
        wallet = Wallet.generate()
        return wallet.to_dict()

    @app.post("/transactions/new", status_code=201)
    def submit_transaction(
        payload: TransactionPayload,
        broadcast: bool = Query(default=True),
    ) -> dict[str, Any]:
        try:
            tx = Transaction(
                sender=payload.sender,
                sender_pubkey=payload.sender_pubkey,
                recipient=payload.recipient,
                amount=payload.amount,
                fee=payload.fee,
                nonce=payload.nonce,
                signature=payload.signature,
            )
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        with active_node.lock:
            accepted, reason = active_node.blockchain.add_transaction(tx)

        if not accepted:
            raise HTTPException(status_code=400, detail=reason)

        if broadcast:
            active_node.broadcast_transaction(tx)

        return {
            "message": reason,
            "tx_hash": tx.tx_hash,
            "transaction": tx.to_dict(),
        }

    @app.post("/mine")
    def mine_block(payload: MinePayload | None = None) -> dict[str, Any]:
        miner_address = (
            payload.miner_address
            if payload is not None and payload.miner_address
            else active_node.default_wallet.address
        )

        with active_node.lock:
            try:
                block = active_node.blockchain.mine_block(miner_address)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            work = active_node.blockchain.calculate_cumulative_work()

        active_node.broadcast_block(block)

        return {
            "message": "New block mined",
            "block": block.to_dict(),
            "cumulative_work": work,
        }

    @app.post("/blocks/receive")
    def receive_block(block_data: dict[str, Any]) -> dict[str, Any]:
        try:
            block = Block.from_dict(block_data)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=f"Malformed block: {exc}") from exc

        need_resolve = False
        with active_node.lock:
            if any(existing.hash == block.hash for existing in active_node.blockchain.chain):
                return {
                    "accepted": False,
                    "message": "Block already known",
                    "block_hash": block.hash,
                }

            accepted, reason = active_node.blockchain.add_block(block)
            if not accepted:
                tip_index = active_node.blockchain.last_block.index
                if block.index >= tip_index:
                    need_resolve = True

        if accepted:
            active_node.broadcast_block(block)
            return {
                "accepted": True,
                "message": reason,
                "block_hash": block.hash,
            }

        if need_resolve:
            resolve_result = active_node.resolve_conflicts()
            return {
                "accepted": bool(resolve_result["replaced"]),
                "message": resolve_result["message"],
                "resolved": resolve_result,
            }

        raise HTTPException(status_code=400, detail=reason)

    @app.get("/chain")
    def get_chain() -> dict[str, Any]:
        with active_node.lock:
            chain_dicts = [block.to_dict() for block in active_node.blockchain.chain]
            mempool_dicts = [
                tx.to_dict() for tx in active_node.blockchain.mempool.get_all_transactions()
            ]
            return {
                "length": len(chain_dicts),
                "cumulative_work": active_node.blockchain.calculate_cumulative_work(),
                "difficulty": active_node.blockchain.current_difficulty,
                "chain": chain_dicts,
                "mempool": mempool_dicts,
            }

    @app.get("/mempool")
    def get_mempool() -> dict[str, Any]:
        with active_node.lock:
            txs = [
                tx.to_dict() for tx in active_node.blockchain.mempool.get_all_transactions()
            ]
            return {
                "count": len(txs),
                "transactions": txs,
            }

    @app.get("/balance/{address}")
    def get_balance(address: str) -> dict[str, Any]:
        with active_node.lock:
            confirmed_balance = active_node.blockchain.get_balance(address)
            pending_spend = active_node.blockchain.mempool.get_pending_spend(address)
            confirmed_nonce = active_node.blockchain.get_nonce(address)
            next_nonce = active_node.blockchain.mempool.get_next_nonce(
                address, confirmed_nonce
            )
            return {
                "address": address,
                "balance": confirmed_balance,
                "pending_spend": pending_spend,
                "available_balance": confirmed_balance - pending_spend,
                "nonce": confirmed_nonce,
                "next_nonce": next_nonce,
            }

    @app.get("/chain/validate")
    def validate_chain() -> dict[str, Any]:
        with active_node.lock:
            valid, reason = active_node.blockchain.validate_chain()
            return {
                "valid": valid,
                "message": reason,
                "length": len(active_node.blockchain.chain),
                "cumulative_work": active_node.blockchain.calculate_cumulative_work(),
            }

    @app.post("/peers/register")
    def register_peers(payload: PeersRegisterPayload) -> dict[str, Any]:
        incoming: list[str] = []
        if payload.peer:
            incoming.append(payload.peer)
        if payload.peers:
            incoming.extend(payload.peers)
        if not incoming:
            raise HTTPException(
                status_code=400,
                detail="Provide 'peer' or non-empty 'peers' list",
            )

        try:
            peers = active_node.register_peers(incoming)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        return {
            "message": "Peers registered",
            "peers": peers,
        }

    @app.get("/peers")
    def list_peers() -> dict[str, Any]:
        return {"peers": active_node.get_peers_snapshot()}

    @app.post("/nodes/resolve")
    def resolve_nodes() -> dict[str, Any]:
        return active_node.resolve_conflicts()

    return app


def parse_config(argv: list[str] | None = None) -> NodeConfig:
    env_peers = [
        p.strip()
        for p in os.environ.get("PEERS", "").split(",")
        if p.strip()
    ]

    parser = argparse.ArgumentParser(description="Run a Python Blockchain P2P Node")
    parser.add_argument(
        "--host",
        default=os.environ.get("NODE_HOST", "0.0.0.0"),
        help="Bind host address",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("NODE_PORT", "5000")),
        help="HTTP server port",
    )
    parser.add_argument(
        "--storage",
        default=os.environ.get("STORAGE_PATH") or None,
        help="Path to JSON blockchain storage file",
    )
    parser.add_argument(
        "--peers",
        default=None,
        help="Comma-separated list of initial peer URLs",
    )
    parser.add_argument(
        "--difficulty",
        type=int,
        default=int(os.environ.get("DIFFICULTY", str(DEFAULT_DIFFICULTY))),
        help="Initial mining difficulty",
    )
    parser.add_argument(
        "--mining-reward",
        type=int,
        default=int(os.environ.get("MINING_REWARD", str(DEFAULT_MINING_REWARD))),
        help="Fixed block mining reward (int)",
    )
    parser.add_argument(
        "--max-tx-per-block",
        type=int,
        default=int(
            os.environ.get("MAX_TX_PER_BLOCK", str(DEFAULT_MAX_TX_PER_BLOCK))
        ),
        help="Maximum user transactions per block",
    )
    parser.add_argument(
        "--adjustment-interval",
        type=int,
        default=int(
            os.environ.get("ADJUSTMENT_INTERVAL", str(DEFAULT_ADJUSTMENT_INTERVAL))
        ),
        help="Number of blocks between difficulty adjustments",
    )
    parser.add_argument(
        "--target-block-time",
        type=int,
        default=int(
            os.environ.get("TARGET_BLOCK_TIME", str(DEFAULT_TARGET_BLOCK_TIME))
        ),
        help="Target block interval in seconds",
    )
    parser.add_argument(
        "--node-url",
        default=os.environ.get("NODE_URL") or None,
        help="Public URL of this node (excluded from self-registration as peer)",
    )

    args = parser.parse_args(argv)
    peers = (
        tuple(p.strip() for p in args.peers.split(",") if p.strip())
        if args.peers is not None
        else tuple(env_peers)
    )

    return NodeConfig(
        host=args.host,
        port=args.port,
        storage_path=args.storage,
        peers=peers,
        difficulty=args.difficulty,
        mining_reward=args.mining_reward,
        max_tx_per_block=args.max_tx_per_block,
        adjustment_interval=args.adjustment_interval,
        target_block_time=args.target_block_time,
        node_url=args.node_url,
    )


def create_node_from_config(config: NodeConfig) -> BlockchainNode:
    blockchain = Blockchain(
        difficulty=config.difficulty,
        mining_reward=config.mining_reward,
        adjustment_interval=config.adjustment_interval,
        target_block_time=config.target_block_time,
        max_tx_per_block=config.max_tx_per_block,
        storage_path=Path(config.storage_path) if config.storage_path else None,
    )
    return BlockchainNode(
        blockchain=blockchain,
        peers=config.peers,
        node_url=config.node_url,
    )


def main(argv: list[str] | None = None) -> None:
    config = parse_config(argv)
    node = create_node_from_config(config)
    app = create_app(node)
    uvicorn.run(app, host=config.host, port=config.port)


if __name__ == "__main__":
    main()
