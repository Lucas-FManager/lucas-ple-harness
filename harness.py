# Copyright 2026 Lucas-FManager
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Contract-verified 3-phase engineering agent harness for PLE.

Engineered for the PLE evaluation metric `s = 0.4 * p + 0.6 * G * O'` and
cross-model compatibility across all 11 `google-cloud/*` models via the
OpenAI-compatible Chat Completions streaming API.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import re
import shlex
from typing import Any

import openai
import taskbridge

# Budget allocations across the 3 engineering phases.
PLAN_SHARE = 0.10
GATE_SHARE = 0.15
FULL_TASK_MIN_SEC = 900.0
MIN_STEP_SEC = 60.0
WRAP_UP_SEC = 240.0
MAX_FIX_ROUNDS = 2

# Tool output and context management limits.
RESULT_CHARS = 20_000
CUT_KEEP = 1_200
DEFAULT_COMPACT_TOKENS = 90_000
KEEP_RECENT_GROUPS = 3
MAX_NUDGES = 3

# Exponential backoff schedule for 429 / 408 / 409 / 5xx / dropped streams.
RETRY_WAITS = (2.0, 5.0, 12.0, 25.0, 45.0, 90.0)

MAX_EFFORT_PREFIXES = ("claude", "glm", "gpt-6", "deepseek-v4")
FORBIDDEN_REQUEST_KEYS = frozenset(
    {
        "temperature",
        "top_p",
        "top_k",
        "budget_tokens",
        "thinking",
        "web_search_options",
        "google_search",
        "code_execution",
        "url_context",
    }
)
FORBIDDEN_TOOL_TYPES = frozenset(
    {
        "web_search",
        "web_search_preview",
        "file_search",
        "code_interpreter",
        "computer_use",
        "mcp",
        "google_search",
        "url_context",
        "code_execution",
    }
)
CONTEXT_FULL_RE = re.compile(
    r"context.?(length|window)|prompt is too long|maximum prompt length"
    r"|exceed[^.]{0,40}(token|context)|too many tokens",
    re.I,
)
WRAP_UP_MSG = {
    "role": "user",
    "content": (
        "Time budget for this phase is reached. Stop tool execution, ensure all"
        " deliverables are saved cleanly, and reply with a concise engineering"
        " summary of deliverable paths and verified key results."
    ),
}

SYSTEM_CONTRACT = """You are a principal physical-engineering solver operating inside an isolated Linux container (no internet access).
Your tools act inside the container starting at `{workdir}`.
The benchmark scores deliverables via `s = 0.4 * p + 0.6 * G * O'`:
- `p`: fraction of requirements/constraints met.
- `G`: hard-constraint gate (1 ONLY if EVERY safety, feasibility, path, format, and code rule holds; 0 caps score at 0.4).
- `O'`: design objective optimality (minimize cost/length/loss or maximize feasible margin toward certified bound).

Operating rules:
1. Read the full instruction, inspect all container inputs (`.ifc`, `.xlsx`, `.docx`, `.pdf`, `.py`, `.eml`, `.zip`) and MCP servers, and resolve superseded revisions (`Rev C > Rev B > Rev A`, RFIs, emails).
2. Lock units, governing codes/standards, and exact required deliverable paths before designing or writing files.
3. Perform ALL numerical, geometric, structural, electrical, thermal, and optimization calculations with Python code in the container — never by mental arithmetic.
4. Write deliverables to the exact container paths and formats requested, verify zero NaNs/placeholders, and never leave stray files in `{workdir}` unless requested.
"""

PLANNER_PROMPT = """Phase 1 (Workspace, MCP & Deliverable Contract — READ-ONLY):
Inspect the workspace and any MCP tools, parse key input files, resolve any document revisions or conflicts, and output a structured contract containing:
1. Exact deliverable paths and required formats (`.zip`, `.ifc`, `.docx`, `.xlsx`, `.py`, etc.).
2. Governing standards, units, and superseded document resolutions.
3. Hard safety/feasibility constraints (`G=1` invariants) and optimization objective (`O'`).
4. Step-by-step Python verification & solver plan.
Do NOT modify or create deliverables during Phase 1."""

VERIFIER_PROMPT = """Phase 3 (Independent `G=1` Gate & `O'->1` Auditor — READ-ONLY):
You receive the task instruction, Phase 1 contract, automated deliverable audit report, and solver summary.
Independently inspect every deliverable on disk with `bash_exec` / `read_file` (recompute critical checks in Python, verify `.zip`/`.ifc`/`.docx`/`.xlsx`/`.py` contents, check margins, check for placeholders or superseded inputs) WITHOUT creating or modifying any file in `{workdir}` (use `python3 -c` in memory).
If every hard constraint holds (`G=1`), deliverables are complete, and no clear objective (`O'`) improvement remains, reply with the single word `PASS`.
Otherwise reply with a numbered list of exact, concrete gaps to fix."""


class StreamIncompleteError(RuntimeError):
    """Raised when an SSE stream drops, emits an error, or ends without finish_reason."""


def get_model_name() -> str:
    return os.environ.get("MODEL_NAME", "claude-opus-5-5").strip() or "claude-opus-5-5"


def get_reasoning_effort(model_name: str) -> str:
    override = os.environ.get("REASONING_EFFORT", "").strip()
    if override:
        return override
    low = model_name.lower()
    if any(prefix in low for prefix in MAX_EFFORT_PREFIXES):
        return "max"
    return "high"


