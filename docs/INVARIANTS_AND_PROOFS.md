# System Invariants, Mathematical Proofs, and Counterexample Witnesses

Audit scope across `/Users/mac/Documents/Kaggle/competitions/01_physical-engineerings-last-exam/repo/`:
- `taskbridge.py` (348 LOC post-slim): Serve Protocol v1 WebSocket bridge & Streamable HTTP MCP client
- `serve.py` (23 LOC post-slim): WebSocket entrypoint & `submission.yaml` schema/healthcheck
- `harness.py` (470 LOC post-slim): 3-phase engineering agent harness (`phase1_recon_and_mcp`, `run_agent_loop`, `run_deterministic_gate`, `solve`)
- `.github/workflows/ple_eval.yml` (357 LOC): 8-shard parallel Harbor Docker evaluation & artifact merge workflow
- `fast_verify.py` (211 LOC): High-speed pure-Python SAT geometry, monotonic bounds, arithmetic DAG DCE, and shard workflow helpers

Total audited invariants: **22** across **5** categories (`I`–`V`).
Documented counterexamples: **7** total (`C1`–`C4` pre-fix bugs now fixed & verified; `C5` newly uncovered post-slim `clip_text` bug, reported at `#11` and fixed at `#12`; `C6` CI whitespace shard-filter edge case; `C7` Phase sub-deadline `TimeoutError` spiral uncovered via `artifacts/*/trajectory.json` audit and fixed in `harness.py`).

---

## Summary Index

| ID | Category | Component | Property | Status |
|---|---|---|---|---|
| INV-I.1 | Protocol & Framing | `taskbridge._clamp` | Totality, non-`bool` `int` purity, `[0, MAX_COUNT]` bounds | Proven (fixes **C1**) |
| INV-I.2 | Protocol & Framing | `taskbridge._sanitize_utf8` | NUL-free, valid UTF-8 & JSON serialization | Proven |
| INV-I.3 | Protocol & Framing | `taskbridge._validate_nonempty_text` | Biconditional non-empty NUL-free UTF-8 gate | Proven |
| INV-I.4 | Protocol & Framing | `taskbridge._header_get` | Case-insensitive insertion-order lookup | Proven |
| INV-I.5 | Protocol & Framing | `taskbridge._parse_mcp_payload` | Total deterministic SSE/JSON framing & `req_id` match | Proven |
| INV-I.6 | Protocol & Framing | `Session.write_file` | `< MAX_FRAME_BYTES` frame bound & append ordering | Proven |
| INV-I.7 | Protocol & Framing | `Session` / `_serve_connection` | `<= MAX_IN_FLIGHT` RPCs & exclusive `done`/`error` exit | Proven |
| INV-II.1 | LLM Context & Provider | `harness.sanitize_request_kwargs` | Forbidden key stripping, `tool_choice`/tool pruning, Argon cap | Proven |
| INV-II.2 | LLM Context & Provider | `harness.mark_claude_cache_breakpoints` | Non-mutation, Claude-only, no top-level/empty `cache_control` | Proven (fixes **C4**) |
| INV-II.3 | LLM Context & Provider | `harness._group_turns` & `compact_messages` | Turn-atomicity & `keep_recent_groups <= 0` slice safety | Proven (fixes **C3**) |
| INV-II.4 | LLM Context & Provider | `harness._extract_verified_facts` | Numeric-anchored unit matching & 45-fact cap | Proven (fixes **C2**) |
| INV-II.5 | LLM Context & Provider | `harness.estimate_tokens` & `clip_text` | $O(N)$ token bound & `clip_text` `limit <= 1` safety | Proven (fixes **C5**) |
| INV-II.6 | LLM Context & Provider | `harness.call_model_with_retry` & `solve` | Monotonic phase sub-deadline handover & Phase 1/3b fallback | Proven (fixes **C7**) |
| INV-III.1 | Tooling & Security | `BINARY_CONTAINER_EXTS` / `run_tool_call` | Binary refusal (ext + magic + NUL) vs `.ifc` allowance | Proven |
| INV-III.2 | Tooling & Security | `run_tool_call` / `Session` | JSON object canonicalization & container-delegated path jail | Proven (boundary documented) |
| INV-III.3 | Tooling & Security | `harness.run_agent_loop` | Read-only `read_file` concurrency order & write serialization | Proven |
| INV-IV.1 | CI & Shard Workflow | `.github/workflows/ple_eval.yml` | Exact 29-task disjoint partition across 8 shards (`3..4` each) | Proven; **C6** on spaced input |
| INV-IV.2 | CI & Shard Workflow | `fast_verify.plan_task_shards` | Bounded `1 <= |S| <= max_per_shard` exact partition | Proven |
| INV-IV.3 | CI & Shard Workflow | `discover_shard_manifests` / `merge-artifacts` | Arbitrary-depth discovery & no-clobber shard merge | Proven |
| INV-V.1 | Algorithmic & Verifier | `fast_verify.has_overlap_spatial` vs `naive` | Exact SAT equivalence over finite squares & margins | Proven |
| INV-V.2 | Algorithmic & Verifier | `fast_verify.dce_and_eval_fast` vs `naive` | Exact backward-liveness DCE & bitmask/value equivalence | Proven |
| INV-V.3 | Algorithmic & Verifier | `fast_verify.check_monotonic_bounds` | Sound non-increasing bound check & explicit NaN rejection | Proven |

