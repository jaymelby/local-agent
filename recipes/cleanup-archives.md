# Cleanup Redundant Archives & Duplicate Installers

Safely audit redundant `.zip` archives and duplicate installer downloads before proposing any cleanup:

1. Call `list_dir` and `find_near_duplicates` on `.`.
2. For each `.zip` that has a matching sibling folder, call `inspect_zip` (with `compare_sibling=true`) to verify whether 100% of its files are already extracted.
3. Also call `find_duplicates` to confirm exact byte-for-byte duplicate installers (e.g., `Setup (1).exe`).
4. Present a clear Markdown table of safe cleanup candidates (already 100%-extracted zips and exact duplicate installers) with disk space reclaimed.
5. Only call `trash_file` (Recycle Bin) on verified 100%-redundant files so the user can review and approve (or uncheck) each item in the batch approval table. Never trash unique files or partially extracted zips.
