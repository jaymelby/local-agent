from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable


PROTECTED_OS_FILENAMES: frozenset[str] = frozenset(
    {
        "desktop.ini",
        "thumbs.db",
        ".ds_store",
        "ntuser.dat",
        ".local_agent_history.json",
        ".local_agent_profiles.json",
        ".local_agent_index.db",
    }
)


class SafetyError(PermissionError):
    """Raised when a tool call violates sandbox or safety boundaries."""


class PathGuard:
    """Enforces strict directory allowlists and blocks path/symlink escapes."""

    def __init__(self, allowed_roots: Iterable[Path]) -> None:
        roots = [Path(r).expanduser().resolve() for r in allowed_roots]
        if not roots:
            raise ValueError("At least one allowed root directory must be configured.")
        self.allowed_roots: tuple[Path, ...] = tuple(roots)

    @property
    def primary_root(self) -> Path:
        return self.allowed_roots[0]

    def _is_within_root(self, candidate: Path, root: Path) -> bool:
        try:
            candidate.relative_to(root)
            return True
        except ValueError:
            return False

    def _check_no_symlink_escape(self, raw_path: Path) -> None:
        """Reject symlinks/reparse points that resolve outside allowed roots."""
        current = raw_path
        # Walk up existing components and check for links pointing outside roots
        checked = set()
        while str(current) not in checked:
            checked.add(str(current))
            if current.exists() and current.is_symlink():
                target = current.resolve()
                if not any(self._is_within_root(target, r) for r in self.allowed_roots):
                    raise SafetyError(
                        f"Symlink escape blocked: '{raw_path}' points outside allowed directories."
                    )
            if current.parent == current:
                break
            current = current.parent

    def resolve_path(self, user_path: str | Path, *, must_exist: bool = False) -> Path:
        """Resolve a relative or absolute path strictly within allowed_roots."""
        if not user_path or str(user_path).strip() == "":
            candidate_raw = self.primary_root
        else:
            raw_str = str(user_path).strip()
            # Reject null bytes, control chars, malformed tool-call syntax, and Windows device paths
            if (
                "\x00" in raw_str
                or "\n" in raw_str
                or "\r" in raw_str
                or raw_str.startswith(("\\\\.\\", "\\\\?\\", "//./", "//?/"))
                or any(
                    bad in raw_str
                    for bad in ('"', "<|", "|>", "<tool_call>", "move_or_rename(", "create_dir(", "trash_file(")
                )
            ):
                raise SafetyError(f"Unsafe path syntax blocked: '{raw_str}'")
            p = Path(raw_str)
            if p.is_absolute():
                candidate_raw = p
            else:
                # Treat "." or "./" or relative paths as relative to primary_root
                candidate_raw = self.primary_root / p

        # Check unresolved symlinks first
        self._check_no_symlink_escape(candidate_raw)

        # Resolve strictly (handles .. traversal, drive letter case on Windows)
        resolved = Path(os.path.abspath(candidate_raw)).resolve()

        if not any(self._is_within_root(resolved, root) for root in self.allowed_roots):
            roots_display = ", ".join(str(r) for r in self.allowed_roots)
            raise SafetyError(
                f"Access denied: '{user_path}' resolves outside allowed roots ({roots_display})."
            )

        if must_exist and not resolved.exists():
            raise FileNotFoundError(f"Path does not exist: '{user_path}'")

        return resolved

    def is_root_itself(self, resolved: Path) -> bool:
        return any(resolved == root for root in self.allowed_roots)

    def is_protected_os_file(self, resolved: Path) -> bool:
        return resolved.name.lower() in PROTECTED_OS_FILENAMES

    def to_display_path(self, resolved: Path) -> str:
        for root in self.allowed_roots:
            try:
                rel = resolved.relative_to(root)
                return "." if str(rel) == "." else rel.as_posix()
            except ValueError:
                continue
        return str(resolved)
