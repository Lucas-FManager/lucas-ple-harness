# SPDX-License-Identifier: Apache-2.0
"""Serve Protocol v1 WebSocket bridge and Streamable HTTP MCP client."""
from __future__ import annotations
import asyncio, base64, inspect, json, math, os, sys, time, traceback
from typing import Any, Awaitable, Callable
import websockets
from websockets.exceptions import ConnectionClosed

PROTOCOL_VERSION, DEFAULT_PORT, MAX_FRAME_BYTES = 1, 8765, 16 << 20
MAX_IN_FLIGHT, MAX_ID_CHARS, MAX_LOG_CHARS = 8, 128, 20_000
MAX_WRITE_BYTES, MAX_COUNT, DEFAULT_EXEC_TIMEOUT_SEC, EXEC_TIMEOUT_SEC = 10_000_000, 2**53 - 1, 120, 600

class Cancelled(Exception):
    """Raised when the evaluator cancels the task."""

class TaskError(RuntimeError):
    """Raised when a task container request fails or violates protocol limits."""

def time_share(left: float | None, margin: float, fraction: float = 0.25) -> float:
    """Computes a wrap-up margin scaled down on short tasks."""
    return margin if left is None else min(margin, max(1.0, left * fraction))

def _clamp(val: Any) -> int:
    """Clamps an arbitrary numeric value safely into [0, MAX_COUNT] without overflow."""
    if val is None or isinstance(val, bool):
        return 0
    if isinstance(val, float):
        return min(max(0, int(val)), MAX_COUNT) if math.isfinite(val) else 0
    if isinstance(val, int):
        return min(max(0, val), MAX_COUNT)
    try:
        return min(max(0, int(val)), MAX_COUNT)
    except (TypeError, ValueError, OverflowError):
        return 0

def _sanitize_utf8(text: str) -> str:
    """Replaces lone surrogates and strips NUL bytes so JSON/UTF-8 never fails."""
    return text.replace("\x00", "").encode("utf-8", errors="replace").decode("utf-8")

def _validate_nonempty_text(name: str, value: str) -> str:
    """Validates a non-empty NUL-free UTF-8 string parameter."""
    if not isinstance(value, str) or not value:
        raise TaskError(f"{name} must be a non-empty string")
    if "\x00" in value:
        raise TaskError(f"{name} must not contain NUL bytes")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise TaskError(f"{name} is not valid UTF-8: {exc}") from exc
    return value

def _check_ok(res: dict[str, Any], default_err: str) -> None:
    if res.get("ok") is False:
        raise TaskError(str(res.get("error") or default_err))

