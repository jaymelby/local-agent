from __future__ import annotations

import json
from pathlib import Path
from typing import Any


class ProfileStore:
    """Persists local workspace profiles (allowed folders + model + mode toggles)."""

    def __init__(self, path: Path) -> None:
        self.path = path.resolve()

    def _load(self) -> dict[str, dict[str, Any]]:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save(self, data: dict[str, dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def list_profiles(self) -> list[dict[str, Any]]:
        data = self._load()
        return [
            {"name": k, **v}
            for k, v in sorted(data.items(), key=lambda x: x[0].lower())
        ]

    def get_profile(self, name: str) -> dict[str, Any] | None:
        clean = name.strip()
        data = self._load()
        if clean not in data:
            return None
        return {"name": clean, **data[clean]}

    def save_profile(
        self,
        name: str,
        *,
        base_url: str,
        model: str,
        allowed_roots: list[str],
        dry_run: bool = False,
        enable_thinking: bool | None = None,
        enable_browser_tools: bool = False,
    ) -> dict[str, Any]:
        clean = name.strip()
        if not clean or len(clean) > 60:
            raise ValueError("Profile name must be 1-60 characters.")
        if not allowed_roots:
            raise ValueError("At least one allowed root folder is required.")
        data = self._load()
        entry = {
            "base_url": base_url.strip(),
            "model": model.strip(),
            "allowed_roots": [str(r) for r in allowed_roots],
            "dry_run": bool(dry_run),
            "enable_thinking": enable_thinking,
            "enable_browser_tools": bool(enable_browser_tools),
        }
        data[clean] = entry
        self._save(data)
        return {"name": clean, **entry}

    def delete_profile(self, name: str) -> bool:
        clean = name.strip()
        data = self._load()
        if clean not in data:
            return False
        del data[clean]
        self._save(data)
        return True
