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

    # Legitimate Unicode curly quotes in book/media titles should be allowed
    book = guard.resolve_path("World War I - The \u201cGreat War\u201d.mp3")
    assert book.parent == sandbox.resolve()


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


def test_read_document_pdf_docx_xlsx_pptx_and_write_undo(tmp_path: Path) -> None:
    import zipfile
    import docx
    import openpyxl
    from pypdf import PdfWriter
    from local_agent.history import HistoryStore

    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()

    # Create a real DOCX with paragraph + table
    doc = docx.Document()
    doc.add_paragraph("Acme Contract Summary 2026")
    tbl = doc.add_table(rows=2, cols=2)
    tbl.cell(0, 0).text = "Item"
    tbl.cell(0, 1).text = "Cost"
    tbl.cell(1, 0).text = "Support"
    tbl.cell(1, 1).text = "$250.00"
    doc.save(str(sandbox / "contract.docx"))

    # Create a real XLSX
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Budget"
    ws.append(["Category", "Amount"])
    ws.append(["Cloud", 120.0])
    wb.save(str(sandbox / "budget.xlsx"))

    # Create a minimal valid PPTX zip
    with zipfile.ZipFile(sandbox / "deck.pptx", "w") as zf:
        zf.writestr(
            "ppt/slides/slide1.xml",
            '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            "<a:t>Quarterly Local AI Roadmap</a:t></p:sld>",
        )

    # Create a valid 1-page blank PDF (verifies pypdf reader path)
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    with (sandbox / "sample.pdf").open("wb") as f:
        writer.write(f)

    guard = PathGuard([sandbox])
    tools = FilesystemTools(guard, dry_run=False)

    r_docx = tools.read_document({"path": "contract.docx"})
    assert r_docx["format"] == "docx"
    assert "Acme Contract Summary 2026" in r_docx["content"]
    assert "$250.00" in r_docx["content"]

    r_xlsx = tools.read_document({"path": "budget.xlsx"})
    assert r_xlsx["format"] == "xlsx"
    assert "Cloud | 120" in r_xlsx["content"]

    r_pptx = tools.read_document({"path": "deck.pptx"})
    assert r_pptx["format"] == "pptx"
    assert "Quarterly Local AI Roadmap" in r_pptx["content"]

    r_pdf = tools.read_document({"path": "sample.pdf"})
    assert r_pdf["format"] == "pdf"
    assert r_pdf["total_pages"] == 1

    # Guarded write_text_file: create new, block overwrite unless explicit, undo removes newly created file
    w = tools.write_text_file({"path": "notes/summary.md", "content": "# Summary\nHello"})
    assert w["status"] == "written"
    assert (sandbox / "notes" / "summary.md").read_text(encoding="utf-8") == "# Summary\nHello"

    with pytest.raises(FileExistsError):
        tools.write_text_file({"path": "notes/summary.md", "content": "new"})

    with pytest.raises(SafetyError):
        tools.write_text_file({"path": "desktop.ini", "content": "nope"})

    store = HistoryStore(tmp_path / "hist.json")
    store.record_run("write test", [sandbox], tools.executed_ops)
    undo_res = store.undo_last(dry_run=False)
    assert undo_res["ok"] is True
    assert not (sandbox / "notes" / "summary.md").exists()


def test_clipboard_roundtrip_and_open_path_guard(tmp_path: Path) -> None:
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()
    (sandbox / "readme.txt").write_text("hi", encoding="utf-8")
    (sandbox / "installer.exe").write_bytes(b"MZ")

    guard = PathGuard([sandbox])
    win = WindowsInspectTools(guard, dry_run=True)

    # open_path blocks direct execution of .exe, allows reveal_in_explorer and normal files in dry-run
    with pytest.raises(SafetyError):
        win.open_path({"path": "installer.exe"})

    rev = win.open_path({"path": "installer.exe", "reveal_in_explorer": True})
    assert rev["status"] == "dry_run"
    assert rev["reveal_in_explorer"] is True

    ok_open = win.open_path({"path": "readme.txt"})
    assert ok_open["status"] == "dry_run"

    with pytest.raises(SafetyError):
        win.open_path({"path": "C:\\Windows\\notepad.exe"})

    # Clipboard live round-trip (preserves and restores user's existing clipboard text)
    live_win = WindowsInspectTools(guard, dry_run=False)
    original = live_win.read_clipboard({})
    try:
        marker = "local-agent-clipboard-test-ok"
        w = live_win.write_clipboard({"text": marker})
        assert w["status"] == "copied_to_clipboard"
        r = live_win.read_clipboard({})
        assert r["has_text"] is True
        assert r["content"] == marker
    finally:
        if original.get("has_text"):
            live_win.write_clipboard({"text": original["content"]})


