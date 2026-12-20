from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import json
import os
import subprocess
from pathlib import Path
from typing import Any

from .safety import PathGuard, SafetyError
from .tools_fs import ToolSpec

_CF_UNICODETEXT = 13
_GMEM_MOVEABLE = 0x0002
_BLOCKED_OPEN_EXEC_SUFFIXES: frozenset[str] = frozenset(
    {".exe", ".msi", ".bat", ".cmd", ".ps1", ".vbs", ".js", ".jse", ".wsf", ".scr", ".com", ".pif", ".reg"}
)


def _win32_clipboard_read(max_chars: int = 12_000) -> dict[str, Any]:
    """Read Unicode text from the Windows clipboard via Win32 API (64-bit safe)."""
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
    user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = wintypes.BOOL

    if not user32.OpenClipboard(None):
        raise RuntimeError("Could not open Windows clipboard (may be locked by another app).")
    try:
        if not user32.IsClipboardFormatAvailable(_CF_UNICODETEXT):
            return {"has_text": False, "chars": 0, "truncated": False, "content": ""}
        handle = user32.GetClipboardData(_CF_UNICODETEXT)
        if not handle:
            return {"has_text": False, "chars": 0, "truncated": False, "content": ""}
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return {"has_text": False, "chars": 0, "truncated": False, "content": ""}
        try:
            text = ctypes.wstring_at(ptr)
        finally:
            kernel32.GlobalUnlock(handle)
        return {
            "has_text": True,
            "chars": len(text),
            "truncated": len(text) > max_chars,
            "content": text[:max_chars],
        }
    finally:
        user32.CloseClipboard()


def _win32_clipboard_write(text: str) -> None:
    """Write Unicode text to the Windows clipboard via Win32 API (64-bit safe)."""
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
    user32.SetClipboardData.restype = ctypes.c_void_p
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
    kernel32.GlobalFree.restype = ctypes.c_void_p

    encoded = (text + "\x00").encode("utf-16-le")
    hmem = kernel32.GlobalAlloc(_GMEM_MOVEABLE, len(encoded))
    if not hmem:
        raise MemoryError("GlobalAlloc failed for clipboard write.")

    ptr = kernel32.GlobalLock(hmem)
    if not ptr:
        kernel32.GlobalFree(hmem)
        raise MemoryError("GlobalLock failed for clipboard write.")
    try:
        ctypes.memmove(ptr, encoded, len(encoded))
    finally:
        kernel32.GlobalUnlock(hmem)

    if not user32.OpenClipboard(None):
        kernel32.GlobalFree(hmem)
        raise RuntimeError("Could not open Windows clipboard for writing.")
    try:
        user32.EmptyClipboard()
        if not user32.SetClipboardData(_CF_UNICODETEXT, hmem):
            kernel32.GlobalFree(hmem)
            raise RuntimeError("SetClipboardData failed.")
    finally:
        user32.CloseClipboard()


