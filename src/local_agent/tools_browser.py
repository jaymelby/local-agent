from __future__ import annotations

import json
import re
import shutil
import subprocess
from typing import Any, Callable

from .tools_fs import ToolSpec


def _default_pw_runner(args: list[str], timeout_s: int = 25) -> tuple[int, str, str]:
    npx = shutil.which("npx.cmd") or shutil.which("npx")
    if not npx:
        return 127, "", "npx not found on PATH (Node.js is required for Playwriter)."
    proc = subprocess.run(
        [npx, "playwriter", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_s,
    )
    return proc.returncode, proc.stdout, proc.stderr


class PlaywriterBrowserTools:
    """Opt-in, strictly read-only Chrome tab reader backed by Playwriter."""

    def __init__(
        self,
        *,
        runner: Callable[[list[str], int], tuple[int, str, str]] | None = None,
        max_chars: int = 8_000,
    ) -> None:
        self._runner = runner or _default_pw_runner
        self._max_chars = max_chars
        self._session_id: str | None = None

    def _ensure_session(self) -> tuple[str | None, str | None]:
        if self._session_id:
            return self._session_id, None
        code, out, err = self._runner(["session", "new", "--tab-group", "localagent"], 20)
        combined = f"{out}\n{err}"
        m = re.search(r"Session\s+(\S+)\s+created", combined)
        if code == 0 and m:
            self._session_id = m.group(1)
            return self._session_id, None
        return None, (
            "Playwriter Chrome extension is not connected. Start the relay with "
            "`npx playwriter session new` and click the Playwriter extension icon on the Chrome tabs you want to read."
        )

    def _exec_js(self, js_code: str, *, timeout_ms: int = 20000) -> tuple[str | None, str | None]:
        sid, err = self._ensure_session()
        if not sid:
            return None, err
        code, out, stderr = self._runner(["-s", sid, "--timeout", str(timeout_ms), "-e", js_code], 30)
        if code != 0:
            # Session might have expired if relay restarted; retry once with a fresh session
            self._session_id = None
            sid2, err2 = self._ensure_session()
            if not sid2:
                return None, err2
            code, out, stderr = self._runner(["-s", sid2, "--timeout", str(timeout_ms), "-e", js_code], 30)
            if code != 0:
                return None, (stderr.strip() or out.strip() or "Playwriter execution failed.")
        return out, None

    def specs(self) -> list[ToolSpec]:
        return [
            ToolSpec(
                name="list_browser_tabs",
                description=(
                    "List currently open Chrome tabs that have the Playwriter extension enabled "
                    "(returns title and URL for each attached tab). Read-only."
                ),
                parameters={
                    "type": "object",
                    "properties": {},
                    "required": [],
                },
                mutating=False,
                handler=self.list_browser_tabs,
            ),
            ToolSpec(
                name="read_browser_tab",
                description=(
                    "Extract clean Reader-View Markdown text from an attached Chrome tab matching a URL "
                    "or title substring. Read-only — never clicks or navigates."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "match": {
                            "type": "string",
                            "description": "Case-insensitive substring matching the tab's URL or title (e.g. 'github.com' or 'huggingface').",
                        },
                        "search": {
                            "type": "string",
                            "description": "Optional keyword to filter lines within the extracted page text.",
                        },
                    },
                    "required": ["match"],
                },
                mutating=False,
                handler=self.read_browser_tab,
            ),
        ]

    def _extract_json_marker(self, stdout: str, marker: str) -> Any | None:
        idx = stdout.find(marker)
        if idx == -1:
            return None
        payload = stdout[idx + len(marker) :].strip()
        # Strip any trailing non-JSON Playwriter hint lines
        end_idx = max(payload.rfind("}"), payload.rfind("]"))
        if end_idx != -1:
            payload = payload[: end_idx + 1]
        return json.loads(payload)

    def list_browser_tabs(self, args: dict[str, Any]) -> dict[str, Any]:
        marker = "__PW_TABS__:"
        js = (
            "const tabs = await Promise.all(context.pages().map(async (p, i) => "
            "({ index: i, title: await p.title().catch(() => ''), url: p.url() }))); "
            f'console.log("{marker}" + JSON.stringify(tabs));'
        )
        out, err = self._exec_js(js)
        if err or out is None:
            return {"connected": False, "error": err, "tabs": []}
        tabs = self._extract_json_marker(out, marker)
        if not isinstance(tabs, list):
            return {"connected": True, "tabs": [], "raw_preview": out[:400]}
        return {"connected": True, "count": len(tabs), "tabs": tabs}

    def read_browser_tab(self, args: dict[str, Any]) -> dict[str, Any]:
        needle = str(args.get("match", "")).strip()
        if not needle:
            raise ValueError("match substring is required.")
        search = str(args.get("search", "")).strip()
        marker = "__PW_PAGE__:"
        needle_js = json.dumps(needle.lower())
        search_js = json.dumps(search)
        max_chars = int(self._max_chars)
        js = (
            f"const q = {needle_js}; const s = {search_js}; "
            "const pages = context.pages(); "
            "let target = null; "
            "for (const p of pages) { "
            "  const t = (await p.title().catch(() => '')).toLowerCase(); "
            "  if (p.url().toLowerCase().includes(q) || t.includes(q)) { target = p; break; } "
            "} "
            "if (!target) { "
            f'  console.log("{marker}" + JSON.stringify({{ found: false, query: q }})); '
            "} else { "
            "  let text = ''; "
            "  try { text = await getPageMarkdown({ page: target, showDiffSinceLastCall: false, ...(s ? { search: s } : {}) }); } "
            "  catch { text = await target.evaluate(() => (document.body.innerText || '').slice(0, 12000)); } "
            f"  const truncated = text.length > {max_chars}; "
            f'  console.log("{marker}" + JSON.stringify({{ found: true, title: await target.title().catch(() => ""), url: target.url(), truncated, content: text.slice(0, {max_chars}) }})); '
            "}"
        )
        out, err = self._exec_js(js)
        if err or out is None:
            return {"connected": False, "found": False, "error": err}
        parsed = self._extract_json_marker(out, marker)
        if not isinstance(parsed, dict):
            return {"connected": True, "found": False, "error": "Could not parse browser tab output."}
        return {"connected": True, **parsed}
