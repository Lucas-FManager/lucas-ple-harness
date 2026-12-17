"""Pure-Python high-speed verifiers and shard workflow planners."""

from __future__ import annotations

import math
import os
import re
from collections.abc import Iterable, Sequence

_ASSIGN_RE = re.compile(r"^\s*r(\d+)\s*=\s*(.+?)\s*$")
_BINOP_RE = re.compile(r"^r(\d+)\s*([+\-*/&|^]|//)\s*r(\d+)$")
_OPS = {
    "+": int.__add__, "-": int.__sub__, "*": int.__mul__,
    "/": lambda a, b: a // b if b else 0, "//": lambda a, b: a // b if b else 0,
    "&": int.__and__, "|": int.__or__, "^": int.__xor__,
}


def _prepare_squares(squares: Sequence[Sequence[float]], margin: float) -> list[tuple[float, float, float, float, float]]:
    if not math.isfinite(float(margin)):
        raise ValueError("margin must be finite")
    pts: list[tuple[float, float, float, float, float]] = []
    cos, sin = math.cos, math.sin
    for sq in squares:
        x, y, ang = float(sq[0]), float(sq[1]), float(sq[2])
        if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(ang)):
            raise ValueError("square coordinates and angle must be finite")
        c, s = cos(ang), sin(ang)
        pts.append((x, y, c, s, 0.5 * (abs(c) + abs(s))))
    return pts


def _sat_pair(a: tuple[float, float, float, float, float], b: tuple[float, float, float, float, float], margin: float) -> bool:
    ax, ay, ac, as_, ar = a
    bx, by, bc, bs, br = b
    dx, dy = bx - ax, by - ay
    rsum = ar + br + margin
    if abs(dx) >= rsum or abs(dy) >= rsum:
        return False
    thresh = 0.5 + 0.5 * (abs(ac * bc + as_ * bs) + abs(as_ * bc - ac * bs)) + margin
    return (
        abs(dx * ac + dy * as_) < thresh and abs(-dx * as_ + dy * ac) < thresh
        and abs(dx * bc + dy * bs) < thresh and abs(-dx * bs + dy * bc) < thresh
    )


def has_overlap_naive(squares: Sequence[Sequence[float]], margin: float = 0.0) -> bool:
    """O(N^2) Separating Axis Theorem overlap check for unit squares."""
    pts = _prepare_squares(squares, margin)
    for i, ai in enumerate(pts):
        for j in range(i + 1, len(pts)):
            if _sat_pair(ai, pts[j], margin):
                return True
    return False


def has_overlap_spatial(squares: Sequence[Sequence[float]], margin: float = 0.0) -> bool:
    """2D spatial grid hash + exact SAT check on neighbor cells (identical to naive)."""
    pts = _prepare_squares(squares, margin)
    if len(pts) <= 1:
        return False
    max_rsum = 2.0 * max(p[4] for p in pts) + margin
    if max_rsum <= 0.0:
        return False
    min_x, min_y = min(p[0] for p in pts), min(p[1] for p in pts)
    scale = max(abs(p[0]) + abs(p[1]) for p in pts)
    cell = max_rsum * (1.0 + 1e-9) + max(1e-6, scale * 1e-11)
    floor = math.floor

    grid: dict[tuple[int, int], list[tuple[float, float, float, float, float]]] = {}
    for p in pts:
        grid.setdefault((floor((p[0] - min_x) / cell), floor((p[1] - min_y) / cell)), []).append(p)

    fwd = ((1, 0), (-1, 1), (0, 1), (1, 1))
    get_cell = grid.get
    for (gx, gy), bucket in grid.items():
        for i, ai in enumerate(bucket):
            for j in range(i + 1, len(bucket)):
                if _sat_pair(ai, bucket[j], margin):
                    return True
        for ox, oy in fwd:
            nb = get_cell((gx + ox, gy + oy))
            if nb is not None:
                for ai in bucket:
                    for bj in nb:
                        if _sat_pair(ai, bj, margin):
                            return True
    return False


def check_monotonic_bounds(Ls: Sequence[float], tol: float = 0.0) -> bool:
    """Check monotonic non-increasing bounds L[i] + tol >= L[i+1] with no NaNs."""
    vals = [float(v) for v in Ls]
    if any(math.isnan(v) for v in vals):
        return False
    return all(vals[i] + tol >= vals[i + 1] for i in range(len(vals) - 1))


