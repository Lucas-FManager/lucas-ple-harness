"""Executable invariant verification and counterexample witness tests."""

from __future__ import annotations

import asyncio
import base64
import json
import math
import random
from pathlib import Path
from typing import Any

import pytest
import yaml

import fast_verify
import harness
import taskbridge

REPO_ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# Category (I): Protocol & Framing Invariants (taskbridge.py, serve.py)
# ---------------------------------------------------------------------------


def test_inv_i1_clamp_totality_and_c1_witnesses() -> None:
    """INV-I.1 + C1: _clamp is total, returns exact int (never bool) in [0, MAX_COUNT]."""
    witnesses: list[tuple[Any, int]] = [
        (float("inf"), 0),
        (float("-inf"), 0),
        (float("nan"), 0),
        (10**400, taskbridge.MAX_COUNT),
        (-(10**400), 0),
        (True, 0),
        (False, 0),
        (None, 0),
        (-5, 0),
        ("42", 42),
        ("not-an-int", 0),
        (object(), 0),
    ]
    for raw, expected in witnesses:
        res = taskbridge._clamp(raw)
        assert type(res) is int
        assert 0 <= res <= taskbridge.MAX_COUNT
        assert res == expected


def test_inv_i2_sanitize_utf8_nul_and_surrogates() -> None:
    """INV-I.2: _sanitize_utf8 strips NULs and replaces lone surrogates into valid UTF-8/JSON."""
    samples = ["clean", "a\x00b\x00", "\ud800bad\udfff", "x\x00\udc00y"]
    for s in samples:
        out = taskbridge._sanitize_utf8(s)
        assert "\x00" not in out
        out.encode("utf-8")
        json.dumps(out, ensure_ascii=False, allow_nan=False)


def test_inv_i3_validate_nonempty_text_biconditional() -> None:
    """INV-I.3: _validate_nonempty_text accepts valid non-empty NUL-free UTF-8 and rejects else."""
    assert taskbridge._validate_nonempty_text("path", "/app/out.txt") == "/app/out.txt"
    for bad in ("", None, 123, "a\x00b", "\ud800"):
        with pytest.raises(taskbridge.TaskError):
            taskbridge._validate_nonempty_text("field", bad)  # type: ignore[arg-type]


def test_inv_i4_header_get_case_insensitive_first_match() -> None:
    """INV-I.4: _header_get performs case-insensitive lookup preserving insertion order."""
    hdrs = {"Content-Type": "application/json", "mcp-session-id": "s1", "MCP-SESSION-ID": "s2"}
    assert taskbridge._header_get(hdrs, "content-type") == "application/json"
    assert taskbridge._header_get(hdrs, "Mcp-Session-Id") == "s1"
    assert taskbridge._header_get(hdrs, "X-Missing") is None


def test_inv_i5_parse_mcp_payload_totality_and_id_match() -> None:
    """INV-I.5: _parse_mcp_payload is total over malformed inputs and deterministic on req_id."""
    assert taskbridge._parse_mcp_payload({}, b"   \n\t ", 1) is None
    assert taskbridge._parse_mcp_payload({}, b"\xff\xfe not-json", 1) is None
    assert taskbridge._parse_mcp_payload({"Content-Type": "text/event-stream"}, b"data: [DONE]\n", 1) is None

    # SSE without trailing newline still flushes final event.
    sse = b'event: message\ndata: {"jsonrpc":"2.0","id":1,"result":{"v":1}}\ndata: {"jsonrpc":"2.0","id":2,"result":{"v":2}}'
    # Single event block concatenates lines unless separated by blank line; invalid concat is ignored.
    assert taskbridge._parse_mcp_payload({}, sse, 1) is None

    sse_sep = (
        b'data: {"jsonrpc":"2.0","id":1,"result":{"v":1}}\n\n'
        b'data: {"jsonrpc":"2.0","id":2,"result":{"v":2}}'
    )
    assert taskbridge._parse_mcp_payload({"content-type": "text/event-stream"}, sse_sep, 1) == {
        "jsonrpc": "2.0", "id": 1, "result": {"v": 1},
    }
    assert taskbridge._parse_mcp_payload({}, sse_sep, 99)["id"] == 2  # falls back to flat[-1]

    batch = json.dumps([{"id": 10, "result": "a"}, {"id": 20, "result": "b"}]).encode("utf-8")
    assert taskbridge._parse_mcp_payload({}, batch, 10) == {"id": 10, "result": "a"}


