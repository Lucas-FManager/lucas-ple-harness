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

"""Serve Protocol v1 WebSocket bridge and Streamable HTTP MCP client.

Implements the exact wire protocol defined in `google-research/ple`:
- `docs/protocol.md` and `kit/protocol.py`
- `sample_submissions/README.md` (`Session`, `MCPClient`, `Cancelled`, `TaskError`, `run`)
"""

from __future__ import annotations

import asyncio
import base64
import inspect
import json
import math
import os
import sys
import time
import traceback
from typing import Any, Awaitable, Callable

import websockets
from websockets.exceptions import ConnectionClosed

PROTOCOL_VERSION = 1
DEFAULT_PORT = 8765
MAX_FRAME_BYTES = 16 << 20
MAX_IN_FLIGHT = 8
MAX_ID_CHARS = 128
MAX_LOG_CHARS = 20_000
MAX_WRITE_BYTES = 10_000_000
MAX_COUNT = 2**53 - 1
DEFAULT_EXEC_TIMEOUT_SEC = 120
EXEC_TIMEOUT_SEC = 600


class Cancelled(Exception):
    """Raised when the evaluator cancels the task (e.g., agent_timeout_sec expired)."""


class TaskError(RuntimeError):
    """Raised when a task container request fails or violates protocol limits."""


def time_share(left: float | None, margin: float, fraction: float = 0.25) -> float:
    """Computes a wrap-up margin scaled down on short tasks.

    Returns `margin` when `left` is None or large enough, or `left * fraction`
    when the total remaining time is tight.
    """
    if left is None:
        return margin
    return min(margin, max(1.0, left * fraction))


def _sanitize_utf8(text: str) -> str:
    """Replaces lone surrogates and strips NUL bytes so JSON/UTF-8 never fails."""
    cleaned = text.replace("\x00", "")
    return cleaned.encode("utf-8", errors="replace").decode("utf-8")


def _validate_nonempty_text(name: str, value: str) -> str:
    if not isinstance(value, str) or not value:
        raise TaskError(f"{name} must be a non-empty string")
    if "\x00" in value:
        raise TaskError(f"{name} must not contain NUL bytes")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise TaskError(f"{name} is not valid UTF-8: {exc}") from exc
    return value


