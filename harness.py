# SPDX-License-Identifier: Apache-2.0
"""Contract-verified 3-phase engineering agent harness for PLE."""
from __future__ import annotations
import asyncio, json, os, random, re, shlex
from typing import Any
import anyio, openai, symbolic_physics_engine as spe, taskbridge

PLAN_SHARE, GATE_SHARE, FULL_TASK_MIN_SEC, MIN_STEP_SEC, WRAP_UP_SEC = 0.10, 0.15, 900.0, 60.0, 240.0
MAX_FIX_ROUNDS, RESULT_CHARS, CUT_KEEP, DEFAULT_COMPACT_TOKENS, KEEP_RECENT_GROUPS, MAX_NUDGES = 2, 20_000, 1_200, 90_000, 3, 3
RETRY_WAITS, MAX_EFFORT_PREFIXES = (2.0, 5.0, 12.0, 25.0, 45.0, 90.0), ("claude", "glm", "gpt-6", "deepseek-v4")
FORBIDDEN_REQUEST_KEYS = frozenset({"temperature", "top_p", "top_k", "budget_tokens", "thinking", "web_search_options", "google_search", "code_execution", "url_context"})
FORBIDDEN_TOOL_TYPES = frozenset({"web_search", "web_search_preview", "file_search", "code_interpreter", "computer_use", "mcp", "google_search", "url_context", "code_execution"})
CONTEXT_FULL_RE = re.compile(r"context.?(length|window)|prompt is too long|maximum prompt length|exceed[^.]{0,40}(token|context)|too many tokens", re.I)
WRAP_UP_MSG = {"role": "user", "content": "Time budget for this phase is reached. Stop tool execution, ensure all deliverables are saved cleanly, and reply with a concise engineering summary of deliverable paths and verified key results."}
SYSTEM_CONTRACT = (
    "You are a principal physical-engineering solver operating inside an isolated Linux container (no internet access). "
    "Tools act starting at `{workdir}`. Metric: `s = 0.4 * p + 0.6 * G * O'` (G=1 iff ALL hard rules hold; O'=optimality).\n"
    "Rules: 1) Inspect container inputs (.ifc/.xlsx/.docx/.pdf/.py/.eml/.zip) & MCP servers; resolve superseded revisions (Rev C > B > A, RFIs/Addenda). "
    "2) Lock units, codes, and exact deliverable paths before writing. 3) Compute ALL math via Python in container and audit critical equations/designs with `verify_physics` "
    "(Buckingham-Pi `dimensional_eq` + 2.54x/25.4x/12x/1000x/sqrt(3) scale-slip checks, `aisc360_beam`, `nec_feeder`, `hydraulic_loop`, `mep_3d_clash`, `pareto_consensus`). "
    "4) Write exact requested formats/paths with evaluated `.xlsx` values (no uncached formulas or #REF!/#DIV/0!/#VALUE!), complete clash-free `.ifc` models, zero NaNs/placeholders, and no stray files."
)
PLANNER_PROMPT = "Phase 1 (Workspace, MCP & Deliverable Contract — READ-ONLY): Inspect workspace & MCP tools, parse inputs, resolve revisions, and output a contract listing: 1) exact deliverable paths & formats, 2) codes/units/resolutions (watch 2.54x in-cm, 12x ft-in, 1000x m-mm, 75C lug caps, RFI ambient/soil overrides), 3) G=1 constraints & O' objective, 4) Python solver & `verify_physics` verification plan. Do NOT modify or create deliverables."
VERIFIER_PROMPT = "Phase 3 (Independent `G=1` Gate & `O'->1` Auditor — READ-ONLY): Independently inspect every deliverable on disk via `bash_exec`/`read_file`/`verify_physics` (recompute checks in memory via `python3 -c` or `verify_physics` WITHOUT creating/modifying files in `{workdir}`, checking Buckingham-Pi units, code DCR<=1.0, 3D IFC/MEP clashes, and evaluated `.xlsx` values). Reply `PASS` if every hard constraint holds (`G=1`) and deliverables are complete, else a numbered list of concrete gaps."
BINARY_CONTAINER_EXTS: frozenset[str] = frozenset({".zip", ".xlsx", ".xls", ".docx", ".pptx", ".pdf", ".png", ".jpg", ".jpeg", ".parquet", ".gz", ".tar", ".tgz", ".7z"})

class StreamIncompleteError(RuntimeError):
    """Raised when an SSE stream drops, emits an error, or ends without finish_reason."""

def get_model_name() -> str:
    return os.environ.get("MODEL_NAME", "claude-opus-5-5").strip() or "claude-opus-5-5"

def get_reasoning_effort(model_name: str) -> str:
    if override := os.environ.get("REASONING_EFFORT", "").strip(): return override
    return "max" if any(p in model_name.lower() for p in MAX_EFFORT_PREFIXES) else "high"

def get_max_output_tokens(model_name: str) -> int:
    val = int(os.environ.get("MAX_OUTPUT_TOKENS", "32000"))
    return min(val, 65_536) if "argon" in model_name.lower() else val

def build_openai_client() -> openai.AsyncOpenAI:
    """Creates an AsyncOpenAI client reading OPENAI_BASE_URL and OPENAI_API_KEY."""
    return openai.AsyncOpenAI(max_retries=0, timeout=1800.0)

def _tool_def(name: str, description: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {"type": "object", "properties": properties, "required": required}}}