*(Note: 22 numbered entries above across categories I–V.)*

---

## Category (I): Protocol & Framing Invariants

### INV-I.1 — `_clamp` Totality, Type Purity & Range Boundedness (`taskbridge.py:23-34`)
- **Statement:** For every Python object $v \in \text{Any}$, `_clamp(v)` terminates without raising any exception, returns an object $r$ such that `type(r) is int` (never `bool`), and satisfies $0 \le r \le \text{MAX\_COUNT} = 2^{53} - 1$.
- **Proof Sketch (Case Analysis):**
  1. $v \in \{\text{None}\} \cup \{\text{True}, \text{False}\}$: explicitly returns `0` (note `isinstance(v, bool)` is checked *before* `isinstance(v, int)` because `bool` subclasses `int`).
  2. `isinstance(v, float)`: if `math.isfinite(v)` is `False` ($\pm\infty, \text{NaN}$), returns `0`; otherwise `int(v)` is guaranteed finite and `min(max(0, int(v)), MAX_COUNT)` produces an `int` in $[0, \text{MAX\_COUNT}]$.
  3. `isinstance(v, int)` (excluding `bool`): Python arbitrary-precision integers compare directly against `0` and `MAX_COUNT` without converting to IEEE-754 `float`, so `min(max(0, v), MAX_COUNT)` cannot raise `OverflowError`.
  4. All other types: `int(v)` is guarded by `try ... except (TypeError, ValueError, OverflowError)` and falls back to `0`; any successful conversion produces an `int` clamped to $[0, \text{MAX\_COUNT}]$. $\blacksquare$
- **Pre-fix Counterexample Witness C1 (Fixed):**
  In pre-slim `taskbridge.py:323-330`, `_clamp` was nested inside `Session.usage`:
  ```python
  def _clamp(val: Any) -> int:
      try:
          num = int(val or 0)
      except (TypeError, ValueError):
          return 0
      if not math.isfinite(num):
          return 0
      return min(max(0, num), MAX_COUNT)
  ```
  - Witness `C1a`: `_clamp(float('inf'))` called `int(float('inf'))`, raising unhandled `OverflowError` (`except (TypeError, ValueError)` did not catch `OverflowError`).
  - Witness `C1b`: `_clamp(10**400)` passed `int(10**400)` and then raised `OverflowError: int too large to convert to float` inside `math.isfinite(num)`.
  - Witness `C1c`: `_clamp(True)` returned `1` instead of rejecting booleans.
  All three witnesses are eliminated in post-slim `taskbridge.py:23-34`.

### INV-I.2 — `_sanitize_utf8` NUL-Free UTF-8 & JSON Safety (`taskbridge.py:36-38`)
- **Statement:** For every `text: str` (including strings containing NUL bytes `\x00` and unpaired UTF-16 surrogates `\ud800`–`\udfff`), `out = _sanitize_utf8(text)` satisfies `"\x00" not in out`, `out.encode("utf-8")` succeeds, and `json.dumps(out, ensure_ascii=False, allow_nan=False)` succeeds.
- **Proof Sketch:** `text.replace("\x00", "")` strips every U+0000 code point. Encoding with `"utf-8", errors="replace"` maps each valid scalar to its UTF-8 sequence (none of which is `0x00`) and each lone surrogate to UTF-8 bytes of U+FFFD (`\xef\xbf\xbd`). Decoding with `"utf-8"` yields a `str` composed purely of non-NUL Unicode scalar values, which is always UTF-8 and JSON serializable. $\blacksquare$

