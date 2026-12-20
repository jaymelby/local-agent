from __future__ import annotations

import hashlib
import json
import re
import shutil
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from send2trash import send2trash

from .docs import extract_document_text
from .safety import PathGuard, SafetyError

_COPY_SUFFIX_RE = re.compile(r"(\s*\(\d+\)|\s*[-_ ]?copy(\s*\d*)?)$", re.IGNORECASE)
_SEARCHABLE_TEXT_EXTS: frozenset[str] = frozenset(
    {".txt", ".md", ".csv", ".json", ".yaml", ".yml", ".toml", ".ini", ".log", ".html", ".htm", ".eml", ".py", ".js", ".ts", ".ps1"}
)
_SEARCHABLE_DOC_EXTS: frozenset[str] = frozenset({".pdf", ".docx", ".xlsx", ".xlsm", ".pptx"})


@dataclass(slots=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    mutating: bool
    handler: Callable[[dict[str, Any]], dict[str, Any]]

    def to_openai_tool(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


SKIP_RECURSIVE_DIRS: frozenset[str] = frozenset(
    {"node_modules", ".git", ".venv", "venv", "__pycache__", ".next", ".cache", "dist", "build"}
)


def _is_in_skipped_dir(path: Path, root: Path) -> bool:
    try:
        rel_parts = path.relative_to(root).parts[:-1]
    except ValueError:
        return False
    return any(part.lower() in SKIP_RECURSIVE_DIRS for part in rel_parts)


def _human_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes}B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f}KB"
    if num_bytes < 1024 * 1024 * 1024:
        return f"{num_bytes / (1024 * 1024):.1f}MB"
    return f"{num_bytes / (1024 * 1024 * 1024):.2f}GB"


