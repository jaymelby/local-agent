# local-agent Backlog

Tracked ideas for future iterations of `local-agent`.

## Planned / Candidate Upgrades

- [x] **Scanned-PDF & Image Offline OCR**
  - When `read_document` or `search_in_files` encounters an image-only/scanned PDF or image file (`.png`/`.jpg`/`.webp`), renders pages via `pypdfium2` and runs Windows built-in offline `Windows.Media.Ocr.OcrEngine` in a single batched call (~0.3–1.0s per document, 0 extra VRAM).
- [x] **Opt-In Playwriter Browser Bridge**
  - Sidebar toggle (**OFF by default**) and `--browser-tools` CLI flag exposing 2 read-only tools (`list_browser_tabs`, `read_browser_tab`) backed by Playwriter, paired with the `summarize-tabs` recipe.
- [x] **Saved Workspace Profiles & 1-Click Save Note**
  - Persist multi-root folder + model + mode presets in `.local_agent_profiles.json` (gitignored) with 1-click switching in the Web UI sidebar, plus **Copy** and **Save `.md`** buttons on every assistant response.
- [x] **Local Semantic Search (RAG) via Nomic Embeddings**
  - Implemented incremental SQLite vector index (`.local_agent_index.db`) using `/v1/embeddings` (`text-embedding-nomic-embed-text-v1.5`) with Nomic `search_document:`/`search_query:` prefixes and `semantic_search_files` tool.
- [x] **Multi-Root Support in the Web UI**
  - Allow selecting and displaying multiple simultaneous allowed root folders in the Web UI sidebar (the backend `AgentConfig.allowed_roots` already supports multiple roots).
- [x] **NAS / Folder Diff & Sync Helper Tool**
  - Read-only `compare_directories(source, target)` tool returning missing files, extra files, size mismatches, and destination free-space check, paired with an approval-gated non-destructive copy (`copy_missing_files`) for local NAS / SSD backups.