### INV-I.3 — `_validate_nonempty_text` Biconditional Gate (`taskbridge.py:40-50`)
- **Statement:** `_validate_nonempty_text(name, value)` returns `value` if and only if `isinstance(value, str) and len(value) > 0 and "\x00" not in value` and `value` has no lone surrogates; otherwise it raises `TaskError`.
- **Proof Sketch:** Direct sequential elimination of `(not isinstance(value, str) or not value)`, `("\x00" in value)`, and `UnicodeEncodeError` from `value.encode("utf-8")`. $\blacksquare$

### INV-I.4 — `_header_get` Case-Insensitive First-Match Lookup (`taskbridge.py:208-211`)
- **Statement:** Given `headers: dict[str, str]` and `target: str`, `_header_get(headers, target)` returns the value associated with the earliest key `k` in `headers` insertion order satisfying `k.lower() == target.lower()`, or `None` if no key matches.
- **Proof Sketch:** `next((v for k, v in headers.items() if k.lower() == target.lower()), None)` evaluates keys strictly in `dict` insertion order and short-circuits on the first case-folded equality. $\blacksquare$

### INV-I.5 — `_parse_mcp_payload` Totality, Framing & `req_id` Determinism (`taskbridge.py:213-238`)
- **Statement:** For any `(headers: dict[str, str], body: bytes, req_id: int | None)`, `_parse_mcp_payload` is total (never raises on malformed UTF-8, invalid JSON, or truncated SSE) and deterministic. Letting `flat` be the flattened list of top-level `dict` JSON objects parsed from SSE events or raw JSON: if `flat` is empty it returns `None`; if `req_id is not None` and some `msg in flat` has `msg.get("id") == req_id`, it returns the first such `msg`; otherwise it returns `flat[-1]`.
- **Proof Sketch:** `body.decode("utf-8", errors="replace")` is total over `bytes`. Both the SSE branch (`for line in [*text.splitlines(), ""]` flushing buffered `data:` lines at blank lines and EOF) and the raw JSON branch guard `json.loads` with `try ... except ValueError`. Appending `[""]` to `text.splitlines()` guarantees the final SSE event is flushed even without a trailing blank line. List comprehension restricts `flat` to `dict` instances before the `req_id` scan and `flat[-1]` fallback. $\blacksquare$

### INV-I.6 — `Session.write_file` Frame-Size Bound & Sequential Append Ordering (`taskbridge.py:151-170`)
- **Statement:** For every valid `data` (`str` or bytes-like of length $N \ge 0$) and `_max_write_bytes >= 1`, `Session.write_file` terminates, returns $N$, sends frames whose encoded JSON size is strictly below `MAX_FRAME_BYTES` ($16\,\text{MiB}$), and emits chunks whose base64-decoded concatenation equals `raw` with `append=bool(append)` on chunk $0$ and `append=True` on all chunks $k \ge 1$.
- **Proof Sketch (Loop Invariant):** `limit = min(self._max_write_bytes, 7_500_000) >= 1`. At the start of iteration $k \ge 0$: `offset` equals the total raw bytes written across chunks $0 \dots k-1$, and `first` is `True` iff $k = 0$. Since `len(chunk) <= 7_500_000`, its base64 encoding has length $4\lceil\text{len(chunk)}/3\rceil \le 10{,}000{,}000$ ASCII bytes; with `< 1 KiB` JSON envelope overhead, every frame is strictly $< 16{,}777{,}216 = \text{MAX\_FRAME\_BYTES}$. When $N = 0$, iteration $0$ sends one frame (`content_b64=""`) and returns `0`. When $N > 0$, `len(chunk) >= 1` strictly increases `offset` until `offset == len(view) == N`. $\blacksquare$

### INV-I.7 — `Session` In-Flight RPC Bound & `_serve_connection` Terminal Frame Exclusivity (`taskbridge.py:72,94-108,294-334`, `serve.py:1-23`)
- **Statement:**
  1. At most `MAX_IN_FLIGHT` ($= 8$) RPC frames are concurrently awaiting responses in `self._pending`.
  2. `_send_lock` serializes all `ws.send` calls with `allow_nan=False`.
  3. On `Cancelled` or `asyncio.CancelledError`, `_serve_connection` emits a `done` frame (preserving `session.final_message`) rather than an `error` frame.
- **Proof Sketch:** Every `_request` enters `async with self._inflight_sem` (`Semaphore(8)`) before inserting into `_pending` and removes `rid` in `finally`. `_send_frame` acquires `self._send_lock` around `ws.send`. `_serve_connection` isolates `solve_task` cancellation in `except (Cancelled, asyncio.CancelledError)` to emit `{"type": "done", ...}`, while unexpected exceptions emit `{"type": "error", ...}`. $\blacksquare$

---

## Category (II): LLM Context & Provider Invariants