def test_recipes_discovery_and_loading(tmp_path: Path) -> None:
    from local_agent.recipes import list_recipes, load_recipe

    recs = list_recipes()
    names = {r.name for r in recs}
    assert {"clean-downloads", "receipt-rollup", "clipboard-to-note"}.issubset(names)

    rec = load_recipe("receipt-rollup", extra_instructions="Focus on Q2.")
    assert "expenses_summary.csv" in rec.prompt
    assert "Focus on Q2." in rec.prompt

    with pytest.raises(FileNotFoundError):
        load_recipe("does-not-exist")


def test_web_bridge_auth_and_sse_streaming_with_approval(tmp_path: Path) -> None:
    import json
    import threading
    from fastapi.testclient import TestClient
    from local_agent.client import ParsedToolCall, TurnResponse
    from local_agent.config import AgentConfig
    from local_agent.web import create_app, run_web_server

    sandbox = seed_sandbox(tmp_path / "sandbox", reset=True)
    cfg = AgentConfig(
        allowed_roots=[sandbox],
        history_file=tmp_path / "hist.json",
        enable_windows_tools=False,
        enable_thinking=False,
    )
    app, state = create_app(cfg)

    # Loopback safety guard
    with pytest.raises(ValueError):
        run_web_server(host="0.0.0.0", port=8765, open_browser=False)

    # Mock LLM turns: create_dir('finance') -> wait for browser approval -> final text
    turns = iter(
        [
            TurnResponse(
                content="",
                thinking="",
                tool_calls=[
                    ParsedToolCall(id="w1", name="create_dir", arguments={"path": "finance"})
                ],
                latency_s=0.1,
                gen_tok_per_s=20.0,
            ),
            TurnResponse(
                content="Created finance folder.",
                thinking="",
                latency_s=0.1,
                gen_tok_per_s=20.0,
            ),
        ]
    )
    state.agent.llm.chat = lambda messages, tools=None, on_token=None, cancel_event=None: next(turns)  # type: ignore[method-assign]

    client = TestClient(app)

    # HTML serves injected token
    r_index = client.get("/")
    assert r_index.status_code == 200
    assert state.token in r_index.text

    # Missing token blocked on mutating endpoints
    assert client.post("/api/clear").status_code == 403

    # Valid token accepted
    hdrs = {"X-Local-Agent-Token": state.token}
    assert client.post("/api/clear", headers=hdrs).status_code == 200

    # Stream SSE chat and resolve approval asynchronously
    events: list[dict] = []
    with client.stream(
        "POST", "/api/chat/stream", headers=hdrs, json={"prompt": "Make finance folder"}
    ) as resp:
        assert resp.status_code == 200
        for line in resp.iter_lines():
            if not line.startswith("data: "):
                continue
            ev = json.loads(line[6:])
            events.append(ev)
            if ev["type"] == "approval_request":
                aid = ev["approval_id"]
                # Approve from background thread so stream doesn't block
                threading.Thread(
                    target=lambda a=aid: client.post(
                        f"/api/approve/{a}", headers=hdrs, json={"decisions": [True]}
                    ),
                    daemon=True,
                ).start()

    types = [e["type"] for e in events]
    assert "step_start" in types
    assert "approval_request" in types
    assert "tool_end" in types
    assert "done" in types
    assert (sandbox / "finance").is_dir()


