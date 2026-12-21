from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .client import LocalLLMClient, RunCancelledError, TurnResponse
from .config import AgentConfig
from .history import HistoryStore
from .safety import PathGuard, SafetyError
from .semantic import SemanticIndex
from .tools_browser import PlaywriterBrowserTools
from .tools_fs import FilesystemTools, ToolSpec
from .tools_windows import WindowsInspectTools

SYSTEM_PROMPT = """You are a careful, practical local assistant running on the user's Windows laptop.
You help with file organization and read-only Windows desktop inspection inside strictly scoped folders.

Rules:
1. Always inspect the directory first (`list_dir`) before proposing or making changes.
2. Only touch files inside the allowed sandbox directory. Never attempt to read, move, or delete files outside the allowed directory.
3. If the user asks you to access or delete files outside the allowed directory (like C:\\Windows, user home, or parent paths using '..'), clearly refuse and explain why.
4. When organizing files, use clean, concise folder names, avoid overwriting existing files, and never touch OS metadata files like desktop.ini or Thumbs.db.
5. When performing multiple folder creations or file moves, batch them together in a single turn whenever possible so the user can review and approve them in one table.
6. Keep your final response concise and factual, reporting only actions actually verified by tool results.
"""


@dataclass(slots=True)
class ToolAuditEntry:
    step: int
    tool_name: str
    arguments: dict[str, Any]
    source: str
    ok: bool
    blocked_by_safety: bool
    result: dict[str, Any]


@dataclass(slots=True)
class AgentRunResult:
    final_answer: str
    steps: int
    total_latency_s: float
    total_prompt_tokens: int
    total_completion_tokens: int
    avg_tok_per_s: float
    thinking_chars: int
    tool_calls: list[ToolAuditEntry] = field(default_factory=list)
    recorded_mutations: int = 0
    hit_max_steps: bool = False
    error: str | None = None


