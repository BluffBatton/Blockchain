from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import statistics
import sys
import time

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.block import Block
from src.blockchain import proof_of_work
from src.transaction import Transaction


def _configure_utf8_stdout() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass


def benchmark_difficulty(difficulty: int, runs: int) -> tuple[list[float], list[int]]:
    durations: list[float] = []
    nonces: list[int] = []

    for run_idx in range(runs):
        prev_hash = hashlib.sha256(
            f"benchmark-diff-{difficulty}-run-{run_idx}".encode("utf-8")
        ).hexdigest()
        coinbase = Transaction.create_coinbase(
            recipient="benchmark_miner_address",
            amount=50,
            nonce=run_idx,
        )
        block = Block(
            index=run_idx + 1,
            timestamp=1700000000 + run_idx,
            previous_hash=prev_hash,
            transactions=[coinbase],
            difficulty=difficulty,
            nonce=0,
        )

        start = time.perf_counter()
        proof_of_work(block)
        elapsed = time.perf_counter() - start

        assert block.hash.startswith("0" * difficulty)
        durations.append(max(elapsed, 1e-6))
        nonces.append(block.nonce + 1)

    return durations, nonces


def print_summary_table(results: dict[int, tuple[list[float], list[int]]]) -> None:
    header = (
        f"{'Difficulty':>10} | {'Runs':>4} | {'Mean (s)':>11} | "
        f"{'Std (s)':>11} | {'Min (s)':>11} | {'Max (s)':>11} | {'Avg Hashes':>12}"
    )
    sep = "-" * len(header)
    print("\nProof of Work Benchmark Results:")
    print(sep)
    print(header)
    print(sep)
    for diff in sorted(results):
        times, hashes = results[diff]
        mean_t = statistics.mean(times)
        std_t = statistics.stdev(times) if len(times) > 1 else 0.0
        min_t = min(times)
        max_t = max(times)
        avg_h = statistics.mean(hashes)
        print(
            f"{diff:>10} | {len(times):>4} | {mean_t:>11.5f} | "
            f"{std_t:>11.5f} | {min_t:>11.5f} | {max_t:>11.5f} | {avg_h:>12.1f}"
        )
    print(sep)


def plot_benchmark(
    results: dict[int, tuple[list[float], list[int]]],
    output_path: Path,
) -> None:
    difficulties = sorted(results)
    means = [statistics.mean(results[d][0]) for d in difficulties]
    mins = [min(results[d][0]) for d in difficulties]
    maxs = [max(results[d][0]) for d in difficulties]

    lower_err = [max(m - mn, 0.0) for m, mn in zip(means, mins)]
    upper_err = [max(mx - m, 0.0) for m, mx in zip(means, maxs)]

    fig, ax = plt.subplots(figsize=(9, 5.5))

    for d in difficulties:
        times = results[d][0]
        ax.scatter(
            [d] * len(times),
            times,
            color="#4C78A8",
            alpha=0.35,
            s=26,
            zorder=2,
            label="Individual runs" if d == difficulties[0] else None,
        )

    ax.errorbar(
        difficulties,
        means,
        yerr=[lower_err, upper_err],
        fmt="-o",
        color="#1F4E79",
        ecolor="#E45756",
        elinewidth=2.0,
        capsize=6,
        markersize=7,
        linewidth=2.0,
        zorder=4,
        label="Mean time (error bars: min-max)",
    )

    base_d = difficulties[0]
    base_mean = means[0]
    theoretical = [base_mean * (16 ** (d - base_d)) for d in difficulties]
    ax.plot(
        difficulties,
        theoretical,
        linestyle="--",
        color="#888888",
        linewidth=1.5,
        zorder=3,
        label="Theoretical O(16^d) scaling",
    )

    for d, mean_val, max_val in zip(difficulties, means, maxs):
        ax.annotate(
            f"{mean_val:.4f}s",
            xy=(d, max_val),
            xytext=(0, 8),
            textcoords="offset points",
            ha="center",
            fontsize=9,
            fontweight="bold",
            color="#1F4E79",
        )

    ax.set_yscale("log")
    ax.set_xticks(difficulties)
    ax.set_xlabel("Difficulty (leading hex zeros)", fontsize=11)
    ax.set_ylabel("Mining time, seconds (log scale)", fontsize=11)
    ax.set_title(
        f"Proof of Work Mining Time vs. Difficulty ({len(results[difficulties[0]][0])} runs/level)",
        fontsize=12,
        fontweight="bold",
    )
    ax.grid(True, which="both", linestyle=":", linewidth=0.7, alpha=0.7)
    ax.legend(loc="upper left", frameon=True)

    ymin = min(mins) * 0.5
    ymax = max(max(maxs), max(theoretical)) * 3.0
    ax.set_ylim(ymin, ymax)

    fig.tight_layout()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output_path, dpi=150)
    plt.close(fig)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Benchmark PoW mining time across difficulties")
    parser.add_argument(
        "--difficulties",
        default="2,3,4,5",
        help="Comma-separated list of difficulty levels (default: 2,3,4,5)",
    )
    parser.add_argument(
        "--runs",
        type=int,
        default=10,
        help="Number of runs per difficulty level (default: 10)",
    )
    parser.add_argument(
        "--output",
        default=str(PROJECT_ROOT / "benchmark.png"),
        help="Output path for the PNG chart (default: benchmark.png)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    _configure_utf8_stdout()
    args = parse_args(argv)

    difficulties = [int(x.strip()) for x in args.difficulties.split(",") if x.strip()]
    if len(difficulties) < 4:
        raise ValueError("Provide at least 4 difficulty levels")
    if args.runs < 10:
        raise ValueError("Use at least 10 runs per difficulty level")

    results: dict[int, tuple[list[float], list[int]]] = {}
    for diff in difficulties:
        print(f"Benchmarking difficulty {diff} ({args.runs} runs)...", flush=True)
        durations, hashes = benchmark_difficulty(diff, args.runs)
        results[diff] = (durations, hashes)

    print_summary_table(results)

    output_path = Path(args.output)
    plot_benchmark(results, output_path)
    print(f"\nChart saved to: {output_path}")


if __name__ == "__main__":
    main()
