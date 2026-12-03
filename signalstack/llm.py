"""LLM client with provider fallback, JSON parsing, response caching and call logging.

Groq and Gemini both expose OpenAI-compatible endpoints, so one SDK covers both.
If a provider hits a rate limit or errors, the next provider in LLM_PROVIDERS is tried.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass
from typing import Any, Iterator, Optional

from openai import OpenAI

from .config import settings
from .db import LLMCall, get_session


@dataclass
class Provider:
    name: str
    base_url: str
    api_key: str
    model: str
    fast_model: str


def _providers() -> list[Provider]:
    available = {
        "groq": Provider(
            "groq", "https://api.groq.com/openai/v1", settings.groq_api_key, settings.groq_model, settings.groq_fast_model
        ),
        "gemini": Provider(
            "gemini",
            "https://generativelanguage.googleapis.com/v1beta/openai/",
            settings.gemini_api_key,
            settings.gemini_model,
            settings.gemini_fast_model,
        ),
    }
    return [available[p] for p in settings.llm_providers if p in available and available[p].api_key]


class LLMError(RuntimeError):
    pass


# When a configured model is retired (404) or overloaded (5xx), fall back to other live models of the same provider.
_PREFS = {
    ("groq", False): ["gpt-oss-120b", "llama-3.3-70b", "kimi-k2", "llama-4-maverick", "qwen3", "llama-4-scout", "70b"],
    ("groq", True): ["gpt-oss-20b", "llama-3.1-8b-instant", "llama-4-scout", "qwen3", "8b", "instant"],
}
_SKIP = ("tts", "live", "image", "audio", "transcribe", "embedding", "vision", "guard", "whisper", "robotics",
         "omni", "veo", "lyria", "imagen", "learnlm", "aqa", "computer-use", "deep-research", "safeguard", "orpheus",
         "banana", "genie", "antigravity", "customtools", "allam")
_model_lists: dict[str, list[str]] = {}
_working: dict[tuple[str, bool], str] = {}  # last model that answered, tried first next time


def list_models(provider: Provider) -> list[str]:
    if provider.name not in _model_lists:
        client = OpenAI(api_key=provider.api_key, base_url=provider.base_url, max_retries=0, timeout=30)
        ids = [m.id.split("/", 1)[1] if m.id.startswith("models/") else m.id for m in client.models.list()]
        _model_lists[provider.name] = sorted({i for i in ids if not any(k in i.lower() for k in _SKIP)})
    return _model_lists[provider.name]


def _version_key(model_id: str) -> tuple:
    nums = [int(n) for n in re.findall(r"\d+", model_id)[:2]]
    return tuple(nums) + ((0,) * (2 - len(nums)))


def ranked_models(provider: Provider, fast: bool) -> list[str]:
    """Live models for this provider, best first."""
    try:
        available = list_models(provider)
    except Exception:
        return []
    if provider.name == "gemini":
        alias = "gemini-flash-lite-latest" if fast else "gemini-flash-latest"
        stable = [m for m in available if m.startswith("gemini-") and "flash" in m and "preview" not in m
                  and "latest" not in m and (("lite" in m) == fast)]
        ranked = ([alias] if alias in available else []) + sorted(stable, key=_version_key, reverse=True)
    else:
        ranked = [m for pat in _PREFS[(provider.name, fast)] for m in available if pat in m.lower()]
    return list(dict.fromkeys(ranked))


def resolve_model(provider: Provider, fast: bool) -> str | None:
    ranked = ranked_models(provider, fast)
    return ranked[0] if ranked else None


_exhausted: dict[tuple[str, str], float] = {}  # (provider, model) -> time its daily quota ran out
EXHAUSTED_TTL = 3600  # re-try an exhausted model after an hour (quotas are rolling windows)


def _usable(provider: Provider, model: str) -> bool:
    t = _exhausted.get((provider.name, model))
    return t is None or time.time() - t > EXHAUSTED_TTL


def _candidates(provider: Provider, fast: bool) -> Iterator[str]:
    """Free-tier quotas are per model, so when one model's daily quota is gone the others are still usable.
    Order: last working model, configured model, ranked alternatives, then (for main calls) the fast model."""
    configured = provider.fast_model if fast else provider.model
    yielded = set()
    pool = [_working.get((provider.name, fast)), configured]
    if not fast:
        pool_tail = [provider.fast_model]
    else:
        pool_tail = []
    for m in pool:
        if m and m not in yielded and _usable(provider, m):
            yielded.add(m)
            yield m
    try:
        ranked = ranked_models(provider, fast)[:3]  # only listed if the first choices fail
    except Exception:
        ranked = []
    for m in ranked + pool_tail:
        if m and m not in yielded and _usable(provider, m):
            yielded.add(m)
            yield m


_WAIT_RE = re.compile(r"(?:try again|retry) in (?:(\d+)m)?([\d.]+)(ms|s)", re.I)


def _retry_after(msg: str) -> float | None:
    m = _WAIT_RE.search(msg)
    if not m:
        return None
    minutes = int(m.group(1) or 0)
    value = float(m.group(2)) / (1000 if m.group(3).lower() == "ms" else 1)
    return minutes * 60 + value


def _hash(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()


def extract_json(text: str) -> Any:
    """Parse JSON from a model reply, tolerating code fences and leading/trailing prose."""
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if fenced:
        text = fenced.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    starts = [i for i in (text.find("{"), text.find("[")) if i != -1]
    if not starts:
        raise ValueError("No JSON found in model output")
    start = min(starts)
    closer = "}" if text[start] == "{" else "]"
    end = text.rfind(closer)
    if end <= start:
        raise ValueError("Unterminated JSON in model output")
    return json.loads(text[start : end + 1])


def _cached(prompt_hash: str) -> Optional[str]:
    with get_session() as s:
        row = (
            s.query(LLMCall)
            .filter(LLMCall.prompt_hash == prompt_hash, LLMCall.ok.is_(True))
            .order_by(LLMCall.id.desc())
            .first()
        )
        return row.response if row else None


def _log(**kwargs: Any) -> None:
    with get_session() as s:
        s.add(LLMCall(**kwargs))


def complete(
    prompt: str,
    *,
    system: str = "You are a precise business intelligence analyst.",
    purpose: str = "general",
    fast: bool = False,
    temperature: float = 0.2,
    max_tokens: int = 2000,
    json_mode: bool = False,
    use_cache: bool = True,
) -> str:
    providers = _providers()
    if not providers:
        raise LLMError("No LLM provider configured. Set GROQ_API_KEY and/or GEMINI_API_KEY in .env")

    prompt_hash = _hash(system, prompt, str(fast), str(json_mode))
    if use_cache:
        hit = _cached(prompt_hash)
        if hit is not None:
            return hit

    errors = []
    for provider in providers:
        client = OpenAI(api_key=provider.api_key, base_url=provider.base_url, max_retries=0, timeout=120)
        provider_exhausted = False
        for model in _candidates(provider, fast):
            if provider_exhausted:
                break
            use_json, use_reasoning = json_mode, True
            for attempt in range(6):
                started = time.time()
                try:
                    kwargs: dict[str, Any] = dict(
                        model=model,
                        messages=[{"role": "system", "content": system}, {"role": "user", "content": prompt}],
                        temperature=temperature,
                        max_tokens=max_tokens,
                    )
                    if use_json:
                        kwargs["response_format"] = {"type": "json_object"}
                    if use_reasoning:
                        kwargs["reasoning_effort"] = "low"  # thinking models: fewer tokens, faster, fits free TPM
                    resp = client.chat.completions.create(**kwargs)
                    text = resp.choices[0].message.content or ""
                    if not text.strip():
                        raise LLMError("empty response")
                    usage = getattr(resp, "usage", None)
                    _log(purpose=purpose, provider=provider.name, model=model, prompt_hash=prompt_hash, response=text,
                         ok=True, prompt_tokens=getattr(usage, "prompt_tokens", None),
                         completion_tokens=getattr(usage, "completion_tokens", None),
                         latency_ms=int((time.time() - started) * 1000))
                    _working[(provider.name, fast)] = model
                    return text
                except Exception as exc:
                    msg = f"{type(exc).__name__}: {exc}"
                    _log(purpose=purpose, provider=provider.name, model=model, prompt_hash=prompt_hash, ok=False,
                         error=msg[:2000], latency_ms=int((time.time() - started) * 1000))
                    errors.append(f"{provider.name}/{model}: {msg[:220]}")
                    low = msg.lower()
                    if use_reasoning and "reasoning" in low and ("400" in msg or "unsupported" in low or "invalid" in low):
                        use_reasoning = False
                        continue
                    if use_json and "response_format" in low:
                        use_json = False  # rely on prompt + parser
                        continue
                    if "429" in msg or "rate limit" in low or "resource_exhausted" in low or "quota" in low:
                        per_day = any(k in low for k in ("per day", "perday", "tokens per day", "requests per day", "tpd", "rpd",
                                                         "limit: 0", "limit 0"))
                        wait = _retry_after(msg)
                        if per_day:
                            _exhausted[(provider.name, model)] = time.time()  # this model's daily quota is gone
                            break  # next model of the same provider (quotas are per model), then next provider
                        if wait is not None and wait > 90:
                            break  # long wait on this model: try another model instead
                        time.sleep(min((wait or 10 * (attempt + 1)) + 1.5, 70))
                        continue
                    if any(code in msg for code in ("500", "502", "503", "504")) or "timeout" in low or "overloaded" in low:
                        if attempt < 2:
                            time.sleep(5 * (attempt + 1))
                            continue
                        break  # try the next model
                    break  # 404 / bad request / other: next model
    raise LLMError("All LLM providers failed:\n" + "\n".join(errors[-8:]))


def complete_json(prompt: str, *, purpose: str = "general", fast: bool = False, **kwargs: Any) -> Any:
    """Ask for JSON and parse it; on a parse failure, ask the model once to repair its output."""
    instruction = "\n\nReturn ONLY valid JSON. No markdown, no commentary."
    raw = complete(prompt + instruction, purpose=purpose, fast=fast, json_mode=True, **kwargs)
    try:
        return extract_json(raw)
    except (ValueError, json.JSONDecodeError):
        repaired = complete(
            "Fix this into valid JSON with the same content. Return only the JSON.\n\n" + raw[:12000],
            purpose=purpose + ":json_repair",
            fast=True,
            json_mode=True,
            use_cache=False,
        )
        return extract_json(repaired)
