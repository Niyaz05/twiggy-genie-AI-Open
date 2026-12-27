"""OpenAI-compatible LLM client with retry/backoff, fallback model, and reasoning stripping."""

from __future__ import annotations

import asyncio
import random
import re
import time
from dataclasses import dataclass, field
from typing import Any

from openai import (
    APIConnectionError,
    APIError,
    APITimeoutError,
    AsyncOpenAI,
    AuthenticationError,
    InternalServerError,
    PermissionDeniedError,
    RateLimitError,
)

from app import config

_THOUGHT_PATTERNS = [
    re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE),
    re.compile(r"<thought>.*?</thought>", re.DOTALL | re.IGNORECASE),
    re.compile(r"<\|channel>thought.*?<channel\|>", re.DOTALL | re.IGNORECASE),
    re.compile(r"```(?:thinking|thought)\s.*?```", re.DOTALL | re.IGNORECASE),
]


def strip_reasoning(text: str | None) -> str:
    """Remove any chain-of-thought/reasoning blocks so users never see model reasoning."""
    if not text:
        return ""
    cleaned = text
    for pat in _THOUGHT_PATTERNS:
        cleaned = pat.sub("", cleaned)
    # Remove an unclosed trailing <think>/<thought> tag if generation truncated mid-thought
    for open_tag in ("<think>", "<thought>", "<|channel>thought"):
        idx = cleaned.lower().find(open_tag)
        if idx != -1:
            cleaned = cleaned[:idx]
    return cleaned.strip()


@dataclass
class EndpointConfig:
    base_url: str
    api_key: str
    model: str


@dataclass
class ToolCallData:
    id: str
    name: str
    arguments_json: str


@dataclass
class LLMResponse:
    content: str
    tool_calls: list[ToolCallData] = field(default_factory=list)
    model_used: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: float = 0.0
    used_fallback: bool = False


class LLMUnavailableError(Exception):
    """Raised when primary (and optional fallback) LLM endpoints fail."""

    def __init__(self, message: str, is_rate_limit: bool = False) -> None:
        super().__init__(message)
        self.message = message
        self.is_rate_limit = is_rate_limit


def get_endpoints() -> list[EndpointConfig]:
    endpoints = [
        EndpointConfig(
            base_url=config.LLM_BASE_URL,
            api_key=config.LLM_API_KEY,
            model=config.LLM_MODEL,
        )
    ]
    if config.FALLBACK_BASE_URL and config.FALLBACK_MODEL:
        endpoints.append(
            EndpointConfig(
                base_url=config.FALLBACK_BASE_URL,
                api_key=config.FALLBACK_API_KEY,
                model=config.FALLBACK_MODEL,
            )
        )
    return endpoints


def estimate_cost_usd(prompt_tokens: int, completion_tokens: int) -> float:
    in_cost = (prompt_tokens / 1_000_000.0) * config.LLM_INPUT_COST_PER_1M
    out_cost = (completion_tokens / 1_000_000.0) * config.LLM_OUTPUT_COST_PER_1M
    return round(in_cost + out_cost, 6)


def _is_retryable(exc: Exception) -> bool:
    if isinstance(exc, (RateLimitError, APITimeoutError, APIConnectionError, InternalServerError)):
        return True
    if isinstance(exc, APIError):
        status = getattr(exc, "status_code", None)
        return status in {408, 429, 500, 502, 503, 504}
    return False


async def chat_completion(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    *,
    temperature: float = 0.2,
    max_retries: int = 3,
    timeout: float = 60.0,
) -> LLMResponse:
    """Call primary OpenAI-compatible model with backoff retry and optional fallback."""
    endpoints = get_endpoints()
    last_error: Exception | None = None
    saw_rate_limit = False
    saw_missing_key = False
    saw_auth_error = False

    for idx, ep in enumerate(endpoints):
        used_fallback = idx > 0
        is_gemini_url = "generativelanguage.googleapis.com" in ep.base_url.lower()
        if is_gemini_url and not ep.api_key:
            saw_missing_key = True
            continue
        client = AsyncOpenAI(
            base_url=ep.base_url,
            api_key=ep.api_key or "not-needed",
            timeout=timeout,
            max_retries=0,  # we manage retry + backoff + fallback explicitly
        )
        for attempt in range(max_retries):
            t0 = time.perf_counter()
            try:
                kwargs: dict[str, Any] = {
                    "model": ep.model,
                    "messages": messages,
                    "temperature": temperature,
                }
                if tools:
                    kwargs["tools"] = tools
                    kwargs["tool_choice"] = "auto"

                resp = await client.chat.completions.create(**kwargs)
                latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)

                choice = resp.choices[0].message
                # Strictly strip any reasoning text; ignore choice.reasoning_content
                clean_content = strip_reasoning(choice.content)

                tool_calls: list[ToolCallData] = []
                if choice.tool_calls:
                    for tc in choice.tool_calls:
                        fn = getattr(tc, "function", None)
                        if fn is not None:
                            tool_calls.append(
                                ToolCallData(
                                    id=tc.id or f"call_{len(tool_calls)+1}",
                                    name=fn.name,
                                    arguments_json=fn.arguments or "{}",
                                )
                            )

                usage = getattr(resp, "usage", None)
                prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
                completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)

                return LLMResponse(
                    content=clean_content,
                    tool_calls=tool_calls,
                    model_used=ep.model,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    latency_ms=latency_ms,
                    used_fallback=used_fallback,
                )
            except Exception as exc:
                last_error = exc
                status = getattr(exc, "status_code", None)
                if isinstance(exc, (AuthenticationError, PermissionDeniedError)) or status in {401, 403}:
                    saw_auth_error = True
                    break
                if isinstance(exc, RateLimitError) or status == 429:
                    saw_rate_limit = True
                if attempt < max_retries - 1 and _is_retryable(exc):
                    delay = min(15.0, (1.5 ** (attempt + 1)) + random.uniform(0.2, 0.8))
                    if saw_rate_limit:
                        delay = min(20.0, delay * 2.0)
                    await asyncio.sleep(delay)
                    continue
                break

    if saw_missing_key and last_error is None:
        raise LLMUnavailableError(
            "Gemini API key is missing. Set GEMINI_API_KEY (or LLM_API_KEY) on the server.",
            is_rate_limit=False,
        )

    if saw_auth_error:
        raise LLMUnavailableError(
            "Gemini API authentication failed. Check that GEMINI_API_KEY is valid and permitted for this model.",
            is_rate_limit=False,
        ) from last_error

    if saw_rate_limit:
        raise LLMUnavailableError(
            "The AI model is currently rate-limited. Please wait a moment and try again.",
            is_rate_limit=True,
        ) from last_error

    raise LLMUnavailableError(
        "The AI model is temporarily unavailable. Please check your LLM settings or try again shortly.",
        is_rate_limit=False,
    ) from last_error
