from __future__ import annotations

import contextlib
import math
import sqlite3
import struct
from pathlib import Path
from typing import Any, Callable

from openai import OpenAI

from .docs import extract_document_text
from .safety import PathGuard
from .tools_fs import SKIP_RECURSIVE_DIRS, _is_in_skipped_dir, _SEARCHABLE_DOC_EXTS, _SEARCHABLE_TEXT_EXTS


def _pack_vector(vec: list[float]) -> bytes:
    return struct.pack(f"<{len(vec)}f", *vec)


def _unpack_vector(blob: bytes) -> tuple[float, ...]:
    count = len(blob) // 4
    return struct.unpack(f"<{count}f", blob)


def _cosine_similarity(a: tuple[float, ...] | list[float], b: tuple[float, ...] | list[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def chunk_text(text: str, *, chunk_size: int = 1000, overlap: int = 150, max_chunks: int = 20) -> list[str]:
    clean = " ".join(text.split())
    if not clean:
        return []
    chunks: list[str] = []
    start = 0
    step = max(1, chunk_size - overlap)
    while start < len(clean) and len(chunks) < max_chunks:
        piece = clean[start : start + chunk_size].strip()
        if piece:
            chunks.append(piece)
        if start + chunk_size >= len(clean):
            break
        start += step
    return chunks


class SemanticIndex:
    """Lightweight local SQLite semantic search index backed by OpenAI-compatible /v1/embeddings."""

    def __init__(
        self,
        db_path: Path,
        *,
        base_url: str = "http://127.0.0.1:1234/v1",
        api_key: str = "lm-studio",
        embedding_model: str = "text-embedding-nomic-embed-text-v1.5",
        embed_fn: Callable[[list[str]], list[list[float]]] | None = None,
    ) -> None:
        self.db_path = db_path.resolve()
        self.base_url = base_url
        self.api_key = api_key
        self.embedding_model = embedding_model
        self._embed_fn = embed_fn
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path))
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_db(self) -> None:
        with contextlib.closing(self._connect()) as conn:
            with conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS files (
                        path TEXT PRIMARY KEY,
                        mtime REAL NOT NULL,
                        size INTEGER NOT NULL,
                        model TEXT NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS chunks (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        path TEXT NOT NULL,
                        chunk_idx INTEGER NOT NULL,
                        text TEXT NOT NULL,
                        embedding BLOB NOT NULL
                    )
                    """
                )
                conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_path ON chunks(path)")

    def _embed_batch(self, texts: list[str]) -> list[list[float]]:
        if self._embed_fn is not None:
            return self._embed_fn(texts)
        client = OpenAI(base_url=self.base_url, api_key=self.api_key, timeout=60.0)
        resp = client.embeddings.create(model=self.embedding_model, input=texts)
        ordered = sorted(resp.data, key=lambda d: d.index)
        return [list(item.embedding) for item in ordered]

    def _apply_prefix(self, text: str, *, is_query: bool) -> str:
        if "nomic" in self.embedding_model.lower():
            return f"search_query: {text}" if is_query else f"search_document: {text}"
        return text

    def index_directory(
        self,
        root: Path,
        guard: PathGuard,
        *,
        max_files: int = 150,
        on_progress: Callable[[str], None] | None = None,
    ) -> dict[str, int]:
        """Incrementally index new or modified documents under root."""
        candidates: list[Path] = []
        for p in sorted(root.rglob("*")):
            if len(candidates) >= max_files:
                break
            if not p.is_file() or guard.is_protected_os_file(p):
                continue
            if _is_in_skipped_dir(p, root):
                continue
            ext = p.suffix.lower()
            if ext not in _SEARCHABLE_TEXT_EXTS and ext not in _SEARCHABLE_DOC_EXTS:
                continue
            try:
                if p.stat().st_size > 15 * 1024 * 1024:
                    continue
            except OSError:
                continue
            candidates.append(p)

        indexed_new = 0
        skipped_cached = 0
        failed = 0

        with contextlib.closing(self._connect()) as conn:
            with conn:
                existing_rows = {
                    row[0]: (row[1], row[2], row[3])
                    for row in conn.execute("SELECT path, mtime, size, model FROM files")
                }

                total_cand = len(candidates)
                for idx_c, p in enumerate(candidates, start=1):
                    key = str(p.resolve())
                    try:
                        st = p.stat()
                    except OSError:
                        continue
                    prev = existing_rows.get(key)
                    if (
                        prev is not None
                        and abs(prev[0] - st.st_mtime) < 1e-3
                        and prev[1] == st.st_size
                        and prev[2] == self.embedding_model
                    ):
                        skipped_cached += 1
                        continue

                    if on_progress:
                        on_progress(f"Indexing {idx_c}/{total_cand} docs — {p.name}")

                    # Extract text
                    try:
                        ext = p.suffix.lower()
                        if ext in _SEARCHABLE_TEXT_EXTS:
                            raw_text = p.read_bytes()[:65_536].decode("utf-8", errors="replace")
                        else:
                            raw_text = extract_document_text(
                                p, max_chars=24_000, max_pages=8, ocr_fallback=True
                            ).get("content", "")
                    except Exception:
                        failed += 1
                        continue

                    pieces = chunk_text(raw_text)
                    if not pieces:
                        conn.execute("DELETE FROM chunks WHERE path = ?", (key,))
                        conn.execute(
                            "INSERT OR REPLACE INTO files(path, mtime, size, model) VALUES (?, ?, ?, ?)",
                            (key, st.st_mtime, st.st_size, self.embedding_model),
                        )
                        continue

                    # Embed in batches of 16
                    vectors: list[list[float]] = []
                    for i in range(0, len(pieces), 16):
                        batch = [self._apply_prefix(c, is_query=False) for c in pieces[i : i + 16]]
                        vectors.extend(self._embed_batch(batch))

                    conn.execute("DELETE FROM chunks WHERE path = ?", (key,))
                    conn.executemany(
                        "INSERT INTO chunks(path, chunk_idx, text, embedding) VALUES (?, ?, ?, ?)",
                        [
                            (key, idx, txt, _pack_vector(vec))
                            for idx, (txt, vec) in enumerate(zip(pieces, vectors))
                        ],
                    )
                    conn.execute(
                        "INSERT OR REPLACE INTO files(path, mtime, size, model) VALUES (?, ?, ?, ?)",
                        (key, st.st_mtime, st.st_size, self.embedding_model),
                    )
                    indexed_new += 1

        return {
            "files_considered": len(candidates),
            "newly_indexed": indexed_new,
            "cached_unchanged": skipped_cached,
            "failed": failed,
        }

    def search(
        self,
        query: str,
        root: Path,
        guard: PathGuard,
        *,
        top_k: int = 6,
        on_progress: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        index_stats = self.index_directory(root, guard, on_progress=on_progress)
        if on_progress:
            on_progress(f"Searching {index_stats['files_considered']} indexed docs...")
        q_vec = self._embed_batch([self._apply_prefix(query, is_query=True)])[0]
        root_resolved = root.resolve()

        scored: list[tuple[float, str, int, str]] = []
        with contextlib.closing(self._connect()) as conn:
            for path_str, chunk_idx, text, blob in conn.execute(
                "SELECT c.path, c.chunk_idx, c.text, c.embedding "
                "FROM chunks c JOIN files f ON c.path = f.path WHERE f.model = ?",
                (self.embedding_model,),
            ):
                p = Path(path_str)
                try:
                    p.relative_to(root_resolved)
                except ValueError:
                    continue
                if not p.exists():
                    continue
                score = _cosine_similarity(q_vec, _unpack_vector(blob))
                scored.append((score, guard.to_display_path(p), int(chunk_idx), text))

        scored.sort(key=lambda x: x[0], reverse=True)
        # Deduplicate keeping at most 2 top chunks per file
        results: list[dict[str, Any]] = []
        per_file: dict[str, int] = {}
        for score, disp, cidx, text in scored:
            if len(results) >= top_k:
                break
            if per_file.get(disp, 0) >= 2:
                continue
            per_file[disp] = per_file.get(disp, 0) + 1
            results.append(
                {
                    "score": round(score, 4),
                    "path": disp,
                    "chunk": cidx,
                    "excerpt": text[:420],
                }
            )

        return {
            "query": query,
            "directory": guard.to_display_path(root_resolved),
            "embedding_model": self.embedding_model,
            "index_stats": index_stats,
            "results": results,
        }
