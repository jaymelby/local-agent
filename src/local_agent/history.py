from __future__ import annotations

import json
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _safe_rmdir(folder: Path, retries: int = 4, delay_s: float = 0.25) -> tuple[bool, str | None]:
    """Remove an empty directory with retries for transient Windows/OneDrive locks."""
    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            folder.rmdir()
            return True, None
        except PermissionError as exc:
            last_err = exc
            if attempt < retries - 1:
                time.sleep(delay_s)
        except OSError as exc:
            return False, str(exc)
    return False, str(last_err) if last_err else "PermissionError"


class HistoryStore:
    """Persists executed filesystem mutations so runs can be undone cleanly."""

    def __init__(self, path: Path) -> None:
        self.path = path.resolve()

    def _load(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _save(self, runs: list[dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(runs, indent=2), encoding="utf-8")

    def record_run(self, prompt: str, roots: list[Path], operations: list[dict[str, Any]]) -> None:
        if not operations:
            return
        runs = self._load()
        runs.append(
            {
                "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "prompt": prompt[:300],
                "roots": [str(r) for r in roots],
                "operations": operations,
            }
        )
        # Keep last 25 runs
        self._save(runs[-25:])

    def peek_last(self) -> dict[str, Any] | None:
        runs = self._load()
        return runs[-1] if runs else None

    def undo_last(self, *, dry_run: bool = False) -> dict[str, Any]:
        runs = self._load()
        if not runs:
            return {"ok": False, "error": "No recorded runs found to undo.", "reverted": []}

        last_run = runs[-1]
        ops: list[dict[str, Any]] = last_run.get("operations", [])
        reverted: list[dict[str, Any]] = []
        warnings: list[str] = []

        for op in reversed(ops):
            action = op.get("action")
            if action == "move_or_rename":
                src = Path(op["source"])
                dst = Path(op["destination"])
                if not dst.exists():
                    warnings.append(f"Missing destination to restore: {dst}")
                    continue
                if src.exists():
                    warnings.append(f"Refusing to overwrite existing path on undo: {src}")
                    continue
                if not dry_run:
                    src.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(dst), str(src))
                reverted.append(
                    {
                        "action": "restore_move",
                        "from": str(dst),
                        "to": str(src),
                        "status": "dry_run" if dry_run else "restored",
                    }
                )
            elif action == "create_dir":
                folder = Path(op["path"])
                existed_before = bool(op.get("existed_before", False))
                if existed_before or not folder.exists():
                    continue
                try:
                    is_empty = not any(folder.iterdir())
                except Exception:
                    is_empty = False
                if not is_empty:
                    warnings.append(f"Kept non-empty directory on undo: {folder}")
                    continue
                if not dry_run:
                    ok_rm, rm_err = _safe_rmdir(folder)
                    if not ok_rm:
                        warnings.append(
                            f"Could not remove empty directory (likely locked by OneDrive/Explorer): {folder} ({rm_err})"
                        )
                        continue
                reverted.append(
                    {
                        "action": "remove_empty_dir",
                        "path": str(folder),
                        "status": "dry_run" if dry_run else "removed",
                    }
                )
            elif action == "write_text_file":
                target_file = Path(op["path"])
                existed_before = bool(op.get("existed_before", False))
                if existed_before:
                    warnings.append(
                        f"Overwritten file cannot be auto-reverted by undo: {target_file}"
                    )
                    continue
                if not target_file.exists():
                    continue
                if not dry_run:
                    from send2trash import send2trash

                    send2trash(str(target_file))
                reverted.append(
                    {
                        "action": "trash_created_file",
                        "path": str(target_file),
                        "status": "dry_run" if dry_run else "sent_to_recycle_bin",
                    }
                )
            elif action == "trash_file":
                warnings.append(
                    f"File was sent to Windows Recycle Bin (restore manually if needed): {op.get('path')}"
                )

        if not dry_run:
            # Also prune any newly emptied parent folders created implicitly by move_or_rename
            for op in reversed(ops):
                if op.get("action") == "move_or_rename":
                    parent = Path(op["destination"]).parent
                    roots = {Path(r).resolve() for r in last_run.get("roots", [])}
                    if parent.exists() and parent.resolve() not in roots:
                        try:
                            if not any(parent.iterdir()):
                                ok_rm, _ = _safe_rmdir(parent)
                                if ok_rm:
                                    reverted.append(
                                        {
                                            "action": "remove_empty_dir",
                                            "path": str(parent),
                                            "status": "removed",
                                        }
                                    )
                        except Exception:
                            pass
            runs.pop()
            self._save(runs)

        return {
            "ok": True,
            "dry_run": dry_run,
            "run_timestamp": last_run.get("timestamp"),
            "run_prompt": last_run.get("prompt"),
            "reverted": reverted,
            "warnings": warnings,
        }
