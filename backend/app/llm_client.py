"""
Every language-model call in the app goes through this one module.

- temperature 0, so the same input gives (nearly) the same output
- providers are tried in order, e.g. "llm_server,gemini": the fine-tuned Qwen on llama.cpp first,
  Gemini if that server is down
- answers are cached in Redis (LLM_CACHE_HOURS), so the same question is never paid for twice
- provider "fake" returns a fixed answer without any network call (automated tests)

The language model only writes text (summaries, answers). It never approves, rejects or pays.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from typing import Callable

import httpx

from .config import settings

log = logging.getLogger(__name__)


class LLMUnavailable(RuntimeError):
    pass


@dataclass
class LLMResult:
    text: str
    provider: str
    model: str
    cached: bool = False


def _cache():
    try:
        import redis
        client = redis.Redis.from_url(settings.redis_url, socket_connect_timeout=1, socket_timeout=1)
        client.ping()
        return client
    except Exception:
        return None


def _cache_key(provider: str, model: str, messages: list[dict], json_mode: bool) -> str:
    raw = json.dumps([provider, model, messages, json_mode], sort_keys=True, ensure_ascii=False)
    return "llm:" + hashlib.sha256(raw.encode()).hexdigest()


def _model_name(provider: str) -> str:
    return {"llm_server": settings.llm_server_model, "gemini": settings.gemini_model,
            "groq": settings.groq_model}.get(provider, provider)


def _call_llm_server(messages: list[dict], json_mode: bool, max_tokens: int) -> str:
    if not settings.llm_server_url:
        raise RuntimeError("LLM_SERVER_URL is not set")
    body = {"model": settings.llm_server_model, "messages": messages, "temperature": 0, "max_tokens": max_tokens}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    timeout = httpx.Timeout(180.0, connect=2.0)  # small CPU model: slow to write, but fail fast if it is down
    r = httpx.post(settings.llm_server_url.rstrip("/") + "/chat/completions", json=body, timeout=timeout)
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"]


def _call_gemini(messages: list[dict], json_mode: bool, max_tokens: int) -> str:
    if not settings.gemini_api_key:
        raise LLMUnavailable("GEMINI_API_KEY is not set")
    from google import genai
    from google.genai import types
    client = genai.Client(api_key=settings.gemini_api_key)
    system = "\n".join(m["content"] for m in messages if m["role"] == "system") or None
    contents = [types.Content(role="model" if m["role"] == "assistant" else "user", parts=[types.Part(text=m["content"])])
                for m in messages if m["role"] != "system"]
    config = types.GenerateContentConfig(system_instruction=system, temperature=0, max_output_tokens=max_tokens,
                                         response_mime_type="application/json" if json_mode else None)
    response = client.models.generate_content(model=settings.gemini_model, contents=contents, config=config)
    if not response.text:
        raise LLMUnavailable("Gemini returned no text")
    return response.text


def _call_groq(messages: list[dict], json_mode: bool, max_tokens: int) -> str:
    if not settings.groq_api_key:
        raise LLMUnavailable("GROQ_API_KEY is not set")
    from groq import Groq
    client = Groq(api_key=settings.groq_api_key, timeout=60)
    kwargs = {"response_format": {"type": "json_object"}} if json_mode else {}
    response = client.chat.completions.create(model=settings.groq_model, messages=messages, temperature=0,
                                              max_tokens=max_tokens, **kwargs)
    return response.choices[0].message.content


CALLERS = {"llm_server": _call_llm_server, "gemini": _call_gemini, "groq": _call_groq}


def chat(messages: list[dict], providers: list[str], *, json_mode: bool = False, max_tokens: int = 800,
         fake: Callable[[list[dict]], str] | None = None, validate: Callable[[str], bool] | None = None) -> LLMResult:
    """Tries each provider in order and returns the first answer that passes `validate`."""
    errors = []
    cache = None
    for provider in providers:
        if provider == "template":
            continue  # handled by the caller (no LLM at all)
        if provider == "fake":
            text = fake(messages) if fake else "This is a fake answer for tests."
            return LLMResult(text, "fake", "fake")
        if provider not in CALLERS:
            errors.append(f"{provider}: unknown provider")
            continue
        model = _model_name(provider)
        key = _cache_key(provider, model, messages, json_mode)
        if settings.llm_cache_hours > 0:
            cache = cache or _cache()
            if cache is not None:
                hit = cache.get(key)
                if hit:
                    return LLMResult(hit.decode(), provider, model, cached=True)
        try:
            text = CALLERS[provider](messages, json_mode, max_tokens)
        except Exception as e:  # network down, quota, bad key: try the next provider
            errors.append(f"{provider}: {type(e).__name__}: {str(e)[:200]}")
            log.warning("LLM provider %s failed: %s", provider, e)
            continue
        if validate is not None and not validate(text):
            errors.append(f"{provider}: answer did not have the required format")
            continue
        if cache is not None and settings.llm_cache_hours > 0:
            cache.setex(key, settings.llm_cache_hours * 3600, text)
        return LLMResult(text, provider, model)
    raise LLMUnavailable("; ".join(errors) or "no LLM provider configured")


def parse_json(text: str) -> dict | None:
    """Models sometimes wrap JSON in ```json fences or add a sentence: take the outermost {...}."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        value = json.loads(text[start:end + 1])
        return value if isinstance(value, dict) else None
    except json.JSONDecodeError:
        return None