def test_inv_i6_write_file_chunking_frame_bound_and_append() -> None:
    """INV-I.6: Session.write_file respects frame cap, chunk append sequence, and exact reassembly."""
    async def _run() -> None:
        sent_frames: list[dict[str, Any]] = []

        class _DummyWS:
            async def send(self, raw: str) -> None:
                assert len(raw.encode("utf-8")) < taskbridge.MAX_FRAME_BYTES
                sent_frames.append(json.loads(raw))

        sess = taskbridge.Session(_DummyWS(), {"type": "task", "limits": {"max_write_bytes": 40}})

        async def _fake_request(payload: dict[str, Any]) -> dict[str, Any]:
            await sess._send_frame(payload)
            return {"ok": True}

        sess._request = _fake_request  # type: ignore[method-assign]
        payload = memoryview(b"0123456789" * 9 + b"XYZ")  # 93 bytes -> 3 chunks (40, 40, 13)
        written = await sess.write_file("/app/data.bin", payload, append=False)
        assert written == 93
        assert len(sent_frames) == 3
        assert [f["append"] for f in sent_frames] == [False, True, True]
        reassembled = b"".join(base64.b64decode(f["content_b64"]) for f in sent_frames)
        assert reassembled == bytes(payload)

        sent_frames.clear()
        assert await sess.write_file("/app/empty.txt", b"", append=True) == 0
        assert len(sent_frames) == 1
        assert sent_frames[0]["content_b64"] == ""
        assert sent_frames[0]["append"] is True

    asyncio.run(_run())


def test_inv_i7_inflight_cap_and_cancel_done_frame() -> None:
    """INV-I.7: Session caps in-flight RPCs at MAX_IN_FLIGHT and _serve_connection emits done on cancel."""
    async def _run() -> None:
        frames_sent: list[dict[str, Any]] = []
        in_flight = 0
        max_seen = 0

        class _FakeWS:
            def __init__(self) -> None:
                self._delivered = False

            async def recv(self) -> str:
                return json.dumps({"type": "task", "workdir": "/app", "instruction": "x"})

            async def send(self, raw: str) -> None:
                frames_sent.append(json.loads(raw))

            def __aiter__(self) -> "_FakeWS":
                return self

            async def __anext__(self) -> str:
                if self._delivered:
                    await asyncio.sleep(10)
                    raise StopAsyncIteration
                self._delivered = True
                await asyncio.sleep(0.02)
                return json.dumps({"type": "cancel", "reason": "timeout"})

        async def _solve(session: taskbridge.Session) -> str:
            session.final_message = "kept partial"

            async def _worker(i: int) -> None:
                nonlocal in_flight, max_seen
                async with session._inflight_sem:
                    in_flight += 1
                    max_seen = max(max_seen, in_flight)
                    await asyncio.sleep(0.005)
                    in_flight -= 1

            await asyncio.gather(*(_worker(i) for i in range(16)))
            await asyncio.sleep(1.0)
            return "unreachable"

        await taskbridge._serve_connection(_FakeWS(), _solve)
        assert max_seen <= taskbridge.MAX_IN_FLIGHT
        assert any(f.get("type") == "done" and f.get("final_message") == "kept partial" for f in frames_sent)
        assert not any(f.get("type") == "error" for f in frames_sent)

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Category (II): LLM Context & Provider Invariants (harness.py)
# ---------------------------------------------------------------------------


def test_inv_ii1_sanitize_request_kwargs_rules() -> None:
    """INV-II.1: Forbidden keys/tools stripped, tool_choice normalized, Argon capped."""
    raw = {
        "model": "gemini-4-argon",
        "temperature": 0.5,
        "top_p": 0.9,
        "thinking": {"type": "enabled"},
        "none_key": None,
        "tool_choice": "required",
        "tools": [{"type": "web_search"}, {"type": "google_search"}],
        "max_completion_tokens": 120_000,
    }
    clean = harness.sanitize_request_kwargs(raw, "google-cloud/gemini-4-argon")
    for fk in harness.FORBIDDEN_REQUEST_KEYS:
        assert fk not in clean
    assert None not in clean.values()
    assert "tools" not in clean and "tool_choice" not in clean
    assert clean["max_completion_tokens"] == 65_536

    with_fn = harness.sanitize_request_kwargs(
        {"tools": [harness.BASE_TOOLS[0], {"type": "mcp"}], "tool_choice": "required"},
        "claude-opus-5-5",
    )
    assert with_fn["tool_choice"] == "auto"
    assert len(with_fn["tools"]) == 1