def test_web_recipe_crud_folder_picker_and_shutdown(tmp_path: Path) -> None:
    import time
    from fastapi.testclient import TestClient
    from local_agent.config import AgentConfig
    from local_agent.web import create_app

    sandbox = seed_sandbox(tmp_path / "sandbox", reset=True)
    recipes_dir = tmp_path / "recipes"
    recipes_dir.mkdir()
    picked_dir = tmp_path / "chosen_folder"
    picked_dir.mkdir()
    shutdown_called = {"flag": False}

    cfg = AgentConfig(
        allowed_roots=[sandbox],
        history_file=tmp_path / "hist.json",
        enable_windows_tools=False,
    )
    app, state = create_app(
        cfg,
        recipes_dir=recipes_dir,
        shutdown_callback=lambda: shutdown_called.__setitem__("flag", True),
        folder_picker=lambda initial: str(picked_dir),
    )
    client = TestClient(app)
    hdrs = {"X-Local-Agent-Token": state.token}

    # 1. Create recipe + verify persisted + edit + block traversal slug + delete
    r_bad = client.post(
        "/api/recipes",
        headers=hdrs,
        json={"name": "../escape", "title": "Bad", "prompt": "nope"},
    )
    assert r_bad.status_code == 400

    r_create = client.post(
        "/api/recipes",
        headers=hdrs,
        json={"name": "weekly-sweep", "title": "Weekly Sweep", "prompt": "1. List files.\n2. Sort them."},
    )
    assert r_create.status_code == 200
    assert (recipes_dir / "weekly-sweep.md").is_file()

    r_get = client.get("/api/recipes/weekly-sweep")
    assert r_get.status_code == 200
    assert r_get.json()["title"] == "Weekly Sweep"

    r_edit = client.post(
        "/api/recipes",
        headers=hdrs,
        json={"name": "weekly-sweep", "title": "Weekly Sweep v2", "prompt": "Updated prompt."},
    )
    assert r_edit.status_code == 200
    assert client.get("/api/recipes/weekly-sweep").json()["title"] == "Weekly Sweep v2"

    r_del = client.delete("/api/recipes/weekly-sweep", headers=hdrs)
    assert r_del.status_code == 200
    assert not (recipes_dir / "weekly-sweep.md").exists()

    # 2. Folder picker requires token and returns selected directory
    assert client.post("/api/pick-folder", json={}).status_code == 403
    r_pick = client.post("/api/pick-folder", headers=hdrs, json={"initial_dir": str(sandbox)})
    assert r_pick.status_code == 200
    assert r_pick.json() == {"cancelled": False, "path": str(picked_dir)}

    # 3. Shutdown requires token and schedules clean server exit callback
    assert client.post("/api/shutdown").status_code == 403
    r_stop = client.post("/api/shutdown", headers=hdrs)
    assert r_stop.status_code == 200
    time.sleep(0.35)
    assert shutdown_called["flag"] is True


def test_archive_near_duplicate_and_content_search_tools(tmp_path: Path) -> None:
    import zipfile
    import docx

    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()

    # Build a zip and an already-extracted sibling folder
    extracted = sandbox / "project_alpha"
    extracted.mkdir()
    (extracted / "README.md").write_text("Claim E2J79746 timeline notes.", encoding="utf-8")
    (extracted / "data.txt").write_text("hello world", encoding="utf-8")
    with zipfile.ZipFile(sandbox / "project_alpha.zip", "w") as zf:
        zf.writestr("project_alpha/README.md", "Claim E2J79746 timeline notes.")
        zf.writestr("project_alpha/data.txt", "hello world")

    # Near-duplicate installers & ignored node_modules file
    (sandbox / "Claude Setup.exe").write_bytes(b"A" * 512)
    (sandbox / "Claude Setup (1).exe").write_bytes(b"B" * 512)
    nm = sandbox / "project_alpha" / "node_modules" / "pkg"
    nm.mkdir(parents=True)
    (nm / "ignored.txt").write_text("Claim E2J79746 should be skipped here", encoding="utf-8")

    # DOCX with searchable text
    d = docx.Document()
    d.add_paragraph("Reference: Claim E2J79746 approved on 2026-05-15.")
    d.save(str(sandbox / "claim_update.docx"))

    guard = PathGuard([sandbox])
    tools = FilesystemTools(guard, dry_run=False)

    # 1. inspect_zip detects 100% extraction in sibling folder
    zinfo = tools.inspect_zip({"path": "project_alpha.zip"})
    assert zinfo["file_count"] == 2
    assert zinfo["sibling_comparison"]["already_extracted_percent"] == 100.0

    # 2. find_near_duplicates catches (1) variant, same-size pair, and zip+sibling
    nd = tools.find_near_duplicates({"path": "."})
    assert any(g["base"] == "claude setup.exe" for g in nd["name_variant_groups"])
    assert any("Claude Setup.exe" in g["files"] for g in nd["same_size_groups"])
    assert any(z["zip"] == "project_alpha.zip" for z in nd["zips_with_matching_folder"])

    # 3. search_in_files finds matches across .md and .docx while skipping node_modules
    sr = tools.search_in_files({"query": "E2J79746", "path": "."})
    matched_paths = {m["path"] for m in sr["matches"]}
    assert "project_alpha/README.md" in matched_paths
    assert "claim_update.docx" in matched_paths
    assert not any("node_modules" in p for p in matched_paths)


