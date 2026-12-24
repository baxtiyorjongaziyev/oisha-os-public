"""Loopback-only OpenAI-compatible fallback. No caller-selected upstream or forwarded auth."""
import asyncio
import json
import os
import secrets
import time
from collections import deque

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse

from src.services.utils.ai_control import controlled
from src.services.utils.free_ai_router import FreeAIProviderRouter, _text
from src.services.utils.groq_body import resolve_model

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
ROLES = ("amina", "mrjon", "oisha")
recent = {r: deque() for r in ROLES}
slots = asyncio.Semaphore(3)


def authorize(header):
    for role in ROLES:
        key = os.getenv("FLEET_" + role.upper(), "")
        if key and secrets.compare_digest(header.encode(), ("Bearer " + key).encode()):
            return role
    raise HTTPException(401)


def admit(role):
    now = time.monotonic()
    window = recent[role]
    while window and window[0] <= now - 60:
        window.popleft()
    if len(window) >= 15:
        raise HTTPException(429, headers={"Retry-After": "60"})
    window.append(now)


def targets():
    router = FreeAIProviderRouter()
    for provider in ("groq", "gemini", "cerebras", "openrouter"):
        if not router.available(provider):
            continue
        if provider == "groq":
            yield ("https://api.groq.com/openai/v1/chat/completions",
                   resolve_model(router.settings.GROQ_TEXT_MODEL), _text(router.settings.GROQ_API_KEY))
        else:
            spec = router._OPENAI_COMPATIBLE[provider]
            model = getattr(router.settings, spec["model"])
            if provider == "openrouter" and not model.endswith(":free"):
                continue
            yield spec["url"], model, _text(getattr(router.settings, spec["key"]))


async def generate(role, body, task="chat"):
    allowed = ("messages", "temperature", "tools", "tool_choice", "response_format")
    options = {k: body[k] for k in allowed if k in body}
    limit = body.get("max_completion_tokens") or body.get("max_tokens") or 2048
    if not isinstance(limit, int) or limit < 1 or not isinstance(options.get("messages"), list):
        raise HTTPException(400)
    async with httpx.AsyncClient(timeout=18, trust_env=False) as client:
        for url, model, key in targets():
            payload = dict(options, model=model, max_tokens=min(limit, 8192), stream=False)
            if "gpt-oss" in model:
                payload["reasoning_effort"] = "low"
            try:
                response = await controlled(client.post, url, role=role, task=task,
                                            headers={"Authorization": "Bearer " + key}, json=payload)
                if response.status_code != 200:
                    continue
                data = response.json()
                message = data["choices"][0]["message"]
                if message.get("content") or message.get("tool_calls"):
                    return data
            except (httpx.HTTPError, ValueError, KeyError, AttributeError, TypeError, IndexError):
                continue
    raise HTTPException(503, "No available model", headers={"Retry-After": "30"})


def chunks(data):
    base = {k: data.get(k) for k in ("id", "created", "model")}
    base["object"] = "chat.completion.chunk"
    choice = data["choices"][0]
    msg = choice["message"]
    delta = {"role": "assistant", "content": msg.get("content")}
    if msg.get("tool_calls"):
        delta["tool_calls"] = [dict(t, index=i) for i, t in enumerate(msg["tool_calls"])]
    for part, reason in [(delta, None), ({}, choice.get("finish_reason") or "stop")]:
        frame = dict(base, choices=[dict(index=0, delta=part, finish_reason=reason)])
        if reason and "usage" in data:
            frame["usage"] = data["usage"]
        yield "data: " + json.dumps(frame) + "\n\n"
    yield "data: [DONE]\n\n"


@app.post("/v1/chat/completions")
async def chat(request: Request):
    role = authorize(request.headers.get("authorization", ""))
    admit(role)
    buf = bytearray()
    async for block in request.stream():
        if len(buf) + len(block) > 2_000_000:
            raise HTTPException(413)
        buf.extend(block)
    try:
        body = json.loads(buf)
    except ValueError as exc:
        raise HTTPException(400) from exc
    if not isinstance(body, dict):
        raise HTTPException(400)
    try:
        async with slots:
            data = await asyncio.wait_for(generate(role, body), timeout=55)
    except asyncio.TimeoutError as exc:
        raise HTTPException(504) from exc
    if body.get("stream"):
        return StreamingResponse(chunks(data), media_type="text/event-stream")
    return data