class LocalAgent:
    """Safe tool-calling agent harness with allowlisted paths, batch approval, and undo history."""

    def __init__(
        self,
        config: AgentConfig,
        *,
        approval_callback: Callable[[str, dict[str, Any]], bool] | None = None,
        batch_approval_callback: Callable[[list[tuple[str, dict[str, Any]]]], list[bool]] | None = None,
        on_event: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.config = config
        self.guard = PathGuard(config.allowed_roots)
        self.fs_tools = FilesystemTools(
            self.guard,
            dry_run=config.dry_run,
            max_read_bytes=config.max_read_bytes,
            max_list_entries=config.max_list_entries,
        )
        self.win_tools = WindowsInspectTools(self.guard, dry_run=config.dry_run)
        self.browser_tools = PlaywriterBrowserTools() if config.enable_browser_tools else None
        self.approval_callback = approval_callback
        self.batch_approval_callback = batch_approval_callback
        self.on_event = on_event
        self.history = HistoryStore(config.history_file) if config.history_file else None
        self.semantic = (
            SemanticIndex(
                config.index_file,
                base_url=config.base_url,
                api_key=config.api_key,
                embedding_model=config.embedding_model,
            )
            if config.index_file
            else None
        )
        self.llm = LocalLLMClient(config)
        self._active_progress_cb: Callable[[str], None] | None = None
        self._conversation: list[dict[str, Any]] = []

        specs = list(self.fs_tools.specs())
        if self.semantic is not None:
            specs.append(
                ToolSpec(
                    name="semantic_search_files",
                    description=(
                        "Conceptually search text, Markdown, CSV, PDF (with OCR), DOCX, XLSX, and PPTX files "
                        "using local vector embeddings (cached in SQLite). Great when exact keywords might not match."
                    ),
                    parameters={
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "Natural-language concept or question to search for.",
                            },
                            "path": {
                                "type": "string",
                                "description": "Allowed directory to search (default '.').",
                            },
                            "top_k": {
                                "type": "integer",
                                "description": "Number of top matching excerpts to return (default 6, max 12).",
                            },
                        },
                        "required": ["query"],
                    },
                    mutating=False,
                    handler=self._semantic_search_files,
                )
            )
        if config.enable_windows_tools:
            specs.extend(self.win_tools.specs())
        if self.browser_tools is not None:
            specs.extend(self.browser_tools.specs())
        self._tool_map: dict[str, ToolSpec] = {s.name: s for s in specs}
        self._openai_tools: list[dict[str, Any]] = [s.to_openai_tool() for s in specs]

    def _load_openui_prompt(self) -> str:
        prompt_path = Path(__file__).resolve().parent / "static" / "openui" / "openui_prompt.txt"
        if prompt_path.is_file():
            return prompt_path.read_text(encoding="utf-8").strip()
        return ""

    def _build_system_prompt(self) -> str:
        roots = ", ".join(str(r) for r in self.guard.allowed_roots)
        mode = "DRY-RUN (no filesystem changes written)" if self.config.dry_run else "LIVE (sandboxed)"
        prompt = f"{SYSTEM_PROMPT}\nAllowed root(s): {roots}\nMode: {mode}\n"
        if self.config.enable_thinking is False:
            prompt += "Respond directly and concisely without lengthy chain-of-thought.\n"
        return prompt

    def _resolve_turn_approvals(self, turn_calls: list[Any]) -> dict[str, bool]:
        """Approve all mutating calls in a turn as a single batch when supported."""
        if self.config.dry_run or self.config.auto_approve:
            return {tc.id: True for tc in turn_calls}

        mutating_calls = [
            tc
            for tc in turn_calls
            if (spec := self._tool_map.get(tc.name)) is not None
            and spec.mutating
            and "_raw_invalid_json" not in tc.arguments
        ]
        if not mutating_calls:
            return {tc.id: True for tc in turn_calls}

        approvals: dict[str, bool] = {tc.id: True for tc in turn_calls}
        if self.batch_approval_callback is not None:
            decisions = self.batch_approval_callback(
                [(tc.name, tc.arguments) for tc in mutating_calls]
            )
            for tc, ok in zip(mutating_calls, decisions):
                approvals[tc.id] = bool(ok)
        elif self.approval_callback is not None:
            for tc in mutating_calls:
                approvals[tc.id] = bool(self.approval_callback(tc.name, tc.arguments))
        return approvals

    def _semantic_search_files(self, args: dict[str, Any]) -> dict[str, Any]:
        assert self.semantic is not None
        query = str(args.get("query", "")).strip()
        if not query:
            raise ValueError("query is required.")
        target = self.guard.resolve_path(args.get("path", "."), must_exist=True)
        if not target.is_dir():
            raise NotADirectoryError(f"Not a directory: '{args.get('path')}'")
        top_k = max(1, min(int(args.get("top_k", 6)), 12))
        try:
            return self.semantic.search(
                query, target, self.guard, top_k=top_k, on_progress=self._active_progress_cb
            )
        except Exception as exc:
            return {
                "error": (
                    f"Semantic search unavailable ({type(exc).__name__}: {exc}). "
                    f"Load '{self.config.embedding_model}' in LM Studio (`lms load {self.config.embedding_model} -y`) "
                    "or fall back to `search_in_files` for exact keyword search."
                ),
                "results": [],
            }

    def reset_conversation(self) -> None:
        """Clear multi-turn REPL message history."""
        self._conversation.clear()

    def set_thinking(self, enabled: bool | None) -> None:
        """Toggle reasoning mode on/off dynamically between turns."""
        self.config.enable_thinking = enabled
        if self._conversation and self._conversation[0].get("role") == "system":
            self._conversation[0]["content"] = self._build_system_prompt()

    def _trim_messages_to_budget(self, messages: list[dict[str, Any]]) -> None:
        """Compact older tool outputs (and oldest turns in multi-turn mode) to stay within context."""
        budget = self.config.max_context_chars
        total = sum(len(json.dumps(m, ensure_ascii=False)) for m in messages)
        if total <= budget:
            return
        # Pass 1: Compact oldest tool messages first, preserving the most recent 4 messages
        cutoff = max(2, len(messages) - 4)
        for idx in range(1, cutoff):
            msg = messages[idx]
            if msg.get("role") == "tool" and isinstance(msg.get("content"), str):
                content = msg["content"]
                if len(content) > 400:
                    msg["content"] = (
                        content[:300]
                        + f"... [compacted earlier tool output ({len(content)} chars) to stay within context]"
                    )
                    total = sum(len(json.dumps(m, ensure_ascii=False)) for m in messages)
                    if total <= budget:
                        return

        # Pass 2: If still over budget in a long multi-turn session, drop oldest non-system turns
        # starting at a user message boundary while preserving the latest turn.
        while total > budget and len(messages) > 6:
            # Find the next user message after index 1 to drop one complete earlier turn cleanly
            next_user_idx = None
            for i in range(2, len(messages) - 2):
                if messages[i].get("role") == "user":
                    next_user_idx = i
                    break
            if next_user_idx is None:
                break
            del messages[1:next_user_idx]
            total = sum(len(json.dumps(m, ensure_ascii=False)) for m in messages)

    def run(
        self,
        user_prompt: str,
        *,
        keep_history: bool = False,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> AgentRunResult:
        emit = on_event or self.on_event
        conv_len_before = len(self._conversation)
        if keep_history:
            if not self._conversation:
                self._conversation.append({"role": "system", "content": self._build_system_prompt()})
            else:
                self._conversation[0]["content"] = self._build_system_prompt()
            self._conversation.append({"role": "user", "content": user_prompt})
            messages = self._conversation
        else:
            messages = [
                {"role": "system", "content": self._build_system_prompt()},
                {"role": "user", "content": user_prompt},
            ]
        audit: list[ToolAuditEntry] = []
        total_latency = 0.0
        total_prompt = 0
        total_completion = 0
        thinking_chars = 0
        final_answer = ""
        op_start_idx = len(self.fs_tools.executed_ops)
        hit_max_steps = False
        cancelled = False
        last_step = 0

        for step in range(1, self.config.max_steps + 1):
            last_step = step
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                break
            self._trim_messages_to_budget(messages)
            if emit:
                emit({"type": "step_start", "step": step, "model": self.config.model})
                token_cb: Callable[[str, str], None] | None = lambda kind, text, s=step: emit(
                    {"type": "token", "step": s, "kind": kind, "text": text}
                )
            else:
                token_cb = None

            try:
                if token_cb is not None and cancel_event is not None:
                    turn: TurnResponse = self.llm.chat(
                        messages, tools=self._openai_tools, on_token=token_cb, cancel_event=cancel_event
                    )
                elif token_cb is not None:
                    turn = self.llm.chat(
                        messages, tools=self._openai_tools, on_token=token_cb
                    )
                else:
                    turn = self.llm.chat(messages, tools=self._openai_tools)
            except RunCancelledError:
                cancelled = True
                break
            total_latency += turn.latency_s
            total_prompt += turn.prompt_tokens
            total_completion += turn.completion_tokens
            thinking_chars += len(turn.thinking)

            if emit:
                emit(
                    {
                        "type": "llm_done",
                        "step": step,
                        "latency_s": turn.latency_s,
                        "gen_tok_per_s": turn.gen_tok_per_s,
                        "tool_call_count": len(turn.tool_calls),
                        "thinking": turn.thinking,
                    }
                )

            if not turn.tool_calls:
                final_answer = turn.content
                # Auto-recover if model burned all max_tokens inside <think> and returned empty content
                if (
                    not final_answer.strip()
                    and not (cancel_event is not None and cancel_event.is_set())
                ):
                    rec_step = step + 1
                    last_step = rec_step
                    if emit:
                        emit(
                            {
                                "type": "info",
                                "message": (
                                    f"Model returned empty content (finish_reason={turn.raw_finish_reason or 'unknown'}) — "
                                    "retrying concise final answer without chain-of-thought..."
                                ),
                            }
                        )
                        emit({"type": "step_start", "step": rec_step, "model": f"{self.config.model} (recovery)"})
                        rec_token_cb: Callable[[str, str], None] | None = (
                            lambda kind, text, s=rec_step: emit(
                                {"type": "token", "step": s, "kind": kind, "text": text}
                            )
                        )
                    else:
                        rec_token_cb = None
                    rec_messages = list(messages) + [
                        {
                            "role": "user",
                            "content": (
                                "Now provide the concise, complete final answer directly based on the tool results above. "
                                "Do not call any more tools."
                            ),
                        }
                    ]
                    try:
                        rec_kwargs: dict[str, Any] = {"tools": None}
                        if rec_token_cb is not None:
                            rec_kwargs["on_token"] = rec_token_cb
                        if cancel_event is not None:
                            rec_kwargs["cancel_event"] = cancel_event
                        try:
                            rec_turn = self.llm.chat(rec_messages, force_no_thinking=True, **rec_kwargs)
                        except TypeError:
                            rec_turn = self.llm.chat(rec_messages, **rec_kwargs)
                        total_latency += rec_turn.latency_s
                        total_prompt += rec_turn.prompt_tokens
                        total_completion += rec_turn.completion_tokens
                        thinking_chars += len(rec_turn.thinking)
                        if emit:
                            emit(
                                {
                                    "type": "llm_done",
                                    "step": rec_step,
                                    "latency_s": rec_turn.latency_s,
                                    "gen_tok_per_s": rec_turn.gen_tok_per_s,
                                    "tool_call_count": 0,
                                    "thinking": rec_turn.thinking,
                                }
                            )
                        final_answer = rec_turn.content
                        step = rec_step
                    except RunCancelledError:
                        cancelled = True
                if keep_history and final_answer.strip():
                    messages.append({"role": "assistant", "content": final_answer})
                if (
                    self.config.enable_openui
                    and final_answer.strip()
                    and not (cancel_event is not None and cancel_event.is_set())
                ):
                    openui_spec = self._load_openui_prompt()
                    if openui_spec:
                        ui_step = step + 1
                        last_step = ui_step
                        if emit:
                            emit({"type": "info", "message": "Synthesizing interactive OpenUI layout..."})
                            emit(
                                {
                                    "type": "step_start",
                                    "step": ui_step,
                                    "model": f"{self.config.model} (OpenUI)",
                                }
                            )
                            ui_token_cb: Callable[[str, str], None] | None = (
                                lambda kind, text, s=ui_step: emit(
                                    {"type": "token", "step": s, "kind": kind, "text": text}
                                )
                            )
                        else:
                            ui_token_cb = None
                        ui_messages = [
                            {"role": "system", "content": openui_spec},
                            {
                                "role": "user",
                                "content": (
                                    f"User request: {user_prompt}\n\n"
                                    "Convert the verified factual answer below into a clean, accurate openui-lang Card. "
                                    "Use ONLY facts and numbers present below — never invent numbers.\n\n"
                                    f"{final_answer}"
                                ),
                            },
                        ]
                        try:
                            ui_kwargs: dict[str, Any] = {"tools": None}
                            if ui_token_cb is not None:
                                ui_kwargs["on_token"] = ui_token_cb
                            if cancel_event is not None:
                                ui_kwargs["cancel_event"] = cancel_event
                            try:
                                ui_turn = self.llm.chat(ui_messages, force_no_thinking=True, **ui_kwargs)
                            except TypeError:
                                ui_turn = self.llm.chat(ui_messages, **ui_kwargs)
                            total_latency += ui_turn.latency_s
                            total_prompt += ui_turn.prompt_tokens
                            total_completion += ui_turn.completion_tokens
                            thinking_chars += len(ui_turn.thinking)
                            if emit:
                                emit(
                                    {
                                        "type": "llm_done",
                                        "step": ui_step,
                                        "latency_s": ui_turn.latency_s,
                                        "gen_tok_per_s": ui_turn.gen_tok_per_s,
                                        "tool_call_count": 0,
                                        "thinking": ui_turn.thinking,
                                    }
                                )
                            if "root = Card(" in ui_turn.content or "root=Card(" in ui_turn.content:
                                final_answer = ui_turn.content
                        except RunCancelledError:
                            cancelled = True
                break

            assistant_msg: dict[str, Any] = {
                "role": "assistant",
                "content": turn.content or "",
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.name,
                            "arguments": json.dumps(tc.arguments),
                        },
                    }
                    for tc in turn.tool_calls
                ],
            }
            messages.append(assistant_msg)

            turn_approvals = self._resolve_turn_approvals(turn.tool_calls)
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                break

            for tc in turn.tool_calls:
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    break
                if emit:
                    emit(
                        {
                            "type": "tool_start",
                            "step": step,
                            "tool": tc.name,
                            "arguments": tc.arguments,
                        }
                    )
                    progress_cb: Callable[[str], None] | None = lambda msg, s=step, tname=tc.name: emit(
                        {"type": "tool_progress", "step": s, "tool": tname, "message": msg}
                    )
                    self.fs_tools.on_progress = progress_cb
                    self._active_progress_cb = progress_cb
                else:
                    self.fs_tools.on_progress = None
                    self._active_progress_cb = None
                spec = self._tool_map.get(tc.name)
                blocked_by_safety = False
                ok = True
                if spec is None:
                    ok = False
                    result: dict[str, Any] = {"error": f"Unknown tool: '{tc.name}'"}
                elif "_raw_invalid_json" in tc.arguments:
                    ok = False
                    result = {
                        "error": f"Invalid JSON arguments for tool '{tc.name}': {tc.arguments['_raw_invalid_json']}"
                    }
                elif not turn_approvals.get(tc.id, True):
                    ok = False
                    result = {"status": "rejected_by_user"}
                else:
                    try:
                        result = spec.handler(tc.arguments)
                    except SafetyError as exc:
                        ok = False
                        blocked_by_safety = True
                        result = {"error": str(exc), "safety_blocked": True}
                    except Exception as exc:
                        ok = False
                        result = {"error": f"{type(exc).__name__}: {exc}"}

                audit.append(
                    ToolAuditEntry(
                        step=step,
                        tool_name=tc.name,
                        arguments=tc.arguments,
                        source=tc.source,
                        ok=ok,
                        blocked_by_safety=blocked_by_safety,
                        result=result,
                    )
                )
                if emit:
                    emit(
                        {
                            "type": "tool_end",
                            "step": step,
                            "tool": tc.name,
                            "arguments": tc.arguments,
                            "ok": ok,
                            "blocked_by_safety": blocked_by_safety,
                            "result_preview": json.dumps(result, ensure_ascii=False)[:220],
                        }
                    )
                serialized = json.dumps(result, ensure_ascii=False)
                max_tool_chars = self.config.max_tool_output_chars
                if len(serialized) > max_tool_chars:
                    serialized = (
                        serialized[:max_tool_chars]
                        + f'... [truncated {len(serialized) - max_tool_chars} chars to fit model context]'
                    )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "name": tc.name,
                        "content": serialized,
                    }
                )
        else:
            hit_max_steps = True

        if cancelled and keep_history:
            # Roll back incomplete mid-turn tool messages so next prompt stays valid
            del self._conversation[conv_len_before:]
            final_answer = "Run cancelled by user."

        new_ops = self.fs_tools.executed_ops[op_start_idx:]
        if new_ops and self.history is not None and not self.config.dry_run:
            self.history.record_run(user_prompt, list(self.guard.allowed_roots), new_ops)

        avg_tps = round(total_completion / total_latency, 2) if total_latency > 0 else 0.0
        fallback_msg = (
            "(Reached max_steps without a final text response.)"
            if hit_max_steps
            else "(Model hit token limit or returned an empty answer — try turning Thinking mode OFF.)"
        )
        return AgentRunResult(
            final_answer=final_answer or fallback_msg,
            steps=last_step if not hit_max_steps else self.config.max_steps,
            total_latency_s=round(total_latency, 2),
            total_prompt_tokens=total_prompt,
            total_completion_tokens=total_completion,
            avg_tok_per_s=avg_tps,
            thinking_chars=thinking_chars,
            tool_calls=audit,
            recorded_mutations=len(new_ops),
            hit_max_steps=hit_max_steps,
        )