def test_web_cancel_run_and_foundry_discovery(tmp_path: Path) -> None:
    import json
    import threading
    from fastapi.testclient import TestClient
    from local_agent.client import ParsedToolCall, TurnResponse
    from local_agent.config import AgentConfig
    from local_agent.web import create_app

    sandbox = seed_sandbox(tmp_path / "sandbox", reset=True)
    cfg = AgentConfig(
        allowed_roots=[sandbox],
        history_file=tmp_path / "hist.json",
        enable_windows_tools=False,
    )
    app, state = create_app(
        cfg,
        foundry_discoverer=lambda: {
            "found": True,
            "base_url": "http://127.0.0.1:56009/v1",
            "models": ["qwen3.5-9b-openvino-gpu"],
        },
    )
    client = TestClient(app)
    hdrs = {"X-Local-Agent-Token": state.token}

    # Foundry discovery updates base_url + model cleanly
    r_f = client.post("/api/discover-foundry", headers=hdrs)
    assert r_f.status_code == 200
    assert r_f.json()["found"] is True
    assert r_f.json()["state"]["base_url"] == "http://127.0.0.1:56009/v1"
    assert r_f.json()["state"]["model"] == "qwen3.5-9b-openvino-gpu"

    # Cancel active run while paused on an approval request
    turns = iter(
        [
            TurnResponse(
                content="",
                thinking="",
                tool_calls=[
                    ParsedToolCall(id="c1", name="create_dir", arguments={"path": "never_created"})
                ],
            )
        ]
    )
    state.agent.llm.chat = lambda messages, tools=None, on_token=None, cancel_event=None: next(turns)  # type: ignore[method-assign]

    events: list[dict] = []
    with client.stream("POST", "/api/chat/stream", headers=hdrs, json={"prompt": "Create dir"}) as resp:
        assert resp.status_code == 200
        for line in resp.iter_lines():
            if not line.startswith("data: "):
                continue
            ev = json.loads(line[6:])
            events.append(ev)
            if ev["type"] == "approval_request":
                threading.Thread(
                    target=lambda: client.post("/api/cancel", headers=hdrs),
                    daemon=True,
                ).start()

    done_events = [e for e in events if e["type"] == "done"]
    assert len(done_events) == 1
    assert done_events[0]["cancelled"] is True
    assert not (sandbox / "never_created").exists()


