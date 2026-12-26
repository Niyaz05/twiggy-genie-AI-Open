"""Small script to verify tool calling works on the configured OpenAI-compatible model."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config
from app.llm import LLMUnavailableError, chat_completion

SAMPLE_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "search_restaurants",
            "description": "Search restaurants by city and cuisine.",
            "parameters": {
                "type": "object",
                "properties": {
                    "city": {"type": "string", "description": "City name, e.g. Bengaluru"},
                    "veg": {"type": "string", "enum": ["veg", "jain", "eggetarian", "nonveg"]},
                },
                "required": ["city"],
            },
        },
    }
]


async def main() -> int:
    print(f"Checking tool calling on {config.LLM_MODEL} at {config.LLM_BASE_URL}...")
    try:
        resp = await chat_completion(
            messages=[
                {"role": "system", "content": "You are a food assistant. Use tools when asked to find food."},
                {"role": "user", "content": "Find me vegetarian restaurants in Bengaluru."},
            ],
            tools=SAMPLE_TOOLS,
            temperature=0.0,
            max_retries=2,
            timeout=30.0,
        )
    except LLMUnavailableError as exc:
        print(f"FAILED: {exc.message}")
        return 1

    print(f"Model used: {resp.model_used} (fallback={resp.used_fallback}, latency={resp.latency_ms} ms)")
    if not resp.tool_calls:
        print(f"FAILED: model returned no tool calls. Content: {resp.content!r}")
        return 2

    tc = resp.tool_calls[0]
    try:
        parsed_args = json.loads(tc.arguments_json)
    except json.JSONDecodeError as exc:
        print(f"FAILED: invalid JSON arguments: {tc.arguments_json!r} ({exc})")
        return 3

    print(f"OK: tool_call={tc.name} args={parsed_args}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