def _enum_visible_windows(max_windows: int = 40) -> list[dict[str, Any]]:
    """List visible top-level Windows desktop windows using Win32 API (read-only)."""
    user32 = ctypes.windll.user32
    windows: list[dict[str, Any]] = []

    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def callback(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title:
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        w = rect.right - rect.left
        h = rect.bottom - rect.top
        if w <= 0 or h <= 0:
            return True
        windows.append(
            {
                "hwnd": int(hwnd),
                "pid": int(pid.value),
                "title": title,
                "bounds": {"x": rect.left, "y": rect.top, "w": w, "h": h},
            }
        )
        return len(windows) < max_windows

    user32.EnumWindows(EnumWindowsProc(callback), 0)
    return windows


def _get_foreground_window() -> dict[str, Any]:
    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return {"hwnd": 0, "title": ""}
    length = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return {"hwnd": int(hwnd), "pid": int(pid.value), "title": buf.value.strip()}


def _inspect_window_uia(title_contains: str, max_controls: int = 40) -> dict[str, Any]:
    """Read-only Windows UI Automation tree inspection for a matching top-level window."""
    safe_filter = title_contains.replace("'", "''")
    ps_script = f"""
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$root = [System.Windows.Automation.AutomationElement]::RootElement
$cond = [System.Windows.Automation.Condition]::TrueCondition
$wins = $root.FindAll([System.Windows.Automation.TreeScope]::Children, $cond)
$target = $null
foreach ($w in $wins) {{
    if ($w.Current.Name -and $w.Current.Name -like '*{safe_filter}*') {{
        $target = $w
        break
    }}
}}
if ($null -eq $target) {{
    @{{ found = $false; query = '{safe_filter}'; controls = @() }} | ConvertTo-Json -Compress
    exit 0
}}
$walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
$queue = New-Object System.Collections.Generic.Queue[object]
$queue.Enqueue($target)
$items = @()
while ($queue.Count -gt 0 -and $items.Count -lt {int(max_controls)}) {{
    $el = $queue.Dequeue()
    try {{
        $name = $el.Current.Name
        $ctype = $el.Current.ControlType.ProgrammaticName -replace '^ControlType\\.', ''
        if ($name -or $ctype -in @('Button','Edit','TabItem','MenuItem','Hyperlink')) {{
            $items += @{{
                control_type = $ctype
                name = if ($name) {{ $name.Substring(0, [Math]::Min(100, $name.Length)) }} else {{ '' }}
                enabled = [bool]$el.Current.IsEnabled
            }}
        }}
        $child = $walker.GetFirstChild($el)
        while ($null -ne $child -and $queue.Count -lt 200) {{
            $queue.Enqueue($child)
            $child = $walker.GetNextSibling($child)
        }}
    }} catch {{}}
}}
@{{
    found = $true
    window_title = $target.Current.Name
    control_count = $items.Count
    controls = $items
}} | ConvertTo-Json -Depth 4 -Compress
"""
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if proc.returncode != 0:
        return {"found": False, "error": proc.stderr.strip() or "UIA query failed"}
    raw = proc.stdout.strip()
    if not raw:
        return {"found": False, "error": "Empty UIA output"}
    return json.loads(raw)


class WindowsInspectTools:
    """Safe Windows desktop inspection, clipboard bridge, and sandbox-scoped Explorer/file opener."""

    def __init__(self, guard: PathGuard | None = None, *, dry_run: bool = False) -> None:
        self.guard = guard
        self.dry_run = dry_run

    def specs(self) -> list[ToolSpec]:
        tools = [
            ToolSpec(
                name="list_open_windows",
                description=(
                    "List currently visible top-level desktop windows on Windows "
                    "(title, process ID, window bounds). Read-only."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "filter": {
                            "type": "string",
                            "description": "Optional case-insensitive substring to filter window titles.",
                        },
                    },
                    "required": [],
                },
                mutating=False,
                handler=self.list_open_windows,
            ),
            ToolSpec(
                name="inspect_window_ui",
                description=(
                    "Inspect accessible UI controls (buttons, tabs, inputs, labels) of a visible "
                    "Windows application via Windows UI Automation. Read-only."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "title_contains": {
                            "type": "string",
                            "description": "Case-insensitive substring matching the target window title.",
                        },
                    },
                    "required": ["title_contains"],
                },
                mutating=False,
                handler=self.inspect_window_ui,
            ),
            ToolSpec(
                name="read_clipboard",
                description="Read plain text currently on the Windows clipboard. Read-only.",
                parameters={
                    "type": "object",
                    "properties": {},
                    "required": [],
                },
                mutating=False,
                handler=self.read_clipboard,
            ),
            ToolSpec(
                name="write_clipboard",
                description="Copy plain text or cleaned Markdown to the Windows clipboard (requires approval).",
                parameters={
                    "type": "object",
                    "properties": {
                        "text": {
                            "type": "string",
                            "description": "The text to place on the Windows clipboard.",
                        },
                    },
                    "required": ["text"],
                },
                mutating=True,
                handler=self.write_clipboard,
            ),
        ]
        if self.guard is not None:
            tools.append(
                ToolSpec(
                    name="open_path",
                    description=(
                        "Open a non-executable file in its default Windows app, or reveal a file/folder "
                        "in Windows File Explorer. Strictly limited to allowed directories."
                    ),
                    parameters={
                        "type": "object",
                        "properties": {
                            "path": {
                                "type": "string",
                                "description": "Relative or allowed path to open or reveal.",
                            },
                            "reveal_in_explorer": {
                                "type": "boolean",
                                "description": "If true, highlight the item in File Explorer without launching it.",
                            },
                        },
                        "required": ["path"],
                    },
                    mutating=True,
                    handler=self.open_path,
                )
            )
        return tools

    def list_open_windows(self, args: dict[str, Any]) -> dict[str, Any]:
        flt = (args.get("filter") or "").strip().lower()
        wins = _enum_visible_windows()
        if flt:
            wins = [w for w in wins if flt in w["title"].lower()]
        return {
            "foreground": _get_foreground_window(),
            "count": len(wins),
            "windows": wins,
        }

    def inspect_window_ui(self, args: dict[str, Any]) -> dict[str, Any]:
        query = str(args.get("title_contains", "")).strip()
        if not query:
            raise ValueError("title_contains is required.")
        return _inspect_window_uia(query)

    def read_clipboard(self, args: dict[str, Any]) -> dict[str, Any]:
        return _win32_clipboard_read()

    def write_clipboard(self, args: dict[str, Any]) -> dict[str, Any]:
        text = str(args.get("text", ""))
        if self.dry_run:
            return {"status": "dry_run", "action": "write_clipboard", "chars": len(text)}
        _win32_clipboard_write(text)
        return {"status": "copied_to_clipboard", "chars": len(text)}

    def open_path(self, args: dict[str, Any]) -> dict[str, Any]:
        if self.guard is None:
            raise SafetyError("PathGuard is required to use open_path.")
        target = self.guard.resolve_path(args["path"], must_exist=True)
        reveal = bool(args.get("reveal_in_explorer", False))
        if not reveal and target.is_file() and target.suffix.lower() in _BLOCKED_OPEN_EXEC_SUFFIXES:
            raise SafetyError(
                f"Refusing to execute '{target.name}'. Pass reveal_in_explorer=true to highlight it in Explorer instead."
            )
        display = self.guard.to_display_path(target)
        if self.dry_run:
            return {
                "status": "dry_run",
                "action": "open_path",
                "path": display,
                "reveal_in_explorer": reveal,
            }
        if reveal:
            subprocess.Popen(["explorer.exe", f"/select,{target}"])
            return {"status": "revealed_in_explorer", "path": display}
        os.startfile(str(target))  # type: ignore[attr-defined]
        return {"status": "opened", "path": display}