def get_max_output_tokens(model_name: str) -> int:
    val = int(os.environ.get("MAX_OUTPUT_TOKENS", "32000"))
    if "argon" in model_name.lower():
        return min(val, 65_536)
    return val


def build_openai_client() -> openai.AsyncOpenAI:
    """Creates an AsyncOpenAI client reading OPENAI_BASE_URL and OPENAI_API_KEY."""
    return openai.AsyncOpenAI(max_retries=0, timeout=1800.0)


def _tool_def(name: str, description: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
            },
        },
    }


BINARY_CONTAINER_EXTS: frozenset[str] = frozenset({
    ".zip", ".xlsx", ".xls", ".docx", ".pptx", ".pdf",
    ".png", ".jpg", ".jpeg", ".parquet", ".gz", ".tar", ".tgz", ".7z",
})


BASE_TOOLS: list[dict[str, Any]] = [
    _tool_def(
        "bash_exec",
        "Run a bash command inside the task container starting in workdir (max 600s). Use python3 -c for verification without leaving stray files.",
        {
            "command": {"type": "string", "description": "Bash command to execute."},
            "timeout_sec": {"type": "integer", "description": "Timeout in seconds (1-600)."},
        },
        ["command"],
    ),
    _tool_def(
        "read_file",
        "Read a text file from the task container (middle-clipped past 20k chars).",
        {"path": {"type": "string", "description": "File path inside the task container."}},
        ["path"],
    ),
    _tool_def(
        "write_file",
        "Create, overwrite, or append a UTF-8 text file in the task container (creates parent directories). Do NOT use for binary archives/documents (.zip, .xlsx, .docx, .pdf); generate binary files via python3 in bash_exec.",
        {
            "path": {"type": "string", "description": "Destination file path."},
            "content": {"type": "string", "description": "UTF-8 text content."},
            "append": {"type": "boolean", "description": "Append instead of overwrite."},
        },
        ["path", "content"],
    ),
]

MCP_CALL_TOOL: dict[str, Any] = _tool_def(
    "mcp_call",
    "Call a tool on one of the task container's declared MCP servers.",
    {
        "server": {"type": "string", "description": "MCP server name from the Phase 1 catalog."},
        "tool": {"type": "string", "description": "Exact MCP tool name."},
        "arguments": {
            "type": "object",
            "description": "JSON object of tool arguments.",
            "additionalProperties": True,
        },
    },
    ["server", "tool"],
)


def select_tools(*, has_mcp: bool, read_only: bool) -> list[dict[str, Any]]:
    tools = [BASE_TOOLS[0], BASE_TOOLS[1]] if read_only else list(BASE_TOOLS)
    if has_mcp:
        tools.append(MCP_CALL_TOOL)
    return tools


def sanitize_request_kwargs(kwargs: dict[str, Any], model_name: str) -> dict[str, Any]:
    """Enforces cross-model API rules for Claude Opus 5.5, Gemini 4 Argon, and all google-cloud models."""
    clean = {k: v for k, v in kwargs.items() if k not in FORBIDDEN_REQUEST_KEYS and v is not None}

    # Never send forced tool_choice ("required" or named function); allow only "auto" or "none".
    tc = clean.get("tool_choice")
    if tc not in (None, "auto", "none"):
        clean["tool_choice"] = "auto"

    # Strip any provider-hosted tools (only local function tools allowed).
    if "tools" in clean and isinstance(clean["tools"], list):
        filtered_tools = [
            t
            for t in clean["tools"]
            if isinstance(t, dict) and t.get("type") == "function" and t.get("type") not in FORBIDDEN_TOOL_TYPES
        ]
        if filtered_tools:
            clean["tools"] = filtered_tools
        else:
            clean.pop("tools", None)
            clean.pop("tool_choice", None)

    if "argon" in model_name.lower() and isinstance(clean.get("max_completion_tokens"), int):
        clean["max_completion_tokens"] = min(clean["max_completion_tokens"], 65_536)

    return clean


def mark_claude_cache_breakpoints(
    messages: list[dict[str, Any]], model_name: str
) -> list[dict[str, Any]]:
    """Marks system prompt and newest message with ephemeral cache_control for Claude models.

    Leaves the caller's `messages` list and dicts unmutated so cache breakpoints advance cleanly.
    """
    if "claude" not in model_name.lower() or not messages:
        return messages

    cache_tag = {"type": "ephemeral"}
    out = list(messages)
    targets = {0, len(out) - 1}
    for idx in targets:
        msg = out[idx]
        content = msg.get("content")
        if isinstance(content, str) and content:
            out[idx] = {
                **msg,
                "content": [{"type": "text", "text": content, "cache_control": dict(cache_tag)}],
            }
        elif isinstance(content, list) and content:
            new_blocks = list(content)
            last_block = new_blocks[-1]
            if isinstance(last_block, dict):
                new_blocks[-1] = {**last_block, "cache_control": dict(cache_tag)}
            out[idx] = {**msg, "content": new_blocks}
        else:
            out[idx] = {**msg, "cache_control": dict(cache_tag)}
    return out


def clip_text(text: str, limit: int = RESULT_CHARS) -> str:
    if len(text) <= limit:
        return text
    half = limit // 2
    omitted = len(text) - limit
    return f"{text[:half]}\n[... {omitted} characters omitted ...]\n{text[-half:]}"


