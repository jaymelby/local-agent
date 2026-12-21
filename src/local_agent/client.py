from __future__ import annotations

import ast
import json
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from openai import OpenAI

from .config import AgentConfig


class RunCancelledError(RuntimeError):
    """Raised when the user cancels an in-flight model run."""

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
    """Thin wrapper over OpenAI-compatible LM Studio / Foundry Local / Ollama endpoints with streaming & metrics."""

    def __init__(self, config: AgentConfig) -> None:
        self.config = config
        self.client = OpenAI(
            base_url=config.base_url,
            api_key=config.api_key,
            timeout=config.timeout_s,
        )

    def _finalize_response(
        self,
        raw_content: str,
        reasoning_text: str,
        raw_tool_calls: list[tuple[str, str, str]],
        elapsed: float,
        prompt_tokens: int,
        completion_tokens: int,
        finish_reason: str | None,
    ) -> TurnResponse:
        cleaned_content, inline_thinking = strip_thinking(raw_content)
        thinking = "\n".join(
            part for part in [reasoning_text.strip(), inline_thinking] if part
        )

        parsed_calls: list[ParsedToolCall] = []
        if raw_tool_calls:
            for idx, (tc_id, name, raw_args) in enumerate(raw_tool_calls, start=1):
                try:
                    args_dict = json.loads(raw_args or "{}")
                except json.JSONDecodeError:
                    args_dict = {"_raw_invalid_json": raw_args}
                parsed_calls.append(
                    ParsedToolCall(
                        id=tc_id or f"call_{idx}",
                        name=name,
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

        if completion_tokens == 0:
            approx_chars = len(raw_content) + len(reasoning_text) + sum(len(a) for _, _, a in raw_tool_calls)
            completion_tokens = max(1, approx_chars // 4) if approx_chars > 0 else 0

        gen_tps = round(completion_tokens / elapsed, 2) if completion_tokens > 0 else 0.0
        return TurnResponse(
            content=cleaned_content,
            thinking=thinking,
            tool_calls=parsed_calls,
            latency_s=round(elapsed, 2),
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            gen_tok_per_s=gen_tps,
            raw_finish_reason=finish_reason,
        )

    def _chat_stream(
        self,
        kwargs: dict[str, Any],
        on_token: Callable[[str, str], None],
        cancel_event: threading.Event | None = None,
    ) -> TurnResponse:
        stream_kwargs = {
            **kwargs,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        t0 = time.perf_counter()
        try:
            stream = self.client.chat.completions.create(**stream_kwargs)
        except Exception:
            # Retry without optional kwargs (stream_options / reasoning_effort) if server rejects them
            stream_kwargs.pop("stream_options", None)
            try:
                t0 = time.perf_counter()
                stream = self.client.chat.completions.create(**stream_kwargs)
            except Exception:
                if "reasoning_effort" in stream_kwargs:
                    stream_kwargs.pop("reasoning_effort", None)
                    t0 = time.perf_counter()
                    stream = self.client.chat.completions.create(**stream_kwargs)
                else:
                    raise

        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        tc_acc: dict[int, dict[str, str]] = {}
        finish_reason: str | None = None
        prompt_tokens = 0
        completion_tokens = 0

        try:
            for chunk in stream:
                if cancel_event is not None and cancel_event.is_set():
                    try:
                        stream.close()
                    except Exception:
                        pass
                    raise RunCancelledError("Cancelled by user.")
                usage = getattr(chunk, "usage", None)
                if usage is not None:
                    prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or prompt_tokens)
                    completion_tokens = int(getattr(usage, "completion_tokens", 0) or completion_tokens)
                choices = getattr(chunk, "choices", None) or []
                if not choices:
                    continue
                choice = choices[0]
                if getattr(choice, "finish_reason", None):
                    finish_reason = choice.finish_reason
                delta = choice.delta
                if delta is None:
                    continue

                rc = getattr(delta, "reasoning_content", None) or getattr(delta, "reasoning", None)
                if rc:
                    reasoning_parts.append(str(rc))
                    on_token("thinking", str(rc))

                piece = getattr(delta, "content", None)
                if piece:
                    content_parts.append(str(piece))
                    on_token("content", str(piece))

                delta_tcs = getattr(delta, "tool_calls", None) or []
                for dtc in delta_tcs:
                    idx = int(getattr(dtc, "index", 0) or 0)
                    slot = tc_acc.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                    if getattr(dtc, "id", None):
                        slot["id"] = str(dtc.id)
                    fn = getattr(dtc, "function", None)
                    if fn is not None:
                        if getattr(fn, "name", None):
                            slot["name"] += str(fn.name)
                            on_token("tool_call", slot["name"])
                        if getattr(fn, "arguments", None):
                            slot["arguments"] += str(fn.arguments)
        finally:
            try:
                stream.close()
            except Exception:
                pass

        elapsed = max(time.perf_counter() - t0, 1e-6)
        raw_tcs = [
            (tc_acc[i]["id"], tc_acc[i]["name"], tc_acc[i]["arguments"])
            for i in sorted(tc_acc)
            if tc_acc[i]["name"]
        ]
        return self._finalize_response(
            "".join(content_parts),
            "".join(reasoning_parts),
            raw_tcs,
            elapsed,
            prompt_tokens,
            completion_tokens,
            finish_reason,
        )

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        *,
        on_token: Callable[[str, str], None] | None = None,
        cancel_event: threading.Event | None = None,
        force_no_thinking: bool = False,
    ) -> TurnResponse:
        if cancel_event is not None and cancel_event.is_set():
            raise RunCancelledError("Cancelled by user.")
        kwargs: dict[str, Any] = {
            "model": self.config.model,
            "messages": messages,
            "temperature": self.config.temperature,
            "max_tokens": self.config.max_tokens,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"

        if force_no_thinking or self.config.enable_thinking is False:
            kwargs["reasoning_effort"] = "none"
        elif self.config.enable_thinking is True:
            kwargs["reasoning_effort"] = "medium"

        if on_token is not None:
            return self._chat_stream(kwargs, on_token, cancel_event=cancel_event)

        t0 = time.perf_counter()
        try:
            resp = self.client.chat.completions.create(**kwargs)
        except Exception:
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
        reasoning_field = str(
            getattr(msg, "reasoning_content", None) or getattr(msg, "reasoning", None) or ""
        )
        raw_tcs: list[tuple[str, str, str]] = []
        if msg.tool_calls:
            for tc in msg.tool_calls:
                raw_tcs.append((tc.id or "", tc.function.name, tc.function.arguments or "{}"))

        usage = resp.usage
        prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
        completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
        return self._finalize_response(
            raw_content,
            reasoning_field,
            raw_tcs,
            elapsed,
            prompt_tokens,
            completion_tokens,
            choice.finish_reason,
        )
