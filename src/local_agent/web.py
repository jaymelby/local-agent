from __future__ import annotations

import argparse
import asyncio
import json
import queue
import re
import secrets
import shutil
import subprocess
import threading
import webbrowser
from pathlib import Path
from typing import Any, Callable

import httpx
import uvicorn
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .agent import LocalAgent
from .config import AgentConfig
from .history import HistoryStore
from .profiles import ProfileStore
from .recipes import delete_recipe, list_recipes, load_recipe, save_recipe

_STATIC_DIR = Path(__file__).resolve().parent / "static"


class ConfigUpdate(BaseModel):
    base_url: str | None = None
    model: str | None = None
    allowed_roots: list[str] | None = None
    dry_run: bool | None = None
    enable_thinking: bool | None = None
    enable_browser_tools: bool | None = None
    enable_openui: bool | None = None


class ProfileSaveRequest(BaseModel):
    name: str


class SaveNoteRequest(BaseModel):
    filename: str
    content: str


class ChatRequest(BaseModel):
    prompt: str = ""
    recipe: str | None = None


class ApprovalDecision(BaseModel):
    decisions: list[bool]


class UndoRequest(BaseModel):
    dry_run: bool = False


class RecipeSaveRequest(BaseModel):
    name: str
    title: str
    prompt: str


class FolderPickRequest(BaseModel):
    initial_dir: str | None = None


class _PendingApproval:
    def __init__(self, count: int) -> None:
        self.event = threading.Event()
        self.decisions: list[bool] = [False] * count


def _pick_folder_windows(initial_dir: str | None = None) -> str | None:
    """Open the native Windows folder selection dialog via STA PowerShell."""
    init_path = ""
    if initial_dir:
        p = Path(initial_dir).expanduser()
        if p.is_dir():
            init_path = str(p.resolve()).replace("'", "''")
    ps_script = f"""
Add-Type -AssemblyName System.Windows.Forms
$owner = New-Object System.Windows.Forms.Form
$owner.TopMost = $true
$dlg = New-Object System.Windows.Forms.FolderBrowserDialog
$dlg.Description = 'Select Allowed Folder for local-agent'
$dlg.UseDescriptionForTitle = $true
$dlg.ShowNewFolderButton = $true
if ('{init_path}' -and (Test-Path '{init_path}')) {{
    $dlg.SelectedPath = '{init_path}'
}}
$res = $dlg.ShowDialog($owner)
$owner.Dispose()
if ($res -eq [System.Windows.Forms.DialogResult]::OK) {{
    Write-Output $dlg.SelectedPath
}}
"""
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-STA", "-Command", ps_script],
        capture_output=True,
        text=True,
        timeout=300,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "Folder picker failed.")
    selected = proc.stdout.strip()
    return selected if selected else None


def _discover_foundry_local() -> dict[str, Any]:
    """Detect a running Microsoft Foundry Local service URL and loaded models."""
    foundry_exe = shutil.which("foundry")
    if not foundry_exe:
        return {"found": False, "error": "Foundry CLI (`foundry`) not found on PATH."}
    url_match: str | None = None
    for subcmd in (["service", "status"], ["server", "status"]):
        try:
            proc = subprocess.run(
                [foundry_exe, *subcmd],
                capture_output=True,
                text=True,
                timeout=8,
            )
            combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
            m = re.search(r"https?://(?:127\.0\.0\.1|localhost):\d+", combined)
            if m:
                url_match = m.group(0).rstrip("/")
                break
        except Exception:
            continue
    if not url_match:
        return {
            "found": False,
            "error": "Foundry Local service is not running. Start it with `foundry service start` or `foundry model run qwen3.5-9b`.",
        }
    base_url = f"{url_match}/v1"
    models: list[str] = []
    try:
        r = httpx.get(f"{base_url}/models", timeout=3.0)
        if r.status_code == 200:
            data = r.json().get("data", [])
            models = [str(item["id"]) for item in data if isinstance(item, dict) and item.get("id")]
    except Exception:
        pass
    return {"found": True, "base_url": base_url, "models": models}