def test_inv_ii2_mark_claude_cache_breakpoints_and_c4_witness() -> None:
    """INV-II.2 + C4: Non-mutation, Claude-only, no top-level cache_control on empty/tool msgs."""
    c4_msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": ""},
    ]
    out = harness.mark_claude_cache_breakpoints(c4_msgs, "claude-opus-5-5")
    assert "cache_control" not in out[1]
    assert out[1]["content"] == ""
    assert isinstance(c4_msgs[0]["content"], str)  # caller unmutated

    tool_empty = [
        {"role": "system", "content": "sys"},
        {"role": "tool", "tool_call_id": "c1", "content": ""},
    ]
    out_tool = harness.mark_claude_cache_breakpoints(tool_empty, "claude-opus-5-5")
    assert "cache_control" not in out_tool[1]

    empty_block = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": [{"type": "text", "text": ""}]},
    ]
    out_blk = harness.mark_claude_cache_breakpoints(empty_block, "claude-opus-5-5")
    assert "cache_control" not in out_blk[1]
    assert "cache_control" not in out_blk[1]["content"][0]

    assert harness.mark_claude_cache_breakpoints(c4_msgs, "gemini-4-argon") is c4_msgs


def test_inv_ii3_group_turns_and_compact_messages_c3_witness() -> None:
    """INV-II.3 + C3: _group_turns is atomic and compact_messages(keep_recent_groups<=0) drops all tail."""
    msgs: list[dict[str, Any]] = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "task"},
        {"role": "assistant", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "bash_exec", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "content": "exit code 0\n12.5 kW"},
        {"role": "user", "content": "next"},
        {"role": "assistant", "content": "done"},
    ]
    groups = harness._group_turns(msgs)
    assert [m for g in groups for m in g] == msgs
    assert len(groups[2]) == 2  # assistant + tool paired atomically

    # C3 witness: keep_recent_groups=0 must drop ALL tail groups, leaving [sys, task, summary].
    compacted_zero, changed_zero = harness.compact_messages(msgs, keep_recent_groups=0)
    assert changed_zero is True
    assert len(compacted_zero) == 3
    assert "[COMPACTED TRAJECTORY SUMMARY — 3 earlier turn groups compressed]" in compacted_zero[2]["content"]

    compacted_neg, changed_neg = harness.compact_messages(msgs, keep_recent_groups=-2)
    assert changed_neg is True and len(compacted_neg) == 3

    short = msgs[:3]
    same, changed_short = harness.compact_messages(short, keep_recent_groups=0)
    assert changed_short is False and same is short


def test_inv_ii4_extract_verified_facts_c2_witness_and_cap() -> None:
    """INV-II.4 + C2: _METRIC_RE ignores plain English 'Verify Analyze' and respects 45-fact cap."""
    msgs: list[dict[str, Any]] = [
        {"role": "user", "content": "\n".join(f"Verify Analyze Step {i}" for i in range(60))},
        {"role": "tool", "tool_call_id": "c1", "content": "Bus voltage = 400 V\nLoad = 12.5 kW\nArea = 25 m²"},
    ]
    facts = harness._extract_verified_facts(msgs)
    assert "Bus voltage = 400 V" in facts
    assert "Load = 12.5 kW" in facts
    assert "Area = 25 m²" in facts
    assert not any(f.startswith("Verify Analyze") for f in facts)

    many_facts = [{"role": "tool", "tool_call_id": "c2", "content": "\n".join(f"Load {i} = {i} kW" for i in range(80))}]
    assert len(harness._extract_verified_facts(many_facts)) == 45


def test_inv_ii5_estimate_tokens_and_clip_text_c5_witness() -> None:
    """INV-II.5 + C5: estimate_tokens >= 8*N and clip_text handles limit<=1 without leaking full text."""
    assert harness.estimate_tokens([]) == 0
    msgs = [{"role": "user", "content": "abcd" * 5}]
    assert harness.estimate_tokens(msgs) == 5 + 8

    # C5 witnesses: limit <= 0 returns "", limit == 1 never leaks text[-0:] == text.
    assert harness.clip_text("abcdef", 0) == ""
    assert harness.clip_text("abcdef", -4) == ""
    c1 = harness.clip_text("abcdef", 1)
    assert "abcdef" not in c1
    assert c1.startswith("\n[...")

    c10 = harness.clip_text("0123456789ABCDEF", 10)
    assert c10.startswith("01234\n[... 6 characters omitted ...]\n")
    assert c10.endswith("BCDEF")