def test_compare_directories_and_copy_missing_files_multi_root(tmp_path: Path) -> None:
    primary = tmp_path / "primary_nas"
    backup = tmp_path / "backup_ssd"
    outside = tmp_path / "outside"
    for d in (primary, backup, outside):
        d.mkdir()

    # Shared book (identical)
    (primary / "BookA").mkdir()
    (primary / "BookA" / "ch1.mp3").write_bytes(b"123456")
    (backup / "BookA").mkdir()
    (backup / "BookA" / "ch1.mp3").write_bytes(b"123456")

    # Shared book with size mismatch (must NEVER be overwritten by copy_missing_files)
    (primary / "BookDiff").mkdir()
    (primary / "BookDiff" / "audio.m4b").write_bytes(b"ABCDEFGH")
    (backup / "BookDiff").mkdir()
    (backup / "BookDiff" / "audio.m4b").write_bytes(b"OLD")

    # Missing books in backup
    (primary / "BookNew1").mkdir()
    (primary / "BookNew1" / "part1.mp3").write_bytes(b"NEW_DATA_1")
    (primary / "BookNew2").mkdir()
    (primary / "BookNew2" / "part1.mp3").write_bytes(b"NEW_DATA_2")

    # Extra book only in backup (must NEVER be deleted)
    (backup / "BackupOnly").mkdir()
    (backup / "BackupOnly" / "old.mp3").write_bytes(b"KEEP_ME")

    guard = PathGuard([primary, backup])
    tools = FilesystemTools(guard, dry_run=False)

    # Rejects unallowed directory
    with pytest.raises(SafetyError):
        tools.compare_directories({"source": str(primary), "destination": str(outside)})

    # Compare accurately identifies missing, extra, and size mismatches
    diff = tools.compare_directories({"source": str(primary), "destination": str(backup)})
    assert diff["missing_count"] == 2
    assert {x["item"] for x in diff["missing_by_item"]} == {"BookNew1", "BookNew2"}
    assert diff["extra_in_destination_count"] == 1
    assert diff["size_mismatch_count"] == 1
    assert diff["destination_summary"]["enough_space_for_missing"] is True

    # Selective copy with include_items copies only BookNew1
    c1 = tools.copy_missing_files(
        {"source": str(primary), "destination": str(backup), "include_items": ["BookNew1"]}
    )
    assert c1["files_copied"] == 1
    assert (backup / "BookNew1" / "part1.mp3").read_bytes() == b"NEW_DATA_1"
    assert not (backup / "BookNew2").exists()

    # Copy all remaining missing copies BookNew2, preserves BookDiff & BackupOnly untouched
    c2 = tools.copy_missing_files({"source": str(primary), "destination": str(backup)})
    assert c2["files_copied"] == 1
    assert (backup / "BookNew2" / "part1.mp3").read_bytes() == b"NEW_DATA_2"
    assert (backup / "BookDiff" / "audio.m4b").read_bytes() == b"OLD"
    assert (backup / "BackupOnly" / "old.mp3").read_bytes() == b"KEEP_ME"


def test_scanned_pdf_and_image_offline_ocr(tmp_path: Path) -> None:
    from PIL import Image, ImageDraw, ImageFont

    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()

    # Render a clean synthetic scanned receipt image (and save as image-only PDF with zero text layer)
    img = Image.new("RGB", (900, 260), color="white")
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("arial.ttf", 44)
    except Exception:
        font = ImageFont.load_default(size=44)
    draw.text((40, 40), "ACME HARDWARE RECEIPT", fill="black", font=font)
    draw.text((40, 120), "DATE 2026-05-12  TOTAL 49.95", fill="black", font=font)

    png_path = sandbox / "receipt_scan.png"
    pdf_path = sandbox / "receipt_scan.pdf"
    img.save(png_path, format="PNG")
    img.save(pdf_path, format="PDF")

    guard = PathGuard([sandbox])
    tools = FilesystemTools(guard, dry_run=False)

    # 1. Image OCR
    r_img = tools.read_document({"path": "receipt_scan.png"})
    assert r_img["format"] == "image_ocr"
    assert r_img["ocr_used"] is True
    assert "ACME" in r_img["content"].upper()
    assert "49.95" in r_img["content"]

    # 2. Image-only scanned PDF triggers automatic OCR fallback
    r_pdf = tools.read_document({"path": "receipt_scan.pdf"})
    assert r_pdf["format"] == "pdf"
    assert r_pdf["ocr_used"] is True
    assert r_pdf["ocr_pages"] == [1]
    assert "ACME" in r_pdf["content"].upper()
    assert "49.95" in r_pdf["content"]

    # 3. search_in_files also finds text inside the scanned PDF
    sr = tools.search_in_files({"query": "HARDWARE", "path": "."})
    assert any(m["path"] == "receipt_scan.pdf" for m in sr["matches"])


