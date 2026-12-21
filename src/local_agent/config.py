from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass(slots=True)
class AgentConfig:
    """Configuration for the local-agent harness."""

    base_url: str = "http://127.0.0.1:1234/v1"
    api_key: str = "lm-studio"
    model: str = "local-model"
    allowed_roots: list[Path] = field(default_factory=list)
    max_steps: int = 16
    temperature: float = 0.2
    max_tokens: int = 4096
    timeout_s: float = 180.0
    dry_run: bool = False
    auto_approve: bool = False
    enable_thinking: bool | None = None  # None = model default, False = suppress thinking, True = enable
    enable_windows_tools: bool = True
    enable_browser_tools: bool = False
    enable_openui: bool = False
    max_read_bytes: int = 12_000
    max_list_entries: int = 120
    max_tool_output_chars: int = 6_000
    max_context_chars: int = 28_000
    embedding_model: str = "text-embedding-nomic-embed-text-v1.5"
    history_file: Path | None = None
    index_file: Path | None = None

    def __post_init__(self) -> None:
        if not self.allowed_roots:
            default_sandbox = Path.cwd() / "sandbox"
            self.allowed_roots = [default_sandbox.resolve()]
        else:
            self.allowed_roots = [Path(p).expanduser().resolve() for p in self.allowed_roots]
        if self.history_file is None:
            self.history_file = (Path.cwd() / ".local_agent_history.json").resolve()
        else:
            self.history_file = Path(self.history_file).expanduser().resolve()
        if self.index_file is None:
            self.index_file = (Path.cwd() / ".local_agent_index.db").resolve()
        else:
            self.index_file = Path(self.index_file).expanduser().resolve()
