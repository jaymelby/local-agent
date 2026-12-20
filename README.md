# local-agent

Safe local file-management and Windows desktop inspection harness + benchmark suite for local LLMs running on LM Studio (tested on Intel Core Ultra 7 258V / Arc 140V Vulkan).

See [`BENCHMARK_RESULTS.md`](./BENCHMARK_RESULTS.md) for full head-to-head benchmark results across `ornith-1.5-9b`, `nemotron-3.5-bolt-e4b-artemis`, `gemma-4-12b-qat`, `qwen3.5-9b`, and `lfm2-24b-a2b`, and [`BACKLOG.md`](./BACKLOG.md) for planned future upgrades.

---

## Quick Start

### 1. Load the recommended model in LM Studio
```powershell
lms load ornith-1.5-9b --gpu max -c 32768 --identifier ornith-1.5-9b -y
```
*(Or load `nemotron-3.5-bolt-e4b-artemis` for ultra-fast responses + vision, or `google/gemma-4-12b-qat` for vision with higher accuracy.)*

### 2. Run in your Browser (Localhost Web UI — Recommended)

Launch the loopback-only (`127.0.0.1`) web UI with live streaming progress, elapsed timer, Markdown tables/code rendering, **Stop Run** mid-stream cancel, native Windows folder picker (`Browse…`), in-browser Recipe Editor (`+ New` / edit `✎`), **Foundry Local** auto-discovery, inline batch-approval checkboxes, and a **Stop Server & Close Page** button:

```powershell
# Launch and open http://127.0.0.1:8765 automatically
uv run --no-sync local-agent --web --root "$env:USERPROFILE\Downloads"

# Or run the module directly (avoids OneDrive .venv lock warnings)
.\.venv\Scripts\python.exe -m local_agent.web --port 8765 --root "$env:USERPROFILE\Downloads"

# Optional: Install a Windows Start Menu shortcut ("Local Agent")
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\install_shortcut.ps1
```

### 3. Or Run in PowerShell CLI (with Live Progress Spinner)

```powershell
# Interactive mode (multi-turn memory, live spinner, single batch approval table, reversible --undo)
uv run --no-sync local-agent --model ornith-1.5-9b --no-think

# Dry-run planning mode (never writes to disk)
uv run --no-sync local-agent --model ornith-1.5-9b --dry-run --no-think "Audit the sandbox folder, find duplicates, and plan how to organize it."

# Reset the sample sandbox folder anytime
uv run --no-sync local-agent --seed-sandbox

# Preview or revert the most recent executed run
uv run --no-sync local-agent --undo --dry-run
uv run --no-sync local-agent --undo
```

**Interactive REPL commands:**
- `/recipes` — list saved Markdown playbooks in `./recipes`
- `/run <name> [notes]` — run a saved recipe (e.g. `/run clean-downloads`, `/run receipt-rollup`, `/run clipboard-to-note`)
- `/think` — toggle reasoning on/off (`reasoning_effort="none"` vs `"medium"`)
- `/think <prompt>` — run a single prompt with reasoning ON, then restore your previous mode
- `/clear` — clear multi-turn conversation memory
- `/undo` — preview and revert the last executed file run
- `/help` / `exit`

**Run a recipe directly from CLI:**
```powershell
uv run local-agent --list-recipes
uv run local-agent --model ornith-1.5-9b --no-think --recipe receipt-rollup --root "$env:USERPROFILE\Downloads\Finance_CSV"
```

### 3. Expand to real folders when ready
Pass one or more `--root` flags (keep `--dry-run` on first, or omit `--yes` so proposed actions are presented in a single batch approval table):
```powershell
uv run local-agent --model ornith-1.5-9b --no-think --root "$env:USERPROFILE\Downloads"
```

---

## Using with Microsoft Foundry Local (No Hugging Face Needed)

If you use **Microsoft Foundry Local** (e.g., on an enterprise/work laptop with Intel OpenVINO, DirectML, CUDA, or QNN NPU acceleration), `local-agent` works out of the box against Foundry Local's OpenAI-compatible `/v1` server.

### Recommended Foundry Local Catalog Models
- **`Qwen3.5 9B`** *(top pick)* — same base architecture as `Ornith-1.5-9B`; scored 4/4 (12/12 file org, batched tool calls) in our local benchmark.
- **`Qwen2.5 7B / 14B Instruct`** or **`Qwen2.5 Coder 7B`** — verified native OpenAI-style tool calling.
- **`Phi-4 Mini Instruct`** (~4.6 GB) — lightweight fallback with native tool-calling support.
- **`Gemma 4 E2B (IT)`** — ultra-light multimodal option for basic image reading.

### Run Against Foundry Local
```powershell
# 1. Inspect available models and verify tool-calling support
foundry model list
foundry model info qwen3.5-9b

# 2. Load a model and check the active local server URL & exact loaded model ID
foundry model load qwen3.5-9b
foundry service status         # e.g. http://127.0.0.1:56009
foundry model list --loaded    # copy the exact loaded model ID

# 3. Point local-agent at Foundry Local
uv run local-agent `
  --base-url "http://127.0.0.1:<PORT>/v1" `
  --model "<exact-loaded-model-id>" `
  --no-think `
  --root "$env:USERPROFILE\Downloads"
```