class Session:
    """Active WebSocket session with a PLE task container."""

    def __init__(self, ws: Any, task_msg: dict[str, Any]) -> None:
        self._ws = ws
        self.protocol = int(task_msg.get("protocol", PROTOCOL_VERSION))
        self.session, self.instruction = str(task_msg.get("session", "")), str(task_msg.get("instruction", ""))
        self.workdir = str(task_msg.get("workdir", "/app"))
        self.limits: dict[str, Any] = dict(task_msg.get("limits") or {})
        self.mcp_servers: list[dict[str, Any]] = list(task_msg.get("mcp_servers") or [])
        self.final_message, self._started_at = "", time.monotonic()
        raw_t = self.limits.get("agent_timeout_sec")
        self._agent_timeout_sec: float | None = float(raw_t) if raw_t is not None else None
        self._exec_timeout_cap = int(self.limits.get("exec_timeout_sec") or EXEC_TIMEOUT_SEC)
        self._max_write_bytes = int(self.limits.get("max_write_bytes") or MAX_WRITE_BYTES)
        self._req_seq, self._pending = 0, {}
        self._inflight_sem, self._send_lock = asyncio.Semaphore(MAX_IN_FLIGHT), asyncio.Lock()
        self._cancelled, self._cancel_reason, self._closed = False, "", False

    def time_left(self) -> float | None:
        """Returns remaining task seconds, or None if untimed."""
        return None if self._agent_timeout_sec is None else max(0.0, self._agent_timeout_sec - (time.monotonic() - self._started_at))

    @property
    def cancelled(self) -> bool:
        return self._cancelled

    async def _send_frame(self, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False, allow_nan=False)
        async with self._send_lock:
            if self._closed:
                raise TaskError("WebSocket connection is closed")
            await self._ws.send(raw)

    def _next_id(self) -> str:
        self._req_seq += 1
        return str(self._req_seq)[-MAX_ID_CHARS:]

    async def _request(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self._cancelled:
            raise Cancelled(self._cancel_reason or "timeout")
        async with self._inflight_sem:
            if self._cancelled:
                raise Cancelled(self._cancel_reason or "timeout")
            rid = self._next_id()
            fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
            self._pending[rid] = fut
            try:
                await self._send_frame({**payload, "id": rid})
                return await fut
            finally:
                self._pending.pop(rid, None)

    def _handle_incoming(self, raw: str) -> str | None:
        """Processes an incoming evaluator frame. Returns cancel reason if cancelled."""
        try:
            msg = json.loads(raw)
        except ValueError:
            return None
        if not isinstance(msg, dict):
            return None
        kind = msg.get("type")
        if kind == "result":
            rid = msg.get("id")
            if isinstance(rid, str) and (fut := self._pending.get(rid)) is not None and not fut.done():
                fut.set_result(msg)
        elif kind == "cancel":
            reason = str(msg.get("reason") or "timeout")
            self._cancelled, self._cancel_reason = True, reason
            self._abort_pending(Cancelled(reason), close=False)
            return reason
        return None

    def _abort_pending(self, exc: BaseException, *, close: bool = True) -> None:
        if close:
            self._closed = True
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.set_exception(exc)

    async def exec(self, command: str, timeout_sec: int = DEFAULT_EXEC_TIMEOUT_SEC) -> dict[str, Any]:
        """Runs `bash -c <command>` inside the task container starting in `workdir`."""
        res = await self._request({"type": "exec", "command": _validate_nonempty_text("command", command), "timeout_sec": max(1, min(int(timeout_sec), self._exec_timeout_cap))})
        _check_ok(res, "exec failed")
        return {"exit_code": int(res.get("exit_code", 0)), "output": str(res.get("output") or ""), "truncated": bool(res.get("truncated", False)), "timed_out": bool(res.get("timed_out", False))}

    async def read_file(self, path: str) -> bytes:
        """Reads a file from the task container as raw bytes."""
        clean = _validate_nonempty_text("path", path)
        res = await self._request({"type": "read_file", "path": clean})
        _check_ok(res, f"read_file failed: {clean}")
        if not isinstance(b64 := res.get("content_b64"), str):
            raise TaskError(f"read_file missing content_b64 for {clean}")
        return base64.b64decode(b64)

    async def write_file(self, path: str, data: str | bytes, append: bool = False) -> int:
        """Writes `data` to `path` in the task container using zero-copy memoryview chunking."""
        clean = _validate_nonempty_text("path", path)
        if isinstance(data, str):
            try:
                view = memoryview(data.encode("utf-8"))
            except UnicodeEncodeError as exc:
                raise ValueError(f"write_file content is not valid UTF-8: {exc}") from exc
        elif isinstance(data, (bytes, bytearray, memoryview)):
            view = memoryview(data)
        else:
            raise TypeError(f"write_file data must be str or bytes, got {type(data).__name__}")
        limit, offset, first = min(self._max_write_bytes, 7_500_000), 0, True
        while True:
            chunk = view[offset : offset + limit]
            res = await self._request({"type": "write_file", "path": clean, "content_b64": base64.b64encode(chunk).decode("ascii") if len(chunk) else "", "append": bool(append) if first else True})
            _check_ok(res, f"write_file failed: {clean}")
            offset, first = offset + len(chunk), False
            if offset >= len(view):
                return offset

    async def http(
        self, url: str, method: str = "GET", headers: dict[str, str] | None = None,
        body: str | bytes | None = None, timeout_sec: int = DEFAULT_EXEC_TIMEOUT_SEC,
    ) -> dict[str, Any]:
        """Sends an HTTP request from inside the task container to a declared MCP server."""
        clean = _validate_nonempty_text("url", url)
        req: dict[str, Any] = {"type": "http", "method": str(method or "GET").upper(), "url": clean, "timeout_sec": max(1, min(int(timeout_sec), self._exec_timeout_cap))}
        if headers:
            req["headers"] = {str(k): str(v) for k, v in headers.items()}
        if body is not None:
            req["body_b64"] = base64.b64encode(body.encode("utf-8") if isinstance(body, str) else memoryview(body)).decode("ascii")
        res = await self._request(req)
        _check_ok(res, f"http failed: {clean}")
        resp_b64 = res.get("body_b64") or ""
        return {
            "ok": True, "status": int(res.get("status", 0)), "headers": dict(res.get("headers") or {}),
            "body": base64.b64decode(resp_b64) if isinstance(resp_b64, str) and resp_b64 else b"",
            "body_b64": resp_b64, "truncated": bool(res.get("truncated", False)),
        }

    async def log(self, text: str) -> None:
        """Sends a one-way log line to the evaluator."""
        if not self._closed:
            try:
                await self._send_frame({"type": "log", "text": _sanitize_utf8(str(text))[:MAX_LOG_CHARS]})
            except Exception:
                pass

    async def usage(self, model: str, input_tokens: int = 0, output_tokens: int = 0, cache_read_tokens: int = 0) -> None:
        """Reports token usage for one model call."""
        if not self._closed:
            try:
                await self._send_frame({"type": "usage", "model": _sanitize_utf8(str(model or ""))[:200], "input_tokens": _clamp(input_tokens), "output_tokens": _clamp(output_tokens), "cache_read_tokens": _clamp(cache_read_tokens)})
            except Exception:
                pass

def _header_get(headers: dict[str, str], target: str) -> str | None:
    """Case-insensitive HTTP header lookup."""
    low = target.lower()
    return next((v for k, v in headers.items() if k.lower() == low), None)

def _parse_mcp_payload(headers: dict[str, str], body: bytes, req_id: int | None) -> Any:
    """Parses either JSON or SSE (`text/event-stream`) Streamable HTTP MCP responses."""
    if not body.strip():
        return None
    text, ctype = body.decode("utf-8", errors="replace"), (_header_get(headers, "content-type") or "").lower()
    candidates: list[Any] = []
    if "text/event-stream" in ctype or text.lstrip().startswith(("event:", "data:", ":")):
        data_lines: list[str] = []
        for line in [*text.splitlines(), ""]:
            if line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
            elif not line.strip() and data_lines:
                raw_ev = "\n".join(data_lines).strip()
                data_lines.clear()
                if raw_ev and raw_ev != "[DONE]":
                    try: candidates.append(json.loads(raw_ev))
                    except ValueError: pass
    else:
        try: candidates.append(json.loads(text))
        except ValueError: pass
    flat = [x for item in candidates for x in (item if isinstance(item, list) else [item]) if isinstance(x, dict)]
    if req_id is not None:
        for msg in flat:
            if msg.get("id") == req_id:
                return msg
    return flat[-1] if flat else None

class MCPClient:
    """Streamable HTTP client for task container MCP servers."""

    def __init__(self, session: Session, url: str, client: str = "lucas-ple-harness", version: str = "1.0.0") -> None:
        self.session, self.url, self.client, self.version = session, url, client, version
        self.session_id: str | None = None
        self.protocol_version, self._rpc_id, self._initialized = "2025-06-18", 0, False

    def _next_rpc_id(self) -> int:
        self._rpc_id += 1
        return self._rpc_id

    async def _rpc(self, method: str, params: dict[str, Any] | None = None, *, notification: bool = False, timeout_sec: int = 120) -> Any:
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if self.session_id: headers["Mcp-Session-Id"] = self.session_id
        if self.protocol_version and method != "initialize": headers["MCP-Protocol-Version"] = self.protocol_version
        rid = None if notification else self._next_rpc_id()
        body_obj = {"jsonrpc": "2.0", "method": method, **({"id": rid} if rid is not None else {}), **({"params": params} if params is not None else {})}
        resp = await self.session.http(self.url, method="POST", headers=headers, body=json.dumps(body_obj, ensure_ascii=False), timeout_sec=timeout_sec)
        if sid := _header_get(resp["headers"], "mcp-session-id"): self.session_id = sid
        if resp["status"] >= 400: raise TaskError(f"MCP {method} HTTP {resp['status']}: {resp['body'].decode('utf-8', errors='replace')[:400]}")
        if notification or resp["status"] in (202, 204): return None
        parsed = _parse_mcp_payload(resp["headers"], resp["body"], rid)
        if not isinstance(parsed, dict): raise TaskError(f"MCP {method} returned non-JSON-RPC payload")
        if parsed.get("error") is not None: raise TaskError(f"MCP {method} error: {parsed['error']}")
        return parsed.get("result")

    async def initialize(self) -> dict[str, Any]:
        """Initializes the MCP session and sends `notifications/initialized`."""
        res = await self._rpc("initialize", {"protocolVersion": self.protocol_version, "capabilities": {}, "clientInfo": {"name": self.client, "version": self.version}})
        if isinstance(res, dict) and isinstance(res.get("protocolVersion"), str):
            self.protocol_version = res["protocolVersion"]
        await self._rpc("notifications/initialized", notification=True)
        self._initialized = True
        return res if isinstance(res, dict) else {}

    async def list_tools(self) -> list[dict[str, Any]]:
        """Lists all tools exposed by this MCP server."""
        if not self._initialized: await self.initialize()
        tools: list[dict[str, Any]] = []
        cursor: str | None = None
        for _ in range(50):
            res = await self._rpc("tools/list", {"cursor": cursor} if cursor else {})
            if not isinstance(res, dict): break
            if isinstance(batch := res.get("tools") or [], list):
                tools.extend(t for t in batch if isinstance(t, dict))
            if not (cursor := res.get("nextCursor")): break
        return tools

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None, timeout_sec: int = 120) -> Any:
        """Invokes an MCP tool by name with JSON arguments."""
        if not self._initialized: await self.initialize()
        return await self._rpc("tools/call", {"name": name, "arguments": arguments or {}}, timeout_sec=timeout_sec)