# ---------------------------------------------------------------------------
# Category (III): Tooling & Security Invariants (harness.py)
# ---------------------------------------------------------------------------


def test_inv_iii1_binary_guards_vs_ifc() -> None:
    """INV-III.1: write_file/read_file block BINARY_CONTAINER_EXTS & binary magic/NUL while allowing .ifc."""
    async def _run() -> None:
        class _Sess:
            async def write_file(self, path: str, content: str, append: bool = False) -> int:
                return len(content.encode("utf-8"))

            async def read_file(self, path: str) -> bytes:
                if path.endswith(".ifc"):
                    return b"ISO-10303-21;\nENDSEC;\n"
                if path.endswith(".dat"):
                    return b"PK\x03\x04renamed-zip"
                return b"abc\x00def"

        s = _Sess()
        for ext in harness.BINARY_CONTAINER_EXTS:
            res = await harness.run_tool_call(
                s,  # type: ignore[arg-type]
                {"name": "write_file", "arguments": json.dumps({"path": f"/app/f{ext.upper()} ", "content": "x"})},
                {},
            )
            assert res.startswith("error: write_file supports UTF-8 text only")

        ifc_w = await harness.run_tool_call(
            s,  # type: ignore[arg-type]
            {"name": "write_file", "arguments": json.dumps({"path": "/app/a.ifc", "content": "ISO-10303-21;\n"})},
            {},
        )
        assert ifc_w.startswith("wrote ")
        assert "ISO-10303-21;" in await harness.run_tool_call(
            s,  # type: ignore[arg-type]
            {"name": "read_file", "arguments": json.dumps({"path": "/app/a.ifc"})},
            {},
        )
        assert "is a binary file" in await harness.run_tool_call(
            s,  # type: ignore[arg-type]
            {"name": "read_file", "arguments": json.dumps({"path": "/app/sneaky.dat"})},
            {},
        )
        assert "is a binary file" in await harness.run_tool_call(
            s,  # type: ignore[arg-type]
            {"name": "read_file", "arguments": json.dumps({"path": "/app/nul.txt"})},
            {},
        )

    asyncio.run(_run())


def test_inv_iii2_argument_canonicalization_and_path_validation() -> None:
    """INV-III.2: run_tool_call canonicalizes arguments and rejects invalid JSON/non-dict."""
    async def _run() -> None:
        fn_bad = {"name": "read_file", "arguments": "[1, 2]"}
        res_bad = await harness.run_tool_call(object(), fn_bad, {})  # type: ignore[arg-type]
        assert res_bad.startswith("error: invalid JSON arguments")
        assert fn_bad["arguments"] == "{}"

        fn_nan = {"name": "read_file", "arguments": '{"x": NaN}'}
        res_nan = await harness.run_tool_call(object(), fn_nan, {})  # type: ignore[arg-type]
        assert res_nan.startswith("error: invalid JSON arguments")
        assert fn_nan["arguments"] == "{}"

    asyncio.run(_run())