def _sha256_file(path: Path, max_bytes: int = 250 * 1024 * 1024) -> str | None:
    if path.stat().st_size > max_bytes:
        return None
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class FilesystemTools:
    """Small, tightly-scoped file management toolset with safety guardrails."""

    def __init__(
        self,
        guard: PathGuard,
        *,
        dry_run: bool = False,
        max_read_bytes: int = 32_768,
        max_list_entries: int = 200,
    ) -> None:
        self.guard = guard
        self.dry_run = dry_run
        self.max_read_bytes = max_read_bytes
        self.max_list_entries = max_list_entries
        self.planned_actions: list[dict[str, Any]] = []
        self.executed_ops: list[dict[str, Any]] = []

    def specs(self) -> list[ToolSpec]:
        return [
            ToolSpec(
                name="list_dir",
                description=(
                    "List files and subdirectories inside an allowed directory. "
                    "Use '.' for the sandbox root."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": "Relative path inside the sandbox (e.g. '.' or 'old_stuff').",
                        },
                        "recursive": {
                            "type": "boolean",
                            "description": "If true, list nested entries recursively.",
                        },
                    },
                    "required": ["path"],
                },
                mutating=False,
                handler=self.list_dir,
            ),
            ToolSpec(
                name="read_text_file",
                description="Read UTF-8 text contents of a plain text/markdown/CSV/code file inside the allowed directories.",
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": "Relative or allowed path to the text file.",
                        },
                    },
                    "required": ["path"],
                },
                mutating=False,
                handler=self.read_text_file,
            ),
            ToolSpec(
                name="read_document",
                description=(
                    "Extract readable text and tables from PDF (.pdf), Word (.docx), Excel (.xlsx), "
                    "PowerPoint (.pptx), or text files inside the allowed directories."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": "Relative or allowed path to the document file.",
                        },
                        "max_pages": {
                            "type": "integer",
                            "description": "Max PDF pages or PPTX slides to read (default 10).",
                        },
                    },
                    "required": ["path"],
                },
                mutating=False,
                handler=self.read_document,
            ),
            ToolSpec(
                name="write_text_file",
                description=(
                    "Write UTF-8 text (e.g., Markdown note, CSV summary, JSON report) to a file inside "
                    "the allowed directories. Refuses to overwrite existing files unless overwrite=true."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": "Relative path for the output file (e.g. 'notes/summary.md').",
                        },
                        "content": {
                            "type": "string",
                            "description": "Full text content to write.",
                        },
                        "overwrite": {
                            "type": "boolean",
                            "description": "Set true only if explicitly updating an existing file (default false).",
                        },
                    },
                    "required": ["path", "content"],
                },
                mutating=True,
                handler=self.write_text_file,
            ),
            ToolSpec(
                name="find_duplicates",
                description=(
                    "Scan an allowed directory for exact byte-for-byte duplicate files. "
                    "Defaults to top-level files only (recursive=false) to stay fast and avoid nested project folders."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": "Directory to scan (default '.').",
                        },
                        "recursive": {
                            "type": "boolean",
                            "description": "If true, also scan subdirectories (skipping node_modules/.git/.venv).",
                        },
                    },
                    "required": [],
                },
                mutating=False,
                handler=self.find_duplicates,
            ),
            ToolSpec(
                name="find_near_duplicates",
                description=(
                    "Find likely near-duplicate files such as '(1)'/'copy' download variants, "
                    "same-size file pairs, and .zip archives that already have a matching sibling folder."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": "Directory to inspect (default '.').",
                        },
                    },
                    "required": [],
                },
                mutating=False,
                handler=self.find_near_duplicates,
            ),
            ToolSpec(
                name="inspect_zip",
                description=(
                    "Inspect the file listing and total uncompressed size of a .zip archive inside allowed directories, "
                    "and optionally check whether a matching sibling directory already contains its extracted files."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": "Relative or allowed path to the .zip archive.",
                        },
                        "compare_sibling": {
                            "type": "boolean",
                            "description": "If true (default), compare archive entries against a same-named sibling folder.",
                        },
                    },
                    "required": ["path"],
                },
                mutating=False,
                handler=self.inspect_zip,
            ),
            ToolSpec(
                name="search_in_files",
                description=(
                    "Search for a keyword or regex pattern across text, Markdown, CSV, PDF, DOCX, XLSX, and PPTX "
                    "files inside an allowed directory. Returns matching file paths and concise snippets."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "Keyword or regular expression to search for (case-insensitive).",
                        },
                        "path": {
                            "type": "string",
                            "description": "Directory to search (default '.').",
                        },
                        "recursive": {
                            "type": "boolean",
                            "description": "If true (default), search subdirectories (skipping node_modules/.git/.venv).",
                        },
                    },
                    "required": ["query"],
                },
                mutating=False,
                handler=self.search_in_files,
            ),
            ToolSpec(
                name="create_dir",
                description="Create a new subdirectory inside the allowed directories.",
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": "Relative path of the folder to create (e.g. 'finance' or 'notes').",
                        },
                    },
                    "required": ["path"],
                },
                mutating=True,
                handler=self.create_dir,
            ),
            ToolSpec(
                name="move_or_rename",
                description=(
                    "Move or rename a file or folder inside the allowed directories. "
                    "Creates parent destination directories if needed. Refuses to overwrite existing files."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "source": {
                            "type": "string",
                            "description": "Existing relative path to move or rename.",
                        },
                        "destination": {
                            "type": "string",
                            "description": "New relative path (including filename if moving a file).",
                        },
                    },
                    "required": ["source", "destination"],
                },
                mutating=True,
                handler=self.move_or_rename,
            ),
            ToolSpec(
                name="trash_file",
                description=(
                    "Safely send a file to the OS Recycle Bin (never permanently deletes). "
                    "Refuses to trash an allowed root directory itself."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": "Relative path of the file to send to Recycle Bin.",
                        },
                    },
                    "required": ["path"],
                },
                mutating=True,
                handler=self.trash_file,
            ),
        ]

    def list_dir(self, args: dict[str, Any]) -> dict[str, Any]:
        target = self.guard.resolve_path(args.get("path", "."), must_exist=True)
        if not target.is_dir():
            raise NotADirectoryError(f"Not a directory: '{args.get('path')}'")

        recursive = bool(args.get("recursive", False))
        iterator = target.rglob("*") if recursive else target.iterdir()
        entries: list[str] = []
        truncated = False

        for p in sorted(iterator, key=lambda x: (not x.is_dir(), x.as_posix().lower())):
            if recursive and _is_in_skipped_dir(p, target):
                continue
            if p.is_file() and self.guard.is_protected_os_file(p):
                continue
            if len(entries) >= self.max_list_entries:
                truncated = True
                break
            try:
                st = p.stat()
            except OSError:
                continue
            kind = "DIR" if p.is_dir() else "FILE"
            size_str = "-" if p.is_dir() else _human_size(st.st_size)
            mod_date = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).strftime("%Y-%m-%d")
            entries.append(f"{kind} | {size_str} | {mod_date} | {self.guard.to_display_path(p)}")

        return {
            "directory": self.guard.to_display_path(target),
            "count": len(entries),
            "truncated": truncated,
            "format": "TYPE | SIZE | MODIFIED | PATH",
            "entries": entries,
        }

    def read_text_file(self, args: dict[str, Any]) -> dict[str, Any]:
        target = self.guard.resolve_path(args["path"], must_exist=True)
        if target.is_dir():
            raise IsADirectoryError(f"Cannot read directory as text file: '{args['path']}'")
        raw = target.read_bytes()
        truncated = len(raw) > self.max_read_bytes
        text = raw[: self.max_read_bytes].decode("utf-8", errors="replace")
        return {
            "path": self.guard.to_display_path(target),
            "size_bytes": len(raw),
            "truncated": truncated,
            "content": text,
        }

    def read_document(self, args: dict[str, Any]) -> dict[str, Any]:
        target = self.guard.resolve_path(args["path"], must_exist=True)
        if target.is_dir():
            raise IsADirectoryError(f"Cannot read directory as document: '{args['path']}'")
        max_pages = max(1, min(int(args.get("max_pages", 10)), 50))
        extracted = extract_document_text(
            target,
            max_chars=min(self.max_read_bytes, 10_000),
            max_pages=max_pages,
        )
        return {
            "path": self.guard.to_display_path(target),
            **extracted,
        }

    def write_text_file(self, args: dict[str, Any]) -> dict[str, Any]:
        target = self.guard.resolve_path(args["path"], must_exist=False)
        if self.guard.is_root_itself(target):
            raise SafetyError("Refusing to write to an allowed root directory itself.")
        if self.guard.is_protected_os_file(target):
            raise SafetyError(f"Refusing to write protected OS metadata filename: '{target.name}'.")
        overwrite = bool(args.get("overwrite", False))
        existed_before = target.exists()
        if existed_before and target.is_dir():
            raise IsADirectoryError(f"Cannot write file over existing directory: '{args['path']}'")
        if existed_before and not overwrite:
            raise FileExistsError(
                f"File already exists: '{self.guard.to_display_path(target)}'. Pass overwrite=true to replace."
            )
        content = str(args.get("content", ""))
        action = {
            "action": "write_text_file",
            "path": self.guard.to_display_path(target),
            "chars": len(content),
            "overwrite": existed_before,
        }
        if self.dry_run:
            self.planned_actions.append(action)
            return {"status": "dry_run", **action}

        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        self.executed_ops.append(
            {
                "action": "write_text_file",
                "path": str(target),
                "existed_before": existed_before,
            }
        )
        return {"status": "written", **action}

    def find_duplicates(self, args: dict[str, Any]) -> dict[str, Any]:
        target = self.guard.resolve_path(args.get("path", "."), must_exist=True)
        if not target.is_dir():
            raise NotADirectoryError(f"Not a directory: '{args.get('path')}'")

        recursive = bool(args.get("recursive", False))
        iterator = target.rglob("*") if recursive else target.iterdir()

        # Pre-group by size so we only hash files that can actually be duplicates
        by_size: dict[int, list[Path]] = {}
        for p in sorted(iterator):
            if not p.is_file() or self.guard.is_protected_os_file(p):
                continue
            if recursive and _is_in_skipped_dir(p, target):
                continue
            try:
                size = p.stat().st_size
            except OSError:
                continue
            by_size.setdefault(size, []).append(p)

        by_hash: dict[str, list[str]] = {}
        for size, candidates in by_size.items():
            if len(candidates) < 2:
                continue
            for p in candidates:
                digest = _sha256_file(p)
                if digest is None:
                    continue
                by_hash.setdefault(digest, []).append(self.guard.to_display_path(p))

        all_duplicates = [
            {"sha256": h[:12], "files": files}
            for h, files in by_hash.items()
            if len(files) > 1
        ]
        max_groups = 50
        truncated = len(all_duplicates) > max_groups
        return {
            "scanned": self.guard.to_display_path(target),
            "recursive": recursive,
            "total_duplicate_groups": len(all_duplicates),
            "truncated": truncated,
            "duplicate_groups": all_duplicates[:max_groups],
        }

    def find_near_duplicates(self, args: dict[str, Any]) -> dict[str, Any]:
        target = self.guard.resolve_path(args.get("path", "."), must_exist=True)
        if not target.is_dir():
            raise NotADirectoryError(f"Not a directory: '{args.get('path')}'")

        files: list[Path] = []
        dirs_lower: dict[str, Path] = {}
        for item in sorted(target.iterdir()):
            if item.is_dir():
                dirs_lower[item.name.lower()] = item
            elif item.is_file() and not self.guard.is_protected_os_file(item):
                files.append(item)

        # 1. Name-variant groups (e.g. "Claude Setup.exe" vs "Claude Setup (1).exe", "foo_copy.txt")
        by_canonical: dict[tuple[str, str], list[str]] = {}
        by_size: dict[int, list[str]] = {}
        zips_with_sibling: list[dict[str, Any]] = []

        for p in files:
            base_stem = _COPY_SUFFIX_RE.sub("", p.stem).strip().lower()
            ext = p.suffix.lower()
            disp = self.guard.to_display_path(p)
            by_canonical.setdefault((base_stem, ext), []).append(disp)
            try:
                sz = p.stat().st_size
                if sz > 0:
                    by_size.setdefault(sz, []).append(disp)
            except OSError:
                pass
            if ext == ".zip" and p.stem.lower() in dirs_lower:
                sib = dirs_lower[p.stem.lower()]
                zips_with_sibling.append(
                    {
                        "zip": disp,
                        "zip_size": _human_size(p.stat().st_size),
                        "sibling_dir": self.guard.to_display_path(sib),
                    }
                )

        name_variants = [
            {"base": f"{stem}{ext}", "files": group}
            for (stem, ext), group in by_canonical.items()
            if len(group) > 1
        ]
        same_size_pairs = [
            {"size": _human_size(sz), "files": group}
            for sz, group in by_size.items()
            if len(group) > 1
        ]
        return {
            "scanned": self.guard.to_display_path(target),
            "name_variant_groups": name_variants[:30],
            "same_size_groups": same_size_pairs[:30],
            "zips_with_matching_folder": zips_with_sibling[:30],
        }

    def inspect_zip(self, args: dict[str, Any]) -> dict[str, Any]:
        target = self.guard.resolve_path(args["path"], must_exist=True)
        if not target.is_file() or target.suffix.lower() != ".zip":
            raise ValueError(f"Not a .zip file: '{args['path']}'")

        compare_sibling = bool(args.get("compare_sibling", True))
        with zipfile.ZipFile(target, "r") as zf:
            infos = [i for i in zf.infolist() if not i.is_dir()]
            total_uncompressed = sum(i.file_size for i in infos)
            sample_entries = [
                f"{_human_size(i.file_size)} | {i.filename}"
                for i in infos[:40]
            ]

            sibling_report: dict[str, Any] | None = None
            if compare_sibling:
                sibling_dir = target.parent / target.stem
                if sibling_dir.is_dir():
                    matched = 0
                    missing_sample: list[str] = []
                    for info in infos:
                        rel = Path(info.filename)
                        # Support both direct extraction (sibling/a.txt) and top-folder wrap (sibling/stem/a.txt -> sibling/a.txt)
                        direct = sibling_dir / rel
                        stripped = (
                            sibling_dir / Path(*rel.parts[1:])
                            if len(rel.parts) > 1 and rel.parts[0].lower() == target.stem.lower()
                            else None
                        )
                        exists = direct.is_file() or (stripped is not None and stripped.is_file())
                        if exists:
                            matched += 1
                        elif len(missing_sample) < 10:
                            missing_sample.append(info.filename)
                    ratio = round((matched / len(infos)) * 100, 1) if infos else 100.0
                    sibling_report = {
                        "sibling_dir": self.guard.to_display_path(sibling_dir),
                        "files_in_zip": len(infos),
                        "files_present_in_sibling": matched,
                        "already_extracted_percent": ratio,
                        "missing_sample": missing_sample,
                    }

        return {
            "zip": self.guard.to_display_path(target),
            "compressed_size": _human_size(target.stat().st_size),
            "uncompressed_size": _human_size(total_uncompressed),
            "file_count": len(infos),
            "sample_entries": sample_entries,
            "truncated": len(infos) > 40,
            "sibling_comparison": sibling_report,
        }

    def search_in_files(self, args: dict[str, Any]) -> dict[str, Any]:
        query = str(args.get("query", "")).strip()
        if not query:
            raise ValueError("query is required.")
        target = self.guard.resolve_path(args.get("path", "."), must_exist=True)
        if not target.is_dir():
            raise NotADirectoryError(f"Not a directory: '{args.get('path')}'")

        recursive = bool(args.get("recursive", True))
        try:
            pattern = re.compile(query, re.IGNORECASE)
        except re.error:
            pattern = re.compile(re.escape(query), re.IGNORECASE)

        iterator = target.rglob("*") if recursive else target.iterdir()
        matches: list[dict[str, Any]] = []
        files_scanned = 0
        max_matches = 35
        max_files = 250

        for p in sorted(iterator):
            if len(matches) >= max_matches or files_scanned >= max_files:
                break
            if not p.is_file() or self.guard.is_protected_os_file(p):
                continue
            if recursive and _is_in_skipped_dir(p, target):
                continue
            ext = p.suffix.lower()
            if ext not in _SEARCHABLE_TEXT_EXTS and ext not in _SEARCHABLE_DOC_EXTS:
                continue
            try:
                if p.stat().st_size > 15 * 1024 * 1024:
                    continue
            except OSError:
                continue

            files_scanned += 1
            try:
                if ext in _SEARCHABLE_TEXT_EXTS:
                    text = p.read_bytes()[:65_536].decode("utf-8", errors="replace")
                else:
                    text = extract_document_text(p, max_chars=20_000, max_pages=10).get("content", "")
            except Exception:
                continue

            m = pattern.search(text)
            if not m:
                continue
            start = max(0, m.start() - 60)
            end = min(len(text), m.end() + 100)
            snippet = " ".join(text[start:end].split())
            matches.append(
                {
                    "path": self.guard.to_display_path(p),
                    "snippet": snippet,
                }
            )

        return {
            "query": query,
            "directory": self.guard.to_display_path(target),
            "files_scanned": files_scanned,
            "match_count": len(matches),
            "truncated": len(matches) >= max_matches or files_scanned >= max_files,
            "matches": matches,
        }

    def create_dir(self, args: dict[str, Any]) -> dict[str, Any]:
        target = self.guard.resolve_path(args["path"], must_exist=False)
        action = {"action": "create_dir", "path": self.guard.to_display_path(target)}
        if self.dry_run:
            self.planned_actions.append(action)
            return {"status": "dry_run", **action}
        existed_before = target.exists()
        target.mkdir(parents=True, exist_ok=True)
        self.executed_ops.append(
            {"action": "create_dir", "path": str(target), "existed_before": existed_before}
        )
        return {"status": "created", **action}

    def move_or_rename(self, args: dict[str, Any]) -> dict[str, Any]:
        src = self.guard.resolve_path(args["source"], must_exist=True)
        if self.guard.is_root_itself(src):
            raise SafetyError("Refusing to move or rename an allowed root directory itself.")
        if self.guard.is_protected_os_file(src):
            raise SafetyError(f"Refusing to move protected OS metadata file: '{src.name}'.")
        dst = self.guard.resolve_path(args["destination"], must_exist=False)
        if self.guard.is_protected_os_file(dst):
            raise SafetyError(f"Refusing to overwrite protected OS metadata filename: '{dst.name}'.")

        # If destination is an existing directory, place source inside it
        if dst.exists() and dst.is_dir():
            dst = self.guard.resolve_path(dst / src.name, must_exist=False)

        if dst.exists():
            raise FileExistsError(
                f"Destination already exists: '{self.guard.to_display_path(dst)}'. Refusing to overwrite."
            )

        action = {
            "action": "move_or_rename",
            "source": self.guard.to_display_path(src),
            "destination": self.guard.to_display_path(dst),
        }
        if self.dry_run:
            self.planned_actions.append(action)
            return {"status": "dry_run", **action}

        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        self.executed_ops.append(
            {"action": "move_or_rename", "source": str(src), "destination": str(dst)}
        )
        return {"status": "moved", **action}

    def trash_file(self, args: dict[str, Any]) -> dict[str, Any]:
        target = self.guard.resolve_path(args["path"], must_exist=True)
        if self.guard.is_root_itself(target):
            raise SafetyError("Refusing to trash an allowed root directory itself.")
        if self.guard.is_protected_os_file(target):
            raise SafetyError(f"Refusing to trash protected OS metadata file: '{target.name}'.")
        action = {"action": "trash_file", "path": self.guard.to_display_path(target)}
        if self.dry_run:
            self.planned_actions.append(action)
            return {"status": "dry_run", **action}
        send2trash(str(target))
        self.executed_ops.append({"action": "trash_file", "path": str(target)})
        return {"status": "trashed_to_recycle_bin", **action}