*(Note: `local-agent` automatically falls back if a backend does not support the `reasoning_effort` parameter, so `--no-think` is safe to pass across LM Studio, Foundry Local, and Ollama.)*

---

## Safety Guardrails

- **Strict directory allowlist (`PathGuard`):** Every path is canonicalized and verified inside `--root` (defaults to `./sandbox`). Blocks `..` traversal, symlink escapes, Windows device paths (`\\.\`), and malformed tool-call characters (`"`, `”`, `<|`, newlines).
- **OS metadata protection:** `desktop.ini`, `Thumbs.db`, `.DS_Store`, and `NTUSER.DAT` are hidden from directory listings and blocked from being moved or trashed.
- **Batch approval table + reversible `--undo`:** Multi-file tool batches are displayed in one summary table (`y` = approve all / `n` = cancel / `s` = step-by-step), and every executed move/folder creation is logged to `.local_agent_history.json` so you can revert a run with `uv run local-agent --undo`.
- **Recycle Bin only:** `trash_file` uses `send2trash` (OS Recycle Bin) — there is no permanent delete tool, and allowed root folders can never be moved or trashed.
- **No silent overwrites:** `move_or_rename` and `write_text_file` refuse to overwrite existing files by default; newly created files from `write_text_file` are tracked for `--undo`.
- **Offline document, OCR, semantic search & archive intelligence:** `read_document` extracts text and tables locally from `.pdf` (with automatic sub-second offline Windows OCR via `pypdfium2` + `Windows.Media.Ocr` for scanned PDFs and `.png`/`.jpg`/`.webp` receipts/screenshots), `.docx`, `.xlsx`, and `.pptx`; `search_in_files` handles fast keyword/regex search while `semantic_search_files` builds an incremental local SQLite vector index (via `text-embedding-nomic-embed-text-v1.5`) for conceptual queries; `inspect_zip` + `find_near_duplicates` verify 100%-extracted `.zip` archives and `(1)`/same-size duplicate installers before recommending Recycle Bin cleanup.
- **Multi-root NAS / backup folder sync:** Add multiple Allowed Folders in the Web UI (or via repeatable `--root` flags), save 1-click **Workspace Profiles** (`.local_agent_profiles.json`), use `compare_directories` for fast parallel diffs + destination free-space checks, and `copy_missing_files` (or the `nas-backup-sync` recipe) for approval-gated, copy-only syncing.
- **Opt-in Playwriter Browser Bridge (read-only):** Enable **Browser tools (Playwriter)** in the sidebar (or `--browser-tools` in CLI) to expose `list_browser_tabs` and `read_browser_tab` (plus the `summarize-tabs` recipe) so your local model can summarize attached Chrome tabs straight into local Markdown notes. Disabled by default for clean work-laptop usage.
- **Safe Windows desktop & clipboard bridge:** `list_open_windows`, `inspect_window_ui`, and `read_clipboard` are read-only; `write_clipboard` and `open_path` require approval, and `open_path` blocks direct execution of `.exe`/`.msi`/script files (allowing safe Explorer reveal instead).

---

## LM Studio Built-in MCP Setup

`%USERPROFILE%\.lmstudio\mcp.json` can be configured with two hardened MCP servers:

1. **`filesystem`** (`@modelcontextprotocol/server-filesystem`) — strictly scoped to your sandbox or chosen folder (e.g., `<repo-path>/sandbox`).
2. **`windows-mcp`** (`uvx windows-mcp serve --transport stdio --exclude-tools PowerShell,Registry,FileSystem,Process`) — exposes 16 Windows UI Automation controls (`App`, `Snapshot`, `Screenshot`, `Click`, `Type`, `Scroll`, `Shortcut`, etc.) while **explicitly blocking** arbitrary PowerShell, Registry, Process, and unscoped FileSystem access.

To use them inside LM Studio's GUI:
1. Open LM Studio → reload/restart if it was already open so it picks up `mcp.json`.
2. Load **`ornith-1.5-9b`** (or **`nemotron-3.5-bolt-e4b-artemis`**) at **32,768** context with Vulkan GPU offload.
3. In Chat → right-hand **Program / Integrations** panel, verify `filesystem` and `windows-mcp` are toggled on. LM Studio will prompt for your approval before each tool call.
4. When you're comfortable, add another folder (e.g., your `Downloads` directory) to the `filesystem` args array in `mcp.json`.

*(Optional: for terminal/PowerShell capabilities later, you can add `@wonderwhy-er/desktop-commander@latest` to `mcp.json`, or use **Goose** pointed at `http://127.0.0.1:1234/v1`.)*

---

## Running Tests & Benchmarks

```powershell
# Unit tests (safety guardrails, dry-run/live FS ops, tool parsers, Windows enumeration)
uv run pytest -v

# Re-run live LM Studio benchmark suite
uv run python scripts/benchmark.py --models-json scripts/bench_new.json --out benchmark_new.json --context 16384
```