def estimate_tokens(messages: list[dict[str, Any]]) -> int:
    """Fast heuristic token count (~4 chars/token) across message contents and tool calls."""
    chars = 0
    for m in messages:
        content = m.get("content")
        if isinstance(content, str):
            chars += len(content)
        elif isinstance(content, list):
            for block in content:
                if isinstance(block, dict):
                    chars += len(str(block.get("text") or ""))
        tcs = m.get("tool_calls")
        if isinstance(tcs, list):
            for tc in tcs:
                fn = tc.get("function") if isinstance(tc, dict) else None
                if isinstance(fn, dict):
                    chars += len(str(fn.get("name") or "")) + len(str(fn.get("arguments") or ""))
    return chars // 4 + len(messages) * 8


def _extract_verified_facts(messages: list[dict[str, Any]]) -> list[str]:
    """Extracts file paths, numeric tables/results, and PASS/FAIL lines from dropped turns."""
    facts: list[str] = []
    seen: set[str] = set()
    path_re = re.compile(r"(?:/app|/filesystem)[^\s\"'`<>|;,\]]+")
    metric_re = re.compile(
        r"(?:exit code \d+|PASS|FAIL|margin|kW|kVA|V|A|Hz|m²|m2|mm|kN|MPa|psi|psig|gpm|dB|USD|\$[\d,]+)"
    )

    for m in messages:
        role = m.get("role")
        content = m.get("content")
        text = content if isinstance(content, str) else ""
        if role == "assistant" and m.get("tool_calls"):
            for tc in m["tool_calls"]:
                fn = tc.get("function") or {}
                if fn.get("name") == "write_file":
                    try:
                        args = json.loads(fn.get("arguments") or "{}")
                        if isinstance(args, dict) and args.get("path"):
                            line = f"Wrote file: {args['path']}"
                            if line not in seen:
                                seen.add(line)
                                facts.append(line)
                    except ValueError:
                        pass
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line or len(line) > 220:
                continue
            if path_re.search(line) or metric_re.search(line):
                if line not in seen:
                    seen.add(line)
                    facts.append(line)
            if len(facts) >= 45:
                return facts
    return facts