### INV-II.1 — `sanitize_request_kwargs` Provider Key & Tool-Choice Cleansing (`harness.py:58-69`)
- **Statement:** For any `kwargs: dict[str, Any]` and `model_name: str`, `clean = sanitize_request_kwargs(kwargs, model_name)` satisfies:
  1. `set(clean).isdisjoint(FORBIDDEN_REQUEST_KEYS)` and `None not in clean.values()`.
  2. If `"tool_choice"` is in `clean`, then `clean["tool_choice"] in ("auto", "none")` and `"tools"` is present and non-empty.
  3. Every tool `t` in `clean.get("tools", [])` satisfies `isinstance(t, dict) and t.get("type") == "function" and t.get("type") not in FORBIDDEN_TOOL_TYPES`.
  4. If `"argon" in model_name.lower()` and `isinstance(clean.get("max_completion_tokens"), int)`, then `clean["max_completion_tokens"] <= 65_536`.
- **Proof Sketch:** Line 60 removes `FORBIDDEN_REQUEST_KEYS` and `None` values. Lines 61-62 project `tool_choice` onto `{None, "auto", "none"}`. Lines 63-66 filter `tools` to `"function"` declarations and pop both `"tools"` and `"tool_choice"` when empty. Lines 67-68 clamp Argon's `max_completion_tokens` with `min(..., 65_536)`. $\blacksquare$

### INV-II.2 — `mark_claude_cache_breakpoints` Non-Mutation, Role/Content Safety & No Top-Level `cache_control` (`harness.py:71-85`)
- **Statement:**
  1. If `"claude" not in model_name.lower()` or `not messages`, `mark_claude_cache_breakpoints` returns `messages` unchanged.
  2. Input `messages` and all nested message dicts/content lists remain unmutated.
  3. At most indices `{0, len(messages) - 1}` are modified; **no** message dict ever receives top-level `"cache_control"`; and empty-string `content=""` or empty-text block `{"type": "text", "text": ""}` never receives `"cache_control"`.
- **Proof Sketch:** Line 73 enforces (1). Line 75 creates shallow list copy `out = list(messages)`, and lines 79/81-84 create fresh dicts (`{**msg, ...}`) and fresh list copies (`list(content)`), proving (2). Line 76 restricts edits to `idx in {0, len(out) - 1}`. Branch 1 requires `isinstance(content, str) and bool(content)` and places `cache_control` inside a text block; Branch 2 requires `isinstance(content, list) and bool(content)` and skips empty text blocks `last.get("type") == "text" and not last.get("text")`. There is no `else` branch, so top-level `"cache_control"` is never attached to any message. $\blacksquare$
- **Pre-fix Counterexample Witness C4 (Fixed):**
  In pre-slim `harness.py:280-281`, an `else: out[idx] = {**msg, "cache_control": dict(cache_tag)}` fallback attached top-level `"cache_control": {"type": "ephemeral"}` whenever `content == ""` (e.g. `[{"role": "system", "content": "sys"}, {"role": "user", "content": ""}]`) or `content is None` (e.g. assistant tool-call / empty `tool` message), causing upstream 400 validation errors. Fixed by removing the `else` branch and guarding empty text blocks in `harness.py:78-84`.

