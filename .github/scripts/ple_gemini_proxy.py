"""Local OpenAI-compatible Gemini AI Studio proxy for Harbor PLE evaluation."""

from __future__ import annotations

import asyncio
import json
import os
import random
import time

import aiohttp
from aiohttp import web

GEMINI_KEY = os.environ["GEMINI_API_KEY"].strip()
UPSTREAM = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
HARNESS_MODELS = [
    "gemini-3-flash-preview",
    "gemini-2.5-flash",
    "gemini-3.1-flash-lite",
]
JUDGE_MODELS = [
    "gemini-3-flash-preview",
    "gemini-2.5-flash",
    "gemini-3.1-flash-lite",
]
SKIP_SIG = {"google": {"thought_signature": "skip_thought_signature_validator"}}


def clean_messages(msgs, force_skip_sig: bool = False):
    out = []
    for m in msgs or []:
        if not isinstance(m, dict):
            continue
        nm = {
            k: v
            for k, v in m.items()
            if k not in ("cache_control", "reasoning_content", "thinking_blocks")
        }
        c = nm.get("content")
        if isinstance(c, list):
            new_blocks = []
            all_text = True
            texts = []
            for b in c:
                if isinstance(b, dict):
                    nb = {k: v for k, v in b.items() if k != "cache_control"}
                    if nb.get("type") == "text":
                        texts.append(str(nb.get("text") or ""))
                    else:
                        all_text = False
                    new_blocks.append(nb)
                else:
                    all_text = False
                    new_blocks.append(b)
            nm["content"] = "\n".join(texts) if all_text else new_blocks
        if "tool_calls" in nm:
            raw_tcs = nm.get("tool_calls") or []
            if raw_tcs:
                fixed_tcs = []
                for tc in raw_tcs:
                    if not isinstance(tc, dict):
                        continue
                    ntc = dict(tc)
                    sig = (((ntc.get("extra_content") or {}).get("google") or {}).get("thought_signature"))
                    if force_skip_sig or not sig:
                        ntc["extra_content"] = dict(SKIP_SIG)
                    fixed_tcs.append(ntc)
                if fixed_tcs:
                    nm["tool_calls"] = fixed_tcs
                else:
                    nm.pop("tool_calls", None)
            else:
                nm.pop("tool_calls", None)
        out.append(nm)
    return out


def build_payload(body, target_model: str, is_judge: bool, force_skip_sig: bool = False):
    payload = {
        "model": target_model,
        "messages": clean_messages(body.get("messages"), force_skip_sig=force_skip_sig),
        "stream": bool(body.get("stream", False)),
    }
    if target_model.startswith(("gemini-3", "gemini-4")):
        payload["reasoning_effort"] = "low" if is_judge else "medium"
    max_tok = body.get("max_completion_tokens") or body.get("max_tokens")
    if isinstance(max_tok, int) and max_tok > 0:
        payload["max_tokens"] = min(max_tok, 65536)
    if isinstance(body.get("tools"), list) and body["tools"]:
        payload["tools"] = body["tools"]
        if body.get("tool_choice") in ("auto", "none"):
            payload["tool_choice"] = body["tool_choice"]
    return payload


async def handle_health(_request):
    return web.json_response({"status": "ok"})


async def handle_models(_request):
    return web.json_response({
        "object": "list",
        "data": [
            {"id": "claude-opus-5-5", "object": "model"},
            {"id": "claude-opus-5-5-judge", "object": "model"},
        ],
    })


async def handle_chat(request):
    body = await request.json()
    req_model = str(body.get("model") or "")
    is_judge = req_model.endswith("-judge")
    models = JUDGE_MODELS if is_judge else HARNESS_MODELS
    stream = bool(body.get("stream", False))
    headers = {
        "Authorization": f"Bearer {GEMINI_KEY}",
        "Content-Type": "application/json",
    }
    timeout = aiohttp.ClientTimeout(total=600, sock_connect=30, sock_read=300)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        last_status = 502
        last_text = "Upstream failed"
        force_skip_sig = False
        for attempt in range(18):
            target = models[attempt % len(models)]
            payload = build_payload(body, target, is_judge, force_skip_sig=force_skip_sig)
            try:
                async with session.post(UPSTREAM, json=payload, headers=headers) as resp:
                    print(
                        f"[{time.strftime('%H:%M:%S')}] attempt={attempt} model={target} judge={is_judge} status={resp.status}",
                        flush=True,
                    )
                    if resp.status == 200:
                        if not stream:
                            data = await resp.read()
                            return web.Response(body=data, status=200, content_type="application/json")
                        out = web.StreamResponse(status=200, headers={"Content-Type": "text/event-stream"})
                        await out.prepare(request)
                        async for chunk in resp.content.iter_any():
                            if chunk:
                                await out.write(chunk)
                        await out.write_eof()
                        return out
                    last_status = resp.status
                    last_text = await resp.text()
                    if resp.status == 400 and "thought_signature" in last_text and not force_skip_sig:
                        force_skip_sig = True
                        continue
                    if resp.status in (404, 408, 429, 500, 502, 503, 504):
                        ra = resp.headers.get("Retry-After")
                        try:
                            delay = (
                                max(1.0, min(65.0, float(ra)))
                                if ra
                                else min(65.0, 4.0 * (1.45 ** min(attempt, 6)) + random.uniform(0.5, 3.5))
                            )
                        except ValueError:
                            delay = min(65.0, 4.0 * (1.45 ** min(attempt, 6)) + random.uniform(0.5, 3.5))
                        await asyncio.sleep(delay)
                        continue
                    return web.Response(text=last_text, status=resp.status, content_type="application/json")
            except Exception as exc:
                last_text = str(exc)
                print(
                    f"[{time.strftime('%H:%M:%S')}] attempt={attempt} model={target} exc={type(exc).__name__}",
                    flush=True,
                )
                await asyncio.sleep(min(30.0, 2.0 * (attempt + 1)))
        return web.Response(text=last_text, status=last_status, content_type="text/plain")


if __name__ == "__main__":
    app = web.Application(client_max_size=32 * 1024 * 1024)
    app.router.add_get("/health", handle_health)
    app.router.add_get("/models", handle_models)
    app.router.add_get("/v1/models", handle_models)
    app.router.add_post("/chat/completions", handle_chat)
    app.router.add_post("/v1/chat/completions", handle_chat)
    web.run_app(app, host="0.0.0.0", port=4000, print=None)