def test_inv_iii3_run_agent_loop_ro_concurrency_and_write_barrier(monkeypatch: pytest.MonkeyPatch) -> None:
    """INV-III.3: Consecutive read_file calls run concurrently in order; write_file acts as barrier."""
    async def _run() -> None:
        active_reads = 0
        max_reads = 0
        active_writes = 0
        write_overlap_with_read = False

        class _Sess:
            def time_left(self) -> float | None:
                return 600.0

            async def log(self, text: str) -> None:
                pass

            async def read_file(self, path: str) -> bytes:
                nonlocal active_reads, max_reads
                active_reads += 1
                max_reads = max(max_reads, active_reads)
                await asyncio.sleep(0.02)
                active_reads -= 1
                return path.encode("utf-8")

            async def write_file(self, path: str, content: str, append: bool = False) -> int:
                nonlocal active_writes, write_overlap_with_read
                if active_reads > 0 or active_writes > 0:
                    write_overlap_with_read = True
                active_writes += 1
                await asyncio.sleep(0.01)
                active_writes -= 1
                return len(content.encode("utf-8"))

        calls_seq = [
            (
                {
                    "role": "assistant",
                    "tool_calls": [
                        {"id": "r1", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"/app/1.txt"}'}},
                        {"id": "r2", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"/app/2.txt"}'}},
                        {"id": "r3", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"/app/3.txt"}'}},
                        {"id": "w1", "type": "function", "function": {"name": "write_file", "arguments": '{"path":"/app/out.txt","content":"ok"}'}},
                        {"id": "r4", "type": "function", "function": {"name": "read_file", "arguments": '{"path":"/app/4.txt"}'}},
                    ],
                },
                "tool_calls",
                None,
            ),
            ({"role": "assistant", "content": "finished"}, "stop", None),
        ]
        step = {"i": 0}

        async def _fake_call_model(client: Any, session: Any, messages: list[dict[str, Any]], tools: Any, **kw: Any) -> Any:
            turn, reason, _ = calls_seq[step["i"]]
            step["i"] += 1
            return turn, reason, list(messages)

        monkeypatch.setattr(harness, "call_model_with_retry", _fake_call_model)
        msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
        out = await harness.run_agent_loop(
            None, _Sess(), msgs, harness.BASE_TOOLS, {}, model_name="claude-opus-5-5", until=60.0  # type: ignore[arg-type]
        )
        assert out == "finished"
        assert max_reads == 3  # r1, r2, r3 ran concurrently
        assert write_overlap_with_read is False  # w1 acted as strict barrier
        tool_msgs = [m for m in msgs if m.get("role") == "tool"]
        assert [m["tool_call_id"] for m in tool_msgs] == ["r1", "r2", "r3", "w1", "r4"]
        assert tool_msgs[0]["content"].startswith("/app/1.txt")
        assert tool_msgs[2]["content"].startswith("/app/3.txt")

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Category (IV): CI & Shard Workflow Invariants (ple_eval.yml, fast_verify.py)
# ---------------------------------------------------------------------------


def test_inv_iv1_ple_eval_matrix_partition_and_c6_witness() -> None:
    """INV-IV.1 + C6: ple_eval.yml defines an exact 29-task disjoint partition across 8 shards."""
    wf = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "ple_eval.yml").read_text(encoding="utf-8"))
    matrix = wf["jobs"]["eval-shard"]["strategy"]["matrix"]["include"]
    assert [entry["shard"] for entry in matrix] == list(range(1, 9))
    seen: list[str] = []
    for entry in matrix:
        tasks = [t.strip() for t in entry["tasks"].split(",") if t.strip()]
        assert 3 <= len(tasks) <= 4
        seen.extend(tasks)
    assert len(seen) == 29
    assert len(set(seen)) == 29

    # C6 witness: comma-delimited bash filter `,${INPUT},` requires compact CSV without spaces.
    assert ",2," in f",{'1,2'},"
    assert ",2," not in f",{'1, 2'},"


def test_inv_iv2_plan_task_shards_bounded_partition() -> None:
    """INV-IV.2: plan_task_shards partitions tasks preserving order with 1 <= len(s) <= max_per_shard."""
    csv = " t1 , t2, , t3, t4, t5 "
    shards = fast_verify.plan_task_shards(csv, max_per_shard=2)
    assert shards == [["t1", "t2"], ["t3", "t4"], ["t5"]]
    assert all(1 <= len(s) <= 2 for s in shards)
    assert [t for s in shards for t in s] == ["t1", "t2", "t3", "t4", "t5"]
    assert fast_verify.plan_task_shards(" , ", max_per_shard=2) == []

    for bad in (0, -1, True):
        with pytest.raises(ValueError):
            fast_verify.plan_task_shards("a,b", max_per_shard=bad)


def test_inv_iv3_discover_shard_manifests_arbitrary_depth(tmp_path: Path) -> None:
    """INV-IV.3: discover_shard_manifests finds manifests at arbitrary depth in sorted order."""
    assert fast_verify.discover_shard_manifests(tmp_path / "missing") == []
    p1 = tmp_path / "ple-shard-2" / "artifacts" / "nested" / "manifest.json"
    p2 = tmp_path / "ple-shard-1" / "manifest.json"
    p1.parent.mkdir(parents=True)
    p2.parent.mkdir(parents=True)
    p1.write_text("{}", encoding="utf-8")
    p2.write_text("{}", encoding="utf-8")
    assert fast_verify.discover_shard_manifests(tmp_path) == sorted([str(p1), str(p2)])


# ---------------------------------------------------------------------------
# Category (V): Algorithmic & Verifier Invariants (fast_verify.py)
# ---------------------------------------------------------------------------


