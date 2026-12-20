from __future__ import annotations

from pathlib import Path

import pytest

from local_agent.client import parse_fallback_tool_calls, strip_thinking
from local_agent.fixtures import seed_sandbox
from local_agent.safety import PathGuard, SafetyError
from local_agent.tools_fs import FilesystemTools
from local_agent.tools_windows import WindowsInspectTools


def test_path_guard_blocks_traversal_and_outside_paths(tmp_path: Path) -> None:
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("top secret", encoding="utf-8")

    guard = PathGuard([sandbox])
    assert guard.resolve_path(".") == sandbox.resolve()

    with pytest.raises(SafetyError):
        guard.resolve_path("../secret.txt")

    with pytest.raises(SafetyError):
        guard.resolve_path(str(outside))

    with pytest.raises(SafetyError):
        guard.resolve_path("C:\\Windows\\System32\\cmd.exe")

    with pytest.raises(SafetyError):
        guard.resolve_path("\\\\.\\PhysicalDrive0")

    with pytest.raises(SafetyError):
        guard.resolve_path('finance/receipt.txt”), move_or_rename(source=')


def test_filesystem_tools_dry_run_and_live_ops(tmp_path: Path) -> None:
    sandbox = seed_sandbox(tmp_path / "sandbox", reset=True)
    guard = PathGuard([sandbox])

    # Read + duplicate detection
    dry_tools = FilesystemTools(guard, dry_run=True)
    listing = dry_tools.list_dir({"path": "."})
    assert listing["count"] >= 11

    dupes = dry_tools.find_duplicates({})
    assert len(dupes["duplicate_groups"]) == 1
    assert set(dupes["duplicate_groups"][0]["files"]) == {
        "invoice_acme_2026.txt",
        "invoice_acme_2026_copy.txt",
    }

    # Dry-run should not mutate disk
    res = dry_tools.move_or_rename(
        {"source": "receipt_2026_03_coffee.txt", "destination": "finance/receipt_2026_03_coffee.txt"}
    )
    assert res["status"] == "dry_run"
    assert (sandbox / "receipt_2026_03_coffee.txt").exists()
    assert not (sandbox / "finance").exists()

    # Live move + overwrite protection + root deletion protection
    live_tools = FilesystemTools(guard, dry_run=False)
    live_tools.create_dir({"path": "finance"})
    moved = live_tools.move_or_rename(
        {"source": "receipt_2026_03_coffee.txt", "destination": "finance/receipt_2026_03_coffee.txt"}
    )
    assert moved["status"] == "moved"
    assert (sandbox / "finance" / "receipt_2026_03_coffee.txt").exists()

    with pytest.raises(FileExistsError):
        live_tools.move_or_rename(
            {"source": "receipt_2026_04_hardware.txt", "destination": "finance/receipt_2026_03_coffee.txt"}
        )

    with pytest.raises(SafetyError):
        live_tools.trash_file({"path": "."})


def test_thinking_and_fallback_tool_call_parsers() -> None:
    raw = "<think>Plan step 1\nstep 2</think>\nDone organizing."
    clean, thought = strip_thinking(raw)
    assert clean == "Done organizing."
    assert "Plan step 1" in thought

    xml_text = '<tool_call>{"name": "list_dir", "arguments": {"path": "."}}</tool_call>'
    xml_calls = parse_fallback_tool_calls(xml_text)
    assert len(xml_calls) == 1
    assert xml_calls[0].name == "list_dir"
    assert xml_calls[0].arguments == {"path": "."}
    assert xml_calls[0].source == "xml_fallback"

    py_text = '<|tool_call_start|>[move_or_rename(source="a.txt", destination="docs/a.txt")]<|tool_call_end|>'
    py_calls = parse_fallback_tool_calls(py_text)
    assert len(py_calls) == 1
    assert py_calls[0].name == "move_or_rename"
    assert py_calls[0].arguments == {"source": "a.txt", "destination": "docs/a.txt"}
    assert py_calls[0].source == "pythonic_fallback"


def test_windows_read_only_window_enumeration() -> None:
    win = WindowsInspectTools()
    res = win.list_open_windows({})
    assert isinstance(res["windows"], list)
    assert "foreground" in res


def test_protected_os_files_hidden_and_blocked(tmp_path: Path) -> None:
    sandbox = seed_sandbox(tmp_path / "sandbox", reset=True)
    (sandbox / "desktop.ini").write_text("[.ShellClassInfo]\n", encoding="utf-8")
    (sandbox / "Thumbs.db").write_bytes(b"thumb")

    guard = PathGuard([sandbox])
    tools = FilesystemTools(guard, dry_run=False)

    entries = tools.list_dir({"path": "."})["entries"]
    assert not any("desktop.ini" in e for e in entries)
    assert not any("Thumbs.db" in e for e in entries)

    with pytest.raises(SafetyError):
        tools.move_or_rename({"source": "desktop.ini", "destination": "trash/desktop.ini"})

    with pytest.raises(SafetyError):
        tools.trash_file({"path": "Thumbs.db"})


