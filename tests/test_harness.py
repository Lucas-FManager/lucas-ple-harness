"""Comprehensive integration tests with mock WebSocket container + mock OpenAI SSE server."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

import pytest
import websockets

import harness
import taskbridge

ALL_11_GOOGLE_CLOUD_MODELS = [
    "google-cloud/gemini-4-argon",
    "google-cloud/gemini-4-carbon",
    "google-cloud/gemini-4-neon",
    "google-cloud/gemini-4-hydrogen",
    "google-cloud/gemini-3.8-flash",
    "google-cloud/gemini-3.1-pro-preview",
    "google-cloud/claude-opus-5-5",
    "google-cloud/gpt-oss-120b",
    "google-cloud/glm-5.2",
    "google-cloud/gemma-4-26b",
    "google-cloud/llama-4-maverick",
]


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class MockOpenAIServer:
    """Minimal asyncio HTTP/1.1 server speaking /v1/chat/completions with SSE streaming."""

    def __init__(self, handler: Callable[[dict[str, Any], int], list[dict[str, Any]]]) -> None:
        self.handler = handler
        self.requests: list[dict[str, Any]] = []
        self.port: int = 0
        self.handler_error: BaseException | None = None
        self._server: asyncio.AbstractServer | None = None

    async def __aenter__(self) -> "MockOpenAIServer":
        self._server = await asyncio.start_server(self._serve_client, "127.0.0.1", 0)
        self.port = int(self._server.sockets[0].getsockname()[1])
        return self

    async def __aexit__(self, *args: Any) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
        if self.handler_error is not None:
            raise self.handler_error

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    async def _serve_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            lines = head.decode("utf-8", errors="replace").split("\r\n")
            content_length = 0
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    if k.strip().lower() == "content-length":
                        content_length = int(v.strip())
            body_bytes = await reader.readexactly(content_length) if content_length else b"{}"
            req_json = json.loads(body_bytes.decode("utf-8"))
            attempt_idx = len(self.requests)
            self.requests.append(req_json)

            actions = self.handler(req_json, attempt_idx)
            # Special control dict in actions[0] for HTTP errors or dropped streams.
            if actions and "_http_status" in actions[0]:
                status = actions[0]["_http_status"]
                err_body = json.dumps(actions[0].get("body", {"error": {"message": "mock error"}})).encode("utf-8")
                resp_head = (
                    f"HTTP/1.1 {status} Error\r\n"
                    f"Content-Type: application/json\r\n"
                    f"Content-Length: {len(err_body)}\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("utf-8")
                writer.write(resp_head + err_body)
                await writer.drain()
                return

            writer.write(
                b"HTTP/1.1 200 OK\r\n"
                b"Content-Type: text/event-stream\r\n"
                b"Cache-Control: no-cache\r\n"
                b"Connection: close\r\n\r\n"
            )
            await writer.drain()

            drop_mid_stream = False
            for item in actions:
                if "_drop_stream" in item:
                    drop_mid_stream = True
                    break
                chunk_bytes = f"data: {json.dumps(item)}\n\n".encode("utf-8")
                writer.write(chunk_bytes)
                await writer.drain()
                await asyncio.sleep(0.005)

            if not drop_mid_stream:
                writer.write(b"data: [DONE]\n\n")
                await writer.drain()
        except Exception as exc:
            if self.handler_error is None:
                self.handler_error = exc
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass


def _sse_text_chunks(text: str, usage: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    eff_usage = usage if usage is not None else {
        "prompt_tokens": 180,
        "completion_tokens": 30,
        "prompt_tokens_details": {"cached_tokens": 100},
    }
    return [
        {"id": "cmpl-1", "object": "chat.completion.chunk", "choices": [{"index": 0, "delta": {"role": "assistant", "content": text}, "finish_reason": None}]},
        {"id": "cmpl-1", "object": "chat.completion.chunk", "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
        {"id": "cmpl-1", "object": "chat.completion.chunk", "choices": [], "usage": eff_usage},
    ]


def _sse_tool_chunks(call_id: str, name: str, args_obj: dict[str, Any]) -> list[dict[str, Any]]:
    arg_str = json.dumps(args_obj)
    mid = max(1, len(arg_str) // 2)
    return [
        {
            "id": "cmpl-tc",
            "object": "chat.completion.chunk",
            "choices": [
                {
                    "index": 0,
                    "delta": {
                        "role": "assistant",
                        "tool_calls": [{"index": 0, "id": call_id, "type": "function", "function": {"name": name, "arguments": arg_str[:mid]}}],
                    },
                    "finish_reason": None,
                }
            ],
        },
        {
            "id": "cmpl-tc",
            "object": "chat.completion.chunk",
            "choices": [
                {
                    "index": 0,
                    "delta": {
                        "tool_calls": [{"index": 0, "function": {"arguments": arg_str[mid:]}}],
                    },
                    "finish_reason": None,
                }
            ],
        },
        {
            "id": "cmpl-tc",
            "object": "chat.completion.chunk",
            "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
        },
        {
            "id": "cmpl-tc",
            "object": "chat.completion.chunk",
            "choices": [],
            "usage": {"prompt_tokens": 200, "completion_tokens": 40, "prompt_tokens_details": {"cached_tokens": 120}},
        },
    ]


class MockTaskContainerEvaluator:
    """Simulates the PLE evaluator + isolated task container + MCP server over WebSocket."""

    def __init__(self, workdir: Path, mcp_servers: list[dict[str, Any]] | None = None) -> None:
        self.workdir = workdir
        self.mcp_servers = mcp_servers or []
        self.logs: list[str] = []
        self.usages: list[dict[str, Any]] = []
        self.requests_seen: list[dict[str, Any]] = []
        self.max_concurrent_observed = 0
        self._in_flight = 0
        self._mcp_session_id = "mock-mcp-session-42"

    def _resolve(self, raw_path: str) -> Path:
        p = Path(raw_path)
        if not p.is_absolute():
            return self.workdir / p
        # Map /app/... inside task container into temp workdir.
        if str(p).startswith("/app/"):
            return self.workdir / str(p)[len("/app/") :]
        if str(p) == "/app":
            return self.workdir
        return p

    def _handle_mcp_http(self, req: dict[str, Any]) -> dict[str, Any]:
        body = base64.b64decode(req.get("body_b64") or "") if req.get("body_b64") else b"{}"
        rpc = json.loads(body.decode("utf-8"))
        method = rpc.get("method")
        if method == "notifications/initialized":
            return {"type": "result", "id": req["id"], "ok": True, "status": 202, "headers": {"Mcp-Session-Id": self._mcp_session_id}, "body_b64": "", "truncated": False}

        rpc_id = rpc.get("id")
        if method == "initialize":
            res_obj = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "apps", "version": "1.0"}}
        elif method == "tools/list":
            res_obj = {
                "tools": [
                    {
                        "name": "get_spec",
                        "description": "Returns governing design pressure limit in MPa.",
                        "inputSchema": {"type": "object", "properties": {"item": {"type": "string"}}},
                    }
                ]
            }
        elif method == "tools/call":
            tname = (rpc.get("params") or {}).get("name")
            if tname == "get_spec":
                res_obj = {"content": [{"type": "text", "text": "MAX_PRESSURE_MPA=12.5"}], "isError": False}
            else:
                res_obj = {"content": [{"type": "text", "text": "unknown"}], "isError": True}
        else:
            res_obj = {}

        sse = f"event: message\ndata: {json.dumps({'jsonrpc': '2.0', 'id': rpc_id, 'result': res_obj})}\n\n".encode("utf-8")
        return {
            "type": "result",
            "id": req["id"],
            "ok": True,
            "status": 200,
            "headers": {"Content-Type": "text/event-stream", "Mcp-Session-Id": self._mcp_session_id},
            "body_b64": base64.b64encode(sse).decode("ascii"),
            "truncated": False,
        }

    async def _run_request(self, req: dict[str, Any]) -> dict[str, Any]:
        self._in_flight += 1
        self.max_concurrent_observed = max(self.max_concurrent_observed, self._in_flight)
        try:
            self.requests_seen.append(req)
            kind = req["type"]
            rid = req["id"]
            if kind == "exec":
                # Rewrite /app to actual temp workdir for python/bash commands in mock container.
                cmd = req["command"].replace("/app/", f"{self.workdir}/").replace("'/app'", f"'{self.workdir}'")
                proc = await asyncio.to_thread(
                    subprocess.run,
                    ["bash", "-c", cmd],
                    cwd=str(self.workdir),
                    capture_output=True,
                    timeout=int(req.get("timeout_sec") or 30),
                )
                out = (proc.stdout + proc.stderr).decode("utf-8", errors="replace")
                return {"type": "result", "id": rid, "exit_code": proc.returncode, "output": out, "truncated": False, "timed_out": False}
            if kind == "read_file":
                target = self._resolve(req["path"])
                if not target.is_file():
                    return {"type": "result", "id": rid, "ok": False, "error": f"missing: {req['path']}"}
                return {"type": "result", "id": rid, "ok": True, "content_b64": base64.b64encode(target.read_bytes()).decode("ascii"), "size": target.stat().st_size, "truncated": False}
            if kind == "write_file":
                target = self._resolve(req["path"])
                target.parent.mkdir(parents=True, exist_ok=True)
                raw = base64.b64decode(req["content_b64"])
                mode = "ab" if req.get("append") else "wb"
                with open(target, mode) as fh:
                    fh.write(raw)
                return {"type": "result", "id": rid, "ok": True, "size": len(raw)}
            if kind == "http":
                url = req["url"]
                allowed = any(url.startswith(s["url"].rstrip("/")) for s in self.mcp_servers)
                if not allowed:
                    return {"type": "result", "id": rid, "ok": False, "error": f"URL not allowed: {url}"}
                return self._handle_mcp_http(req)
            return {"type": "result", "id": rid, "ok": False, "error": f"unknown type {kind}"}
        finally:
            self._in_flight -= 1

    async def run_task(
        self,
        ws_url: str,
        instruction: str,
        *,
        agent_timeout_sec: int | None = 3600,
        cancel_after_sec: float | None = None,
    ) -> dict[str, Any]:
        async with websockets.connect(ws_url, max_size=16 * 2**20, ping_interval=None) as ws:
            await ws.send(
                json.dumps(
                    {
                        "type": "task",
                        "protocol": 1,
                        "session": "test-session-1",
                        "instruction": instruction,
                        "workdir": str(self.workdir),
                        "limits": {
                            "agent_timeout_sec": agent_timeout_sec,
                            "exec_timeout_sec": 600,
                            "max_output_bytes": 100_000,
                            "max_write_bytes": 10_000_000,
                        },
                        "mcp_servers": self.mcp_servers,
                    }
                )
            )

            async def _cancel_timer() -> None:
                if cancel_after_sec is not None:
                    await asyncio.sleep(cancel_after_sec)
                    await ws.send(json.dumps({"type": "cancel", "reason": "timeout"}))

            canceller = asyncio.create_task(_cancel_timer())
            pending_tasks: set[asyncio.Task[Any]] = set()
            try:
                async for frame in ws:
                    msg = json.loads(frame)
                    mtype = msg.get("type")
                    if mtype == "log":
                        self.logs.append(msg["text"])
                    elif mtype == "usage":
                        self.usages.append(msg)
                    elif mtype in ("done", "error"):
                        return msg
                    elif mtype in ("exec", "read_file", "write_file", "http"):
                        async def _dispatch(req_msg: dict[str, Any]) -> None:
                            res = await self._run_request(req_msg)
                            try:
                                await ws.send(json.dumps(res))
                            except Exception:
                                pass

                        t = asyncio.create_task(_dispatch(msg))
                        pending_tasks.add(t)
                        t.add_done_callback(pending_tasks.discard)
            finally:
                canceller.cancel()
                for t in list(pending_tasks):
                    t.cancel()
        raise AssertionError("WebSocket closed without done/error")


def test_claude_cache_breakpoints_and_non_mutation() -> None:
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "u1"},
        {"role": "assistant", "content": "a1"},
        {"role": "user", "content": "u2"},
    ]
    marked_claude = harness.mark_claude_cache_breakpoints(msgs, "claude-opus-5-5")
    assert marked_claude is not msgs
    assert marked_claude[0]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert isinstance(marked_claude[1]["content"], str)
    assert isinstance(marked_claude[2]["content"], str)
    assert marked_claude[3]["content"][0]["cache_control"] == {"type": "ephemeral"}
    # Original list remains untouched so next turn advances breakpoint.
    assert isinstance(msgs[0]["content"], str)
    assert isinstance(msgs[3]["content"], str)

    marked_gemini = harness.mark_claude_cache_breakpoints(msgs, "gemini-4-argon")
    assert marked_gemini == msgs


def test_model_agnostic_parameter_sanitization_all_11_models() -> None:
    for full_api in ALL_11_GOOGLE_CLOUD_MODELS:
        bare = full_api.split("/", 1)[1]
        raw = {
            "model": bare,
            "messages": [{"role": "user", "content": "hi"}],
            "tools": [
                harness.BASE_TOOLS[0],
                {"type": "web_search"},
                {"type": "google_search"},
                {"type": "code_execution"},
            ],
            "tool_choice": "required",
            "temperature": 0.2,
            "top_p": 0.9,
            "top_k": 40,
            "budget_tokens": 4096,
            "thinking": {"type": "enabled", "budget_tokens": 4096},
            "web_search_options": {"search_context_size": "high"},
            "max_completion_tokens": 100_000,
            "reasoning_effort": harness.get_reasoning_effort(bare),
        }
        clean = harness.sanitize_request_kwargs(raw, bare)
        for forbidden in harness.FORBIDDEN_REQUEST_KEYS:
            assert forbidden not in clean
        assert clean["tool_choice"] == "auto"
        assert len(clean["tools"]) == 1
        assert clean["tools"][0]["type"] == "function"
        if "argon" in bare:
            assert clean["max_completion_tokens"] <= 65_536
        if any(p in bare for p in ("claude", "glm")):
            assert clean["reasoning_effort"] == "max"
        else:
            assert clean["reasoning_effort"] == "high"


def test_context_compaction_preserves_invariants_and_tool_pairing() -> None:
    msgs: list[dict[str, Any]] = [
        {"role": "system", "content": "System invariants"},
        {"role": "user", "content": "Task + Phase 1 Contract: write /app/out.json"},
    ]
    for i in range(6):
        cid = f"call_{i}"
        msgs.append(
            {
                "role": "assistant",
                "tool_calls": [{"id": cid, "type": "function", "function": {"name": "bash_exec", "arguments": '{"command": "echo ok"}'}}],
            }
        )
        msgs.append(
            {
                "role": "tool",
                "tool_call_id": cid,
                "content": f"exit code 0\nChecked /app/step_{i}.py margin={0.01 * (i + 1):.3f} MPa\n" + ("X" * 5000),
            }
        )

    compacted, changed = harness.compact_messages(msgs, keep_recent_groups=2)
    assert changed is True
    assert compacted[0]["content"] == "System invariants"
    assert compacted[1]["content"].startswith("Task + Phase 1 Contract")
    assert "[COMPACTED TRAJECTORY SUMMARY" in compacted[2]["content"]
    assert "margin=0.010 MPa" in compacted[2]["content"]

    # Ensure every tool message immediately follows an assistant message with matching tool_call_id.
    active_ids: set[str] = set()
    for m in compacted:
        if m["role"] == "assistant" and m.get("tool_calls"):
            active_ids = {tc["id"] for tc in m["tool_calls"]}
        elif m["role"] == "tool":
            assert m["tool_call_id"] in active_ids


def test_retry_429_and_partial_stream_discard(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _run() -> None:
        monkeypatch.setattr(harness, "RETRY_WAITS", (0.01, 0.01, 0.01))

        def handler(req: dict[str, Any], attempt: int) -> list[dict[str, Any]]:
            if attempt == 0:
                return [{"_http_status": 429, "body": {"error": {"message": "rate limit"}}}]
            if attempt == 1:
                return [
                    {"id": "c1", "object": "chat.completion.chunk", "choices": [{"index": 0, "delta": {"role": "assistant", "content": "PARTIAL_GARBAGE_"}, "finish_reason": None}]},
                    {"_drop_stream": True},
                ]
            return _sse_text_chunks("CLEAN_FINAL_ANSWER", usage={"prompt_tokens": 50, "completion_tokens": 10})

        class _DummySession:
            def time_left(self) -> float:
                return 600.0

            async def log(self, text: str) -> None:
                pass

            async def usage(self, model: str, input_tokens: int = 0, output_tokens: int = 0, cache_read_tokens: int = 0) -> None:
                pass

        async with MockOpenAIServer(handler) as srv:
            monkeypatch.setenv("OPENAI_BASE_URL", srv.base_url)
            monkeypatch.setenv("OPENAI_API_KEY", "test-mock-key-local")
            client = harness.build_openai_client()
            turn, finish, _ = await harness.call_model_with_retry(
                client,
                _DummySession(),  # type: ignore[arg-type]
                [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}],
                harness.BASE_TOOLS,
                model_name="claude-opus-5-5",
                wrap_up=False,
                step_deadline_until=10.0,
            )
            assert finish == "stop"
            assert turn["content"] == "CLEAN_FINAL_ANSWER"
            assert "PARTIAL_GARBAGE" not in turn["content"]
            assert len(srv.requests) == 3

    asyncio.run(_run())


def test_end_to_end_three_phase_loop_mcp_and_gate_fix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _run() -> None:
        (tmp_path / "input.txt").write_text("Design pressure spec is via MCP.\n", encoding="utf-8")

        step_counter = {"n": 0}

        def openai_handler(req: dict[str, Any], attempt: int) -> list[dict[str, Any]]:
            # Verify Claude cache breakpoints & zero forbidden keys on every single call.
            assert req["model"] == "claude-opus-5-5"
            for forbidden in harness.FORBIDDEN_REQUEST_KEYS:
                assert forbidden not in req
            assert req["tool_choice"] in ("auto", "none")
            assert req["messages"][0]["content"][0]["cache_control"] == {"type": "ephemeral"}
            last_msg = req["messages"][-1]
            if isinstance(last_msg.get("content"), list):
                assert last_msg["content"][-1]["cache_control"] == {"type": "ephemeral"}
            else:
                assert last_msg.get("cache_control") == {"type": "ephemeral"}

            step_counter["n"] += 1
            n = step_counter["n"]
            # Call 1: Phase 1b Contract Lock (read-only).
            if n == 1:
                assert all(t["function"]["name"] != "write_file" for t in req["tools"])
                return _sse_text_chunks("Contract: Deliverable is /app/design.json; fetch pressure via MCP `apps.get_spec`.")
            # Call 2: Phase 2 invokes MCP tool.
            if n == 2:
                return _sse_tool_chunks("tc_mcp", "mcp_call", {"server": "apps", "tool": "get_spec", "arguments": {"item": "tank"}})
            # Call 3: Phase 2 writes /app/design.json with a placeholder TBD (deliberate defect for Phase 3 to catch!).
            if n == 3:
                return _sse_tool_chunks("tc_write1", "write_file", {"path": "/app/design.json", "content": '{"max_mpa": "TBD"}'})
            # Call 4: Phase 2 finishes initial solve.
            if n == 4:
                return _sse_text_chunks("Wrote initial /app/design.json.")
            # Call 5: Phase 3b Gate Auditor sees deterministic gate failed on placeholder -> flags fix.
            if n == 5:
                m1_content = req["messages"][1]["content"]
                m1_text = m1_content[0]["text"] if isinstance(m1_content, list) else m1_content
                assert "contains placeholder token" in m1_text
                return _sse_text_chunks("1. Replace TBD placeholder in /app/design.json with verified 12.5 MPa from MCP.")
            # Call 6: Phase 2 fix round writes verified numeric JSON.
            if n == 6:
                return _sse_tool_chunks("tc_write2", "write_file", {"path": "/app/design.json", "content": '{"max_mpa": 12.5}'})
            # Call 7: Phase 2 fix round finishes.
            if n == 7:
                return _sse_text_chunks("Updated /app/design.json with verified 12.5 MPa.")
            # Call 8: Phase 3b Gate Auditor confirms PASS.
            return _sse_text_chunks("PASS")

        async with MockOpenAIServer(openai_handler) as oai:
            monkeypatch.setenv("OPENAI_BASE_URL", oai.base_url)
            monkeypatch.setenv("OPENAI_API_KEY", "test-mock-key-local")
            monkeypatch.setenv("MODEL_NAME", "claude-opus-5-5")

            ws_port = _free_port()
            ready = asyncio.Event()
            server_task = asyncio.create_task(
                taskbridge.serve(harness.solve, host="127.0.0.1", port=ws_port, ready_event=ready)
            )
            await asyncio.wait_for(ready.wait(), timeout=5.0)
            try:
                evaluator = MockTaskContainerEvaluator(
                    tmp_path,
                    mcp_servers=[{"name": "apps", "url": "http://127.0.0.1:8000/mcp/", "transport": "streamable-http"}],
                )
                instruction = "Read input.txt, query MCP `apps.get_spec`, and write `/app/design.json`."
                done_msg = await evaluator.run_task(f"ws://127.0.0.1:{ws_port}", instruction, agent_timeout_sec=3600)
                assert done_msg["type"] == "done"
                assert "12.5 MPa" in done_msg["final_message"]
                assert json.loads((tmp_path / "design.json").read_text(encoding="utf-8")) == {"max_mpa": 12.5}
                assert any(r["type"] == "http" for r in evaluator.requests_seen)
                assert len(evaluator.usages) >= 6
                assert step_counter["n"] == 8
            finally:
                server_task.cancel()
                try:
                    await server_task
                except asyncio.CancelledError:
                    pass

    asyncio.run(_run())


def test_cancel_grace_sends_done_and_chunked_write(tmp_path: Path) -> None:
    async def _run() -> None:
        async def slow_solver(session: taskbridge.Session) -> str:
            session.final_message = "Partial deliverables safely written."
            # Test chunked write_file (> custom chunk limit) and 10-way exec concurrency (<= 8 in flight).
            session._max_write_bytes = 50
            written = await session.write_file("big.txt", "A" * 130)
            assert written == 130
            await asyncio.gather(*(session.exec(f"echo {i}") for i in range(10)))
            await asyncio.sleep(10.0)
            return "Finished"

        ws_port = _free_port()
        ready = asyncio.Event()
        server_task = asyncio.create_task(
            taskbridge.serve(slow_solver, host="127.0.0.1", port=ws_port, ready_event=ready)
        )
        await asyncio.wait_for(ready.wait(), timeout=5.0)
        try:
            evaluator = MockTaskContainerEvaluator(tmp_path)
            done_msg = await evaluator.run_task(
                f"ws://127.0.0.1:{ws_port}",
                "Long task",
                agent_timeout_sec=600,
                cancel_after_sec=0.25,
            )
            assert done_msg["type"] == "done"
            assert done_msg["final_message"] == "Partial deliverables safely written."
            assert (tmp_path / "big.txt").read_text(encoding="utf-8") == "A" * 130
            assert evaluator.max_concurrent_observed <= taskbridge.MAX_IN_FLIGHT
        finally:
            server_task.cancel()
            try:
                await server_task
            except asyncio.CancelledError:
                pass

    asyncio.run(_run())


def test_stream_chat_completion_preserves_extra_content_thought_signature() -> None:
    """Gemini OpenAI-compat requires preserving tool_calls[].extra_content across turns."""
    import openai

    def handler(req: dict[str, Any], call_num: int) -> list[dict[str, Any]]:
        if call_num == 0:
            return [
                {
                    "choices": [
                        {
                            "delta": {
                                "role": "assistant",
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "id": "call_gem_1",
                                        "type": "function",
                                        "extra_content": {
                                            "google": {"thought_signature": "sig_abc"}
                                        },
                                        "function": {"name": "ping", "arguments": '{"x":"ok"}'},
                                    }
                                ],
                            },
                            "finish_reason": None,
                        }
                    ]
                },
                {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
            ]
        return [
            {"choices": [{"delta": {"content": "done"}, "finish_reason": "stop"}]}
        ]

    async def _run() -> None:
        async with MockOpenAIServer(handler) as srv:
            client = openai.AsyncOpenAI(
                base_url=f"http://127.0.0.1:{srv.port}/v1",
                api_key="test-key",
            )
            try:
                turn, reason, _ = await harness.stream_chat_completion(
                    client,
                    {
                        "model": "claude-opus-5-5",
                        "messages": [{"role": "user", "content": "hi"}],
                        "stream": True,
                    },
                )
            finally:
                await client.close()

            assert reason == "tool_calls"
            assert turn["tool_calls"][0]["extra_content"] == {
                "google": {"thought_signature": "sig_abc"}
            }

    asyncio.run(_run())


def test_binary_file_guards_allow_ifc_and_block_zip_xlsx(tmp_path: Path) -> None:
    """Text formats like .ifc work in write_file/read_file; binary .zip/.xlsx are guarded."""

    class _MockSession:
        def __init__(self) -> None:
            self.writes: list[tuple[str, str, bool]] = []
            self.files: dict[str, bytes] = {
                "/app/out.zip": b"PK\x03\x04binary-zip-payload",
                "/app/model.ifc": b"ISO-10303-21;\nHEADER;\nENDSEC;\n",
            }

        async def write_file(self, path: str, content: str, append: bool = False) -> int:
            self.writes.append((path, content, append))
            data = content.encode("utf-8")
            self.files[path] = data
            return len(data)

        async def read_file(self, path: str) -> bytes:
            return self.files[path]

    async def _run() -> None:
        sess = _MockSession()

        ifc_write = await harness.run_tool_call(
            sess,  # type: ignore[arg-type]
            {
                "name": "write_file",
                "arguments": json.dumps({"path": "/app/model.ifc", "content": "ISO-10303-21;\n"}),
            },
            {},
        )
        assert ifc_write.startswith("wrote ")
        assert len(sess.writes) == 1

        zip_write = await harness.run_tool_call(
            sess,  # type: ignore[arg-type]
            {
                "name": "write_file",
                "arguments": json.dumps({"path": "/app/submission.zip", "content": ""}),
            },
            {},
        )
        assert "error: write_file supports UTF-8 text only" in zip_write
        assert len(sess.writes) == 1

        xlsx_write = await harness.run_tool_call(
            sess,  # type: ignore[arg-type]
            {
                "name": "write_file",
                "arguments": json.dumps({"path": "/app/calc.xlsx", "content": "bad"}),
            },
            {},
        )
        assert "error: write_file supports UTF-8 text only" in xlsx_write
        assert len(sess.writes) == 1

        zip_read = await harness.run_tool_call(
            sess,  # type: ignore[arg-type]
            {"name": "read_file", "arguments": json.dumps({"path": "/app/out.zip"})},
            {},
        )
        assert "is a binary file" in zip_read

        ifc_read = await harness.run_tool_call(
            sess,  # type: ignore[arg-type]
            {"name": "read_file", "arguments": json.dumps({"path": "/app/model.ifc"})},
            {},
        )
        assert "ISO-10303-21;" in ifc_read

    asyncio.run(_run())