def test_workspace_profiles_save_note_and_playwriter_bridge(tmp_path: Path) -> None:
    import json
    from fastapi.testclient import TestClient
    from local_agent.config import AgentConfig
    from local_agent.tools_browser import PlaywriterBrowserTools
    from local_agent.web import create_app

    sb1 = seed_sandbox(tmp_path / "sb1", reset=True)
    sb2 = tmp_path / "sb2"
    sb2.mkdir()

    # 1. PlaywriterBrowserTools with mocked runner (read-only tab listing + markdown reading)
    def fake_pw_runner(args: list[str], timeout_s: int = 25) -> tuple[int, str, str]:
        if args[:2] == ["session", "new"]:
            return 0, "Session 99 created.", ""
        code = args[-1]
        if "__PW_TABS__:" in code:
            tabs = [{"index": 0, "title": "GitHub", "url": "https://github.com/jaymelby/local-agent"}]
            return 0, f"Console output:\n[log] __PW_TABS__:{json.dumps(tabs)}\n", ""
        if "__PW_PAGE__:" in code:
            page = {
                "found": True,
                "title": "GitHub",
                "url": "https://github.com/jaymelby/local-agent",
                "truncated": False,
                "content": "# local-agent\nSafe local assistant.",
            }
            return 0, f"Console output:\n[log] __PW_PAGE__:{json.dumps(page)}\n", ""
        return 1, "", "unexpected"

    pw = PlaywriterBrowserTools(runner=fake_pw_runner)
    tlist = pw.list_browser_tabs({})
    assert tlist["connected"] is True
    assert tlist["count"] == 1
    tread = pw.read_browser_tab({"match": "github.com"})
    assert tread["found"] is True
    assert "Safe local assistant" in tread["content"]

    # 2. Web API: workspace profiles + browser tools opt-in toggle + 1-click Save .md
    cfg = AgentConfig(
        allowed_roots=[sb1],
        history_file=tmp_path / "hist.json",
        enable_windows_tools=False,
        enable_browser_tools=False,
    )
    app, state = create_app(cfg, profiles_file=tmp_path / "profiles.json")
    assert "list_browser_tabs" not in state.agent._tool_map

    client = TestClient(app)
    hdrs = {"X-Local-Agent-Token": state.token}

    # Enable browser tools & add second root, then save as profile
    r_cfg = client.post(
        "/api/config",
        headers=hdrs,
        json={"allowed_roots": [str(sb1), str(sb2)], "enable_browser_tools": True},
    )
    assert r_cfg.status_code == 200
    assert "list_browser_tabs" in state.agent._tool_map

    r_save = client.post("/api/profiles", headers=hdrs, json={"name": "Dual Sync"})
    assert r_save.status_code == 200
    assert any(p["name"] == "Dual Sync" for p in r_save.json()["state"]["profiles"])

    # Switch away, then re-apply saved profile
    client.post("/api/config", headers=hdrs, json={"allowed_roots": [str(sb1)], "enable_browser_tools": False})
    assert len(state.config.allowed_roots) == 1
    r_app = client.post("/api/profiles/Dual%20Sync/apply", headers=hdrs)
    assert r_app.status_code == 200
    assert len(state.config.allowed_roots) == 2
    assert state.config.enable_browser_tools is True

    # 1-click Save .md writes inside primary root notes/ and blocks traversal
    r_bad = client.post("/api/save-note", headers=hdrs, json={"filename": "../evil.md", "content": "nope"})
    assert r_bad.status_code == 400
    r_note = client.post("/api/save-note", headers=hdrs, json={"filename": "summary", "content": "# Hi"})
    assert r_note.status_code == 200
    assert (sb1 / "notes" / "summary.md").read_text(encoding="utf-8") == "# Hi"

    # Delete profile
    assert client.delete("/api/profiles/Dual%20Sync", headers=hdrs).status_code == 200