async def _serve_connection(ws: Any, solve: Callable[[Session], Awaitable[str]]) -> None:
    """Handles a single task WebSocket connection."""
    try:
        first_raw = await ws.recv()
        task_msg = json.loads(first_raw) if isinstance(first_raw, str) else None
    except (ConnectionClosed, ValueError):
        return
    if not isinstance(task_msg, dict) or task_msg.get("type") != "task":
        return
    session = Session(ws, task_msg)
    solve_task = asyncio.create_task(_invoke_solve(solve, session))

    async def _reader() -> None:
        try:
            async for frame in ws:
                if isinstance(frame, str) and session._handle_incoming(frame) is not None and not solve_task.done():
                    solve_task.cancel()
        except ConnectionClosed as exc:
            session._abort_pending(TaskError(f"WebSocket closed: {exc}"))
        except Exception as exc:  # pragma: no cover
            session._abort_pending(exc)

    reader_task = asyncio.create_task(_reader())
    try:
        final_msg = await solve_task
        msg = (session.final_message or "Task cancelled at time limit; partial deliverables preserved.") if session.cancelled else str(final_msg or session.final_message or "Completed.")
        await session._send_frame({"type": "done", "final_message": _sanitize_utf8(msg)})
    except (Cancelled, asyncio.CancelledError):
        try: await session._send_frame({"type": "done", "final_message": _sanitize_utf8(session.final_message or "Task cancelled at time limit; partial deliverables preserved.")})
        except Exception: pass
    except Exception as exc:
        traceback.print_exc(file=sys.stderr)
        try: await session._send_frame({"type": "error", "message": _sanitize_utf8(f"{type(exc).__name__}: {exc}")[:4000]})
        except Exception: pass
    finally:
        session._closed = True
        if not reader_task.done():
            reader_task.cancel()
            try: await reader_task
            except (asyncio.CancelledError, Exception): pass

async def _invoke_solve(solve: Callable[[Session], Awaitable[str]], session: Session) -> str:
    res = solve(session)
    return await res if inspect.isawaitable(res) else str(res)

async def serve(solve: Callable[[Session], Awaitable[str]], host: str = "0.0.0.0", port: int | None = None, ready_event: asyncio.Event | None = None) -> None:
    """Starts the Serve Protocol v1 WebSocket server on `$PORT` forever."""
    bind_port = int(port if port is not None else os.environ.get("PORT", DEFAULT_PORT))
    async with websockets.serve(lambda ws: _serve_connection(ws, solve), host, bind_port, max_size=MAX_FRAME_BYTES, ping_interval=None):
        if ready_event is not None: ready_event.set()
        await asyncio.Future()

def run(solve: Callable[[Session], Awaitable[str]]) -> None:
    """Blocking entrypoint compatible with all PLE Python sample submissions."""
    asyncio.run(serve(solve))