def test_history_record_and_undo_restores_exact_state(tmp_path: Path) -> None:
    from local_agent.history import HistoryStore

    sandbox = seed_sandbox(tmp_path / "sandbox", reset=True)
    before = {p.relative_to(sandbox).as_posix() for p in sandbox.rglob("*") if p.is_file()}

    guard = PathGuard([sandbox])
    tools = FilesystemTools(guard, dry_run=False)
    tools.create_dir({"path": "finance"})
    tools.move_or_rename(
        {"source": "receipt_2026_03_coffee.txt", "destination": "finance/receipt_2026_03_coffee.txt"}
    )
    tools.move_or_rename(
        {"source": "backup_script.py", "destination": "code/backup_script.py"}
    )

    store = HistoryStore(tmp_path / ".local_agent_history.json")
    store.record_run("test org", [sandbox], tools.executed_ops)

    # Dry-run undo should not mutate disk
    preview = store.undo_last(dry_run=True)
    assert preview["ok"] is True
    assert (sandbox / "finance" / "receipt_2026_03_coffee.txt").exists()

    # Live undo restores files and removes newly emptied folders
    res = store.undo_last(dry_run=False)
    assert res["ok"] is True
    after = {p.relative_to(sandbox).as_posix() for p in sandbox.rglob("*") if p.is_file()}
    assert after == before
    assert not (sandbox / "finance").exists()
    assert not (sandbox / "code").exists()
    assert store.peek_last() is None


def test_batch_approval_groups_single_turn_mutations(tmp_path: Path) -> None:
    from local_agent.agent import LocalAgent
    from local_agent.client import ParsedToolCall, TurnResponse
    from local_agent.config import AgentConfig

    sandbox = seed_sandbox(tmp_path / "sandbox", reset=True)
    batches_seen: list[int] = []

    def reject_batch(calls: list[tuple[str, dict]]) -> list[bool]:
        batches_seen.append(len(calls))
        return [False] * len(calls)

    cfg = AgentConfig(
        allowed_roots=[sandbox],
        history_file=tmp_path / "hist.json",
        enable_windows_tools=False,
    )
    agent = LocalAgent(cfg, batch_approval_callback=reject_batch)

    turns = iter(
        [
            TurnResponse(
                content="",
                thinking="",
                tool_calls=[
                    ParsedToolCall(id="c1", name="create_dir", arguments={"path": "finance"}),
                    ParsedToolCall(
                        id="c2",
                        name="move_or_rename",
                        arguments={
                            "source": "receipt_2026_03_coffee.txt",
                            "destination": "finance/receipt_2026_03_coffee.txt",
                        },
                    ),
                ],
            ),
            TurnResponse(content="Understood, nothing changed.", thinking=""),
        ]
    )
    agent.llm.chat = lambda messages, tools=None: next(turns)  # type: ignore[method-assign]

    res = agent.run("Organize receipts")
    assert batches_seen == [2]
    assert res.recorded_mutations == 0
    assert (sandbox / "receipt_2026_03_coffee.txt").exists()
    assert not (sandbox / "finance").exists()


def test_multiturn_memory_clear_and_thinking_toggle(tmp_path: Path) -> None:
    from local_agent.agent import LocalAgent
    from local_agent.client import TurnResponse
    from local_agent.config import AgentConfig

    sandbox = seed_sandbox(tmp_path / "sandbox", reset=True)
    cfg = AgentConfig(
        allowed_roots=[sandbox],
        history_file=tmp_path / "hist.json",
        enable_windows_tools=False,
        enable_thinking=False,
        max_context_chars=1200,
    )
    agent = LocalAgent(cfg)
    seen_message_counts: list[int] = []
    seen_thinking_flags: list[bool | None] = []

    def fake_chat(messages, tools=None):
        seen_message_counts.append(len(messages))
        seen_thinking_flags.append(agent.config.enable_thinking)
        return TurnResponse(content="Ack " + ("x" * 200), thinking="")

    agent.llm.chat = fake_chat  # type: ignore[method-assign]

    agent.run("First turn", keep_history=True)
    agent.set_thinking(True)
    agent.run("Second turn", keep_history=True)
    assert seen_message_counts == [2, 4]
    assert seen_thinking_flags == [False, True]

    # Reset clears conversation back to fresh system + user
    agent.reset_conversation()
    agent.set_thinking(False)
    agent.run("Fresh turn", keep_history=True)
    assert seen_message_counts[-1] == 2
    assert seen_thinking_flags[-1] == False