def _parse_program_lines(program_lines: Iterable[str | tuple[str, int, int, int]]) -> list[tuple[str, int, int, int]]:
    ops: list[tuple[str, int, int, int]] = []
    for item in program_lines:
        if not isinstance(item, str):
            op, s1, s2, dst = item
            if op != "const" and op not in _OPS:
                raise ValueError(f"Unsupported op: {op}")
            ops.append((str(op), int(s1), int(s2), int(dst)))
            continue
        line = item.split("#", 1)[0].strip()
        if not line:
            continue
        m = _ASSIGN_RE.match(line)
        if m:
            dst, rhs = int(m.group(1)), m.group(2).strip()
            bm = _BINOP_RE.match(rhs)
            ops.append((bm.group(2), int(bm.group(1)), int(bm.group(3)), dst) if bm else ("const", int(rhs), 0, dst))
            continue
        parts = line.split()
        if len(parts) == 4 and (parts[0] == "const" or parts[0] in _OPS):
            ops.append((parts[0], int(parts[1]), int(parts[2]), int(parts[3])))
            continue
        raise ValueError(f"Cannot parse instruction line: {item!r}")
    return ops


def _eval_ops(ops: Sequence[tuple[str, int, int, int]], targets: Sequence[int],
              init_regs: dict[int, int] | Sequence[int] | None) -> tuple[list[bool], int, tuple[int, ...]]:
    regs = ({int(k): int(v) for k, v in init_regs.items()} if isinstance(init_regs, dict)
            else {i: int(v) for i, v in enumerate(init_regs)} if init_regs is not None else {})
    produced, tlist = set(regs.values()), [int(t) for t in targets]
    tset, hits_new = set(tlist), [False] * len(ops)
    for idx, (op, s1, s2, dst) in enumerate(ops):
        if op == "const":
            val = s1
        elif op in _OPS:
            val = _OPS[op](regs.get(s1, 0), regs.get(s2, 0))
        else:
            raise ValueError(f"Unsupported op: {op}")
        regs[dst] = val
        if val in tset and val not in produced:
            hits_new[idx] = True
        produced.add(val)
    mask = 0
    hvals = []
    for k, t in enumerate(tlist):
        if t in produced:
            mask |= 1 << k
            hvals.append(t)
    return hits_new, mask, tuple(hvals)


def dce_and_eval_naive(program_lines: Iterable[str | tuple[str, int, int, int]], targets: Sequence[int],
                       init_regs: dict[int, int] | Sequence[int] | None = None) -> tuple[list[tuple[str, int, int, int]], int, tuple[int, ...]]:
    """Naive O(N^2) fixed-point DCE + re-evaluation on arithmetic DAG lines."""
    ops = _parse_program_lines(program_lines)
    hits_new, _, _ = _eval_ops(ops, targets, init_regs)
    live = {i for i, hit in enumerate(hits_new) if hit}
    changed = True
    while changed:
        changed = False
        for i in list(live):
            op, s1, s2, _ = ops[i]
            if op != "const":
                for src in (s1, s2):
                    for j in range(i - 1, -1, -1):
                        if ops[j][3] == src:
                            if j not in live:
                                live.add(j)
                                changed = True
                            break
    pruned = [ops[i] for i in range(len(ops)) if i in live]
    _, mask, hvals = _eval_ops(pruned, targets, init_regs)
    return pruned, mask, hvals


def dce_and_eval_fast(ops_tuples: Sequence[tuple[str, int, int, int]], target_vals: Sequence[int],
                      init_regs: dict[int, int] | Sequence[int] | None = None) -> tuple[list[tuple[str, int, int, int]], int, tuple[int, ...]]:
    """Single-pass forward eval + O(N) backward liveness DCE (exact naive equivalence)."""
    ops = [(str(op), int(s1), int(s2), int(dst)) for op, s1, s2, dst in ops_tuples]
    hits_new, _, _ = _eval_ops(ops, target_vals, init_regs)
    needed: set[int] = set()
    keep = [False] * len(ops)
    for idx in range(len(ops) - 1, -1, -1):
        op, s1, s2, dst = ops[idx]
        if dst in needed or hits_new[idx]:
            keep[idx] = True
            needed.discard(dst)
            if op != "const":
                needed.add(s1)
                needed.add(s2)
    pruned = [ops[idx] for idx in range(len(ops)) if keep[idx]]
    _, mask, hvals = _eval_ops(pruned, target_vals, init_regs)
    return pruned, mask, hvals


def discover_shard_manifests(root_dir: str | os.PathLike[str]) -> list[str]:
    """Discover all manifest.json files at arbitrary nesting depth under root_dir."""
    root = os.fspath(root_dir)
    if not os.path.isdir(root):
        return []
    found = [os.path.join(dp, "manifest.json") for dp, _, fns in os.walk(root) if "manifest.json" in fns]
    found.sort()
    return found


def plan_task_shards(task_list_csv: str | Sequence[str], max_per_shard: int = 2) -> list[list[str]]:
    """Partition tasks into bounded shards (1 <= len(shard) <= max_per_shard) preserving order."""
    if isinstance(max_per_shard, bool) or not isinstance(max_per_shard, int) or max_per_shard < 1:
        raise ValueError("max_per_shard must be an integer >= 1")
    raw = task_list_csv.split(",") if isinstance(task_list_csv, str) else task_list_csv
    tasks = [str(t).strip() for t in raw if str(t).strip()]
    return [tasks[i : i + max_per_shard] for i in range(0, len(tasks), max_per_shard)]
