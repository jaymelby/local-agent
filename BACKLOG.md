# local-agent Backlog

Tracked ideas for future iterations of `local-agent`.

## Planned / Candidate Upgrades

- [ ] **Scanned-PDF OCR / Local VLM Fallback**
  - When `read_document` encounters an image-only/scanned PDF (e.g. bank statements or scanned receipts with zero extractable text), render pages to images (e.g. `pypdfium2`) and route them to a local vision model (`gemma-4-12b-qat` or `nemotron-3.5-bolt-e4b-artemis`) or lightweight local OCR.
- [ ] **Opt-In Playwriter Browser Bridge**
  - Add an opt-in sidebar toggle exposing 2 read-only tools (`list_browser_tabs`, `read_tab_markdown`) backed by Playwriter so `local-agent` can pull clean Markdown from attached Chrome tabs into local notes or CSVs (disabled by default for work-laptop compatibility).
- [ ] **Local Semantic Search (RAG) via Nomic Embeddings**
  - Optional local SQLite index using `text-embedding-nomic-embed-text-v1.5` (already available in LM Studio) for semantic search over large personal `Documents` / notes folders.
- [x] **Multi-Root Support in the Web UI**
  - Allow selecting and displaying multiple simultaneous allowed root folders in the Web UI sidebar (the backend `AgentConfig.allowed_roots` already supports multiple roots).
- [x] **NAS / Folder Diff & Sync Helper Tool**
  - Read-only `compare_directories(source, target)` tool returning missing files, extra files, size mismatches, and destination free-space check, paired with an approval-gated non-destructive copy (`copy_missing_files`) for local NAS / SSD backups.