class Session:
    """Active WebSocket session with a PLE task container."""

    def __init__(self, ws: Any, task_msg: dict[str, Any]) -> None:
        self._ws = ws
        self.protocol: int = int(task_msg.get("protocol", PROTOCOL_VERSION))
        self.session: str = str(task_msg.get("session", ""))
        self.instruction: str = str(task_msg.get("instruction", ""))
        self.workdir: str = str(task_msg.get("workdir", "/app"))
        self.limits: dict[str, Any] = dict(task_msg.get("limits") or {})
        self.mcp_servers: list[dict[str, Any]] = list(task_msg.get("mcp_servers") or [])
        self.final_message: str = ""

        self._started_at: float = time.monotonic()
        raw_timeout = self.limits.get("agent_timeout_sec")
        self._agent_timeout_sec: float | None = (
            float(raw_timeout) if raw_timeout is not None else None
        )
        self._exec_timeout_cap: int = int(
            self.limits.get("exec_timeout_sec") or EXEC_TIMEOUT_SEC
        )
        self._max_write_bytes: int = int(
            self.limits.get("max_write_bytes") or MAX_WRITE_BYTES
        )

        self._req_seq: int = 0
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._inflight_sem = asyncio.Semaphore(MAX_IN_FLIGHT)
        self._send_lock = asyncio.Lock()
        self._cancelled = False
        self._cancel_reason = ""
        self._closed = False

    def time_left(self) -> float | None:
        """Returns remaining task seconds, or None if untimed."""
        if self._agent_timeout_sec is None:
            return None
        elapsed = time.monotonic() - self._started_at
        return max(0.0, self._agent_timeout_sec - elapsed)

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
        rid = str(self._req_seq)
        if len(rid) > MAX_ID_CHARS:
            rid = rid[-MAX_ID_CHARS:]
        return rid

    async def _request(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self._cancelled:
            raise Cancelled(self._cancel_reason or "timeout")
        async with self._inflight_sem:
            if self._cancelled:
                raise Cancelled(self._cancel_reason or "timeout")
            rid = self._next_id()
            loop = asyncio.get_running_loop()
            fut: asyncio.Future[dict[str, Any]] = loop.create_future()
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
            if isinstance(rid, str) and rid in self._pending:
                fut = self._pending[rid]
                if not fut.done():
                    fut.set_result(msg)
            return None
        if kind == "cancel":
            reason = str(msg.get("reason") or "timeout")
            self._cancelled = True
            self._cancel_reason = reason
            for fut in list(self._pending.values()):
                if not fut.done():
                    fut.set_exception(Cancelled(reason))
            return reason
        return None

    def _abort_pending(self, exc: BaseException) -> None:
        self._closed = True
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.set_exception(exc)

    async def exec(self, command: str, timeout_sec: int = DEFAULT_EXEC_TIMEOUT_SEC) -> dict[str, Any]:
        """Runs `bash -c <command>` inside the task container starting in `workdir`."""
        cmd = _validate_nonempty_text("command", command)
        t = max(1, min(int(timeout_sec), self._exec_timeout_cap))
        res = await self._request({"type": "exec", "command": cmd, "timeout_sec": t})
        if res.get("ok") is False:
            raise TaskError(str(res.get("error") or "exec failed"))
        return {
            "exit_code": int(res.get("exit_code", 0)),
            "output": str(res.get("output") or ""),
            "truncated": bool(res.get("truncated", False)),
            "timed_out": bool(res.get("timed_out", False)),
        }

    async def read_file(self, path: str) -> bytes:
        """Reads a file from the task container (up to 10 MB) as raw bytes."""
        clean_path = _validate_nonempty_text("path", path)
        res = await self._request({"type": "read_file", "path": clean_path})
        if res.get("ok") is False:
            raise TaskError(str(res.get("error") or f"read_file failed: {clean_path}"))
        b64 = res.get("content_b64")
        if not isinstance(b64, str):
            raise TaskError(f"read_file missing content_b64 for {clean_path}")
        return base64.b64decode(b64)

    async def write_file(self, path: str, data: str | bytes, append: bool = False) -> int:
        """Writes `data` (`str` or `bytes`) to `path` in the task container, chunking > 10 MB."""
        clean_path = _validate_nonempty_text("path", path)
        if isinstance(data, str):
            try:
                raw = data.encode("utf-8")
            except UnicodeEncodeError as exc:
                raise ValueError(f"write_file content is not valid UTF-8: {exc}") from exc
        elif isinstance(data, (bytes, bytearray, memoryview)):
            raw = bytes(data)
        else:
            raise TypeError(f"write_file data must be str or bytes, got {type(data).__name__}")

        if not raw:
            res = await self._request(
                {
                    "type": "write_file",
                    "path": clean_path,
                    "content_b64": "",
                    "append": bool(append),
                }
            )
            if res.get("ok") is False:
                raise TaskError(str(res.get("error") or f"write_file failed: {clean_path}"))
            return 0

        # Keep base64 payload comfortably under both max_write_bytes (10 MB) and 16 MiB frame cap.
        chunk_limit = min(self._max_write_bytes, 7_500_000)
        written = 0
        offset = 0
        first = True
        while offset < len(raw):
            chunk = raw[offset : offset + chunk_limit]
            b64 = base64.b64encode(chunk).decode("ascii")
            res = await self._request(
                {
                    "type": "write_file",
                    "path": clean_path,
                    "content_b64": b64,
                    "append": bool(append) if first else True,
                }
            )
            if res.get("ok") is False:
                raise TaskError(str(res.get("error") or f"write_file failed: {clean_path}"))
            written += len(chunk)
            offset += len(chunk)
            first = False
        return written

    async def http(
        self,
        url: str,
        method: str = "GET",
        headers: dict[str, str] | None = None,
        body: str | bytes | None = None,
        timeout_sec: int = DEFAULT_EXEC_TIMEOUT_SEC,
    ) -> dict[str, Any]:
        """Sends an HTTP request from inside the task container to a declared MCP server."""
        clean_url = _validate_nonempty_text("url", url)
        req: dict[str, Any] = {
            "type": "http",
            "method": str(method or "GET").upper(),
            "url": clean_url,
            "timeout_sec": max(1, min(int(timeout_sec), self._exec_timeout_cap)),
        }
        if headers:
            req["headers"] = {str(k): str(v) for k, v in headers.items()}
        if body is not None:
            raw_body = body.encode("utf-8") if isinstance(body, str) else bytes(body)
            req["body_b64"] = base64.b64encode(raw_body).decode("ascii")
        res = await self._request(req)
        if res.get("ok") is False:
            raise TaskError(str(res.get("error") or f"http failed: {clean_url}"))
        resp_b64 = res.get("body_b64") or ""
        resp_bytes = base64.b64decode(resp_b64) if isinstance(resp_b64, str) and resp_b64 else b""
        return {
            "ok": True,
            "status": int(res.get("status", 0)),
            "headers": dict(res.get("headers") or {}),
            "body": resp_bytes,
            "body_b64": resp_b64,
            "truncated": bool(res.get("truncated", False)),
        }

    async def log(self, text: str) -> None:
        """Sends a one-way log line to the evaluator."""
        if self._closed:
            return
        safe_text = _sanitize_utf8(str(text))[:MAX_LOG_CHARS]
        try:
            await self._send_frame({"type": "log", "text": safe_text})
        except Exception:
            pass

    async def usage(
        self,
        model: str,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cache_read_tokens: int = 0,
    ) -> None:
        """Reports token usage for one model call."""
        if self._closed:
            return

        def _clamp(val: Any) -> int:
            try:
                num = int(val or 0)
            except (TypeError, ValueError):
                return 0
            if not math.isfinite(num):
                return 0
            return min(max(0, num), MAX_COUNT)

        payload = {
            "type": "usage",
            "model": _sanitize_utf8(str(model or ""))[:200],
            "input_tokens": _clamp(input_tokens),
            "output_tokens": _clamp(output_tokens),
            "cache_read_tokens": _clamp(cache_read_tokens),
        }
        try:
            await self._send_frame(payload)
        except Exception:
            pass


def _header_get(headers: dict[str, str], target: str) -> str | None:
    low = target.lower()
    for k, v in headers.items():
        if k.lower() == low:
            return v
    return None


def _parse_mcp_payload(headers: dict[str, str], body: bytes, req_id: int | None) -> Any:
    """Parses either JSON or SSE (`text/event-stream`) Streamable HTTP MCP responses."""
    if not body.strip():
        return None
    text = body.decode("utf-8", errors="replace")
    ctype = (_header_get(headers, "content-type") or "").lower()

    candidates: list[Any] = []
    if "text/event-stream" in ctype or text.lstrip().startswith(("event:", "data:", ":")):
        data_lines: list[str] = []
        for line in text.splitlines():
            if line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
            elif line.strip() == "" and data_lines:
                raw_event = "\n".join(data_lines).strip()
                data_lines.clear()
                if raw_event and raw_event != "[DONE]":
                    try:
                        candidates.append(json.loads(raw_event))
                    except ValueError:
                        pass
        if data_lines:
            raw_event = "\n".join(data_lines).strip()
            if raw_event and raw_event != "[DONE]":
                try:
                    candidates.append(json.loads(raw_event))
                except ValueError:
                    pass
    else:
        candidates.append(json.loads(text))

    # Flatten JSON-RPC batch arrays and match req_id if provided.
    flat: list[dict[str, Any]] = []
    for item in candidates:
        if isinstance(item, list):
            flat.extend(x for x in item if isinstance(x, dict))
        elif isinstance(item, dict):
            flat.append(item)

    if req_id is not None:
        for msg in flat:
            if msg.get("id") == req_id:
                return msg
    return flat[-1] if flat else None


class MCPClient:
    """Streamable HTTP client for task container MCP servers."""

    def __init__(
        self,
        session: Session,
        url: str,
        client: str = "lucas-ple-harness",
        version: str = "1.0.0",
    ) -> None:
        self.session = session
        self.url = url
        self.client = client
        self.version = version
        self.session_id: str | None = None
        self.protocol_version: str = "2025-06-18"
        self._rpc_id: int = 0
        self._initialized: bool = False

    def _next_rpc_id(self) -> int:
        self._rpc_id += 1
        return self._rpc_id

    async def _rpc(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        notification: bool = False,
        timeout_sec: int = 120,
    ) -> Any:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        if self.protocol_version and method != "initialize":
            headers["MCP-Protocol-Version"] = self.protocol_version

        body_obj: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        rid: int | None = None
        if not notification:
            rid = self._next_rpc_id()
            body_obj["id"] = rid
        if params is not None:
            body_obj["params"] = params

        resp = await self.session.http(
            self.url,
            method="POST",
            headers=headers,
            body=json.dumps(body_obj, ensure_ascii=False),
            timeout_sec=timeout_sec,
        )
        sid = _header_get(resp["headers"], "mcp-session-id")
        if sid:
            self.session_id = sid

        status = resp["status"]
        if status >= 400:
            snippet = resp["body"].decode("utf-8", errors="replace")[:400]
            raise TaskError(f"MCP {method} HTTP {status}: {snippet}")
        if notification or status in (202, 204):
            return None

        parsed = _parse_mcp_payload(resp["headers"], resp["body"], rid)
        if not isinstance(parsed, dict):
            raise TaskError(f"MCP {method} returned non-JSON-RPC payload")
        if "error" in parsed and parsed["error"] is not None:
            raise TaskError(f"MCP {method} error: {parsed['error']}")
        return parsed.get("result")

    async def initialize(self) -> dict[str, Any]:
        """Initializes the MCP session and sends `notifications/initialized`."""
        result = await self._rpc(
            "initialize",
            {
                "protocolVersion": self.protocol_version,
                "capabilities": {},
                "clientInfo": {"name": self.client, "version": self.version},
            },
        )
        if isinstance(result, dict) and isinstance(result.get("protocolVersion"), str):
            self.protocol_version = result["protocolVersion"]
        await self._rpc("notifications/initialized", notification=True)
        self._initialized = True
        return result if isinstance(result, dict) else {}

    async def list_tools(self) -> list[dict[str, Any]]:
        """Lists all tools exposed by this MCP server (following pagination cursors)."""
        if not self._initialized:
            await self.initialize()
        tools: list[dict[str, Any]] = []
        cursor: str | None = None
        for _ in range(50):
            params = {"cursor": cursor} if cursor else {}
            res = await self._rpc("tools/list", params)
            if not isinstance(res, dict):
                break
            batch = res.get("tools") or []
            if isinstance(batch, list):
                tools.extend(t for t in batch if isinstance(t, dict))
            cursor = res.get("nextCursor")
            if not cursor:
                break
        return tools

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        timeout_sec: int = 120,
    ) -> Any:
        """Invokes an MCP tool by name with JSON arguments."""
        if not self._initialized:
            await self.initialize()
        return await self._rpc(
            "tools/call",
            {"name": name, "arguments": arguments or {}},
            timeout_sec=timeout_sec,
        )