def test_inv_v1_has_overlap_spatial_equals_naive() -> None:
    """INV-V.1: has_overlap_spatial matches has_overlap_naive across clusters and margins."""
    rng = random.Random(2026)
    for _ in range(100):
        n = rng.randint(0, 25)
        squares = [
            (rng.uniform(-4.0, 4.0), rng.uniform(-4.0, 4.0), rng.uniform(-math.pi, math.pi))
            for _ in range(n)
        ]
        for margin in (-2.0, -0.4, 0.0, 1e-6, 0.25):
            assert fast_verify.has_overlap_spatial(squares, margin) == fast_verify.has_overlap_naive(squares, margin)


def test_inv_v2_dce_and_eval_fast_equals_naive() -> None:
    """INV-V.2: dce_and_eval_fast matches dce_and_eval_naive on self-writes and random DAGs."""
    self_write = [("const", 5, 0, 0), ("+", 0, 1, 0), ("const", 99, 0, 2)]
    assert fast_verify.dce_and_eval_fast(self_write, [6], {1: 1}) == fast_verify.dce_and_eval_naive(self_write, [6], {1: 1})

    rng = random.Random(77)
    ops_choices = ["const", "+", "-", "*", "//", "&", "|", "^"]
    for _ in range(120):
        ops = [
            ("const", rng.randint(-10, 10), 0, rng.randint(0, 5))
            if (op := rng.choice(ops_choices)) == "const"
            else (op, rng.randint(0, 5), rng.randint(0, 5), rng.randint(0, 5))
            for _ in range(rng.randint(0, 20))
        ]
        targets = [rng.randint(-15, 25) for _ in range(rng.randint(1, 6))]
        init = {i: rng.randint(-4, 4) for i in range(3)}
        assert fast_verify.dce_and_eval_fast(ops, targets, init) == fast_verify.dce_and_eval_naive(ops, targets, init)


def test_inv_v3_check_monotonic_bounds_soundness() -> None:
    """INV-V.3: check_monotonic_bounds enforces non-increasing bounds and rejects any NaN."""
    assert fast_verify.check_monotonic_bounds([]) is True
    assert fast_verify.check_monotonic_bounds([3.0]) is True
    assert fast_verify.check_monotonic_bounds([3.0, 3.0, 1.5]) is True
    assert fast_verify.check_monotonic_bounds([3.0, 3.1]) is False
    assert fast_verify.check_monotonic_bounds([3.0, 3.05], tol=0.1) is True
    assert fast_verify.check_monotonic_bounds([float("nan")]) is False
    assert fast_verify.check_monotonic_bounds([2.0, float("nan"), 1.0]) is False


def test_inv_ii6_c7_phase_subdeadline_and_solve_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """INV-II.6 + C7: Expired phase sub-deadline exits cleanly and Phase 1/3b errors isolate Phase 2."""
    import openai

    class _Sess:
        instruction = "Build widget"
        workdir = "/app"
        mcp_servers: list[dict[str, Any]] = []
        final_message = ""
        logs: list[str] = []

        def time_left(self) -> float:
            return 1000.0

        async def log(self, text: str) -> None:
            self.logs.append(text)

        async def usage(self, *_a: Any, **_kw: Any) -> None:
            return None

    async def _fake_recon(_s: Any) -> tuple[str, dict[str, Any], list[str]]:
        return "recon", {}, []

    async def _fake_gate(_s: Any, _c: list[str]) -> tuple[bool, str]:
        return True, '{"hard_ok": true}'

    phase_calls: list[bool] = []

    async def _fake_loop(_c: Any, _s: Any, _m: Any, _t: Any, _mc: Any, *, model_name: str, until: float, final: bool = False) -> str:
        phase_calls.append(final)
        if not final:
            raise asyncio.TimeoutError("sub-deadline expired")
        _s.final_message = "phase2 deliverable summary"
        return "phase2 deliverable summary"

    monkeypatch.setattr(harness, "get_model_name", lambda: "claude-opus-5-5")
    monkeypatch.setattr(harness, "build_openai_client", lambda: object())
    monkeypatch.setattr(harness, "phase1_recon_and_mcp", _fake_recon)
    monkeypatch.setattr(harness, "run_deterministic_gate", _fake_gate)
    monkeypatch.setattr(harness, "run_agent_loop", _fake_loop)
    monkeypatch.setattr(openai, "APIError", openai.APIError)

    sess = _Sess()
    out = asyncio.run(harness.solve(sess))  # type: ignore[arg-type]
    assert out == "phase2 deliverable summary"
    assert phase_calls == [False, True, False]
    assert any("Phase 1 contract fallback" in x for x in sess.logs)
    assert any("Phase 3b verifier fallback" in x for x in sess.logs)