class WebBridgeState:
    """Thread-safe holder for the active LocalAgent session and pending UI approvals."""

    def __init__(
        self,
        config: AgentConfig,
        *,
        recipes_dir: Path | None = None,
        profiles_file: Path | None = None,
        shutdown_callback: Callable[[], None] | None = None,
        folder_picker: Callable[[str | None], str | None] | None = None,
        foundry_discoverer: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self.config = config
        self.recipes_dir = recipes_dir
        self.profiles = ProfileStore(profiles_file or (Path.cwd() / ".local_agent_profiles.json"))
        self.shutdown_callback = shutdown_callback
        self.folder_picker = folder_picker or _pick_folder_windows
        self.foundry_discoverer = foundry_discoverer or _discover_foundry_local
        self.token = secrets.token_urlsafe(24)
        self.lock = threading.Lock()
        self.run_lock = threading.Lock()
        self.active_cancel: threading.Event | None = None
        self.pending: dict[str, _PendingApproval] = {}
        self.agent = self._make_agent()

    def _make_agent(self) -> LocalAgent:
        return LocalAgent(self.config)

    def update_config(self, upd: ConfigUpdate) -> dict[str, Any]:
        with self.lock:
            if upd.base_url is not None and upd.base_url.strip():
                self.config.base_url = upd.base_url.strip().rstrip("/")
            if upd.model is not None and upd.model.strip():
                self.config.model = upd.model.strip()
            if upd.allowed_roots is not None:
                cleaned = [Path(p).expanduser().resolve() for p in upd.allowed_roots if p.strip()]
                if not cleaned:
                    raise ValueError("At least one valid root folder is required.")
                self.config.allowed_roots = cleaned
            if upd.dry_run is not None:
                self.config.dry_run = bool(upd.dry_run)
            if upd.enable_thinking is not None:
                self.config.enable_thinking = upd.enable_thinking
            if upd.enable_browser_tools is not None:
                self.config.enable_browser_tools = bool(upd.enable_browser_tools)
            if upd.enable_openui is not None:
                self.config.enable_openui = bool(upd.enable_openui)
            self.agent = self._make_agent()
            return self.snapshot()

    def fetch_models(self) -> list[str]:
        try:
            r = httpx.get(f"{self.config.base_url.rstrip('/')}/models", timeout=3.0)
            if r.status_code == 200:
                data = r.json().get("data", [])
                return [str(item["id"]) for item in data if isinstance(item, dict) and item.get("id")]
        except Exception:
            pass
        return []

    def snapshot(self) -> dict[str, Any]:
        history_path = self.config.history_file or (Path.cwd() / ".local_agent_history.json")
        last_undo = HistoryStore(history_path).peek_last()
        recipes = [
            {"name": r.name, "title": r.title, "prompt": r.prompt}
            for r in list_recipes(self.recipes_dir)
        ]
        user_home = Path.home()
        presets = [
            {"label": "Sandbox", "path": str((Path.cwd() / "sandbox").resolve())},
            {"label": "Downloads", "path": str((user_home / "Downloads").resolve())},
            {"label": "Documents", "path": str((user_home / "Documents").resolve())},
        ]
        available_models = self.fetch_models()
        emb_model = self.config.embedding_model.lower()
        emb_ready = any(m.lower() == emb_model or "embed" in m.lower() for m in available_models)
        openui_ready = (_STATIC_DIR / "openui" / "openui-bundle.js").is_file()
        return {
            "base_url": self.config.base_url,
            "model": self.config.model,
            "embedding_model": self.config.embedding_model,
            "allowed_roots": [str(r) for r in self.config.allowed_roots],
            "dry_run": self.config.dry_run,
            "enable_thinking": self.config.enable_thinking,
            "enable_browser_tools": self.config.enable_browser_tools,
            "enable_openui": self.config.enable_openui,
            "openui_available": openui_ready,
            "available_models": available_models,
            "health": {
                "llm_connected": len(available_models) > 0,
                "model_count": len(available_models),
                "embeddings_available": emb_ready,
                "browser_enabled": self.config.enable_browser_tools,
                "openui_enabled": self.config.enable_openui and openui_ready,
            },
            "recipes": recipes,
            "profiles": self.profiles.list_profiles(),
            "root_presets": [p for p in presets if Path(p["path"]).exists()],
            "last_undo": (
                {
                    "timestamp": last_undo.get("timestamp"),
                    "prompt": last_undo.get("prompt"),
                    "op_count": len(last_undo.get("operations", [])),
                }
                if last_undo
                else None
            ),
        }


def create_app(
    config: AgentConfig,
    *,
    recipes_dir: Path | None = None,
    profiles_file: Path | None = None,
    shutdown_callback: Callable[[], None] | None = None,
    folder_picker: Callable[[str | None], str | None] | None = None,
    foundry_discoverer: Callable[[], dict[str, Any]] | None = None,
) -> tuple[FastAPI, WebBridgeState]:
    state = WebBridgeState(
        config,
        recipes_dir=recipes_dir,
        profiles_file=profiles_file,
        shutdown_callback=shutdown_callback,
        folder_picker=folder_picker,
        foundry_discoverer=foundry_discoverer,
    )
    app = FastAPI(title="local-agent localhost bridge", docs_url=None, redoc_url=None)
    openui_dir = _STATIC_DIR / "openui"
    if openui_dir.is_dir():
        app.mount("/static/openui", StaticFiles(directory=str(openui_dir)), name="openui")

    _LOCAL_ONLY_CSP = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; "
        "font-src 'self' data:; "
        "connect-src 'self'; "
        "frame-ancestors 'none'; "
        "base-uri 'self'"
    )

    def _require_token(x_local_agent_token: str | None) -> None:
        if not x_local_agent_token or not secrets.compare_digest(x_local_agent_token, state.token):
            raise HTTPException(status_code=403, detail="Invalid or missing session token.")

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        html_path = _STATIC_DIR / "index.html"
        html = html_path.read_text(encoding="utf-8")
        html = html.replace("__LOCAL_AGENT_TOKEN__", state.token)
        return HTMLResponse(content=html, headers={"Content-Security-Policy": _LOCAL_ONLY_CSP})

    @app.get("/api/state")
    def get_state() -> dict[str, Any]:
        return state.snapshot()

    @app.post("/api/config")
    def post_config(
        upd: ConfigUpdate,
        x_local_agent_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _require_token(x_local_agent_token)
        try:
            return state.update_config(upd)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/pick-folder")
    async def post_pick_folder(
        req: FolderPickRequest,
        x_local_agent_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _require_token(x_local_agent_token)
        initial = req.initial_dir or (str(state.config.allowed_roots[0]) if state.config.allowed_roots else None)
        try:
            chosen = await asyncio.to_thread(state.folder_picker, initial)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc))
        if not chosen:
            return {"cancelled": True, "path": None}
        return {"cancelled": False, "path": chosen}

    @app.get("/api/recipes/{name}")
    def get_recipe(name: str) -> dict[str, Any]:
        try:
            rec = load_recipe(name, recipes_dir=state.recipes_dir)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        return {"name": rec.name, "title": rec.title, "prompt": rec.prompt}

    @app.post("/api/recipes")
    def post_recipe(
        req: RecipeSaveRequest,
        x_local_agent_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _require_token(x_local_agent_token)
        try:
            rec = save_recipe(req.name, req.title, req.prompt, recipes_dir=state.recipes_dir)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {
            "ok": True,
            "recipe": {"name": rec.name, "title": rec.title, "prompt": rec.prompt},
            "state": state.snapshot(),
        }

    @app.delete("/api/recipes/{name}")
    def remove_recipe(
        name: str,
        x_local_agent_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _require_token(x_local_agent_token)
        try:
            delete_recipe(name, recipes_dir=state.recipes_dir)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        return {"ok": True, "state": state.snapshot()}

    @app.post("/api/profiles")
    def post_profile(
        req: ProfileSaveRequest,
        x_local_agent_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _require_token(x_local_agent_token)
        try:
            saved = state.profiles.save_profile(
                req.name,
                base_url=state.config.base_url,
                model=state.config.model,
                allowed_roots=[str(r) for r in state.config.allowed_roots],
                dry_run=state.config.dry_run,
                enable_thinking=state.config.enable_thinking,
                enable_browser_tools=state.config.enable_browser_tools,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"ok": True, "profile": saved, "state": state.snapshot()}

    @app.post("/api/profiles/{name}/apply")
    def apply_profile(
        name: str,
        x_local_agent_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _require_token(x_local_agent_token)
        prof = state.profiles.get_profile(name)
        if prof is None:
            raise HTTPException(status_code=404, detail=f"Profile '{name}' not found.")
        try:
            new_state = state.update_config(
                ConfigUpdate(
                    base_url=prof.get("base_url"),
                    model=prof.get("model"),
                    allowed_roots=prof.get("allowed_roots"),
                    dry_run=prof.get("dry_run"),
                    enable_thinking=prof.get("enable_thinking"),
                    enable_browser_tools=prof.get("enable_browser_tools"),
                )
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"ok": True, "state": new_state}

    @app.delete("/api/profiles/{name}")
    def remove_profile(
        name: str,
        x_local_agent_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _require_token(x_local_agent_token)
        if not state.profiles.delete_profile(name):
            raise HTTPException(status_code=404, detail=f"Profile '{name}' not found.")
        return {"ok": True, "state": state.snapshot()}

    @app.post("/api/save-note")
    def post_save_note(
        req: SaveNoteRequest,
        x_local_agent_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _require_token(x_local_agent_token)
        raw_name = req.filename.strip()
        if not raw_name:
            raise HTTPException(status_code=400, detail="Filename is required.")
        if not raw_name.lower().endswith((".md", ".txt", ".csv")):
            raw_name += ".md"
        rel = raw_name if ("/" in raw_name or "\\" in raw_name) else f"notes/{raw_name}"
        try:
            was_dry = state.agent.fs_tools.dry_run
            state.agent.fs_tools.dry_run = False
            try:
                res = state.agent.fs_tools.write_text_file(
                    {"path": rel, "content": req.content, "overwrite": False}
                )
            finally:
                state.agent.fs_tools.dry_run = was_dry
            if state.agent.history is not None and state.agent.fs_tools.executed_ops:
                state.agent.history.record_run(
                    f"Saved note: {rel}",
                    list(state.agent.guard.allowed_roots),
                    [state.agent.fs_tools.executed_ops[-1]],
                )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {"ok": True, **res, "state": state.snapshot()}

    @app.post("/api/clear")
    def post_clear(x_local_agent_token: str | None = Header(default=None)) -> dict[str, Any]:
        _require_token(x_local_agent_token)
        state.agent.reset_conversation()
        return {"ok": True}

    @app.post("/api/cancel")
    def post_cancel(x_local_agent_token: str | None = Header(default=None)) -> dict[str, Any]:
        _require_token(x_local_agent_token)
        ev = state.active_cancel
        if ev is not None:
            ev.set()
        # Also unblock any pending approval wait immediately
        for pending in list(state.pending.values()):
            pending.decisions = [False] * len(pending.decisions)
            pending.event.set()
        return {"ok": True, "had_active_run": ev is not None}

    @app.post("/api/discover-foundry")
    async def post_discover_foundry(
        x_local_agent_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _require_token(x_local_agent_token)
        info = await asyncio.to_thread(state.foundry_discoverer)
        if not info.get("found"):
            return info
        upd = ConfigUpdate(
            base_url=info["base_url"],
            model=info["models"][0] if info.get("models") else None,
        )
        new_state = state.update_config(upd)
        return {**info, "state": new_state}

    @app.post("/api/undo")
    def post_undo(
        req: UndoRequest,
        x_local_agent_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _require_token(x_local_agent_token)
        history_path = state.config.history_file or (Path.cwd() / ".local_agent_history.json")
        res = HistoryStore(history_path).undo_last(dry_run=req.dry_run)
        return {**res, "state": state.snapshot()}

    @app.post("/api/shutdown")
    def post_shutdown(x_local_agent_token: str | None = Header(default=None)) -> dict[str, Any]:
        _require_token(x_local_agent_token)
        if state.shutdown_callback is not None:
            threading.Timer(0.25, state.shutdown_callback).start()
        return {"ok": True, "message": "Local server shutting down."}

    @app.post("/api/approve/{approval_id}")
    def post_approve(
        approval_id: str,
        body: ApprovalDecision,
        x_local_agent_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _require_token(x_local_agent_token)
        pending = state.pending.get(approval_id)
        if pending is None:
            raise HTTPException(status_code=404, detail="Approval request not found or already resolved.")
        pending.decisions = [bool(d) for d in body.decisions]
        pending.event.set()
        return {"ok": True}

    @app.post("/api/chat/stream")
    async def post_chat_stream(
        req: ChatRequest,
        x_local_agent_token: str | None = Header(default=None),
    ) -> StreamingResponse:
        _require_token(x_local_agent_token)

        prompt_text = req.prompt.strip()
        recipe_title: str | None = None
        if req.recipe:
            try:
                rec = load_recipe(
                    req.recipe,
                    recipes_dir=state.recipes_dir,
                    extra_instructions=prompt_text,
                )
            except (FileNotFoundError, ValueError) as exc:
                raise HTTPException(status_code=404, detail=str(exc))
            prompt_text = rec.prompt
            recipe_title = f"{rec.name} ({rec.title})"
        if not prompt_text:
            raise HTTPException(status_code=400, detail="Prompt or recipe is required.")

        event_q: queue.Queue[dict[str, Any] | None] = queue.Queue()

        def emit(ev: dict[str, Any]) -> None:
            event_q.put(ev)

        def ui_batch_approval(calls: list[tuple[str, dict[str, Any]]]) -> list[bool]:
            approval_id = secrets.token_hex(8)
            pending = _PendingApproval(len(calls))
            state.pending[approval_id] = pending
            emit(
                {
                    "type": "approval_request",
                    "approval_id": approval_id,
                    "actions": [
                        {"index": i, "tool": name, "arguments": args}
                        for i, (name, args) in enumerate(calls)
                    ],
                }
            )
            resolved = pending.event.wait(timeout=600)
            state.pending.pop(approval_id, None)
            if not resolved:
                return [False] * len(calls)
            decisions = pending.decisions
            if len(decisions) < len(calls):
                decisions = decisions + [False] * (len(calls) - len(decisions))
            return decisions[: len(calls)]

        def worker() -> None:
            if not state.run_lock.acquire(blocking=False):
                emit({"type": "error", "message": "Another run is already in progress. Wait for it to finish."})
                event_q.put(None)
                return
            cancel_ev = threading.Event()
            state.active_cancel = cancel_ev
            try:
                if recipe_title:
                    emit({"type": "info", "message": f"Running recipe: {recipe_title}"})
                state.agent.batch_approval_callback = ui_batch_approval
                res = state.agent.run(
                    prompt_text,
                    keep_history=True,
                    on_event=emit,
                    cancel_event=cancel_ev,
                )
                emit(
                    {
                        "type": "done",
                        "final_answer": res.final_answer,
                        "steps": res.steps,
                        "latency_s": res.total_latency_s,
                        "avg_tok_per_s": res.avg_tok_per_s,
                        "tool_call_count": len(res.tool_calls),
                        "recorded_mutations": res.recorded_mutations,
                        "cancelled": cancel_ev.is_set(),
                        "state": state.snapshot(),
                    }
                )
            except Exception as exc:
                resp = getattr(exc, "response", None)
                detail = getattr(resp, "text", None) or str(exc)
                emit({"type": "error", "message": f"{type(exc).__name__}: {detail[:900]}"})
            finally:
                state.active_cancel = None
                state.run_lock.release()
                event_q.put(None)

        threading.Thread(target=worker, daemon=True).start()

        async def sse_gen():
            while True:
                try:
                    ev = await asyncio.to_thread(event_q.get, True, 1.0)
                except queue.Empty:
                    yield ": keepalive\n\n"
                    continue
                if ev is None:
                    break
                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"

        return StreamingResponse(
            sse_gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return app, state


def run_web_server(
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    base_url: str = "http://127.0.0.1:1234/v1",
    model: str = "ornith-1.5-9b",
    roots: list[Path] | None = None,
    dry_run: bool = False,
    no_think: bool = True,
    open_browser: bool = True,
    recipes_dir: Path | None = None,
) -> None:
    if host not in {"127.0.0.1", "localhost"}:
        raise ValueError("For safety, local-agent web UI only binds to loopback (127.0.0.1 / localhost).")
    cfg = AgentConfig(
        base_url=base_url,
        model=model,
        allowed_roots=roots or [Path.cwd() / "sandbox"],
        dry_run=dry_run,
        enable_thinking=False if no_think else None,
    )
    server_holder: dict[str, uvicorn.Server | None] = {"server": None}

    def request_shutdown() -> None:
        srv = server_holder.get("server")
        if srv is not None:
            srv.should_exit = True

    app, _state = create_app(cfg, recipes_dir=recipes_dir, shutdown_callback=request_shutdown)
    uv_config = uvicorn.Config(app, host=host, port=port, log_level="warning")
    server = uvicorn.Server(uv_config)
    server_holder["server"] = server

    url = f"http://{host}:{port}"
    print(f"local-agent web UI running at {url} (loopback only)")
    if open_browser:
        threading.Timer(0.9, lambda: webbrowser.open(url)).start()
    server.run()


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="local-agent-web",
        description="Run the localhost browser UI for local-agent (127.0.0.1 only).",
    )
    parser.add_argument("--port", type=int, default=8765, help="Localhost port (default: 8765).")
    parser.add_argument("--base-url", default="http://127.0.0.1:1234/v1", help="LM Studio / Foundry Local / Ollama base URL.")
    parser.add_argument("--model", default="ornith-1.5-9b", help="Default model ID.")
    parser.add_argument("--root", action="append", default=[], help="Allowed root folder (repeatable).")
    parser.add_argument("--dry-run", action="store_true", help="Start in dry-run mode.")
    parser.add_argument("--think", action="store_true", help="Start with thinking mode ON (default is no-think).")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open the browser tab.")
    args = parser.parse_args()

    roots = [Path(r) for r in args.root] if args.root else [Path.cwd() / "sandbox"]
    run_web_server(
        port=args.port,
        base_url=args.base_url,
        model=args.model,
        roots=roots,
        dry_run=args.dry_run,
        no_think=not args.think,
        open_browser=not args.no_browser,
    )


if __name__ == "__main__":
    main()
