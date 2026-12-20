from __future__ import annotations

import ast
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any

from openai import OpenAI

from .config import AgentConfig

_THINK_RE = re.compile(r"<think>(.*?)</think>", re.DOTALL | re.IGNORECASE)
_XML_TOOL_RE = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.DOTALL | re.IGNORECASE)
_PYTHONIC_TOOL_RE = re.compile(
    r"<\|tool_call_start\|>\s*(.*?)\s*<\|tool_call_end\|>", re.DOTALL
)


@dataclass(slots=True)
class ParsedToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    source: str = "native"  # "native" | "xml_fallback" | "pythonic_fallback"


@dataclass(slots=True)
class TurnResponse:
    content: str
    thinking: str
    tool_calls: list[ParsedToolCall] = field(default_factory=list)
    latency_s: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    gen_tok_per_s: float = 0.0
    raw_finish_reason: str | None = None


def strip_thinking(text: str) -> tuple[str, str]:
    """Separate <think>...</think> reasoning blocks from visible answer text."""
    thoughts = _THINK_RE.findall(text)
    cleaned = _THINK_RE.sub("", text).strip()
    return cleaned, "\n".join(t.strip() for t in thoughts if t.strip())


def parse_fallback_tool_calls(text: str) -> list[ParsedToolCall]:
    """Parse tool calls emitted in content text (Qwen XML or LFM2.5 Pythonic format)."""
    calls: list[ParsedToolCall] = []

    # 1. XML <tool_call>{...}</tool_call>
    for idx, block in enumerate(_XML_TOOL_RE.findall(text), start=1):
        try:
            obj = json.loads(block)
            if isinstance(obj, dict) and "name" in obj:
                args = obj.get("arguments", {})
                if isinstance(args, str):
                    args = json.loads(args)
                calls.append(
                    ParsedToolCall(
                        id=f"xml_call_{idx}",
                        name=str(obj["name"]),
                        arguments=args if isinstance(args, dict) else {},
                        source="xml_fallback",
                    )
                )
        except Exception:
            continue

    if calls:
        return calls

    # 2. LFM2.5 Pythonic <|tool_call_start|>[func(a="b")]<|tool_call_end|>
    for block in _PYTHONIC_TOOL_RE.findall(text):
        try:
            tree = ast.parse(block.strip(), mode="eval")
            nodes = tree.body.elts if isinstance(tree.body, ast.List) else [tree.body]
            for idx, node in enumerate(nodes, start=1):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    kwargs: dict[str, Any] = {}
                    for kw in node.keywords:
                        if kw.arg is not None:
                            kwargs[kw.arg] = ast.literal_eval(kw.value)
                    calls.append(
                        ParsedToolCall(
                            id=f"py_call_{idx}",
                            name=node.func.id,
                            arguments=kwargs,
                            source="pythonic_fallback",
                        )
                    )
        except Exception:
            continue

    return calls


class LocalLLMClient:
    """Thin wrapper over OpenAI-compatible LM Studio / llama.cpp endpoints with metrics."""

    def __init__(self, config: AgentConfig) -> None:
        self.config = config
        self.client = OpenAI(
            base_url=config.base_url,
            api_key=config.api_key,
            timeout=config.timeout_s,
        )

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
    ) -> TurnResponse:
        kwargs: dict[str, Any] = {
            "model": self.config.model,
            "messages": messages,
            "temperature": self.config.temperature,
            "max_tokens": self.config.max_tokens,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"

        if self.config.enable_thinking is False:
            kwargs["reasoning_effort"] = "none"
        elif self.config.enable_thinking is True:
            kwargs["reasoning_effort"] = "medium"

        t0 = time.perf_counter()
        try:
            resp = self.client.chat.completions.create(**kwargs)
        except Exception:
            # Retry once without reasoning_effort if a backend rejects it
            if "reasoning_effort" in kwargs:
                kwargs.pop("reasoning_effort", None)
                t0 = time.perf_counter()
                resp = self.client.chat.completions.create(**kwargs)
            else:
                raise
        elapsed = max(time.perf_counter() - t0, 1e-6)

        choice = resp.choices[0]
        msg = choice.message
        raw_content = msg.content or ""
        reasoning_field = getattr(msg, "reasoning_content", None) or getattr(
            msg, "reasoning", None
        )

        cleaned_content, inline_thinking = strip_thinking(raw_content)
        thinking = "\n".join(
            part for part in [str(reasoning_field or "").strip(), inline_thinking] if part
        )

        parsed_calls: list[ParsedToolCall] = []
        if msg.tool_calls:
            for tc in msg.tool_calls:
                raw_args = tc.function.arguments or "{}"
                try:
                    args_dict = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                except json.JSONDecodeError:
                    args_dict = {"_raw_invalid_json": raw_args}
                parsed_calls.append(
                    ParsedToolCall(
                        id=tc.id or f"call_{len(parsed_calls) + 1}",
                        name=tc.function.name,
                        arguments=args_dict if isinstance(args_dict, dict) else {},
                        source="native",
                    )
                )
        else:
            fallback = parse_fallback_tool_calls(cleaned_content)
            if fallback:
                parsed_calls.extend(fallback)
                cleaned_content = _XML_TOOL_RE.sub("", cleaned_content)
                cleaned_content = _PYTHONIC_TOOL_RE.sub("", cleaned_content).strip()

        usage = resp.usage
        prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
        completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
        gen_tps = round(completion_tokens / elapsed, 2) if completion_tokens > 0 else 0.0

        return TurnResponse(
            content=cleaned_content,
            thinking=thinking,
            tool_calls=parsed_calls,
            latency_s=round(elapsed, 2),
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            gen_tok_per_s=gen_tps,
            raw_finish_reason=choice.finish_reason,
        )