def test_semantic_index_incremental_caching_and_ranking(tmp_path: Path) -> None:
    from local_agent.semantic import SemanticIndex

    sandbox = seed_sandbox(tmp_path / "sandbox", reset=True)
    guard = PathGuard([sandbox])

    # Deterministic 3D toy embeddings: [finance, travel, coding]
    def fake_embed(texts: list[str]) -> list[list[float]]:
        vecs: list[list[float]] = []
        for t in texts:
            low = t.lower()
            v = [
                float(sum(low.count(w) for w in ("invoice", "receipt", "budget", "amount", "coffee", "$"))) + 0.01,
                float(sum(low.count(w) for w in ("banff", "trip", "photo", "camera", "outdoor", "vacation"))) + 0.01,
                float(sum(low.count(w) for w in ("python", "import", "backup", "pathlib", "script"))) + 0.01,
            ]
            vecs.append(v)
        return vecs

    idx = SemanticIndex(tmp_path / "idx.db", embed_fn=fake_embed)

    # Pass 1: indexes all supported files and ranks vacation_photo_info.txt #1 for travel query
    r1 = idx.search("outdoor camera vacation trip", sandbox, guard, top_k=3)
    assert r1["index_stats"]["newly_indexed"] >= 8
    assert r1["index_stats"]["cached_unchanged"] == 0
    assert r1["results"][0]["path"] == "vacation_photo_info.txt"

    # Pass 2: all unchanged files are served from SQLite cache (0 newly indexed)
    r2 = idx.search("python backup script", sandbox, guard, top_k=3)
    assert r2["index_stats"]["newly_indexed"] == 0
    assert r2["index_stats"]["cached_unchanged"] >= 8
    assert r2["results"][0]["path"] == "backup_script.py"


