# Python Blockchain From Scratch

A Proof-of-Work blockchain built from scratch in Python 3.10+ without external blockchain frameworks. Includes ECDSA (`secp256k1`) cryptographic wallets, deterministic transactions, custom SHA-256 Merkle trees, a 4-check mempool, dynamic difficulty adjustment, fee-prioritized block assembly with per-block transaction limits, and a FastAPI P2P network featuring cumulative-work fork resolution ($\sum 16^{\text{difficulty}}$) and orphaned transaction recovery back into the mempool.

## Design Highlights

1. **Strict integer accounting:** All monetary values (`amount`, `fee`, block rewards, balances) are stored and computed strictly as `int` (`float` and `bool` are rejected in both core modules and the FastAPI layer via `StrictInt`).
2. **Public key address binding:** Every standard transaction carries `sender_pubkey`; verification first checks `SHA-256(sender_pubkey) == sender` before validating the ECDSA signature.
3. **Non-blocking FastAPI node:** All endpoints in `src/node.py` are synchronous `def` handlers (executed in FastAPI's worker threadpool), shared state is protected by `threading.Lock`, and outbound peer HTTP calls run outside the lock.
4. **Core isolation:** `wallet.py`, `transaction.py`, `merkle.py`, `block.py`, `mempool.py`, and `blockchain.py` have zero imports from `fastapi`, `requests`, or `httpx`.

## Project Structure

```text
├── src/
│   ├── wallet.py        # ECDSA (secp256k1), SHA-256 addresses, deterministic signing & verification
│   ├── transaction.py   # Transaction model, coinbase support, deterministic JSON serialization
│   ├── merkle.py        # Custom SHA-256 Merkle tree (duplicates last hash on odd levels)
│   ├── block.py         # Block header, body, deterministic SHA-256 header hash
│   ├── mempool.py       # Transaction pool with 4 validation checks
│   ├── blockchain.py    # Genesis block, PoW, difficulty adjustment, fee selection, validation, JSON storage
│   └── node.py          # FastAPI REST API, P2P broadcast, cumulative-work consensus
├── tests/
│   ├── test_wallet_tx.py
│   ├── test_mempool_merkle.py
│   ├── test_blockchain.py
│   └── test_network.py
├── scripts/
│   ├── demo_attacks.py  # Demonstration of 5 attacks and cryptographic defenses
│   ├── demo_fork.py     # 3-node artificial fork, cumulative-work resolution, and mempool return
│   └── benchmark.py     # PoW mining benchmark and logarithmic chart generator (benchmark.png)
├── Dockerfile
├── docker-compose.yml   # 5-node network (ports 5001-5005)
├── requirements.txt
└── benchmark.png
```

## Setup

```bash
python -m venv .venv
```

Activate the virtual environment and install dependencies:

- **Windows (PowerShell):**
  ```powershell
  .\.venv\Scripts\Activate.ps1
  pip install -r requirements.txt
  ```
- **Linux / macOS:**
  ```bash
  source .venv/bin/activate
  pip install -r requirements.txt
  ```

## Running 3 Nodes Locally

### Windows (PowerShell - single command)

```powershell
5001,5002,5003 | ForEach-Object { Start-Process .\.venv\Scripts\python.exe -ArgumentList "-m","src.node","--port","$_","--node-url","http://127.0.0.1:$_","--storage","data/chain_$_.json","--peers","http://127.0.0.1:5001,http://127.0.0.1:5002,http://127.0.0.1:5003" }
```

### Linux / macOS (Bash - single command)

```bash
for p in 5001 5002 5003; do python -m src.node --port $p --node-url http://127.0.0.1:$p --storage data/chain_$p.json --peers http://127.0.0.1:5001,http://127.0.0.1:5002,http://127.0.0.1:5003 & done
```

Quick check:

```bash
curl -X POST http://127.0.0.1:5001/wallet/new
curl -X POST http://127.0.0.1:5001/mine -H "Content-Type: application/json" -d "{}"
curl http://127.0.0.1:5002/chain
curl http://127.0.0.1:5003/chain/validate
```

## Running a 5-Node Network with Docker Compose

```bash
docker compose up --build
```

This starts 5 interconnected nodes on ports `5001`-`5005`:
- `http://localhost:5001` (`node1`)
- `http://localhost:5002` (`node2`)
- `http://localhost:5003` (`node3`)
- `http://localhost:5004` (`node4`)
- `http://localhost:5005` (`node5`)

Stop and remove containers and volumes:

```bash
docker compose down -v
```

## REST API Reference

| Method & Endpoint | Description |
| --- | --- |
| `POST /wallet/new` | Generate a new wallet (`address`, `public_key`, `private_key`) |
| `POST /transactions/new` | Validate, enqueue into mempool, and broadcast a signed transaction |
| `POST /mine` | Mine a new block (selecting highest-fee transactions) and broadcast to peers |
| `GET /chain` | Return the current chain, cumulative work, difficulty, and mempool |
| `GET /balance/{address}` | Return confirmed balance, pending spend, available balance, and nonce |
| `GET /chain/validate` | Run full cryptographic and state validation on the chain |
| `POST /peers/register` | Register peer URLs (`{"peer": "..."}` or `{"peers": [...]}`) |
| `POST /nodes/resolve` | Synchronize with peers and adopt the valid chain with highest cumulative work ($\sum 16^{\text{difficulty}}$) |

## Running Tests

```bash
pytest -v
```

The test suite includes 40 automated tests covering wallets, transactions, Merkle trees, blocks, mempool rules, Proof of Work, difficulty adjustment, fee-priority selection, JSON persistence, full chain validation, P2P broadcast, and fork resolution.

## Demonstration Scripts & Benchmark

1. **5-Attack Defense Demo** (old block amount tampering, block re-mining with `previous_hash` break, forged signature & `sender_pubkey` substitution, double spend, and confirmed transaction replay):
   ```bash
   python scripts/demo_attacks.py
   ```
2. **3-Node Live Fork Demo** (network partition, diverging branches, reconnection, switching to the higher-work chain, and returning orphaned transactions to the mempool):
   ```bash
   python scripts/demo_fork.py
   ```
3. **Proof of Work Benchmark** (difficulties 2, 3, 4, and 5 with 10 runs each; prints summary statistics and generates `benchmark.png` with a logarithmic time axis and min-max error bars):
   ```bash
   python scripts/benchmark.py
   ```
