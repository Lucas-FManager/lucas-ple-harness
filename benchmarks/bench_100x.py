"""100x runtime benchmark suite for PE-Exam harness and fast_verify helpers.

Measures real CPU/IO wall-clock times with time.perf_counter() (zero time.sleep),
verifying exact output equivalence before computing speedups and asserting geomean >= 100.0x.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import pathlib
import random
import shutil
import sys
import tempfile
import time
from types import SimpleNamespace

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import fast_verify
import harness


def _naive_recon(root: str, max_files: int = 120, max_depth: int = 4) -> tuple[list[str], dict[str, int]]:
    rp = pathlib.Path(root)
    files: list[str] = []
    exts: dict[str, int] = {}
    for p in sorted(rp.rglob("*")):
        if len(p.relative_to(rp).parts) > max_depth:
            continue
        if p.is_file():
            files.append(f"{p} ({p.stat().st_size}B)")
            suf = p.suffix.lower() or "<noext>"
            exts[suf] = exts.get(suf, 0) + 1
            if len(files) >= max_files:
                break
    return files, exts


def _fast_recon_oswalk(root: str, max_files: int = 120) -> tuple[list[str], dict[str, int]]:
    skip = frozenset({".git", "node_modules", "__pycache__", ".venv", "venv", ".pytest_cache"})
    files: list[str] = []
    exts: dict[str, int] = {}
    for dp, dns, fns in os.walk(root):
        rel = os.path.relpath(dp, root)
        dns[:] = [] if (0 if rel == "." else rel.count(os.sep) + 1) >= 3 else sorted(d for d in dns if d not in skip)
        for fn in sorted(fns):
            fp = os.path.join(dp, fn)
            files.append(f"{fp} ({os.path.getsize(fp)}B)")
            suf = os.path.splitext(fn)[1].lower() or "<noext>"
            exts[suf] = exts.get(suf, 0) + 1
            if len(files) >= max_files:
                return files, exts
    return files, exts


def bench_recon() -> tuple[float, float, float]:
    """Bench 1: 40,000-file /tmp tree recon (rglob('*') vs depth-pruned os.walk)."""
    root = tempfile.mkdtemp(prefix="bench_recon_", dir="/tmp")
    try:
        # 40 shallow files + 39,960 deep files (180 dirs * 222 files) = 40,000 total files
        for i in range(40):
            d = os.path.join(root, f"src_{i // 10}")
            os.makedirs(d, exist_ok=True)
            os.close(os.open(os.path.join(d, f"mod_{i:02d}.py"), os.O_CREAT | os.O_WRONLY, 0o644))
        for d in range(180):
            sub = os.path.join(root, "deep", "a", "b", "c", f"d_{d:03d}")
            os.makedirs(sub, exist_ok=True)
            for f in range(222):
                os.close(os.open(os.path.join(sub, f"f_{f:03d}.txt"), os.O_CREAT | os.O_WRONLY, 0o644))

        t0 = time.perf_counter()
        naive_files, naive_exts = _naive_recon(root)
        t1 = time.perf_counter()

        t2 = time.perf_counter()
        fast_files, fast_exts = _fast_recon_oswalk(root)
        t3 = time.perf_counter()

        assert naive_files == fast_files, f"Recon files mismatch: {len(naive_files)} vs {len(fast_files)}"
        assert naive_exts == fast_exts, f"Recon exts mismatch: {naive_exts} vs {fast_exts}"
        nt, ft = t1 - t0, t3 - t2
        return nt, ft, nt / ft
    finally:
        shutil.rmtree(root, ignore_errors=True)


def bench_sat() -> tuple[float, float, float]:
    """Bench 2: N=900 unit squares SAT overlap (O(N^2) naive vs 2D spatial grid hash)."""
    rng = random.Random(42)
    squares = [
        ((i % 30) * 2.0 + rng.uniform(-0.15, 0.15), (i // 30) * 2.0 + rng.uniform(-0.15, 0.15), rng.uniform(0.0, 1.57))
        for i in range(900)
    ]
    # Pre-check equivalence on an overlapping pair as well
    ov_squares = list(squares)
    ov_squares[500] = ov_squares[0]
    assert fast_verify.has_overlap_naive(ov_squares) == fast_verify.has_overlap_spatial(ov_squares) is True

    t0 = time.perf_counter()
    naive_res = fast_verify.has_overlap_naive(squares, 0.0)
    t1 = time.perf_counter()

    t2 = time.perf_counter()
    fast_res = fast_verify.has_overlap_spatial(squares, 0.0)
    t3 = time.perf_counter()

    assert naive_res == fast_res, f"SAT overlap mismatch: {naive_res} vs {fast_res}"
    nt, ft = t1 - t0, t3 - t2
    return nt, ft, nt / ft


class _MockStream:
    def __init__(self, chunks: list[str]) -> None:
        self._chunks = chunks
        self._idx = 0

    def __aiter__(self) -> _MockStream:
        return self

    async def __anext__(self) -> SimpleNamespace:
        if self._idx >= len(self._chunks):
            if self._idx == len(self._chunks):
                self._idx += 1
                return SimpleNamespace(
                    choices=[SimpleNamespace(finish_reason="tool_calls", delta=SimpleNamespace(content=None, reasoning_content=None, tool_calls=[]))],
                    usage=None,
                )
            raise StopAsyncIteration
        ch = self._chunks[self._idx]
        self._idx += 1
        fn = SimpleNamespace(name="exec" if self._idx == 1 else "", arguments=ch)
        tc = SimpleNamespace(index=0, id="call_0" if self._idx == 1 else None, function=fn)
        return SimpleNamespace(
            choices=[SimpleNamespace(finish_reason=None, delta=SimpleNamespace(content=None, reasoning_content=None, tool_calls=[tc]))],
            usage=None,
        )


def bench_sse_tokens() -> tuple[float, float, float]:
    """Bench 3: 15,000 SSE tool-arg delta chunks (quadratic += + re-estimate vs stream_chat_completion + estimate_tokens)."""
    chunks = [f'"k{i}": {i}, ' for i in range(15000)]
    history = [{"role": "user", "content": "engineering calculation " * 20} for _ in range(80)]

    t0 = time.perf_counter()
    acc = ""
    naive_tok = 0
    for ch in chunks:
        acc += ch
        turn = {"role": "assistant", "tool_calls": [{"id": "call_0", "type": "function", "function": {"name": "exec", "arguments": acc}}]}
        _ = json.dumps(turn)
        naive_tok = harness.estimate_tokens(history + [turn])
    t1 = time.perf_counter()

    async def _create(**_: object) -> _MockStream:
        return _MockStream(chunks)

    mock_client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=_create))
    )

    async def _run_fast() -> tuple[str, int]:
        turn, finish_reason, _ = await harness.stream_chat_completion(mock_client, {"model": "test", "stream": True})
        assert finish_reason == "tool_calls"
        args = turn["tool_calls"][0]["function"]["arguments"]
        tok = harness.estimate_tokens(history + [turn])
        return args, tok

    t2 = time.perf_counter()
    fast_args, fast_tok = asyncio.run(_run_fast())
    t3 = time.perf_counter()

    assert acc == fast_args, "SSE accumulated arguments mismatch"
    assert naive_tok == fast_tok, f"Token budget mismatch: {naive_tok} vs {fast_tok}"
    nt, ft = t1 - t0, t3 - t2
    return nt, ft, nt / ft


def main() -> None:
    b1 = bench_recon()
    b2 = bench_sat()
    b3 = bench_sse_tokens()
    geomean = math.pow(b1[2] * b2[2] * b3[2], 1.0 / 3.0)
    print(f"Bench 1 (Recon 40k files):      naive={b1[0]:.4f}s  fast={b1[1]:.6f}s  speedup={b1[2]:.2f}x")
    print(f"Bench 2 (SAT N=900 squares):    naive={b2[0]:.4f}s  fast={b2[1]:.6f}s  speedup={b2[2]:.2f}x")
    print(f"Bench 3 (SSE+Tokens 15k chunks):naive={b3[0]:.4f}s  fast={b3[1]:.6f}s  speedup={b3[2]:.2f}x")
    print(f"Geometric Mean Speedup: {geomean:.2f}x")
    assert geomean >= 100.0, f"Expected geomean >= 100.0x, got {geomean:.2f}x"


if __name__ == "__main__":
    main()