def test_ux_progress_callbacks_health_payload_and_ui_markup(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient
    from local_agent.config import AgentConfig
    from local_agent.history import HistoryStore
    from local_agent.semantic import SemanticIndex
    from local_agent.web import create_app

    # 1. copy_missing_files emits live progress strings
    src = tmp_path / "src_dir"
    dst = tmp_path / "dst_dir"
    src.mkdir()
    dst.mkdir()
    (src / "a.txt").write_text("alpha", encoding="utf-8")
    (src / "b.txt").write_text("beta", encoding="utf-8")

    guard = PathGuard([src, dst])
    fs_tools = FilesystemTools(guard, dry_run=False)
    copy_msgs: list[str] = []
    fs_tools.on_progress = copy_msgs.append
    res = fs_tools.copy_missing_files({"source": str(src), "destination": str(dst)})
    assert res["files_copied"] == 2
    assert any("Copying 1/2" in m for m in copy_msgs)
    assert any("Copying 2/2" in m for m in copy_msgs)

    # 2. SemanticIndex.search emits indexing & search progress strings
    sem_msgs: list[str] = []
    idx = SemanticIndex(tmp_path / "sem_prog.db", embed_fn=lambda texts: [[1.0, 0.2] for _ in texts])
    idx.search("alpha", src, guard, top_k=2, on_progress=sem_msgs.append)
    assert any("Indexing" in m for m in sem_msgs)
    assert any("Searching" in m for m in sem_msgs)

    # 3. Web UI /api/state health payload, /api/undo dry-run preview, and inline modal markup
    sandbox = seed_sandbox(tmp_path / "sandbox", reset=True)
    hist_path = tmp_path / "hist.json"
    cfg = AgentConfig(
        allowed_roots=[sandbox],
        history_file=hist_path,
        enable_windows_tools=False,
        enable_browser_tools=False,
    )
    app, state = create_app(cfg, profiles_file=tmp_path / "profiles.json")
    client = TestClient(app)
    hdrs = {"X-Local-Agent-Token": state.token}

    r_state = client.get("/api/state")
    assert r_state.status_code == 200
    payload = r_state.json()
    assert "health" in payload
    assert set(payload["health"].keys()) >= {
        "llm_connected",
        "model_count",
        "embeddings_available",
        "browser_enabled",
    }
    assert payload["health"]["browser_enabled"] is False
    assert "embedding_model" in payload

    # Verify UI markup has all 6 UX upgrades + collapsible thought process bubble and zero native dialogs
    html = client.get("/").text
    for marker in (
        "healthStrip",
        "activity-wrap",
        "thought-wrap",
        "thought-body",
        "undoModal",
        "dialogModal",
        "toastStack",
        "side-group",
    ):
        assert marker in html
    assert "window.prompt(" not in html
    assert "window.confirm(" not in html
    assert "window.alert(" not in html

    # Verify /api/undo dry_run preview leaves file intact until confirmed
    sb_tools = FilesystemTools(PathGuard([sandbox]), dry_run=False)
    sb_tools.create_dir({"path": "undo_preview_folder"})
    HistoryStore(hist_path).record_run("mkdir test", [sandbox], sb_tools.executed_ops)
    assert (sandbox / "undo_preview_folder").is_dir()

    r_prev = client.post("/api/undo", headers=hdrs, json={"dry_run": True})
    assert r_prev.status_code == 200
    assert r_prev.json()["ok"] is True
    assert r_prev.json()["dry_run"] is True
    assert (sandbox / "undo_preview_folder").is_dir()

    r_exec = client.post("/api/undo", headers=hdrs, json={"dry_run": False})
    assert r_exec.status_code == 200
    assert r_exec.json()["ok"] is True
    assert not (sandbox / "undo_preview_folder").exists()


def test_openui_local_bundle_csp_and_system_prompt(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient
    from local_agent.config import AgentConfig
    from local_agent.web import create_app

    sandbox = seed_sandbox(tmp_path / "sandbox", reset=True)
    cfg = AgentConfig(
        allowed_roots=[sandbox],
        history_file=tmp_path / "hist.json",
        enable_windows_tools=False,
        enable_openui=False,
    )
    app, state = create_app(cfg, profiles_file=tmp_path / "profiles.json")
    client = TestClient(app)
    hdrs = {"X-Local-Agent-Token": state.token}

    # 1. Strict local-only Content-Security-Policy prevents any outbound remote traffic
    r_index = client.get("/")
    assert r_index.status_code == 200
    csp = r_index.headers.get("content-security-policy", "")
    assert "connect-src 'self'" in csp
    assert "default-src 'self'" in csp
    assert "/static/openui/openui-bundle.js" in r_index.text
    assert "openuiToggle" in r_index.text

    # 2. Local OpenUI bundle assets are served directly from localhost
    assert client.get("/static/openui/openui-bundle.js").status_code == 200
    assert client.get("/static/openui/openui-bundle.css").status_code == 200

    # 3. Toggling enable_openui enables the tool-free OpenUI synthesis pass (Stage 2)
    from local_agent.client import TurnResponse

    r_on = client.post("/api/config", headers=hdrs, json={"enable_openui": True})
    assert r_on.status_code == 200
    assert r_on.json()["enable_openui"] is True
    assert r_on.json()["health"]["openui_enabled"] is True
    assert "openui-lang" in state.agent._load_openui_prompt()

    calls_seen: list[object] = []
    mock_turns = iter(
        [
            TurnResponse(content="Top files: a.txt (10 MB), b.txt (5 MB).", thinking="", latency_s=0.1, gen_tok_per_s=20.0),
            TurnResponse(
                content='root = Card([hdr])\nhdr = CardHeader("Top Files", "Summary")',
                thinking="",
                latency_s=0.1,
                gen_tok_per_s=20.0,
            ),
        ]
    )

    def fake_chat(messages, tools=None, on_token=None, cancel_event=None):
        calls_seen.append(tools)
        return next(mock_turns)

    state.agent.llm.chat = fake_chat  # type: ignore[method-assign]
    res = state.agent.run("Summarize files")
    assert len(calls_seen) == 2
    assert calls_seen[0] is not None  # Stage 1 has tools
    assert calls_seen[1] is None  # Stage 2 OpenUI synthesis is tool-free
    assert res.final_answer.startswith("root = Card(")

    # 4. Auto-recovery when model exhausts max_tokens inside <think> and returns empty content
    rec_turns = iter(
        [
            TurnResponse(content="", thinking="long thought...", raw_finish_reason="length", latency_s=0.1, gen_tok_per_s=15.0),
            TurnResponse(content="Recovered factual answer.", thinking="", latency_s=0.1, gen_tok_per_s=20.0),
            TurnResponse(
                content='root = Card([hdr])\nhdr = CardHeader("Recovered", "OK")',
                thinking="",
                latency_s=0.1,
                gen_tok_per_s=20.0,
            ),
        ]
    )
    force_flags: list[bool] = []

    def fake_recovery_chat(messages, tools=None, on_token=None, cancel_event=None, force_no_thinking=False):
        force_flags.append(force_no_thinking)
        return next(rec_turns)

    state.agent.llm.chat = fake_recovery_chat  # type: ignore[method-assign]
    res2 = state.agent.run("Complex dashboard")
    assert force_flags == [False, True, True]
    assert 'CardHeader("Recovered"' in res2.final_answer
