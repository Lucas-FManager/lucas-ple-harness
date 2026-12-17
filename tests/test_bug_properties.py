"""Hypothesis property-based tests covering all 12 historical project & Kaggle bugs."""

from __future__ import annotations

import asyncio
import copy
import json
import math
import tempfile
from pathlib import Path
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

import fast_verify
import harness
import taskbridge

ALL_MODELS = [
    "gemini-4-argon",
    "gemini-4-carbon",
    "gemini-4-neon",
    "gemini-4-hydrogen",
    "gemini-3.8-flash",
    "gemini-3.1-pro-preview",
    "claude-opus-5-5",
    "gpt-oss-120b",
    "glm-5.2",
    "gemma-4-26b",
    "llama-4-maverick",
]

_SAFE_TEXT = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters="\x00\r\n"),
    min_size=0,
    max_size=40,
)
_NONEMPTY_SAFE_TEXT = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters="\x00\r\n"),
    min_size=1,
    max_size=40,
)


# ---------------------------------------------------------------------------
# Bug 1: Gemini thought_signature preservation & cross-model sanitization
# ---------------------------------------------------------------------------
@given(
    model_name=st.sampled_from(ALL_MODELS),
    sig=st.sampled_from(["skip_thought_signature_validator", "sig_real_abc123", "sig_xyz"]),
    tool_choice=st.sampled_from([None, "auto", "none", "required", "bash_exec"]),
    max_tokens=st.integers(min_value=1, max_value=200_000),
    include_forbidden_tools=st.booleans(),
    include_function_tool=st.booleans(),
)
def test_prop_bug01_sanitize_request_kwargs_and_thought_signature(
    model_name: str,
    sig: str,
    tool_choice: str | None,
    max_tokens: int,
    include_forbidden_tools: bool,
    include_function_tool: bool,
) -> None:
    tools: list[dict[str, Any]] = []
    if include_function_tool:
        tools.append(harness.BASE_TOOLS[0])
    if include_forbidden_tools:
        tools.extend({"type": ft} for ft in ("web_search", "google_search", "code_execution"))

    msgs = [
        {"role": "user", "content": "Solve task"},
        {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": "call_0",
                    "type": "function",
                    "extra_content": {"google": {"thought_signature": sig}},
                    "function": {"name": "bash_exec", "arguments": '{"command":"echo 1"}'},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_0", "content": "exit code 0\n1"},
    ]
    raw: dict[str, Any] = {
        "model": model_name,
        "messages": copy.deepcopy(msgs),
        "tools": tools,
        "tool_choice": tool_choice,
        "max_completion_tokens": max_tokens,
        "temperature": 0.7,
        "top_p": 0.9,
        "top_k": 40,
        "thinking": {"type": "enabled"},
        "google_search": {},
        "none_field": None,
    }
    raw_snapshot = copy.deepcopy(raw)
    clean = harness.sanitize_request_kwargs(raw, model_name)

    assert raw == raw_snapshot
    for forbidden in harness.FORBIDDEN_REQUEST_KEYS:
        assert forbidden not in clean
    assert "none_field" not in clean

    if include_function_tool:
        assert clean["tools"] == [harness.BASE_TOOLS[0]]
        assert clean.get("tool_choice") in (None, "auto", "none")
    else:
        assert "tools" not in clean
        assert "tool_choice" not in clean

    if "argon" in model_name.lower():
        assert clean["max_completion_tokens"] == min(max_tokens, 65_536)
    else:
        assert clean["max_completion_tokens"] == max_tokens

    # Tool-call thought_signature / skip_thought_signature_validator is preserved on messages.
    assert clean["messages"][1]["tool_calls"][0]["extra_content"]["google"]["thought_signature"] == sig


# ---------------------------------------------------------------------------
# Bug 2: Binary container extensions (.ifc allowed vs binary guards)
# ---------------------------------------------------------------------------
@given(
    ext=st.sampled_from(sorted(harness.BINARY_CONTAINER_EXTS) + [".ifc", ".txt", ".py", ".json", ".md"]),
    upper_case=st.booleans(),
    lead_pad=st.sampled_from(["", "  "]),
    trail_pad=st.sampled_from(["", " "]),
    payload_kind=st.sampled_from(["utf8", "pk_zip", "pdf", "png", "nul"]),
)
def test_prop_bug02_binary_container_guards(
    ext: str,
    upper_case: bool,
    lead_pad: str,
    trail_pad: str,
    payload_kind: str,
) -> None:
    assert ".ifc" not in harness.BINARY_CONTAINER_EXTS
    eff_ext = ext.upper() if upper_case else ext
    path = f"{lead_pad}/app/artifact{eff_ext}{trail_pad}"
    is_binary_ext = ext.lower() in harness.BINARY_CONTAINER_EXTS

    magic_map = {
        "utf8": b"ISO-10303-21;\nDATA;\nENDSEC;\n",
        "pk_zip": b"PK\x03\x04zip-bytes",
        "pdf": b"%PDF-1.7\n",
        "png": b"\x89PNG\r\n\x1a\n",
        "nul": b"abc\x00def",
    }
    raw_bytes = magic_map[payload_kind]

    class _MockSession:
        def __init__(self) -> None:
            self.writes: list[tuple[str, str]] = []

        async def write_file(self, p: str, content: str, append: bool = False) -> int:
            self.writes.append((p, content))
            return len(content.encode("utf-8"))

        async def read_file(self, p: str) -> bytes:
            return raw_bytes

    async def _check() -> None:
        sess = _MockSession()
        w_res = await harness.run_tool_call(
            sess,  # type: ignore[arg-type]
            {"name": "write_file", "arguments": json.dumps({"path": path, "content": "hello"})},
            {},
        )
        if is_binary_ext:
            assert "write_file supports UTF-8 text only" in w_res
            assert sess.writes == []
        else:
            assert w_res.startswith("wrote 5 bytes to ")
            assert len(sess.writes) == 1

        r_res = await harness.run_tool_call(
            sess,  # type: ignore[arg-type]
            {"name": "read_file", "arguments": json.dumps({"path": path})},
            {},
        )
        if is_binary_ext or payload_kind != "utf8":
            assert "is a binary file" in r_res
        else:
            assert "ISO-10303-21;" in r_res

    asyncio.run(_check())


# ---------------------------------------------------------------------------
# Bug 3: Arbitrary nested shard manifest discovery
# ---------------------------------------------------------------------------
@given(
    rel_dirs=st.lists(
        st.lists(
            st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789_-", min_size=1, max_size=8),
            min_size=0,
            max_size=4,
        ),
        min_size=0,
        max_size=10,
    ),
    has_manifest=st.lists(st.booleans(), min_size=10, max_size=10),
)
def test_prop_bug03_discover_shard_manifests(
    rel_dirs: list[list[str]],
    has_manifest: list[bool],
) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "shards"
        root.mkdir()
        expected: set[str] = set()
        for parts, put_manifest in zip(rel_dirs, has_manifest):
            d = root.joinpath(*parts) if parts else root
            d.mkdir(parents=True, exist_ok=True)
            (d / "other.json").write_text("{}", encoding="utf-8")
            if put_manifest:
                m = d / "manifest.json"
                m.write_text('{"ok": true}', encoding="utf-8")
                expected.add(str(m))

        got = fast_verify.discover_shard_manifests(root)
        assert got == sorted(expected)
        assert fast_verify.discover_shard_manifests(Path(tmp) / "does_not_exist") == []


# ---------------------------------------------------------------------------
# Bug 4: Disk-safe bounded shard splitting
# ---------------------------------------------------------------------------
@given(
    raw_tasks=st.lists(
        st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789-_ ", min_size=0, max_size=14),
        min_size=0,
        max_size=30,
    ),
    max_per_shard=st.integers(min_value=1, max_value=10),
    as_csv=st.booleans(),
)
def test_prop_bug04_plan_task_shards_partition(
    raw_tasks: list[str],
    max_per_shard: int,
    as_csv: bool,
) -> None:
    inp: str | list[str] = ",".join(raw_tasks) if as_csv else raw_tasks
    expected_flat = [t.strip() for t in raw_tasks if t.strip()]

    shards = fast_verify.plan_task_shards(inp, max_per_shard=max_per_shard)
    for shard in shards:
        assert 1 <= len(shard) <= max_per_shard
    flattened = [t for shard in shards for t in shard]
    assert flattened == expected_flat
    if expected_flat:
        assert len(shards) == (len(expected_flat) + max_per_shard - 1) // max_per_shard
    else:
        assert shards == []


# ---------------------------------------------------------------------------
# Bug 5: taskbridge._clamp totality on pathological numbers/bools/overflows
# ---------------------------------------------------------------------------
@given(
    val=st.one_of(
        st.none(),
        st.booleans(),
        st.integers(min_value=-(10**450), max_value=10**450),
        st.floats(allow_nan=True, allow_infinity=True),
        st.sampled_from(["", "123", "not-a-number", "10" * 500, float("inf"), float("-inf"), float("nan"), 10**400, -(10**400)]),
        st.builds(object),
    )
)
def test_prop_bug05_clamp_total_no_overflow(val: Any) -> None:
    out = taskbridge._clamp(val)
    assert type(out) is int
    assert 0 <= out <= taskbridge.MAX_COUNT
    if val is None or isinstance(val, bool):
        assert out == 0
    elif isinstance(val, float) and not math.isfinite(val):
        assert out == 0


# ---------------------------------------------------------------------------
# Bug 6: _extract_verified_facts ignores plain English words & honors 45-cap
# ---------------------------------------------------------------------------
@given(
    english_words=st.lists(
        st.sampled_from(["Verify", "Analyze", "Save", "Available", "Value", "Area", "Validate", "Avoid", "Check", "Design"]),
        min_size=1,
        max_size=8,
    ),
    metric_lines=st.lists(
        st.sampled_from([
            "Load = 12 kW",
            "Bus voltage = 400 V",
            "Freq = 50 Hz",
            "Peak pressure = 12.5 MPa",
            "exit code 0",
            "PASS",
            "FAIL",
            "Wrote /app/out.json",
            "Budget $1,500",
        ]),
        min_size=0,
        max_size=60,
    ),
    extra_noise_count=st.integers(min_value=0, max_value=60),
)
def test_prop_bug06_extract_verified_facts_metric_re_and_cap(
    english_words: list[str],
    metric_lines: list[str],
    extra_noise_count: int,
) -> None:
    english_line = " ".join(english_words)
    all_lines = [english_line] + metric_lines + [f"Unit_{i} = {i}.5 kW" for i in range(extra_noise_count)]
    msgs = [{"role": "tool", "content": "\n".join(all_lines)}]
    facts = harness._extract_verified_facts(msgs)

    assert len(facts) <= 45
    assert len(facts) == len(set(facts))
    assert english_line not in facts
    if metric_lines:
        unique_metrics = list(dict.fromkeys(metric_lines))
        for m in unique_metrics[:45]:
            if len(facts) < 45:
                assert m in facts


# ---------------------------------------------------------------------------
# Bug 7: compact_messages turn grouping & keep_recent_groups <= 0 safety
# ---------------------------------------------------------------------------
@given(
    turn_specs=st.lists(
        st.tuples(
            st.sampled_from(["user", "assistant", "tool_seq"]),
            st.integers(min_value=1, max_value=3),
        ),
        min_size=1,
        max_size=12,
    ),
    keep_recent_groups=st.integers(min_value=-4, max_value=6),
    force_shrink_tools=st.booleans(),
)
def test_prop_bug07_compact_messages_adjacency_and_zero_keep(
    turn_specs: list[tuple[str, int]],
    keep_recent_groups: int,
    force_shrink_tools: bool,
) -> None:
    msgs: list[dict[str, Any]] = [
        {"role": "system", "content": "sys invariants"},
        {"role": "user", "content": "contract"},
    ]
    call_counter = 0
    for kind, n_calls in turn_specs:
        if kind == "user":
            msgs.append({"role": "user", "content": f"note {call_counter}"})
            call_counter += 1
        elif kind == "assistant":
            msgs.append({"role": "assistant", "content": f"reply {call_counter}"})
            call_counter += 1
        else:
            tcs = []
            for j in range(n_calls):
                cid = f"c_{call_counter}_{j}"
                tcs.append({"id": cid, "type": "function", "function": {"name": "read_file", "arguments": "{}"}})
            msgs.append({"role": "assistant", "tool_calls": tcs})
            for j in range(n_calls):
                cid = f"c_{call_counter}_{j}"
                msgs.append({"role": "tool", "tool_call_id": cid, "content": f"out {cid}"})
            call_counter += 1

    compacted, changed = harness.compact_messages(
        msgs, keep_recent_groups=keep_recent_groups, force_shrink_tools=force_shrink_tools
    )
    assert compacted[:2] == msgs[:2]

    # Every tool message must belong to an immediately preceding assistant tool_calls group.
    active_ids: set[str] | None = None
    for m in compacted:
        if m.get("role") == "assistant" and m.get("tool_calls"):
            active_ids = {tc["id"] for tc in m["tool_calls"]}
        elif m.get("role") == "tool":
            assert active_ids is not None
            assert m["tool_call_id"] in active_ids
        else:
            active_ids = None

    # Regression check for Python groups[-0:] bug when keep_recent_groups <= 0.
    n_groups = len(harness._group_turns(msgs[2:]))
    if len(msgs) > 3 and keep_recent_groups <= 0 and n_groups > keep_recent_groups:
        assert changed is True
        assert len(compacted) == 3
        assert "[COMPACTED TRAJECTORY SUMMARY" in compacted[2]["content"]


# ---------------------------------------------------------------------------
# Bug 8: mark_claude_cache_breakpoints empty string / tool role safety
# ---------------------------------------------------------------------------
@given(
    msgs=st.lists(
        st.fixed_dictionaries(
            {
                "role": st.sampled_from(["system", "user", "assistant", "tool"]),
                "content": st.one_of(
                    st.just(""),
                    _NONEMPTY_SAFE_TEXT,
                    st.just([]),
                    st.just([{"type": "text", "text": ""}]),
                    st.just([{"type": "text", "text": "nonempty"}]),
                ),
            }
        ),
        min_size=0,
        max_size=6,
    ),
    model_name=st.sampled_from(["claude-opus-5-5", "gemini-4-argon", "gpt-oss-120b"]),
)
def test_prop_bug08_mark_claude_cache_breakpoints_invariants(
    msgs: list[dict[str, Any]],
    model_name: str,
) -> None:
    snapshot = copy.deepcopy(msgs)
    out = harness.mark_claude_cache_breakpoints(msgs, model_name)

    assert msgs == snapshot
    assert len(out) == len(msgs)
    assert [m["role"] for m in out] == [m["role"] for m in msgs]

    for m in out:
        # Never attach invalid top-level cache_control on a message dict.
        assert "cache_control" not in m
        content = m.get("content")
        if isinstance(content, list):
            for b in content:
                if isinstance(b, dict) and b.get("type") == "text" and not b.get("text"):
                    assert "cache_control" not in b

    if "claude" not in model_name.lower():
        assert out == msgs


# ---------------------------------------------------------------------------
# Bug 9: clip_text & _sanitize_utf8 valid UTF-8 & length bounds
# ---------------------------------------------------------------------------
@given(
    raw_text=st.text(min_size=0, max_size=500),
    limit=st.integers(min_value=-5, max_value=300),
)
def test_prop_bug09_clip_text_and_sanitize_utf8(raw_text: str, limit: int) -> None:
    sanitized = taskbridge._sanitize_utf8(raw_text)
    assert "\x00" not in sanitized
    encoded = sanitized.encode("utf-8")
    assert encoded.decode("utf-8") == sanitized

    clipped = harness.clip_text(sanitized, limit=limit)
    clipped.encode("utf-8")
    if limit <= 0:
        assert clipped == ""
    elif len(sanitized) <= limit:
        assert clipped == sanitized
    else:
        half = limit // 2
        tail = sanitized[-half:] if half else ""
        assert clipped.startswith(sanitized[:half])
        assert clipped.endswith(tail)
        assert f"{len(sanitized) - limit} characters omitted" in clipped


# ---------------------------------------------------------------------------
# Bug 10: _parse_mcp_payload deterministic SSE/JSON/text framing
# ---------------------------------------------------------------------------
@given(
    headers=st.dictionaries(
        st.sampled_from(["Content-Type", "content-type", "CONTENT-TYPE", "X-Other"]),
        st.sampled_from(["application/json", "text/event-stream; charset=utf-8", "text/plain", ""]),
        max_size=3,
    ),
    body_kind=st.sampled_from(["empty", "json_obj", "json_batch", "sse_multi", "sse_bad", "garbage"]),
    req_id=st.one_of(st.none(), st.integers(min_value=1, max_value=5)),
    raw_bytes=st.binary(min_size=0, max_size=120),
)
def test_prop_bug10_parse_mcp_payload_deterministic(
    headers: dict[str, str],
    body_kind: str,
    req_id: int | None,
    raw_bytes: bytes,
) -> None:
    if body_kind == "empty":
        body = b"   \n\t "
    elif body_kind == "json_obj":
        body = json.dumps({"jsonrpc": "2.0", "id": 2, "result": {"ok": True}}).encode("utf-8")
    elif body_kind == "json_batch":
        body = json.dumps([{"id": 1, "result": "a"}, {"id": 3, "result": "b"}]).encode("utf-8")
    elif body_kind == "sse_multi":
        body = (
            b"event: message\n"
            b'data: {"id": 1, "result": "first"}\n\n'
            b"data: [DONE]\n\n"
            b'data: {"id": 4, "result": "fourth"}\n\n'
        )
    elif body_kind == "sse_bad":
        body = b"event: err\ndata: {not-json\n\ndata: [DONE]\n\n"
    else:
        body = raw_bytes

    r1 = taskbridge._parse_mcp_payload(headers, body, req_id)
    r2 = taskbridge._parse_mcp_payload(headers, body, req_id)
    assert r1 == r2
    assert r1 is None or isinstance(r1, dict)

    if body_kind == "sse_multi" and req_id in (1, 4):
        assert isinstance(r1, dict) and r1["id"] == req_id
    if body_kind == "json_batch" and req_id in (1, 3):
        if "text/event-stream" not in (taskbridge._header_get(headers, "content-type") or "").lower():
            assert isinstance(r1, dict) and r1["id"] == req_id


# ---------------------------------------------------------------------------
# Bug 11: Squares SAT spatial grid exact equivalence with naive O(N^2)
# ---------------------------------------------------------------------------
@given(
    squares=st.lists(
        st.tuples(
            st.floats(min_value=-25.0, max_value=25.0, allow_nan=False, allow_infinity=False),
            st.floats(min_value=-25.0, max_value=25.0, allow_nan=False, allow_infinity=False),
            st.floats(min_value=-2 * math.pi, max_value=2 * math.pi, allow_nan=False, allow_infinity=False),
        ),
        min_size=0,
        max_size=28,
    ),
    margin=st.floats(min_value=-2.0, max_value=2.0, allow_nan=False, allow_infinity=False),
)
@settings(max_examples=150)
def test_prop_bug11_squares_spatial_equals_naive(
    squares: list[tuple[float, float, float]],
    margin: float,
) -> None:
    naive = fast_verify.has_overlap_naive(squares, margin=margin)
    spatial = fast_verify.has_overlap_spatial(squares, margin=margin)
    assert spatial is naive


# ---------------------------------------------------------------------------
# Bug 12: Santa DAG DCE + fast eval equivalence & monotonic bounds
# ---------------------------------------------------------------------------
@given(
    ops=st.lists(
        st.one_of(
            st.tuples(
                st.just("const"),
                st.integers(min_value=-20, max_value=20),
                st.just(0),
                st.integers(min_value=0, max_value=5),
            ),
            st.tuples(
                st.sampled_from(["+", "-", "*", "/", "//", "&", "|", "^"]),
                st.integers(min_value=0, max_value=5),
                st.integers(min_value=0, max_value=5),
                st.integers(min_value=0, max_value=5),
            ),
        ),
        min_size=0,
        max_size=20,
    ),
    targets=st.lists(st.integers(min_value=-100, max_value=100), min_size=0, max_size=6),
    init_regs=st.lists(st.integers(min_value=-10, max_value=10), min_size=6, max_size=6),
    bounds=st.lists(st.floats(min_value=0.0, max_value=1000.0, allow_nan=False, allow_infinity=False), min_size=0, max_size=12),
    tol=st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False),
)
@settings(max_examples=150)
def test_prop_bug12_santa_dce_equivalence_and_monotonic_bounds(
    ops: list[tuple[str, int, int, int]],
    targets: list[int],
    init_regs: list[int],
    bounds: list[float],
    tol: float,
) -> None:
    pruned_n, mask_n, vals_n = fast_verify.dce_and_eval_naive(ops, targets, init_regs=init_regs)
    pruned_f, mask_f, vals_f = fast_verify.dce_and_eval_fast(ops, targets, init_regs=init_regs)
    assert pruned_f == pruned_n
    assert mask_f == mask_n
    assert vals_f == vals_n

    # Verify monotonic check matches explicit pairwise definition and rejects NaN.
    expected_mono = all(bounds[i] + tol >= bounds[i + 1] for i in range(len(bounds) - 1))
    assert fast_verify.check_monotonic_bounds(bounds, tol=tol) is expected_mono
    assert fast_verify.check_monotonic_bounds([*bounds, float("nan")], tol=tol) is False