### INV-II.3 — `_group_turns` & `compact_messages` Turn-Atomicity & `keep_recent_groups <= 0` Boundary (`harness.py:135-163`)
- **Statement:**
  1. `_group_turns(messages)` forms an exact order-preserving partition (`[m for g in groups for m in g] == messages`) in which every `assistant` message with non-empty `tool_calls` is grouped with all immediately following contiguous `role == "tool"` messages.
  2. In `compact_messages(messages, keep_recent_groups=k)`: if `len(messages) <= 3`, returns `(messages, False)`; if `len(groups) > k` and `k <= 0`, `kept == []` (all tail groups are dropped, `len(new_msgs) == 3`, never hitting Python's `groups[-0:]` trap).
  3. Every `role == "tool"` message in `new_msgs` remains immediately preceded (within its group) by its matching `assistant` `tool_calls` message.
- **Proof Sketch:**
  - *Loop invariant for `_group_turns`*: Before each outer iteration, `groups` partitions `messages[:i]`, and `i == 0` or `messages[i-1]` is not an `assistant(tool_calls)` waiting for trailing `tool` results. Each inner `while` absorbs all contiguous `role == "tool"` messages into `grp`.
  - *Boundary case `k <= 0`*: Line 151 explicitly branches `(groups, []) if keep_recent_groups <= 0 else (groups[:-keep_recent_groups], groups[-keep_recent_groups:])`. Since `prefix = messages[:2]` and `kept` is a suffix of atomic turn groups, tool-call/tool-result adjacency is preserved iff it held in `messages`. $\blacksquare$
- **Pre-fix Counterexample Witness C3 (Fixed):**
  In pre-slim `harness.py:390-391`, `dropped_groups = groups[:-keep_recent_groups]` and `kept_groups = groups[-keep_recent_groups:]` were evaluated unconditionally when `len(groups) > keep_recent_groups`. For `keep_recent_groups = 0` and 4 messages (`2` prefix + `2` tail groups), `groups[:-0]` evaluated to `[]` and `groups[-0:]` evaluated to `groups`, dropping 0 groups while still inserting a `[COMPACTED TRAJECTORY SUMMARY — 0 earlier turn groups compressed]` message (growing `len(new_msgs)` from 4 to 5!). Fixed in `harness.py:151`.

### INV-II.4 — `_extract_verified_facts` Numeric-Unit Anchoring & 45-Fact Cap (`harness.py:110-133`)
- **Statement:** `_extract_verified_facts(messages)` returns a deduplicated list of length $\le 45$, and `_METRIC_RE` never matches bare English words such as `"Verify"`, `"Analyze"`, or `"Save"` (unit tokens `kW, kVA, V, A, Hz, m², m2, mm, kN, MPa, psi, psig, gpm, dB, USD` must be preceded by `\b\d+(?:\.\d+)?\s*` and followed by `(?!\w)`).
- **Proof Sketch:** `_add` checks `line not in seen and len(facts) < 45` before appending. Every unit alternative in `_METRIC_RE` sits inside `\b\d+(?:\.\d+)?\s*(?:...|V|A|...)(?!\w)`, requiring at least one leading digit; non-unit alternatives (`\bexit code \d+\b`, `\bPASS\b`, `\bFAIL\b`, `\bmargin\b`, `\$[\d,]+`) are word/symbol-bounded. $\blacksquare$
- **Pre-fix Counterexample Witness C2 (Fixed):**
  In pre-slim `harness.py:319`, `metric_re` had unanchored `|V|A|` alternatives. Any line containing capital `V` or `A` (e.g., `"Verify Analyze"` across 45 prose lines) matched `metric_re` and filled the 45-fact quota before real engineering values (`"400 V"`, `"12 kW"`) later in the log could be preserved. Fixed in `harness.py:111`.

### INV-II.5 — `estimate_tokens` Linearity & `clip_text` Bounds (`harness.py:87-108`)
- **Statement:**
  1. `estimate_tokens(messages)` executes in $O(M + C)$ time (where $M = |\text{messages}|$ and $C$ is total content/tool-call character count) and returns $\lfloor C/4 \rfloor + 8M \ge 8M \ge 0$.
  2. For `limit <= 0`, `clip_text(text, limit) == ""`; for `limit == 1` and `len(text) > 1`, `clip_text(text, 1)` keeps `0` prefix chars and `0` suffix chars (only the omission marker, never leaking `text[-0:] == text`); for `limit >= 2` and `len(text) > limit`, `clip_text(text, limit)` preserves exact prefix `text[:limit//2]` and suffix `text[-(limit//2):]` with `len(out) <= limit + len(marker)`.
- **Proof Sketch:** `estimate_tokens` sums `len(...)` across `str`/list-block `text` and `tool_calls` in a single pass with zero `json.dumps` calls. In `clip_text` (`harness.py:87-92`), `if limit <= 0: return ""` eliminates negative/zero limits, and `text[-half:] if half else ''` prevents `text[-0:] == text[0:]` when `limit == 1` (`half == 0`). For `limit >= 2`, `half = limit // 2 >= 1`, so `len(text[:half]) + len(text[-half:]) == 2 * half <= limit`. $\blacksquare$
- **Newly Uncovered Counterexample Witness C5 (Found in post-slim audit & Fixed at `#12`):**
  Before our audit report (`#11`), post-slim `harness.py:87-91` computed `half = limit // 2` without guarding `limit <= 0` or `half == 0`.
  - Witness: `harness.clip_text("abcdef", 0)` evaluated `half = 0` and Python `text[-0:] == text[0:] == "abcdef"`, returning `"\n[... 6 characters omitted ...]\nabcdef"` (`len == 39 > 6 == len("abcdef")`); `limit = 1` similarly returned `"\n[... 5 characters omitted ...]\nabcdef"`.
  - Fixed by `@core-engine` at `#12` in `harness.py:89,92`: `clip_text("abcdef", 0) == ""`, `clip_text("abcdef", -5) == ""`, and `"abcdef" not in clip_text("abcdef", 1)`.

### INV-II.6 — Monotonic Phase Sub-Deadline Handover & Phase 1/3b Fault Isolation (`harness.py`)
- **Statement:**
  1. In `call_model_with_retry(..., wrap_up=False, step_deadline_until=d)`: whenever `left = session.time_left()` satisfies `left is not None and left <= d`, the call immediately returns `({"role": "assistant", "content": ""}, "stop", work_msgs)` without invoking the model or entering retry backoff; when `left > d`, non-wrap-up `timeout >= min(left, 90.0)`, and an `asyncio.TimeoutError` triggered once `session.time_left() <= d` exits cleanly with `("", "stop")` rather than retrying against a shrunk timeout.
  2. In `solve(session)`: `asyncio.TimeoutError` or `openai.APIError` in Phase 1 (`contract` planner) or Phase 3b (`verifier`) logs a fallback and preserves execution/deliverables of Phase 2 rather than crashing `solve()`.
- **Proof Sketch:** Guard check `if not wrap_up and left is not None and left <= step_deadline_until` precedes both request dispatch and backoff (`except asyncio.TimeoutError`), preventing retry-loop starvation when an optional planner/verifier budget expires. `solve` isolates Phase 1 and Phase 3b `run_agent_loop` calls in `try ... except (asyncio.TimeoutError, openai.APIError)` blocks, guaranteeing Phase 2 execution and deliverable retention. $\blacksquare$
- **Counterexample Witness C7 (Uncovered from `artifacts/*/trajectory.json` Audit & Fixed):**
  Previously, `timeout = max(5.0, left - step_deadline_until)` collapsed to `5.0s` whenever Phase 1 (`left <= 0.90 * total`) or Phase 3b exceeded its budget, causing all 6 retries in `RETRY_WAITS` to time out in 5s and terminate `solve()` with `TimeoutError` (`"the harness gave up: TimeoutError: "`) before Phase 2 or `done` could run. Fixed in `harness.py` (`call_model_with_retry` & `solve`).

---

## Category (III): Tooling & Security Invariants

### INV-III.1 — `BINARY_CONTAINER_EXTS` & Magic-Byte Guards vs Text `.ifc` (`harness.py:24,289-299`)
- **Statement:**
  1. `run_tool_call` `"write_file"` refuses every path whose stripped lowercase extension belongs to `BINARY_CONTAINER_EXTS` (`{".zip", ".xlsx", ".xls", ".docx", ".pptx", ".pdf", ".png", ".jpg", ".jpeg", ".parquet", ".gz", ".tar", ".tgz", ".7z"}`), while permitting `.ifc` (STEP ASCII `ISO-10303-21`).
  2. `run_tool_call` `"read_file"` refuses every payload whose path extension is in `BINARY_CONTAINER_EXTS`, OR whose first 4 bytes are in `{b"PK\x03\x04", b"%PDF", b"\x89PNG"}`, OR whose first 4096 bytes contain `b"\x00"`.
- **Proof Sketch:** Direct case analysis on lines 291–299 of `harness.py`: `ext = os.path.splitext(path_str.strip())[1].lower()`. Notice `".ifc" not in BINARY_CONTAINER_EXTS`, and valid STEP text lacks magic prefixes and `b"\x00"`. $\blacksquare$

### INV-III.2 — JSON Argument Canonicalization & Container-Delegated Path Containment (`harness.py:277-284`, `taskbridge.py:40-50`)
- **Statement:** `run_tool_call` canonicalizes `fn["arguments"]` into a NaN-free JSON object string (`"{}"` on invalid JSON or non-`dict`) before dispatch, and `Session` enforces non-empty NUL-free UTF-8 `path` / `command` / `url` strings; **workspace path containment** (`..` traversal or paths outside `workdir`) is enforced by the isolated container evaluator rather than client-side `Path.resolve()`.
- **Proof Sketch:** Lines 278–283 parse `fn["arguments"]` with `json.loads`, require `isinstance(args, dict)`, and re-encode with `allow_nan=False`. `Session.read_file` and `Session.write_file` call `_validate_nonempty_text("path", path)` without resolving `..` segments or comparing against `self.workdir`—explicitly relying on the remote container runtime for filesystem jailing. $\blacksquare$

### INV-III.3 — Read-Only Concurrency Determinism vs Write Serialization (`harness.py:386-392,417-440`)
- **Statement:** In `run_agent_loop`, every maximal contiguous run of `read_file` calls in `tool_calls` executes concurrently via `anyio.create_task_group` while appending `"tool"` messages in exact original `tool_calls` index order (`zip(batch, outs)`), and every non-`read_file` call (`write_file`, `bash_exec`, `mcp_call`) executes only after all prior tool calls complete (sequential barrier). Moreover, `_unwrap_cancelled` extracts `taskbridge.Cancelled` from `BaseExceptionGroup`.
- **Proof Sketch:** The `while idx < len(tool_calls)` loop partitions `tool_calls` into maximal contiguous `read_file` slices `batch = tool_calls[idx:end]` and singleton barrier calls. For `len(batch) > 1`, each task writes exclusively to its disjoint index `outs[pos]` before the `anyio.create_task_group()` context exits (join barrier), after which `messages.extend(... for call, out in zip(batch, outs))` preserves index order and `tool_call_id` pairing. No `write_file`/`bash_exec`/`mcp_call` overlaps any other tool call. $\blacksquare$

---

## Category (IV): CI & Shard Workflow Invariants

### INV-IV.1 — `ple_eval.yml` 29-Task Exact Matrix Partition (`.github/workflows/ple_eval.yml:15-49`)
- **Statement:** The 8 matrix entries `shard: 1..8` form an exact pairwise-disjoint partition of all 29 PLE dev tasks with bounded shard cardinality $3 \le |\text{shard}_i| \le 4$ (`max-parallel: 3`, with `.NET`/Android/GHC/Docker cleanup before Harbor runs).
- **Proof Sketch (Exhaustive Counting):**
  Shard sizes are $(4, 4, 4, 3, 4, 4, 3, 3)$, summing to $4\times 5 + 3\times 3 = 29$; the union of comma-split task names across `shard: 1..8` has cardinality $29$ (zero duplicates, zero missing tasks). $\blacksquare$
- **Operational Edge-Case Witness C6:**
  `.github/workflows/ple_eval.yml:45` filters shards via `echo ",$INPUT," | grep -q ",${{ matrix.shard }},"`. If `workflow_dispatch` receives `shards: "1, 2"` (with a space after the comma), `",1, 2,"` does not match `",2,"`, silently skipping shard 2. Callers must pass compact CSV without whitespace (e.g., `"1,2"`).

### INV-IV.2 — `plan_task_shards` Bounded Partition & Order Preservation (`fast_verify.py:205-211`)
- **Statement:** For any `task_list_csv: str | Sequence[str]` and integer `max_per_shard >= 1` (`bool` and `< 1` rejected with `ValueError`), `shards = plan_task_shards(task_list_csv, max_per_shard)` satisfies:
  1. $\forall S \in \text{shards}: 1 \le |S| \le \text{max\_per\_shard}$.
  2. `[t for S in shards for t in S] == [str(t).strip() for t in raw if str(t).strip()]` (exact order-preserving partition, zero drops, zero duplicates).
- **Proof Sketch:** Guard on line 207 enforces `type(max_per_shard) is not bool` and `max_per_shard >= 1`. Slicing `tasks[i : i + max_per_shard]` for `i in range(0, len(tasks), max_per_shard)` covers `[0, len(tasks))` with disjoint contiguous intervals of length `max_per_shard` (and $1 \le \text{tail} \le \text{max\_per\_shard}$). $\blacksquare$

### INV-IV.3 — `discover_shard_manifests` & `merge-artifacts` No-Clobber Completeness (`fast_verify.py:195-202`, `.github/workflows/ple_eval.yml:288-344`)
- **Statement:** `merge-artifacts` downloads `ple-shard-*` with `merge-multiple: false` into `/tmp/shards` (eliminating cross-shard `results.json`/`manifest.json` overwrites), discovers every `manifest.json` regardless of nesting depth via `find /tmp/shards -name manifest.json | sort` (matching `discover_shard_manifests(root_dir)`), and aborts (`exit 1`) iff `IMPORTED == 0`.
- **Proof Sketch:** `merge-multiple: false` isolates each shard artifact into `/tmp/shards/ple-shard-<i>/`; `os.walk(root)` / `find` visits all depths $d \ge 0$ and sorts deterministically; `if: always()` on upload/merge ensures partial shard results are preserved even when one task fails. $\blacksquare$

---

## Category (V): Algorithmic Equivalence & Geometric/Arithmetic Verifier Invariants

### INV-V.1 — `has_overlap_spatial == has_overlap_naive` Exact Geometric Equivalence (`fast_verify.py:19-88`)
- **Statement:** For every finite sequence of unit squares `squares = [(x_i, y_i, \theta_i)]` and finite `margin` (within IEEE-754 float64 precision where `scale * 1e-11` exceeds coordinate rounding ULP), `has_overlap_spatial(squares, margin) == has_overlap_naive(squares, margin)`.
- **Proof Sketch:**
  1. *AABB Half-Extent Bound*: A unit square centered at $(x_i, y_i)$ rotated by $\theta_i$ has axis-aligned half-width and half-height $r_i = \frac{1}{2}(|\cos\theta_i| + |\sin\theta_i|) \in [0.5, \frac{\sqrt{2}}{2}]$. Any overlapping pair $(i, j)$ in `_sat_pair` must pass the pre-filter $|x_j - x_i| < r_i + r_j + m \le \text{max\_rsum}$ and $|y_j - y_i| < \text{max\_rsum}$, where $\text{max\_rsum} = 2\max_k r_k + m$.
  2. *Negative-Margin Cutoff*: If $\text{max\_rsum} \le 0$, then for every pair $r_i + r_j + m \le \text{max\_rsum} \le 0 \le |x_j - x_i|$, so `_sat_pair` is identically `False`; returning `False` immediately on line 64 is exact.
  3. *Grid Containment & Directional Symmetry*: When $\text{max\_rsum} > 0$, `cell > max_rsum`, so any overlapping pair satisfies $|g_x(j) - g_x(i)| \le 1$ and $|g_y(j) - g_y(i)| \le 1$. Because `_sat_pair(a, b, m)` is symmetric in `(a, b)` (`abs(dx*ac + dy*as_)` and `abs(as_*bc - ac*bs)` are invariant under $a \leftrightarrow b$) and $\{(0,0)\} \cup \text{fwd} \cup (-\text{fwd}) = \{-1, 0, 1\}^2$ for `fwd = ((1,0), (-1,1), (0,1), (1,1))`, checking intra-cell pairs and the 4 forward neighbor cells tests every candidate overlapping pair with zero false positives and zero false negatives. $\blacksquare$

### INV-V.2 — `dce_and_eval_fast == dce_and_eval_naive` Backward-Liveness Equivalence (`fast_verify.py:125-192`)
- **Statement:** For any valid instruction sequence `ops_tuples`, `target_vals`, and `init_regs`, `dce_and_eval_fast(ops_tuples, target_vals, init_regs) == dce_and_eval_naive(ops_tuples, target_vals, init_regs)` (identical pruned operation list, hit bitmask `mask`, and hit-value tuple `hvals`).
- **Proof Sketch (Backward Induction):**
  Both functions compute identical `hits_new` via `_eval_ops`. In `dce_and_eval_naive`, `live` is the least fixed point containing `{i | hits_new[i]}` closed under `last_writer(i, src)` for `src in (s1, s2)` of every non-`const` `i in live`.
  In `dce_and_eval_fast`, consider the backward loop from `idx = len(ops) - 1` down to `0`.
  - *Loop Invariant*: After processing indices `> idx`, register $r \in \text{needed}$ iff there exists a kept instruction $i > \text{idx}$ reading $r$ such that no instruction in $(\text{idx}, i)$ writes to $r$.
  - *Inductive Step*: At `idx`, instruction `idx` is the last writer before some reading instruction $i > \text{idx}$ iff `dst in needed`; thus `keep[idx]` is `True` iff `hits_new[idx]` or `dst in needed` — precisely iff `idx in live`. Updating `needed.discard(dst)` (killing `dst` before `idx`, *before* adding sources `s1, s2` so self-referential writes `r0 = r0 + r1` still keep `r0` live) preserves the invariant at `idx - 1`.
  Finally, because dead instructions neither hit a new target nor supply the latest definition to any live instruction, re-evaluating `pruned` produces identical `mask` and `hvals`. $\blacksquare$

### INV-V.3 — `check_monotonic_bounds` Soundness & Explicit NaN Rejection (`fast_verify.py:91-96`)
- **Statement:** `check_monotonic_bounds(Ls, tol=0.0)` returns `False` whenever any element of `Ls` is `NaN`; otherwise returns `True` iff $\forall i \in \{0, \dots, |Ls|-2\}: L_i + \text{tol} \ge L_{i+1}$ (vacuously `True` for $|Ls| \le 1$).
- **Proof Sketch:** `vals = [float(v) for v in Ls]` converts elements once; `if any(math.isnan(v) for v in vals): return False` catches single-element `[float('nan')]` inputs that would otherwise pass vacuous `all(...)`; `all(vals[i] + tol >= vals[i + 1] ...)` checks all adjacent pairs. $\blacksquare$