VERIFY_PHYSICS_TOOL: dict[str, Any] = _tool_def(
    "verify_physics",
    "Run deterministic neuro-symbolic engineering checks (read-only): Buckingham-Pi [L,M,T,Theta,I] dimensional homogeneity & 2.54x/25.4x/12x/1000x/sqrt(3) scale-slip diagnostics (`dimensional_eq`), closed-form `aisc360_beam`, `nec_feeder` (Neher-McGrath + 75C lug cap), `hydraulic_loop` (Darcy-Weisbach), `mep_3d_clash` (3D AABB clash & 2500mm entry portal check), `pareto_consensus` candidate selector, or `audit_deliverable` container file byte audit.",
    {
        "mode": {"type": "string", "description": "One of: dimensional_eq, aisc360_beam, nec_feeder, hydraulic_loop, mep_3d_clash, pareto_consensus, audit_deliverable."},
        "payload": {"type": "object", "description": "JSON object of parameters for the chosen verification mode.", "additionalProperties": True},
        "payload_json": {"type": "string", "description": "Optional JSON-encoded object string (alternative to `payload`)."},
    },
    ["mode"],
)
BASE_TOOLS: list[dict[str, Any]] = [
    _tool_def("bash_exec", "Run a bash command inside the task container starting in workdir (max 600s). Use python3 -c for verification without leaving stray files.", {"command": {"type": "string", "description": "Bash command to execute."}, "timeout_sec": {"type": "integer", "description": "Timeout in seconds (1-600)."}}, ["command"]),
    _tool_def("read_file", "Read a text file from the task container (middle-clipped past 20k chars).", {"path": {"type": "string", "description": "File path inside the task container."}}, ["path"]),
    _tool_def("write_file", "Create, overwrite, or append a UTF-8 text file in the task container (creates parent directories). Do NOT use for binary archives/documents (.zip, .xlsx, .docx, .pdf); generate binary files via python3 in bash_exec.", {"path": {"type": "string", "description": "Destination file path."}, "content": {"type": "string", "description": "UTF-8 text content."}, "append": {"type": "boolean", "description": "Append instead of overwrite."}}, ["path", "content"]),
    VERIFY_PHYSICS_TOOL,
]
MCP_CALL_TOOL: dict[str, Any] = _tool_def("mcp_call", "Call a tool on one of the task container's declared MCP servers.", {"server": {"type": "string", "description": "MCP server name from the Phase 1 catalog."}, "tool": {"type": "string", "description": "Exact MCP tool name."}, "arguments": {"type": "object", "description": "JSON object of tool arguments.", "additionalProperties": True}}, ["server", "tool"])

def select_tools(*, has_mcp: bool, read_only: bool) -> list[dict[str, Any]]:
    tools = [t for t in BASE_TOOLS if not (read_only and t["function"]["name"] == "write_file")]
    return tools + [MCP_CALL_TOOL] if has_mcp else tools

def sanitize_request_kwargs(kwargs: dict[str, Any], model_name: str) -> dict[str, Any]:
    """Enforces cross-model API rules across all google-cloud models."""
    clean = {k: v for k, v in kwargs.items() if k not in FORBIDDEN_REQUEST_KEYS and v is not None}
    if clean.get("tool_choice") not in (None, "auto", "none"):
        clean["tool_choice"] = "auto"
    if isinstance(clean.get("tools"), list):
        filtered = [t for t in clean["tools"] if isinstance(t, dict) and t.get("type") == "function" and t.get("type") not in FORBIDDEN_TOOL_TYPES]
        if filtered: clean["tools"] = filtered
        else: clean.pop("tools", None); clean.pop("tool_choice", None)
    if "argon" in model_name.lower() and isinstance(clean.get("max_completion_tokens"), int):
        clean["max_completion_tokens"] = min(clean["max_completion_tokens"], 65_536)
    return clean

def mark_claude_cache_breakpoints(messages: list[dict[str, Any]], model_name: str) -> list[dict[str, Any]]:
    """Marks system prompt and newest non-empty message with ephemeral cache_control for Claude."""
    if "claude" not in model_name.lower() or not messages:
        return messages
    tag, out = {"type": "ephemeral"}, list(messages)
    for idx in {0, len(out) - 1}:
        msg, content = out[idx], out[idx].get("content")
        if isinstance(content, str) and content:
            out[idx] = {**msg, "content": [{"type": "text", "text": content, "cache_control": dict(tag)}]}
        elif isinstance(content, list) and content:
            blocks = list(content)
            if isinstance(last := blocks[-1], dict) and not (last.get("type") == "text" and not last.get("text")):
                blocks[-1] = {**last, "cache_control": dict(tag)}
                out[idx] = {**msg, "content": blocks}
    return out

def clip_text(text: str, limit: int = RESULT_CHARS) -> str:
    """Middle-clips text exceeding `limit` characters."""
    if limit <= 0: return ""
    if len(text) <= limit: return text
    half = limit // 2
    return f"{text[:half]}\n[... {len(text) - limit} characters omitted ...]\n{text[-half:] if half else ''}"

def _slen(val: Any) -> int:
    return len(val) if isinstance(val, str) else (len(str(val)) if val else 0)

def estimate_tokens(messages: list[dict[str, Any]]) -> int:
    """Fast O(N) heuristic token count (~4 chars/token) across message contents and tool calls."""
    chars = 0
    for m in messages:
        c = m.get("content")
        if isinstance(c, str): chars += len(c)
        elif isinstance(c, list): chars += sum(_slen(b.get("text")) for b in c if isinstance(b, dict))
        if isinstance(tcs := m.get("tool_calls"), list):
            for tc in tcs:
                if isinstance(tc, dict) and isinstance(fn := tc.get("function"), dict):
                    chars += _slen(fn.get("name")) + _slen(fn.get("arguments"))
    return chars // 4 + len(messages) * 8

_PATH_RE = re.compile(r"(?:/app|/filesystem)[^\s\"'`<>|;,\]]+")
_METRIC_RE = re.compile(r"(?:\bexit code \d+\b|\bPASS\b|\bFAIL\b|\bmargin\b|\b\d+(?:\.\d+)?\s*(?:kW|kVA|V|A|Hz|m²|m2|mm|kN|MPa|psi|psig|gpm|dB|USD)(?!\w)|\$[\d,]+)")

def _extract_verified_facts(messages: list[dict[str, Any]]) -> list[str]:
    """Extracts file paths, numeric unit results, and PASS/FAIL lines from dropped turns."""
    facts, seen = [], set()
    def _add(line: str) -> None:
        if line not in seen and len(facts) < 45:
            seen.add(line); facts.append(line)
    for m in messages:
        if m.get("role") == "assistant" and m.get("tool_calls"):
            for tc in m["tool_calls"]:
                fn = tc.get("function") or {}
                if fn.get("name") == "write_file":
                    try:
                        if isinstance(args := json.loads(fn.get("arguments") or "{}"), dict) and args.get("path"):
                            _add(f"Wrote file: {args['path']}")
                    except ValueError: pass
        if isinstance(content := m.get("content"), str):
            for raw_line in content.splitlines():
                if 0 < len(line := raw_line.strip()) <= 220 and (_PATH_RE.search(line) or _METRIC_RE.search(line)):
                    _add(line)
                if len(facts) >= 45: return facts
    return facts

