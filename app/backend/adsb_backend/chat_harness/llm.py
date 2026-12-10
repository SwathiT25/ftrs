"""Shared async LLM client for the ADS-B chat harness (one reused httpx client, no import-time config).

Same sglang endpoint as ``main_v3._get_llm_base``: ``LLM_BASE``/``LLM_BASE_URL`` (``/v1`` appended when
missing), model ``LLM_MODEL``. The repo's other JSON callers use ``response_format={"type":"json_object"}``
(``RAG_SGLANG_JSON_SCHEMA_ENABLED`` gates ``json_schema`` mode and is off by default), so this client does the
same and puts the schema in the prompt, then parses strictly. Reasoning is disabled via
``chat_template_kwargs.enable_thinking=false`` and any ``<think>`` block is stripped defensively.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from typing import Any, Optional

import httpx

log = logging.getLogger("adsb.chat_harness.llm")
_DEFAULT_BASE = "http://10.10.180.241:30004/v1"
_RETRY_PHRASE = "model output must contain either output text or tool calls"  # sglang --sleep-on-idle wakeup
_THINK = re.compile(r"<think>.*?</think>", re.S | re.I)
_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.I)

_client: Optional[httpx.AsyncClient] = None


class LLMUnavailable(Exception):
    """Timeout, HTTP error, empty output or unparseable/invalid JSON."""


def _base() -> str:
    base = (os.getenv("LLM_BASE") or os.getenv("LLM_BASE_URL") or _DEFAULT_BASE).rstrip("/")
    return base if base.endswith("/v1") else f"{base}/v1"


def _model() -> str:
    return os.getenv("LLM_MODEL", "gemma-4-26b-a4b-it")


def _get_client() -> httpx.AsyncClient:
    global _client
    if _client is None or _client.is_closed:
        _client = httpx.AsyncClient(limits=httpx.Limits(max_connections=8, max_keepalive_connections=4))
    return _client


async def aclose() -> None:
    global _client
    if _client is not None and not _client.is_closed:
        await _client.aclose()
    _client = None


def strip_think(text: str) -> str:
    text = _THINK.sub("", text or "")
    if "</think>" in text:  # opening tag eaten by the chat template
        text = text.split("</think>", 1)[1]
    return text.strip()


async def _chat(payload: dict, timeout: float) -> str:
    client = _get_client()
    url = f"{_base()}/chat/completions"
    last = "unknown"
    for attempt in (1, 2):
        try:
            resp = await asyncio.wait_for(client.post(url, json=payload, timeout=timeout), timeout=timeout + 0.5)
        except (asyncio.TimeoutError, httpx.TimeoutException):
            raise LLMUnavailable("timeout") from None
        except httpx.HTTPError as exc:
            raise LLMUnavailable(f"http_error:{type(exc).__name__}") from None
        if resp.status_code == 200:
            try:
                content = resp.json()["choices"][0]["message"]["content"]
            except (ValueError, KeyError, IndexError, TypeError):
                raise LLMUnavailable("bad_response") from None
            if not isinstance(content, str) or not content.strip():
                raise LLMUnavailable("empty_output")
            return content
        last = f"status_{resp.status_code}"
        if attempt == 1 and _RETRY_PHRASE in resp.text:
            await asyncio.sleep(1.0)
            continue
        break
    raise LLMUnavailable(last)


def _payload(messages: list[dict], max_tokens: int, temperature: float) -> dict:
    return {
        "model": _model(),
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "chat_template_kwargs": {"enable_thinking": False},
    }


_TYPES = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "array": list, "object": dict}


def _check(value: Any, schema: dict, path: str = "$") -> None:
    """Minimal JSON-schema subset: type, enum, required, properties, items."""
    t = schema.get("type")
    if t is not None:
        types = t if isinstance(t, list) else [t]
        ok = False
        for one in types:
            if one == "null":
                ok = ok or value is None
            elif one in _TYPES and isinstance(value, _TYPES[one]) and not (one in ("integer", "number") and isinstance(value, bool)):
                ok = True
        if not ok:
            raise LLMUnavailable(f"schema_type:{path}")
    if "enum" in schema and value not in schema["enum"]:
        raise LLMUnavailable(f"schema_enum:{path}")
    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                raise LLMUnavailable(f"schema_required:{path}.{key}")
        for key, sub in (schema.get("properties") or {}).items():
            if key in value:
                _check(value[key], sub, f"{path}.{key}")
    elif isinstance(value, list) and isinstance(schema.get("items"), dict):
        for i, item in enumerate(value):
            _check(item, schema["items"], f"{path}[{i}]")


def parse_json_object(text: str) -> dict:
    text = _FENCE.sub("", strip_think(text)).strip()
    try:
        obj = json.loads(text)
    except ValueError:
        start = text.find("{")
        if start < 0:
            raise LLMUnavailable("json_parse") from None
        try:
            obj, _ = json.JSONDecoder().raw_decode(text[start:])
        except ValueError:
            raise LLMUnavailable("json_parse") from None
    if not isinstance(obj, dict):
        raise LLMUnavailable("json_not_object")
    return obj


async def complete_json(messages: list[dict], schema: dict, *, max_tokens: int = 800, timeout: float = 8.0) -> dict:
    """One temperature-0 call returning a dict that satisfies ``schema`` (subset check) or LLMUnavailable."""
    msgs = [dict(m) for m in messages]
    instruction = "Reply with ONE JSON object only (no prose, no code fences) matching this JSON schema:\n" + json.dumps(schema, separators=(",", ":"))
    if msgs and msgs[0].get("role") == "system":
        msgs[0]["content"] = f"{msgs[0]['content']}\n\n{instruction}"
    else:
        msgs.insert(0, {"role": "system", "content": instruction})
    payload = _payload(msgs, max_tokens, 0.0)
    if os.getenv("RAG_SGLANG_JSON_SCHEMA_ENABLED", "").strip().lower() in ("1", "true", "yes", "on"):
        payload["response_format"] = {"type": "json_schema", "json_schema": {"name": "reply", "schema": schema, "strict": True}}
    else:
        payload["response_format"] = {"type": "json_object"}
    obj = parse_json_object(await _chat(payload, timeout))
    _check(obj, schema)
    return obj


async def complete_text(messages: list[dict], *, max_tokens: int = 900, timeout: float = 15.0) -> str:
    text = strip_think(await _chat(_payload(messages, max_tokens, 0.2), timeout))
    if not text:
        raise LLMUnavailable("empty_output")
    return text