# ---------------------------------------------------------------------------
# Bug 13 (C7): Phase sub-deadline expiry must never spiral into 5s TimeoutError
# ---------------------------------------------------------------------------
@given(
    total=st.floats(min_value=100.0, max_value=21600.0, allow_nan=False, allow_infinity=False),
    plan_share=st.floats(min_value=0.05, max_value=0.35, allow_nan=False, allow_infinity=False),
    overshoot=st.floats(min_value=0.0, max_value=200.0, allow_nan=False, allow_infinity=False),
)
@settings(max_examples=80)
def test_bug13_phase_subdeadline_never_spirals_into_timeout_error(
    total: float,
    plan_share: float,
    overshoot: float,
) -> None:
    step_deadline_until = total * (1.0 - plan_share)
    left = max(0.0, step_deadline_until - overshoot)
    calls = {"n": 0}

    class _FakeSess:
        def time_left(self) -> float:
            return left

        async def log(self, _text: str) -> None:
            return None

        async def usage(self, *_args: Any, **_kwargs: Any) -> None:
            return None

    class _NeverCreate:
        class chat:
            class completions:
                @staticmethod
                async def create(**_kwargs: Any) -> Any:
                    calls["n"] += 1
                    raise AssertionError("Model must not be called once phase sub-deadline expired")

    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
    turn, reason, out_msgs = asyncio.run(
        harness.call_model_with_retry(
            _NeverCreate(),  # type: ignore[arg-type]
            _FakeSess(),  # type: ignore[arg-type]
            msgs,
            harness.BASE_TOOLS,
            model_name="claude-opus-5-5",
            wrap_up=False,
            step_deadline_until=step_deadline_until,
        )
    )
    assert calls["n"] == 0
    assert turn == {"role": "assistant", "content": ""}
    assert reason == "stop"
    assert out_msgs == msgs