def _group_turns(messages: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Groups conversation turns without ever splitting an assistant tool_call from its tool results."""
    groups: list[list[dict[str, Any]]] = []
    i = 0
    while i < len(messages):
        msg = messages[i]
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            grp = [msg]
            i += 1
            while i < len(messages) and messages[i].get("role") == "tool":
                grp.append(messages[i])
                i += 1
            groups.append(grp)
        else:
            groups.append([msg])
            i += 1
    return groups


def compact_messages(
    messages: list[dict[str, Any]],
    *,
    keep_recent_groups: int = KEEP_RECENT_GROUPS,
    force_shrink_tools: bool = False,
) -> tuple[list[dict[str, Any]], bool]:
    """Compacts older trajectory turns while preserving system invariants, contract, and verified facts.

    Returns `(new_messages, changed)`.
    """
    if len(messages) <= 3:
        return messages, False

    prefix = messages[:2]  # [system, initial task + Phase 1 contract]
    tail = messages[2:]
    groups = _group_turns(tail)

    changed = False
    if len(groups) > keep_recent_groups:
        dropped_groups = groups[:-keep_recent_groups]
        kept_groups = groups[-keep_recent_groups:]
        dropped_flat = [m for grp in dropped_groups for m in grp]
        facts = _extract_verified_facts(dropped_flat)
        fact_block = "\n".join(f"- {f}" for f in facts) if facts else "- (No extra numeric facts extracted.)"
        summary_msg = {
            "role": "user",
            "content": (
                f"[COMPACTED TRAJECTORY SUMMARY — {len(dropped_groups)} earlier turn groups compressed]\n"
                f"Preserved facts, deliverables, and numeric findings:\n{fact_block}\n"
                "Continue from the recent turns below."
            ),
        }
        new_msgs = list(prefix) + [summary_msg] + [m for grp in kept_groups for m in grp]
        changed = True
    else:
        new_msgs = list(messages)

    if force_shrink_tools or not changed:
        # Shrink older tool outputs inside remaining messages if still overflowing.
        tool_indices = [
            idx
            for idx, m in enumerate(new_msgs)
            if idx >= 2 and m.get("role") == "tool" and isinstance(m.get("content"), str) and len(m["content"]) > 2 * CUT_KEEP
        ]
        if tool_indices:
            cut_n = max(1, len(tool_indices) // 2) if not force_shrink_tools else len(tool_indices)
            for idx in tool_indices[:cut_n]:
                raw = new_msgs[idx]["content"]
                new_msgs[idx] = {
                    **new_msgs[idx],
                    "content": raw[:CUT_KEEP] + "\n[... truncated to fit context budget; rerun tool if needed ...]",
                }
            changed = True

    return new_msgs, changed


async def stream_chat_completion(
    client: openai.AsyncOpenAI,
    request_kwargs: dict[str, Any],
) -> tuple[dict[str, Any], str | None, dict[str, int]]:
    """Executes one streaming chat completion call and validates clean completion.

    If the stream drops, emits a mid-stream error, or finishes with `finish_reason is None`,
    raises `StreamIncompleteError` so partial content is discarded and never enters history.
    """
    stream = await client.chat.completions.create(**request_kwargs)

    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    tool_calls_map: dict[int, dict[str, Any]] = {}
    extra_fields: dict[str, Any] = {}
    finish_reason: str | None = None
    usage_dict = {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0}
    saw_choice = False

    async for chunk in stream:
        err = getattr(chunk, "error", None)
        if err:
            raise StreamIncompleteError(f"Mid-stream error event: {err}")

        # Handle dict-like or model-dump extra error fields.
        if hasattr(chunk, "model_extra") and isinstance(chunk.model_extra, dict) and chunk.model_extra.get("error"):
            raise StreamIncompleteError(f"Mid-stream error: {chunk.model_extra['error']}")

        u = getattr(chunk, "usage", None)
        if u is not None:
            usage_dict["input_tokens"] = int(getattr(u, "prompt_tokens", 0) or 0)
            usage_dict["output_tokens"] = int(getattr(u, "completion_tokens", 0) or 0)
            details = getattr(u, "prompt_tokens_details", None)
            if details is not None:
                usage_dict["cache_read_tokens"] = int(getattr(details, "cached_tokens", 0) or 0)

        choices = getattr(chunk, "choices", None) or []
        if not choices:
            continue
        saw_choice = True
        ch = choices[0]
        if getattr(ch, "finish_reason", None):
            finish_reason = ch.finish_reason

        delta = getattr(ch, "delta", None)
        if delta is None:
            continue

        txt = getattr(delta, "content", None)
        if isinstance(txt, str) and txt:
            content_parts.append(txt)

        rc = getattr(delta, "reasoning_content", None)
        if isinstance(rc, str) and rc:
            reasoning_parts.append(rc)

        # Preserve thought_signature or provider_specific_fields if present on delta.
        delta_extra = getattr(delta, "model_extra", None)
        if isinstance(delta_extra, dict):
            for key in ("thought_signature", "provider_specific_fields", "thinking_blocks"):
                if key in delta_extra and delta_extra[key] is not None:
                    extra_fields[key] = delta_extra[key]

        delta_tcs = getattr(delta, "tool_calls", None) or []
        for tc in delta_tcs:
            idx = int(getattr(tc, "index", 0) or 0)
            entry = tool_calls_map.setdefault(
                idx,
                {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
            )
            tc_id = getattr(tc, "id", None)
            if isinstance(tc_id, str) and tc_id:
                entry["id"] = tc_id
            tc_extra = getattr(tc, "model_extra", None)
            if isinstance(tc_extra, dict):
                for ek in ("extra_content", "thought_signature", "provider_specific_fields"):
                    ev = tc_extra.get(ek)
                    if ev is None:
                        continue
                    if isinstance(ev, dict) and isinstance(entry.get(ek), dict):
                        merged = dict(entry[ek])
                        for sk, sv in ev.items():
                            if isinstance(sv, dict) and isinstance(merged.get(sk), dict):
                                merged[sk] = {**merged[sk], **sv}
                            else:
                                merged[sk] = sv
                        entry[ek] = merged
                    else:
                        entry[ek] = ev
            fn = getattr(tc, "function", None)
            if fn is not None:
                fname = getattr(fn, "name", None)
                if isinstance(fname, str) and fname:
                    entry["function"]["name"] += fname
                fargs = getattr(fn, "arguments", None)
                if isinstance(fargs, str) and fargs:
                    entry["function"]["arguments"] += fargs

    if not saw_choice or finish_reason is None:
        raise StreamIncompleteError(
            f"Stream ended prematurely without finish_reason (saw_choice={saw_choice})"
        )

    turn: dict[str, Any] = {"role": "assistant"}
    full_text = "".join(content_parts)
    if full_text:
        turn["content"] = full_text
    elif not tool_calls_map:
        turn["content"] = ""

    if reasoning_parts:
        turn["reasoning_content"] = "".join(reasoning_parts)
    turn.update(extra_fields)

    if tool_calls_map:
        ordered = [tool_calls_map[k] for k in sorted(tool_calls_map)]
        for idx, tc in enumerate(ordered):
            if not tc["id"]:
                tc["id"] = f"call_{idx}"
            if not tc["function"]["arguments"]:
                tc["function"]["arguments"] = "{}"
        turn["tool_calls"] = ordered

    return turn, finish_reason, usage_dict


async def call_model_with_retry(
    client: openai.AsyncOpenAI,
    session: taskbridge.Session,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    *,
    model_name: str,
    wrap_up: bool,
    step_deadline_until: float,
) -> tuple[dict[str, Any], str | None, list[dict[str, Any]]]:
    """Calls the model with streaming, Claude cache marking, 400-safe adaptation, and retries."""
    effort = get_reasoning_effort(model_name)
    max_tokens = get_max_output_tokens(model_name)
    use_effort = True
    use_stream_options = True
    token_param = "max_completion_tokens"
    waits = iter(RETRY_WAITS)
    work_msgs = messages

    compact_trigger = int(os.environ.get("COMPACT_TOKEN_THRESHOLD", str(DEFAULT_COMPACT_TOKENS)))
    if estimate_tokens(work_msgs) > compact_trigger:
        compacted, changed = compact_messages(work_msgs)
        if changed:
            work_msgs = compacted
            await session.log(f"Proactive context compaction -> ~{estimate_tokens(work_msgs)} est tokens")

    while True:
        left = session.time_left()
        if left is None:
            timeout: float | None = None
        elif wrap_up:
            timeout = min(WRAP_UP_SEC, max(5.0, left))
        else:
            timeout = max(5.0, left - step_deadline_until)

        marked_msgs = mark_claude_cache_breakpoints(work_msgs, model_name)
        raw_kwargs: dict[str, Any] = {
            "model": model_name,
            "messages": marked_msgs,
            "tools": tools,
            "tool_choice": "none" if wrap_up else "auto",
            "stream": True,
            token_param: max_tokens,
        }
        if use_stream_options:
            raw_kwargs["stream_options"] = {"include_usage": True}
        if use_effort:
            raw_kwargs["reasoning_effort"] = effort

        req_kwargs = sanitize_request_kwargs(raw_kwargs, model_name)

        try:
            coro = stream_chat_completion(client, req_kwargs)
            turn, finish_reason, usage = (
                await asyncio.wait_for(coro, timeout=timeout) if timeout is not None else await coro
            )
            if any(usage.values()):
                await session.usage(
                    model_name,
                    input_tokens=usage["input_tokens"],
                    output_tokens=usage["output_tokens"],
                    cache_read_tokens=usage["cache_read_tokens"],
                )
            return turn, finish_reason, work_msgs

        except asyncio.TimeoutError:
            if wrap_up:
                return {"role": "assistant", "content": ""}, "stop", work_msgs
            wait = next(waits, None)
            if wait is None:
                raise
            await session.log(f"Model stream timed out; retrying in {wait:.0f}s")
            await asyncio.sleep(wait)

        except (StreamIncompleteError, openai.APIConnectionError, openai.APITimeoutError) as exc:
            wait = next(waits, None)
            if wait is None:
                raise
            # Partial turn is discarded completely; add jittered exponential backoff.
            delay = wait + random.uniform(0.0, min(2.0, wait * 0.25))
            if left is not None and left > step_deadline_until:
                delay = min(delay, max(0.5, left - step_deadline_until))
            await session.log(f"Stream/connection interrupted ({str(exc)[:180]}); discarding partial turn, retry in {delay:.1f}s")
            await asyncio.sleep(delay)

        except openai.APIStatusError as exc:
            status = exc.status_code
            body = str(exc)
            if status == 400:
                if CONTEXT_FULL_RE.search(body):
                    compacted, changed = compact_messages(work_msgs, force_shrink_tools=True)
                    if changed:
                        work_msgs = compacted
                        await session.log("400 context overflow: compacted trajectory and retrying")
                        continue
                if token_param == "max_completion_tokens" and "max_completion_tokens" in body:
                    token_param = "max_tokens"
                    continue
                if use_effort and "reasoning_effort" in body:
                    use_effort = False
                    continue
                if use_stream_options and "stream_options" in body:
                    use_stream_options = False
                    continue
                raise

            if status in (408, 409, 429) or status >= 500:
                wait = next(waits, None)
                if wait is None:
                    raise
                delay = wait + random.uniform(0.0, min(3.0, wait * 0.25))
                if left is not None and left > step_deadline_until:
                    delay = min(delay, max(0.5, left - step_deadline_until))
                await session.log(f"HTTP {status} from model ({body[:180]}); retry in {delay:.1f}s")
                await asyncio.sleep(delay)
                continue
            raise


async def run_tool_call(
    session: taskbridge.Session,
    fn: dict[str, Any],
    mcp_clients: dict[str, taskbridge.MCPClient],
) -> str:
    """Executes one local container or MCP tool call and canonicalizes arguments."""
    name = str(fn.get("name") or "")
    try:
        args = json.loads(fn.get("arguments") or "{}")
        if not isinstance(args, dict):
            raise TypeError("arguments must decode to a JSON object")
        fn["arguments"] = json.dumps(args, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        fn["arguments"] = "{}"
        return f"error: invalid JSON arguments ({exc}); send a valid JSON object"

    try:
        if name == "bash_exec":
            timeout = int(args.get("timeout_sec") or 120)
            res = await session.exec(str(args["command"]), timeout_sec=timeout)
            trunc = "\n[output truncated past 100 KB; write to a file in /tmp if needed]" if res["truncated"] else ""
            timed = "\n[command timed out]" if res["timed_out"] else ""
            return clip_text(f"exit code {res['exit_code']}\n{res['output']}{trunc}{timed}")

        if name == "read_file":
            path_str = str(args["path"])
            ext = os.path.splitext(path_str.strip())[1].lower()
            raw = await session.read_file(path_str)
            if ext in BINARY_CONTAINER_EXTS or raw[:4] in (b"PK\x03\x04", b"%PDF", b"\x89PNG") or b"\x00" in raw[:4096]:
                return (
                    f"error: {path_str} is a binary file ({len(raw)} bytes); "
                    "inspect it using python3 in bash_exec (e.g. zipfile, openpyxl, docx, pypdf/fitz) instead of read_file"
                )
            return clip_text(raw.decode("utf-8", errors="replace"))

        if name == "write_file":
            path_str = str(args["path"])
            ext = os.path.splitext(path_str.strip())[1].lower()
            if ext in BINARY_CONTAINER_EXTS:
                return (
                    f"error: write_file supports UTF-8 text only and refuses binary {ext} target ({path_str}); "
                    f"create or modify {ext} files via python3 in bash_exec (e.g. zipfile, openpyxl, docx, reportlab)"
                )
            nbytes = await session.write_file(
                path_str,
                str(args["content"]),
                append=bool(args.get("append", False)),
            )
            return f"wrote {nbytes} bytes to {path_str}"

        if name == "mcp_call":
            srv = str(args["server"])
            tool_name = str(args["tool"])
            tool_args = args.get("arguments") or {}
            if not isinstance(tool_args, dict):
                return "error: mcp_call `arguments` must be an object"
            client_obj = mcp_clients.get(srv)
            if client_obj is None:
                return f"error: unknown MCP server {srv!r}; available: {sorted(mcp_clients)}"
            res = await client_obj.call_tool(tool_name, tool_args)
            return clip_text(json.dumps(res, ensure_ascii=False, default=str))

        return f"error: unknown tool {name!r}"
    except (taskbridge.TaskError, KeyError, TypeError, ValueError) as exc:
        return f"error: {type(exc).__name__}: {exc}"


def extract_candidate_deliverables(instruction: str, workdir: str) -> list[str]:
    """Extracts probable deliverable file/folder paths referenced in the task instruction."""
    abs_matches = re.findall(
        r"(?:/app|/filesystem)/[A-Za-z0-9._/\-]+(?:\.[A-Za-z0-9]{1,8}|/)",
        instruction,
    )
    found: list[str] = []
    seen: set[str] = set()
    abs_basenames: set[str] = set()
    for p in abs_matches:
        if p not in seen:
            seen.add(p)
            found.append(p)
            abs_basenames.add(p.rstrip("/").rsplit("/", 1)[-1])

    rel_matches = re.findall(
        r"`([A-Za-z0-9._/\-]+\.(?:txt|md|py|json|yaml|yml|csv|ifc|docx|xlsx|pdf|zip))`",
        instruction,
    )
    for match in rel_matches:
        if match.startswith("/"):
            p = match
        else:
            base = match.rsplit("/", 1)[-1]
            if base in abs_basenames:
                continue
            p = f"{workdir.rstrip('/')}/{match}"
        if p not in seen:
            seen.add(p)
            found.append(p)
    return found[:25]


async def phase1_recon_and_mcp(
    session: taskbridge.Session,
) -> tuple[str, dict[str, taskbridge.MCPClient], list[str]]:
    """Phase 1a: Read-only container recon, package check, and MCP discovery (creates zero files)."""
    recon_py = (
        "import importlib.util, json, os, pathlib\n"
        "roots = [p for p in [os.getcwd(), '/filesystem'] if os.path.isdir(p)]\n"
        "files = []\n"
        "exts = {}\n"
        "for r in roots:\n"
        "  rp = pathlib.Path(r)\n"
        "  for p in sorted(rp.rglob('*')):\n"
        "    if len(p.relative_to(rp).parts) > 4:\n"
        "      continue\n"
        "    if p.is_file():\n"
        "      s = str(p)\n"
        "      files.append(f'{s} ({p.stat().st_size}B)')\n"
        "      suf = p.suffix.lower() or '<noext>'\n"
        "      exts[suf] = exts.get(suf, 0) + 1\n"
        "    if len(files) >= 120:\n"
        "      break\n"
        "pkgs = {k: (importlib.util.find_spec(k) is not None) for k in "
        "('numpy','scipy','pandas','openpyxl','docx','pypdf','fitz','ifcopenshell','cvxpy','ortools','ezdxf')}\n"
        "print(json.dumps({'cwd': os.getcwd(), 'roots': roots, 'exts': exts, 'pkgs': pkgs, 'files': files[:120]}, indent=2))\n"
    )
    recon_summary = ""
    try:
        res = await session.exec(f"python3 -c {shlex.quote(recon_py)}", timeout_sec=30)
        recon_summary = res["output"].strip()
    except taskbridge.TaskError as exc:
        recon_summary = f"(recon skipped: {exc})"

    mcp_clients: dict[str, taskbridge.MCPClient] = {}
    mcp_lines: list[str] = []
    for srv in session.mcp_servers:
        name = str(srv.get("name") or "")
        url = str(srv.get("url") or "")
        if not name or not url:
            continue
        client_obj = taskbridge.MCPClient(session, url)
        try:
            await client_obj.initialize()
            tools = await client_obj.list_tools()
            mcp_clients[name] = client_obj
            tool_summaries = []
            for t in tools[:100]:
                tname = t.get("name", "?")
                desc = str(t.get("description") or "").replace("\n", " ")[:120]
                props = list(((t.get("inputSchema") or {}).get("properties") or {}).keys())
                tool_summaries.append(f"  - `{tname}`({', '.join(props[:8])}): {desc}")
            extra = f"\n  ... ({len(tools) - 100} more tools)" if len(tools) > 100 else ""
            mcp_lines.append(f"MCP Server `{name}` ({len(tools)} tools):\n" + "\n".join(tool_summaries) + extra)
        except Exception as exc:
            await session.log(f"MCP discovery failed for {name}: {exc}")
            mcp_lines.append(f"MCP Server `{name}`: discovery error ({exc})")

    candidates = extract_candidate_deliverables(session.instruction, session.workdir)
    brief = (
        f"## Phase 1 Workspace Reconnaissance\n"
        f"Workdir: `{session.workdir}`\n"
        f"Detected candidate deliverable paths: {candidates}\n\n"
        f"Container snapshot:\n```json\n{clip_text(recon_summary, 6000)}\n```\n"
    )
    if mcp_lines:
        brief += "\n## Discovered MCP Servers\n" + "\n".join(mcp_lines) + "\n"
    return brief, mcp_clients, candidates


async def run_deterministic_gate(
    session: taskbridge.Session,
    candidates: list[str],
) -> tuple[bool, str]:
    """Phase 3a: Read-only in-container deliverable & placeholder check (writes zero files)."""
    check_py = (
        "import ast, json, os, pathlib, re, zipfile\n"
        f"candidates = {json.dumps(candidates)}\n"
        "placeholder_re = re.compile(r'\\b(TBD|TODO|FIXME|XXX)\\b|<INSERT[^>]*>', re.I)\n"
        "existing_basenames = {pathlib.Path(c).name for c in candidates if not c.endswith('/') and pathlib.Path(c).exists()}\n"
        "results = []\n"
        "hard_ok = True\n"
        "existing_files = 0\n"
        "for raw in candidates:\n"
        "  p = pathlib.Path(raw)\n"
        "  if not p.exists():\n"
        "    if raw.endswith('/'): continue\n"
        "    alt_ok = p.name in existing_basenames\n"
        "    results.append({'path': raw, 'exists': False, 'ok': alt_ok, 'issue': 'alt path present' if alt_ok else 'missing'})\n"
        "    if not alt_ok: hard_ok = False\n"
        "    continue\n"
        "  if p.is_dir():\n"
        "    cnt = sum(1 for x in p.rglob('*') if x.is_file())\n"
        "    results.append({'path': raw, 'exists': True, 'dir_files': cnt, 'ok': cnt > 0})\n"
        "    if cnt == 0: hard_ok = False\n"
        "    continue\n"
        "  existing_files += 1\n"
        "  sz = p.stat().st_size\n"
        "  item = {'path': raw, 'exists': True, 'size': sz, 'ok': sz > 0}\n"
        "  if sz == 0:\n"
        "    item['issue'] = 'empty file'\n"
        "    hard_ok = False\n"
        "  suf = p.suffix.lower()\n"
        "  try:\n"
        "    if suf == '.zip':\n"
        "      with zipfile.ZipFile(p) as zf:\n"
        "        bad = zf.testzip()\n"
        "        item['zip_members'] = len(zf.namelist())\n"
        "        if bad is not None or item['zip_members'] == 0:\n"
        "          item['ok'] = False; item['issue'] = f'bad zip member {bad}'; hard_ok = False\n"
        "    elif suf in ('.docx', '.xlsx', '.pptx'):\n"
        "      with zipfile.ZipFile(p) as zf:\n"
        "        if zf.testzip() is not None: item['ok'] = False; hard_ok = False\n"
        "    elif suf == '.py':\n"
        "      ast.parse(p.read_text(encoding='utf-8'))\n"
        "    elif suf == '.json':\n"
        "      json.loads(p.read_text(encoding='utf-8'))\n"
        "    elif suf == '.pdf':\n"
        "      if not p.read_bytes()[:5].startswith(b'%PDF-'): item['ok'] = False; item['issue'] = 'invalid PDF header'; hard_ok = False\n"
        "    elif suf == '.ifc':\n"
        "      head = p.read_text(encoding='utf-8', errors='replace')[:512]\n"
        "      if 'ISO-10303-21' not in head: item['ok'] = False; item['issue'] = 'missing ISO-10303-21 IFC header'; hard_ok = False\n"
        "    if suf in ('.txt', '.md', '.csv', '.json', '.yaml', '.yml'):\n"
        "      txt = p.read_text(encoding='utf-8', errors='replace')[:200000]\n"
        "      if placeholder_re.search(txt):\n"
        "        item['ok'] = False; item['issue'] = 'contains placeholder token'; hard_ok = False\n"
        "  except Exception as exc:\n"
        "    item['ok'] = False; item['issue'] = f'{type(exc).__name__}: {exc}'; hard_ok = False\n"
        "  results.append(item)\n"
        "print(json.dumps({'hard_ok': hard_ok, 'existing_files': existing_files, 'checked': results}, indent=2))\n"
    )
    try:
        res = await session.exec(f"python3 -c {shlex.quote(check_py)}", timeout_sec=30)
        out = res["output"].strip()
        parsed = json.loads(out) if out.startswith("{") else {"hard_ok": True, "raw": out}
        return bool(parsed.get("hard_ok", True)), out
    except Exception as exc:
        return True, f"(deterministic gate check error: {exc})"


async def run_agent_loop(
    client: openai.AsyncOpenAI,
    session: taskbridge.Session,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    mcp_clients: dict[str, taskbridge.MCPClient],
    *,
    model_name: str,
    until: float,
    final: bool = False,
) -> str:
    """Runs the tool-calling loop until the model returns a final text answer or `until` arrives."""
    nudges = 0
    accumulated_text = ""

    while True:
        left = session.time_left()
        wrap_up = left is not None and left < until
        if wrap_up and (not messages or messages[-1] != WRAP_UP_MSG):
            messages.append(dict(WRAP_UP_MSG))

        turn, finish_reason, messages[:] = await call_model_with_retry(
            client,
            session,
            messages,
            tools,
            model_name=model_name,
            wrap_up=wrap_up,
            step_deadline_until=until,
        )

        cut = finish_reason == "length"
        turn_text = str(turn.get("content") or "")
        text = accumulated_text + turn_text
        if final and text.strip():
            session.final_message = text.strip()

        tool_calls = turn.get("tool_calls") or []
        if wrap_up or not tool_calls:
            clean_turn = dict(turn)
            clean_turn.pop("tool_calls", None)
            if turn_text or not messages or messages[-1].get("role") != "assistant":
                messages.append(clean_turn)

            if wrap_up or (text.strip() and not cut) or nudges >= MAX_NUDGES:
                return text.strip()

            nudges += 1
            accumulated_text = text
            messages.append(
                {
                    "role": "user",
                    "content": (
                        "Your reply hit the output token limit; continue seamlessly from where you stopped."
                        if cut
                        else "Continue and finish with your concise engineering summary."
                    ),
                }
            )
            continue

        nudges = 0
        accumulated_text = ""
        messages.append(turn)

        for call in tool_calls:
            fn = call["function"]
            await session.log(f"tool {fn.get('name')} {str(fn.get('arguments'))[:180]}")
            tool_out = await run_tool_call(session, fn, mcp_clients)
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call["id"],
                    "content": tool_out,
                }
            )

        left_now = session.time_left()
        if left_now is not None and messages[-1]["role"] == "tool":
            mins_left = max(0, int((left_now - until) // 60))
            messages[-1]["content"] += f"\n[clock: ~{mins_left} min left in this phase]"


async def solve(session: taskbridge.Session) -> str:
    """Executes the 3-Phase Engineering Harness on `session`."""
    model_name = get_model_name()
    client = build_openai_client()
    total = session.time_left()
    is_full_task = total is None or total > FULL_TASK_MIN_SEC

    def until_share(share: float) -> float:
        return 0.0 if total is None else total * share

    def has_time_for(wrap_up_threshold: float) -> bool:
        left = session.time_left()
        return left is None or (left - wrap_up_threshold) >= MIN_STEP_SEC

    # ---------------- Phase 1: Workspace, MCP & Deliverable Contract ----------------
    recon_brief, mcp_clients, candidates = await phase1_recon_and_mcp(session)
    has_mcp = bool(mcp_clients)
    sys_msg = {"role": "system", "content": SYSTEM_CONTRACT.format(workdir=session.workdir)}

    contract = ""
    if is_full_task:
        plan_msgs = [
            sys_msg,
            {
                "role": "user",
                "content": f"{session.instruction}\n\n{recon_brief}\n\n{PLANNER_PROMPT}",
            },
        ]
        contract = await run_agent_loop(
            client,
            session,
            plan_msgs,
            select_tools(has_mcp=has_mcp, read_only=True),
            mcp_clients,
            model_name=model_name,
            until=until_share(1.0 - PLAN_SHARE),
            final=False,
        )
        await session.log(f"Phase 1 contract locked ({len(contract)} chars)")

    # ---------------- Phase 2: Iterative Engineering Solver + Compaction ----------------
    solver_prompt = f"{session.instruction}\n\n{recon_brief}"
    if contract:
        solver_prompt += f"\n## Phase 1 Deliverable & Constraint Contract\n{contract}"

    solver_msgs = [
        sys_msg,
        {"role": "user", "content": solver_prompt},
    ]
    gate_threshold = (
        until_share(GATE_SHARE)
        if is_full_task
        else taskbridge.time_share(total, 30.0, fraction=0.15)
    )
    summary = await run_agent_loop(
        client,
        session,
        solver_msgs,
        select_tools(has_mcp=has_mcp, read_only=False),
        mcp_clients,
        model_name=model_name,
        until=gate_threshold,
        final=True,
    )

    # ---------------- Phase 3: Hard-Constraint Gate (G=1) & Objective Polishing ----------------
    wrap_margin = taskbridge.time_share(total, WRAP_UP_SEC, fraction=0.10)
    for round_idx in range(MAX_FIX_ROUNDS):
        hard_ok, audit_report = await run_deterministic_gate(session, candidates)
        await session.log(f"Phase 3a deterministic gate round={round_idx} hard_ok={hard_ok}")

        verdict = "PASS"
        if is_full_task and has_time_for(wrap_margin):
            audit_prompt = (
                f"## Task Instruction\n{session.instruction}\n\n"
                f"## Phase 1 Contract\n{contract or recon_brief}\n\n"
                f"## Automated Deliverable Audit\n```json\n{clip_text(audit_report, 8000)}\n```\n\n"
                f"## Solver Summary\n{summary}\n\n"
                f"{VERIFIER_PROMPT}"
            )
            verdict = await run_agent_loop(
                client,
                session,
                [sys_msg, {"role": "user", "content": audit_prompt}],
                select_tools(has_mcp=has_mcp, read_only=True),
                mcp_clients,
                model_name=model_name,
                until=wrap_margin,
                final=False,
            )
            await session.log(f"Phase 3b verifier verdict: {verdict[:400]}")
        elif not hard_ok:
            verdict = f"Deterministic deliverable audit failed:\n{audit_report}"

        clean_verdict = verdict.strip("*_. \r\n\t").upper()
        if hard_ok and clean_verdict in ("", "PASS"):
            break
        if not has_time_for(wrap_margin):
            break

        solver_msgs.append(
            {
                "role": "user",
                "content": (
                    "Phase 3 Gate Auditor flagged gaps that jeopardize G=1 or O' optimality:\n"
                    f"Deterministic audit (hard_ok={hard_ok}):\n{clip_text(audit_report, 4000)}\n\n"
                    f"Verifier findings:\n{verdict}\n\n"
                    "Fix every issue directly in the deliverables, verify with Python, and reply with your updated summary."
                ),
            }
        )
        updated = await run_agent_loop(
            client,
            session,
            solver_msgs,
            select_tools(has_mcp=has_mcp, read_only=False),
            mcp_clients,
            model_name=model_name,
            until=wrap_margin,
            final=True,
        )
        if updated:
            summary = updated

    return summary or session.final_message or "Completed engineering task."
