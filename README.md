# local-agent

Safe local file-management and Windows desktop inspection harness + benchmark suite for local LLMs running on LM Studio (tested on Intel Core Ultra 7 258V / Arc 140V Vulkan).

See [`BENCHMARK_RESULTS.md`](./BENCHMARK_RESULTS.md) for full head-to-head benchmark results across `ornith-1.5-9b`, `nemotron-3.5-bolt-e4b-artemis`, `gemma-4-12b-qat`, `qwen3.5-9b`, and `lfm2-24b-a2b`.

---

## Quick Start

### 1. Load the recommended model in LM Studio
```powershell
lms load ornith-1.5-9b --gpu max -c 32768 --identifier ornith-1.5-9b -y
```
*(Or load `nemotron-3.5-bolt-e4b-artemis` for ultra-fast responses + vision, or `google/gemma-4-12b-qat` for vision with higher accuracy.)*

### 2. Run `local-agent` safely against `./sandbox`

```powershell
# Interactive mode (multi-turn memory, single batch approval table, reversible --undo)
uv run local-agent --model ornith-1.5-9b --no-think

# Dry-run planning mode (never writes to disk)
uv run local-agent --model ornith-1.5-9b --dry-run --no-think "Audit the sandbox folder, find duplicates, and plan how to organize it."

# Reset the sample sandbox folder anytime
uv run local-agent --seed-sandbox

# Preview or revert the most recent executed run
uv run local-agent --undo --dry-run
uv run local-agent --undo
```

**Interactive REPL commands:**
- `/think` — toggle reasoning on/off (`reasoning_effort="none"` vs `"medium"`)
- `/think <prompt>` — run a single prompt with reasoning ON, then restore your previous mode
- `/clear` — clear multi-turn conversation memory
- `/undo` — preview and revert the last executed file run
- `/help` / `exit`

### 3. Expand to real folders when ready
Pass one or more `--root` flags (keep `--dry-run` on first, or omit `--yes` so proposed actions are presented in a single batch approval table):
```powershell
uv run local-agent --model ornith-1.5-9b --no-think --root "$env:USERPROFILE\Downloads"
```

---

## Safety Guardrails

- **Strict directory allowlist (`PathGuard`):** Every path is canonicalized and verified inside `--root` (defaults to `./sandbox`). Blocks `..` traversal, symlink escapes, Windows device paths (`\\.\`), and malformed tool-call characters (`"`, `”`, `<|`, newlines).
- **OS metadata protection:** `desktop.ini`, `Thumbs.db`, `.DS_Store`, and `NTUSER.DAT` are hidden from directory listings and blocked from being moved or trashed.
- **Batch approval table + reversible `--undo`:** Multi-file tool batches are displayed in one summary table (`y` = approve all / `n` = cancel / `s` = step-by-step), and every executed move/folder creation is logged to `.local_agent_history.json` so you can revert a run with `uv run local-agent --undo`.
- **Recycle Bin only:** `trash_file` uses `send2trash` (OS Recycle Bin) — there is no permanent delete tool, and allowed root folders can never be moved or trashed.
- **No silent overwrites:** `move_or_rename` refuses to overwrite existing destination files.
- **Read-only Windows inspection:** `list_open_windows` and `inspect_window_ui` inspect visible windows and Windows UI Automation trees without sending synthetic clicks or keystrokes.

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