async def _serve_connection(ws: Any, solve: Callable[[Session], Awaitable[str]]) -> None:
    """Handles a single task WebSocket connection."""
    try:
        first_raw = await ws.recv()
    except ConnectionClosed:
        # `kit check` listen stage opens and immediately closes a connection.
        return
    if not isinstance(first_raw, str):
        return
    try:
        task_msg = json.loads(first_raw)
    except ValueError:
        return
    if not isinstance(task_msg, dict) or task_msg.get("type") != "task":
        return

    session = Session(ws, task_msg)
    solve_task = asyncio.create_task(_invoke_solve(solve, session))

    async def _reader() -> None:
        try:
            async for frame in ws:
                if isinstance(frame, str):
                    reason = session._handle_incoming(frame)
                    if reason is not None and not solve_task.done():
                        solve_task.cancel()
        except ConnectionClosed as exc:
            session._abort_pending(TaskError(f"WebSocket closed: {exc}"))
        except Exception as exc:  # pragma: no cover
            session._abort_pending(exc)

    reader_task = asyncio.create_task(_reader())
    done_sent = False
    try:
        final_msg = await solve_task
        if session.cancelled:
            msg = session.final_message or "Task cancelled at time limit; partial deliverables preserved."
            await session._send_frame({"type": "done", "final_message": _sanitize_utf8(msg)})
            done_sent = True
        else:
            msg = str(final_msg or session.final_message or "Completed.")
            await session._send_frame({"type": "done", "final_message": _sanitize_utf8(msg)})
            done_sent = True
    except (Cancelled, asyncio.CancelledError):
        if not done_sent:
            msg = session.final_message or "Task cancelled at time limit; partial deliverables preserved."
            try:
                await session._send_frame({"type": "done", "final_message": _sanitize_utf8(msg)})
                done_sent = True
            except Exception:
                pass
    except Exception as exc:
        traceback.print_exc(file=sys.stderr)
        if not done_sent:
            try:
                await session._send_frame(
                    {
                        "type": "error",
                        "message": _sanitize_utf8(f"{type(exc).__name__}: {exc}")[:4000],
                    }
                )
            except Exception:
                pass
    finally:
        session._closed = True
        if not reader_task.done():
            reader_task.cancel()
            try:
                await reader_task
            except (asyncio.CancelledError, Exception):
                pass


async def _invoke_solve(solve: Callable[[Session], Awaitable[str]], session: Session) -> str:
    res = solve(session)
    if inspect.isawaitable(res):
        return await res
    return str(res)


async def serve(
    solve: Callable[[Session], Awaitable[str]],
    host: str = "0.0.0.0",
    port: int | None = None,
    ready_event: asyncio.Event | None = None,
) -> None:
    """Starts the Serve Protocol v1 WebSocket server on `$PORT` forever."""
    bind_port = int(port if port is not None else os.environ.get("PORT", DEFAULT_PORT))
    async with websockets.serve(
        lambda ws: _serve_connection(ws, solve),
        host,
        bind_port,
        max_size=MAX_FRAME_BYTES,
        ping_interval=None,
    ):
        if ready_event is not None:
            ready_event.set()
        await asyncio.Future()


def run(solve: Callable[[Session], Awaitable[str]]) -> None:
    """Blocking entrypoint compatible with all PLE Python sample submissions."""
    asyncio.run(serve(solve))