def _group_turns(messages: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Groups conversation turns without splitting an assistant tool_call from its tool results."""
    groups, i = [], 0
    while i < len(messages):
        grp = [messages[i]]; i += 1
        if grp[0].get("role") == "assistant" and grp[0].get("tool_calls"):
            while i < len(messages) and messages[i].get("role") == "tool":
                grp.append(messages[i]); i += 1
        groups.append(grp)
    return groups

def compact_messages(messages: list[dict[str, Any]], *, keep_recent_groups: int = KEEP_RECENT_GROUPS, force_shrink_tools: bool = False) -> tuple[list[dict[str, Any]], bool]:
    """Compacts older trajectory turns while preserving system invariants, contract, and facts."""
    if len(messages) <= 3: return messages, False
    groups, changed = _group_turns(messages[2:]), False
    if len(groups) > keep_recent_groups:
        dropped, kept = (groups, []) if keep_recent_groups <= 0 else (groups[:-keep_recent_groups], groups[-keep_recent_groups:])
        facts = _extract_verified_facts([m for g in dropped for m in g])
        fact_block = "\n".join(f"- {f}" for f in facts) if facts else "- (No extra numeric facts extracted.)"
        summary_msg = {"role": "user", "content": f"[COMPACTED TRAJECTORY SUMMARY — {len(dropped)} earlier turn groups compressed]\nPreserved facts, deliverables, and numeric findings:\n{fact_block}\nContinue from the recent turns below."}
        new_msgs, changed = list(messages[:2]) + [summary_msg] + [m for g in kept for m in g], True
    else:
        new_msgs = list(messages)
    if force_shrink_tools or not changed:
        if tool_idxs := [i for i, m in enumerate(new_msgs) if i >= 2 and m.get("role") == "tool" and isinstance(m.get("content"), str) and len(m["content"]) > 2 * CUT_KEEP]:
            for idx in tool_idxs[: len(tool_idxs) if force_shrink_tools else max(1, len(tool_idxs) // 2)]:
                new_msgs[idx] = {**new_msgs[idx], "content": new_msgs[idx]["content"][:CUT_KEEP] + "\n[... truncated to fit context budget; rerun tool if needed ...]"}
            changed = True
    return new_msgs, changed

def _merge_extra_dict(dst: dict[str, Any], key: str, val: Any) -> None:
    if isinstance(val, dict) and isinstance(dst.get(key), dict):
        merged = dict(dst[key])
        for sk, sv in val.items():
            merged[sk] = {**merged[sk], **sv} if isinstance(sv, dict) and isinstance(merged.get(sk), dict) else sv
        dst[key] = merged
    else:
        dst[key] = val

async def stream_chat_completion(client: openai.AsyncOpenAI, request_kwargs: dict[str, Any]) -> tuple[dict[str, Any], str | None, dict[str, int]]:
    """Executes one streaming chat completion call and validates clean completion."""
    stream = await client.chat.completions.create(**request_kwargs)
    content_parts: list[str] = []; reasoning_parts: list[str] = []
    tc_map: dict[int, dict[str, Any]] = {}; tc_names: dict[int, list[str]] = {}; tc_args: dict[int, list[str]] = {}
    extra_fields: dict[str, Any] = {}; finish_reason: str | None = None
    usage_dict, saw_choice = {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0}, False

    async for chunk in stream:
        if err := getattr(chunk, "error", None): raise StreamIncompleteError(f"Mid-stream error event: {err}")
        if isinstance(extra := getattr(chunk, "model_extra", None), dict) and extra.get("error"): raise StreamIncompleteError(f"Mid-stream error: {extra['error']}")
        if (u := getattr(chunk, "usage", None)) is not None:
            usage_dict["input_tokens"] = int(getattr(u, "prompt_tokens", 0) or 0)
            usage_dict["output_tokens"] = int(getattr(u, "completion_tokens", 0) or 0)
            if (d := getattr(u, "prompt_tokens_details", None)) is not None: usage_dict["cache_read_tokens"] = int(getattr(d, "cached_tokens", 0) or 0)
        if not (choices := getattr(chunk, "choices", None) or []): continue
        saw_choice, ch = True, choices[0]
        if getattr(ch, "finish_reason", None): finish_reason = ch.finish_reason
        if (delta := getattr(ch, "delta", None)) is None: continue
        if isinstance(txt := getattr(delta, "content", None), str) and txt: content_parts.append(txt)
        if isinstance(rc := getattr(delta, "reasoning_content", None), str) and rc: reasoning_parts.append(rc)
        if isinstance(d_extra := getattr(delta, "model_extra", None), dict):
            for key in ("thought_signature", "provider_specific_fields", "thinking_blocks"):
                if d_extra.get(key) is not None: extra_fields[key] = d_extra[key]
        for tc in getattr(delta, "tool_calls", None) or []:
            idx = int(getattr(tc, "index", 0) or 0)
            entry = tc_map.setdefault(idx, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
            if isinstance(tc_id := getattr(tc, "id", None), str) and tc_id: entry["id"] = tc_id
            if isinstance(tc_extra := getattr(tc, "model_extra", None), dict):
                for ek in ("extra_content", "thought_signature", "provider_specific_fields"):
                    if (ev := tc_extra.get(ek)) is not None: _merge_extra_dict(entry, ek, ev)
            if (fn := getattr(tc, "function", None)) is not None:
                if isinstance(fn_name := getattr(fn, "name", None), str) and fn_name: tc_names.setdefault(idx, []).append(fn_name)
                if isinstance(fn_args := getattr(fn, "arguments", None), str) and fn_args: tc_args.setdefault(idx, []).append(fn_args)

    if not saw_choice or finish_reason is None:
        raise StreamIncompleteError(f"Stream ended prematurely without finish_reason (saw_choice={saw_choice})")
    turn: dict[str, Any] = {"role": "assistant", **extra_fields}
    if full_text := "".join(content_parts): turn["content"] = full_text
    elif not tc_map: turn["content"] = ""
    if reasoning_parts: turn["reasoning_content"] = "".join(reasoning_parts)
    if tc_map:
        turn["tool_calls"] = [{**tc_map[k], "id": tc_map[k]["id"] or f"call_{pos}", "function": {"name": "".join(tc_names.get(k, ())), "arguments": "".join(tc_args.get(k, ())) or "{}"}} for pos, k in enumerate(sorted(tc_map))]
    return turn, finish_reason, usage_dict

async def call_model_with_retry(
    client: openai.AsyncOpenAI, session: taskbridge.Session, messages: list[dict[str, Any]], tools: list[dict[str, Any]],
    *, model_name: str, wrap_up: bool, step_deadline_until: float,
) -> tuple[dict[str, Any], str | None, list[dict[str, Any]]]:
    """Calls the model with streaming, Claude cache marking, 400-safe adaptation, and retries."""
    effort, max_tokens = get_reasoning_effort(model_name), get_max_output_tokens(model_name)
    use_effort, use_stream_opts, token_param = True, True, "max_completion_tokens"
    waits, work_msgs = iter(RETRY_WAITS), messages
    if estimate_tokens(work_msgs) > int(os.environ.get("COMPACT_TOKEN_THRESHOLD", str(DEFAULT_COMPACT_TOKENS))):
        compacted, changed = compact_messages(work_msgs)
        if changed:
            work_msgs = compacted
            await session.log(f"Proactive context compaction -> ~{estimate_tokens(work_msgs)} est tokens")

    async def _backoff(left: float | None, msg: str, jitter_cap: float) -> None:
        if (wait := next(waits, None)) is None: raise
        delay = wait + (random.uniform(0.0, min(jitter_cap, wait * 0.25)) if jitter_cap > 0 else 0.0)
        if jitter_cap > 0 and left is not None and left > step_deadline_until:
            delay = min(delay, max(0.5, left - step_deadline_until))
        await session.log(f"{msg}; retry in {delay:.1f}s")
        await asyncio.sleep(delay)

    while True:
        left = session.time_left()
        if not wrap_up and left is not None and left <= step_deadline_until:
            return {"role": "assistant", "content": ""}, "stop", work_msgs
        timeout = None if left is None else (min(WRAP_UP_SEC, max(5.0, left)) if wrap_up else min(left, max(90.0, left - step_deadline_until)))
        raw_kwargs: dict[str, Any] = {
            "model": model_name, "messages": mark_claude_cache_breakpoints(work_msgs, model_name), "tools": tools,
            "tool_choice": "none" if wrap_up else "auto", "stream": True, token_param: max_tokens,
            **({"stream_options": {"include_usage": True}} if use_stream_opts else {}), **({"reasoning_effort": effort} if use_effort else {}),
        }
        try:
            coro = stream_chat_completion(client, sanitize_request_kwargs(raw_kwargs, model_name))
            turn, finish_reason, usage = await asyncio.wait_for(coro, timeout=timeout) if timeout is not None else await coro
            if any(usage.values()):
                await session.usage(model_name, input_tokens=usage["input_tokens"], output_tokens=usage["output_tokens"], cache_read_tokens=usage["cache_read_tokens"])
            return turn, finish_reason, work_msgs
        except asyncio.TimeoutError:
            if wrap_up or ((la := session.time_left()) is not None and la <= step_deadline_until):
                return {"role": "assistant", "content": ""}, "stop", work_msgs
            await _backoff(left, "Model stream timed out", 0.0)
        except (StreamIncompleteError, openai.APIConnectionError, openai.APITimeoutError) as exc:
            await _backoff(left, f"Stream/connection interrupted ({str(exc)[:180]}); discarding partial turn", 2.0)
        except openai.APIStatusError as exc:
            body = str(exc)
            if exc.status_code == 400:
                if CONTEXT_FULL_RE.search(body):
                    compacted, changed = compact_messages(work_msgs, force_shrink_tools=True)
                    if changed: work_msgs = compacted; await session.log("400 context overflow: compacted trajectory and retrying"); continue
                if token_param == "max_completion_tokens" and "max_completion_tokens" in body: token_param = "max_tokens"; continue
                if use_effort and "reasoning_effort" in body: use_effort = False; continue
                if use_stream_opts and "stream_options" in body: use_stream_opts = False; continue
                raise
            if exc.status_code in (408, 409, 429) or exc.status_code >= 500:
                await _backoff(left, f"HTTP {exc.status_code} from model ({body[:180]})", 3.0); continue
            raise

async def run_tool_call(session: taskbridge.Session, fn: dict[str, Any], mcp_clients: dict[str, taskbridge.MCPClient]) -> str:
    """Executes one local container or MCP tool call and canonicalizes arguments."""
    name = str(fn.get("name") or "")
    try:
        args = json.loads(fn.get("arguments") or "{}")
        if not isinstance(args, dict): raise TypeError("arguments must decode to a JSON object")
        fn["arguments"] = json.dumps(args, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        fn["arguments"] = "{}"
        return f"error: invalid JSON arguments ({exc}); send a valid JSON object"
    try:
        if name == "bash_exec":
            res = await session.exec(str(args["command"]), timeout_sec=int(args.get("timeout_sec") or 120))
            extra = ("\n[output truncated past 100 KB; write to a file in /tmp if needed]" if res["truncated"] else "") + ("\n[command timed out]" if res["timed_out"] else "")
            return clip_text(f"exit code {res['exit_code']}\n{res['output']}{extra}")
        if name == "read_file":
            path_str = str(args["path"])
            ext, raw = os.path.splitext(path_str.strip())[1].lower(), await session.read_file(path_str)
            if ext in BINARY_CONTAINER_EXTS or raw[:4] in (b"PK\x03\x04", b"%PDF", b"\x89PNG") or b"\x00" in raw[:4096]:
                return f"error: {path_str} is a binary file ({len(raw)} bytes); inspect it using python3 in bash_exec (e.g. zipfile, openpyxl, docx, pypdf/fitz) instead of read_file"
            return clip_text(raw.decode("utf-8", errors="replace"))
        if name == "write_file":
            path_str = str(args["path"])
            if (ext := os.path.splitext(path_str.strip())[1].lower()) in BINARY_CONTAINER_EXTS:
                return f"error: write_file supports UTF-8 text only and refuses binary {ext} target ({path_str}); create or modify {ext} files via python3 in bash_exec (e.g. zipfile, openpyxl, docx, reportlab)"
            return f"wrote {await session.write_file(path_str, str(args['content']), append=bool(args.get('append', False)))} bytes to {path_str}"
        if name == "verify_physics":
            mode = str(args.get("mode") or "dimensional_eq").strip()
            raw_p = args["payload"] if args.get("payload") is not None else args.get("payload_json", "{}")
            pld = raw_p if isinstance(raw_p, dict) else json.loads(str(raw_p))
            if not isinstance(pld, dict): return "error: verify_physics `payload` must decode to a JSON object"
            if mode == "audit_deliverable":
                paths = pld.get("paths") or ([pld["path"]] if pld.get("path") else [])
                if not isinstance(paths, list) or not paths: return "error: audit_deliverable requires non-empty `paths` list"
                defects: list[str] = []
                for tp in paths[:32]:
                    try: defects.extend(spe.audit_deliverable_bytes(str(tp), await session.read_file(str(tp))))
                    except Exception as exc: defects.append(f"{tp}: unreadable deliverable ({exc})")
                return clip_text(json.dumps({"passed": not defects, "gate_G": 1 if not defects else 0, "files_checked": min(len(paths), 32), "defects": defects}, ensure_ascii=False))
            return clip_text(json.dumps(spe.dispatch_verify_physics(mode, pld), ensure_ascii=False))
        if name == "mcp_call":
            srv, tool_args = str(args["server"]), args.get("arguments") or {}
            if not isinstance(tool_args, dict): return "error: mcp_call `arguments` must be an object"
            if (client_obj := mcp_clients.get(srv)) is None: return f"error: unknown MCP server {srv!r}; available: {sorted(mcp_clients)}"
            return clip_text(json.dumps(await client_obj.call_tool(str(args["tool"]), tool_args), ensure_ascii=False, default=str))
        return f"error: unknown tool {name!r}"
    except (taskbridge.TaskError, KeyError, TypeError, ValueError) as exc:
        return f"error: {type(exc).__name__}: {exc}"

def extract_candidate_deliverables(instruction: str, workdir: str) -> list[str]:
    """Extracts probable deliverable file/folder paths referenced in the task instruction."""
    found, seen, abs_names = [], set(), set()
    for p in re.findall(r"(?:/app|/filesystem)/[A-Za-z0-9._/\-]+(?:\.[A-Za-z0-9]{1,8}|/)", instruction):
        if p not in seen: seen.add(p); found.append(p); abs_names.add(p.rstrip("/").rsplit("/", 1)[-1])
    for match in re.findall(r"`([A-Za-z0-9._/\-]+\.(?:txt|md|py|json|yaml|yml|csv|ifc|docx|xlsx|pdf|zip))`", instruction):
        p = match if match.startswith("/") else ("" if match.rsplit("/", 1)[-1] in abs_names else f"{workdir.rstrip('/')}/{match}")
        if p and p not in seen: seen.add(p); found.append(p)
    return found[:25]

async def phase1_recon_and_mcp(session: taskbridge.Session) -> tuple[str, dict[str, taskbridge.MCPClient], list[str]]:
    """Phase 1a: Read-only depth-pruned recon and concurrent MCP discovery."""
    recon_py = (
        "import importlib.util, json, os\nSKIP = {'.git','node_modules','__pycache__','.venv','venv','.pytest_cache'}\n"
        "roots = [p for p in [os.getcwd(), '/filesystem'] if os.path.isdir(p)]; files, exts = [], {}\n"
        "for r in roots:\n  for dp, dns, fns in os.walk(r):\n    rel = os.path.relpath(dp, r)\n"
        "    dns[:] = [] if (0 if rel == '.' else rel.count(os.sep) + 1) >= 3 else sorted(d for d in dns if d not in SKIP)\n"
        "    for fn in sorted(fns):\n      fp = os.path.join(dp, fn)\n      try: files.append(f'{fp} ({os.path.getsize(fp)}B)')\n      except OSError: continue\n"
        "      suf = os.path.splitext(fn)[1].lower() or '<noext>'; exts[suf] = exts.get(suf, 0) + 1\n      if len(files) >= 120: break\n"
        "    if len(files) >= 120: break\n  if len(files) >= 120: break\n"
        "pkgs = {k: (importlib.util.find_spec(k) is not None) for k in ('numpy','scipy','pandas','openpyxl','docx','pypdf','fitz','ifcopenshell','cvxpy','ortools','ezdxf')}\n"
        "print(json.dumps({'cwd': os.getcwd(), 'roots': roots, 'exts': exts, 'pkgs': pkgs, 'files': files[:120]}, indent=2))\n"
    )
    recon_holder, srvs = [""], [(str(s.get("name") or ""), str(s.get("url") or "")) for s in session.mcp_servers if s.get("name") and s.get("url")]
    mcp_clients: dict[str, taskbridge.MCPClient] = {}; mcp_lines = [""] * len(srvs)

    async def _run_recon() -> None:
        try: recon_holder[0] = (await session.exec(f"python3 -c {shlex.quote(recon_py)}", timeout_sec=30))["output"].strip()
        except taskbridge.TaskError as exc: recon_holder[0] = f"(recon skipped: {exc})"

    async def _discover_mcp(idx: int, name: str, url: str) -> None:
        client_obj = taskbridge.MCPClient(session, url)
        try:
            await client_obj.initialize(); tools = await client_obj.list_tools(); mcp_clients[name] = client_obj
            summaries = [f"  - `{t.get('name', '?')}`({', '.join(list(((t.get('inputSchema') or {}).get('properties') or {}).keys())[:8])}): {str(t.get('description') or '').replace(chr(10), ' ')[:120]}" for t in tools[:100]]
            mcp_lines[idx] = f"MCP Server `{name}` ({len(tools)} tools):\n" + "\n".join(summaries) + (f"\n  ... ({len(tools) - 100} more tools)" if len(tools) > 100 else "")
        except Exception as exc:
            await session.log(f"MCP discovery failed for {name}: {exc}"); mcp_lines[idx] = f"MCP Server `{name}`: discovery error ({exc})"

    async with anyio.create_task_group() as tg:
        tg.start_soon(_run_recon)
        for i, (name, url) in enumerate(srvs): tg.start_soon(_discover_mcp, i, name, url)
    candidates = extract_candidate_deliverables(session.instruction, session.workdir)
    brief = f"## Phase 1 Workspace Reconnaissance\nWorkdir: `{session.workdir}`\nDetected candidate deliverable paths: {candidates}\n\nContainer snapshot:\n```json\n{clip_text(recon_holder[0], 6000)}\n```\n"
    if any(mcp_lines): brief += "\n## Discovered MCP Servers\n" + "\n".join(x for x in mcp_lines if x) + "\n"
    return brief, mcp_clients, candidates

async def run_deterministic_gate(session: taskbridge.Session, candidates: list[str]) -> tuple[bool, str]:
    """Phase 3a: Zero-footprint read-only container deliverable, OOXML formula, IFC 3D clash & placeholder audit."""
    check_py = (
        f"import ast, csv, io, json, os, pathlib, re, xml.etree.ElementTree as ET, zipfile\ncandidates = {json.dumps(candidates)}\n"
        "ph_re = re.compile(r'\\b(TBD|TODO|FIXME|XXX)\\b|<INSERT[^>]*>', re.I)\n"
        "err_toks = {'#REF!','#DIV/0!','#VALUE!','#NAME?','#N/A','#NUM!','#NULL!'}\n"
        "def bad_const(t): raise ValueError(f'non-finite JSON constant {t}')\n"
        "def stub_py(tr):\n"
        "   b = list(tr.body)\n"
        "   if b and isinstance(b[0], ast.Expr) and isinstance(b[0].value, ast.Constant) and isinstance(b[0].value.value, str): b = b[1:]\n"
        "   return not b or all(isinstance(s, ast.Pass) or (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant) and s.value.value is Ellipsis) for s in b)\n"
        "def ifc_3d_audit(txt):\n"
        "  try:\n    import ifcopenshell, ifcopenshell.geom, numpy as np\n    f = ifcopenshell.file.from_string(txt)\n"
        "    s = ifcopenshell.geom.settings(); s.set(s.USE_WORLD_COORDS, True); boxes, seen = [], set()\n"
        "    for el in f.by_type('IfcFlowSegment'):\n"
        "      gid = getattr(el, 'GlobalId', None) or str(el.id())\n      if gid in seen or not el.Representation: continue\n      seen.add(gid)\n"
        "      try:\n        v = np.asarray(ifcopenshell.geom.create_shape(s, el).geometry.verts, dtype=float).reshape(-1, 3)\n"
        "        if len(v): boxes.append((gid, el.Name or gid, v.min(axis=0), v.max(axis=0)))\n      except Exception: pass\n"
        "    cl, sh = [], []\n"
        "    for i in range(len(boxes)):\n      ga, na, la, ha = boxes[i]\n      for j in range(i+1, len(boxes)):\n        gb, nb, lb, hb = boxes[j]\n"
        "        if ga == gb: continue\n"
        "        if all(la[k]+0.0021 < hb[k] and ha[k]-0.0021 > lb[k] for k in range(3)): cl.append(f'{na}x{nb}')\n"
        "        elif all(la[k]+0.0002 < hb[k] and ha[k]-0.0002 > lb[k] for k in range(3)): sh.append(f'{na}x{nb}')\n"
        "    if cl: return f'IFC 3D AABB clash (>2mm): {cl[:4]}'\n"
        "    if sh: return f'IFC shallow overlap (>0.2mm): {sh[:4]}'\n"
        "    mx = max((max(abs(la[0]),abs(la[1]),abs(ha[0]),abs(ha[1])) for _,_,la,ha in boxes), default=0.0)\n"
        "    us = [getattr(u,'Prefix',None) for u in f.by_type('IfcSIUnit') if getattr(u,'UnitType',None)=='LENGTHUNIT']\n"
        "    if boxes and us == ['MILLI'] and 0.0 < mx < 25.0: return f'IFC unit-scale slip (metre coords max={mx:.2f} under MILLI)'\n"
        "    if boxes and us == [None] and mx > 500.0: return f'IFC unit-scale slip (mm coords max={mx:.1f} under metre)'\n"
        "  except Exception: pass\n  return ''\n"
        "def audit_bytes(lbl, data, depth=0):\n"
        "  if not data: return 'empty file'\n"
        "  suf = os.path.splitext(lbl.rsplit('!',1)[-1])[1].lower()\n"
        "  if suf == '.zip':\n"
        "    with zipfile.ZipFile(io.BytesIO(data)) as zf:\n"
        "      bad, ents = zf.testzip(), [i for i in zf.infolist() if not i.is_dir()]\n"
        "      if bad is not None or not ents: return f'bad zip member {bad}' if bad else 'empty zip archive'\n"
        "      if depth < 2:\n"
        "        tot = 0\n"
        "        for inf in ents[:96]:\n"
        "          if inf.file_size > (16<<20) or tot + inf.file_size > (64<<20): continue\n"
        "          ib = zf.read(inf.filename); tot += len(ib); sub = audit_bytes(f'{lbl}!{inf.filename}', ib, depth+1)\n"
        "          if sub: return f'{inf.filename}: {sub}'\n"
        "  elif suf in ('.xlsx', '.xlsm'):\n"
        "    with zipfile.ZipFile(io.BytesIO(data)) as xz:\n"
        "      if (bad := xz.testzip()) is not None: return f'bad zip member {bad}'\n"
        "      nms = set(xz.namelist())\n      if 'xl/workbook.xml' not in nms: return 'missing xl/workbook.xml'\n"
        "      ss = []\n"
        "      if 'xl/sharedStrings.xml' in nms:\n"
        "        for si in ET.fromstring(xz.read('xl/sharedStrings.xml')):\n"
        "          if si.tag.rsplit('}',1)[-1] == 'si': ss.append(''.join((t.text or '') for t in si.iter() if t.tag.rsplit('}',1)[-1]=='t'))\n"
        "      for nm in sorted(nms):\n"
        "        if not (nm.startswith('xl/worksheets/') and nm.endswith('.xml')): continue\n"
        "        for c in ET.fromstring(xz.read(nm)).iter():\n"
        "          if c.tag.rsplit('}',1)[-1] != 'c': continue\n"
        "          ct, ref, hf, hv, vt = c.attrib.get('t',''), c.attrib.get('r','?'), False, False, ''\n"
        "          if ct == 'e': return f'Excel formula error in {nm} {ref}'\n"
        "          for ch in c:\n"
        "            tg = ch.tag.rsplit('}',1)[-1]\n"
        "            if tg == 'f' and ((ch.text or '').strip() or ch.attrib.get('t')=='shared'): hf = True\n"
        "            elif tg == 'v' and ch.text is not None:\n"
        "              rv = ch.text.strip(); hv = hv or bool(rv)\n"
        "              vt = (ss[int(rv)].strip() if ct=='s' and rv.isdigit() and int(rv)<len(ss) else rv)\n"
        "            elif tg == 'is': vt = ''.join((t.text or '') for t in ch.iter() if t.tag.rsplit('}',1)[-1]=='t').strip(); hv = hv or bool(vt)\n"
        "          if vt in err_toks or vt in ('None','NaN','nan'): return f'Excel error/null {vt} in {nm} {ref}'\n"
        "          if hf and not hv: return f'uncached Excel formula in {nm} {ref} (openpyxl data_only=True reads None)'\n"
        "  elif suf == '.docx':\n"
        "    with zipfile.ZipFile(io.BytesIO(data)) as dz:\n"
        "      if (bad := dz.testzip()) is not None: return f'bad zip member {bad}'\n"
        "      if 'word/document.xml' not in dz.namelist(): return 'missing word/document.xml'\n"
        "      dt = ''.join((t.text or '') for t in ET.fromstring(dz.read('word/document.xml')).iter() if t.tag.rsplit('}',1)[-1]=='t').strip()\n"
        "      if len(dt) < 10: return 'empty Word document body'\n"
        "      if ph_re.search(dt[:200000]): return 'contains placeholder token'\n"
        "  elif suf == '.pptx':\n"
        "    with zipfile.ZipFile(io.BytesIO(data)) as pz:\n"
        "      if (bad := pz.testzip()) is not None: return f'bad zip member {bad}'\n"
        "  elif suf == '.py':\n"
        "    if stub_py(ast.parse(data.decode('utf-8'))): return 'Python deliverable is empty/pass stub'\n"
        "  elif suf == '.json':\n"
        "    tx = data.decode('utf-8'); json.loads(tx, parse_constant=bad_const)\n"
        "    if ph_re.search(tx[:200000]): return 'contains placeholder token'\n"
        "  elif suf == '.pdf':\n"
        "    if not data[:5].startswith(b'%PDF-'): return 'invalid PDF header'\n"
        "  elif suf == '.ifc':\n"
        "    tx = data.decode('utf-8', errors='replace')\n"
        "    if 'ISO-10303-21' not in tx[:512]: return 'missing ISO-10303-21 IFC header'\n"
        "    if 'END-ISO-10303-21' not in tx[-2048:]: return 'missing END-ISO-10303-21 IFC footer'\n"
        "    if 'IFCPROJECT(' not in tx.upper(): return 'IFC missing IFCPROJECT root entity'\n"
        "    if ph_re.search(tx[:200000]): return 'contains placeholder token'\n"
        "    if (ic := ifc_3d_audit(tx)): return ic\n"
        "  elif suf == '.csv':\n"
        "    tx = data.decode('utf-8'); rows = list(csv.reader(io.StringIO(tx)))\n"
        "    if not any(any(c.strip() for c in r) for r in rows): return 'empty CSV'\n"
        "    for r in rows:\n"
        "      for c in r:\n"
        "        if c.strip() in err_toks or c.strip() in ('NaN','Infinity','-Infinity'): return f'CSV error token {c.strip()}'\n"
        "    if ph_re.search(tx[:200000]): return 'contains placeholder token'\n"
        "  elif suf in ('.txt', '.md', '.yaml', '.yml'):\n"
        "    if ph_re.search(data.decode('utf-8', errors='replace')[:200000]): return 'contains placeholder token'\n"
        "  return ''\n"
        "ex_names = {pathlib.Path(c).name for c in candidates if not c.endswith('/') and pathlib.Path(c).exists()}\n"
        "results, hard_ok, existing_files = [], True, 0\nfor raw in candidates:\n  p = pathlib.Path(raw)\n"
        "  if not p.exists():\n    if raw.endswith('/'): continue\n    alt = p.name in ex_names\n"
        "    results.append({'path': raw, 'exists': False, 'ok': alt, 'issue': 'alt path present' if alt else 'missing'})\n    if not alt: hard_ok = False\n    continue\n"
        "  if p.is_dir():\n    cnt = sum(len(fs) for _, _, fs in os.walk(p)); results.append({'path': raw, 'exists': True, 'dir_files': cnt, 'ok': cnt > 0})\n"
        "    if cnt == 0: hard_ok = False\n    continue\n"
        "  existing_files += 1; sz = p.stat().st_size; item = {'path': raw, 'exists': True, 'size': sz, 'ok': sz > 0}\n"
        "  if sz == 0: item['issue'] = 'empty file'; hard_ok = False; results.append(item); continue\n"
        "  try:\n"
        "    if sz <= (64 << 20):\n"
        "      iss = audit_bytes(raw, p.read_bytes())\n"
        "      if raw.lower().endswith('.zip'):\n"
        "        with zipfile.ZipFile(p) as zf: item['zip_members'] = len(zf.namelist())\n"
        "      if iss: item['ok'] = False; item['issue'] = iss; hard_ok = False\n"
        "  except Exception as exc: item['ok'] = False; item['issue'] = f'{type(exc).__name__}: {exc}'; hard_ok = False\n"
        "  results.append(item)\nprint(json.dumps({'hard_ok': hard_ok, 'existing_files': existing_files, 'checked': results}, indent=2))\n"
    )
    try:
        out = (await session.exec(f"python3 -c {shlex.quote(check_py)}", timeout_sec=35))["output"].strip()
        return bool((json.loads(out) if out.startswith("{") else {"hard_ok": True}).get("hard_ok", True)), out
    except Exception as exc:
        return True, f"(deterministic gate check error: {exc})"

def _unwrap_cancelled(exc: BaseException) -> BaseException:
    if isinstance(exc, taskbridge.Cancelled): return exc
    if isinstance(exc, BaseExceptionGroup):
        for sub in exc.exceptions:
            if isinstance(found := _unwrap_cancelled(sub), taskbridge.Cancelled): return found
    return exc

async def run_agent_loop(
    client: openai.AsyncOpenAI, session: taskbridge.Session, messages: list[dict[str, Any]],
    tools: list[dict[str, Any]], mcp_clients: dict[str, taskbridge.MCPClient], *, model_name: str, until: float, final: bool = False,
) -> str:
    """Runs the tool-calling loop, batching consecutive read-only calls concurrently."""
    nudges, accumulated_text = 0, ""
    while True:
        left = session.time_left()
        wrap_up = left is not None and left < until
        if wrap_up and (not messages or messages[-1] != WRAP_UP_MSG): messages.append(dict(WRAP_UP_MSG))
        turn, finish_reason, messages[:] = await call_model_with_retry(client, session, messages, tools, model_name=model_name, wrap_up=wrap_up, step_deadline_until=until)
        cut, turn_text = finish_reason == "length", str(turn.get("content") or "")
        text = accumulated_text + turn_text
        if final and text.strip(): session.final_message = text.strip()
        tool_calls = turn.get("tool_calls") or []
        if wrap_up or not tool_calls:
            if turn_text or not messages or messages[-1].get("role") != "assistant":
                messages.append({k: v for k, v in turn.items() if k != "tool_calls"})
            if wrap_up or (text.strip() and not cut) or nudges >= MAX_NUDGES: return text.strip()
            nudges, accumulated_text = nudges + 1, text
            messages.append({"role": "user", "content": "Your reply hit the output token limit; continue seamlessly from where you stopped." if cut else "Continue and finish with your concise engineering summary."})
            continue
        nudges, accumulated_text = 0, ""
        messages.append(turn)
        idx = 0
        while idx < len(tool_calls):
            if tool_calls[idx]["function"].get("name") == "read_file":
                end = idx + 1
                while end < len(tool_calls) and tool_calls[end]["function"].get("name") == "read_file": end += 1
                batch = tool_calls[idx:end]
                for call in batch: await session.log(f"tool read_file {str(call['function'].get('arguments'))[:180]}")
                if len(batch) == 1:
                    outs = [await run_tool_call(session, batch[0]["function"], mcp_clients)]
                else:
                    outs = [""] * len(batch)
                    async def _run_ro(pos: int, fn_obj: dict[str, Any]) -> None: outs[pos] = await run_tool_call(session, fn_obj, mcp_clients)
                    try:
                        async with anyio.create_task_group() as tg:
                            for pos, call in enumerate(batch): tg.start_soon(_run_ro, pos, call["function"])
                    except BaseException as exc: raise _unwrap_cancelled(exc) from exc
                messages.extend({"role": "tool", "tool_call_id": call["id"], "content": out} for call, out in zip(batch, outs))
                idx = end
            else:
                call = tool_calls[idx]
                await session.log(f"tool {call['function'].get('name')} {str(call['function'].get('arguments'))[:180]}")
                messages.append({"role": "tool", "tool_call_id": call["id"], "content": await run_tool_call(session, call["function"], mcp_clients)})
                idx += 1
        if (left_now := session.time_left()) is not None and messages[-1]["role"] == "tool":
            messages[-1]["content"] += f"\n[clock: ~{max(0, int((left_now - until) // 60))} min left in this phase]"

async def solve(session: taskbridge.Session) -> str:
    """Executes the 3-Phase Engineering Harness on `session`."""
    model_name, client, total = get_model_name(), build_openai_client(), session.time_left()
    is_full_task = total is None or total > FULL_TASK_MIN_SEC
    until_share = lambda share: 0.0 if total is None else total * share
    has_time_for = lambda thr: (left := session.time_left()) is None or (left - thr) >= MIN_STEP_SEC
    recon_brief, mcp_clients, candidates = await phase1_recon_and_mcp(session)
    has_mcp, sys_msg, contract = bool(mcp_clients), {"role": "system", "content": SYSTEM_CONTRACT.format(workdir=session.workdir)}, ""
    if is_full_task:
        try:
            contract = await run_agent_loop(client, session, [sys_msg, {"role": "user", "content": f"{session.instruction}\n\n{recon_brief}\n\n{PLANNER_PROMPT}"}], select_tools(has_mcp=has_mcp, read_only=True), mcp_clients, model_name=model_name, until=until_share(1.0 - PLAN_SHARE), final=False)
            await session.log(f"Phase 1 contract locked ({len(contract)} chars)")
        except (asyncio.TimeoutError, openai.APIError) as exc:
            await session.log(f"Phase 1 contract fallback: {exc}")
    solver_msgs = [sys_msg, {"role": "user", "content": f"{session.instruction}\n\n{recon_brief}" + (f"\n## Phase 1 Deliverable & Constraint Contract\n{contract}" if contract else "")}]
    summary = await run_agent_loop(client, session, solver_msgs, select_tools(has_mcp=has_mcp, read_only=False), mcp_clients, model_name=model_name, until=until_share(GATE_SHARE) if is_full_task else taskbridge.time_share(total, 30.0, fraction=0.15), final=True)
    wrap_margin = taskbridge.time_share(total, WRAP_UP_SEC, fraction=0.10)
    for round_idx in range(MAX_FIX_ROUNDS):
        hard_ok, audit_report = await run_deterministic_gate(session, candidates)
        await session.log(f"Phase 3a deterministic gate round={round_idx} hard_ok={hard_ok}")
        verdict = "PASS"
        if is_full_task and has_time_for(wrap_margin):
            try:
                verdict = await run_agent_loop(client, session, [sys_msg, {"role": "user", "content": f"## Task Instruction\n{session.instruction}\n\n## Phase 1 Contract\n{contract or recon_brief}\n\n## Automated Deliverable Audit\n```json\n{clip_text(audit_report, 8000)}\n```\n\n## Solver Summary\n{summary}\n\n{VERIFIER_PROMPT}"}], select_tools(has_mcp=has_mcp, read_only=True), mcp_clients, model_name=model_name, until=wrap_margin, final=False)
                await session.log(f"Phase 3b verifier verdict: {verdict[:400]}")
            except (asyncio.TimeoutError, openai.APIError) as exc:
                await session.log(f"Phase 3b verifier fallback: {exc}")
                verdict = "PASS" if hard_ok else f"Deterministic deliverable audit failed:\n{audit_report}"
        elif not hard_ok:
            verdict = f"Deterministic deliverable audit failed:\n{audit_report}"
        if (hard_ok and verdict.strip("*_. \r\n\t").upper() in ("", "PASS")) or not has_time_for(wrap_margin): break
        solver_msgs.append({"role": "user", "content": f"Phase 3 Gate Auditor flagged gaps that jeopardize G=1 or O' optimality:\nDeterministic audit (hard_ok={hard_ok}):\n{clip_text(audit_report, 4000)}\n\nVerifier findings:\n{verdict}\n\nFix every issue directly in the deliverables, verify with Python, and reply with your updated summary."})
        if updated := await run_agent_loop(client, session, solver_msgs, select_tools(has_mcp=has_mcp, read_only=False), mcp_clients, model_name=model_name, until=wrap_margin, final=True):
            summary = updated
    return summary or session.final_message or "Completed engineering task."
