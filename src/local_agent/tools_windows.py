from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import json
import subprocess
from typing import Any

from .tools_fs import ToolSpec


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
    """Safe, read-only Windows desktop inspection tools (no synthetic clicks/keystrokes)."""

    def specs(self) -> list[ToolSpec]:
        return [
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
        ]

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
