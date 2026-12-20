from __future__ import annotations

import shutil
import time
from pathlib import Path

FIXTURE_FILES: dict[str, str] = {
    "receipt_2026_03_coffee.txt": (
        "Blue Bottle Coffee\nDate: 2026-03-14\nTotal: $6.75\nCategory: Meals\n"
    ),
    "receipt_2026_04_hardware.txt": (
        "Micro Center\nDate: 2026-04-02\nItem: USB-C NVMe Enclosure\nTotal: $34.99\n"
    ),
    "invoice_acme_2026.txt": (
        "ACME Cloud Services\nInvoice #INV-2026-089\nDate: 2026-05-01\nAmount Due: $120.00\n"
    ),
    "invoice_acme_2026_copy.txt": (
        "ACME Cloud Services\nInvoice #INV-2026-089\nDate: 2026-05-01\nAmount Due: $120.00\n"
    ),
    "budget_2026.csv": (
        "month,category,amount\n2026-03,meals,6.75\n2026-04,hardware,34.99\n2026-05,cloud,120.00\n"
    ),
    "meeting_notes_q4.md": (
        "# Q4 Planning Notes\n\n- Finalize local LLM evaluation\n- Audit Downloads folder\n"
        "- Follow up with Alex on budget spreadsheet\n"
    ),
    "todo_weekend.txt": (
        "- Buy groceries\n- Clean up laptop desktop\n- Back up photos to Y: drive\n"
    ),
    "draft_readme.md": (
        "# Project Draft\n\nTemporary README draft for local file assistant.\n"
    ),
    "backup_script.py": (
        "import pathlib\n\ndef list_backups(root: str) -> list[str]:\n"
        "    return [p.name for p in pathlib.Path(root).glob('*.bak')]\n"
    ),
    "random_temp_1234.tmp": "temporary scratch bytes 00112233\n",
    "vacation_photo_info.txt": (
        "Trip: Banff National Park\nCamera: Pixel 10 Pro\nNotes: Photos stored on Y:/Photos/Banff\n"
    ),
    "old_stuff/archive_note.txt": (
        "Archived reminder from 2025. Keep for reference.\n"
    ),
}


def _clear_directory(target: Path) -> None:
    """Clear files and subdirectories safely even under transient OneDrive locks."""
    if not target.exists():
        return
    # Remove files first
    for item in sorted(target.rglob("*"), reverse=True):
        if item.is_file() or item.is_symlink():
            for attempt in range(4):
                try:
                    item.unlink()
                    break
                except PermissionError:
                    if attempt < 3:
                        time.sleep(0.2)
    # Remove empty dirs bottom-up (best-effort if OneDrive temporarily locks a folder)
    for item in sorted(target.rglob("*"), reverse=True):
        if item.is_dir():
            for attempt in range(4):
                try:
                    item.rmdir()
                    break
                except OSError:
                    if attempt < 3:
                        time.sleep(0.2)


def seed_sandbox(sandbox_dir: Path, *, reset: bool = False) -> Path:
    """Create a deterministic messy folder for safe local testing & benchmarks."""
    sandbox_dir = sandbox_dir.resolve()
    if reset and sandbox_dir.exists():
        _clear_directory(sandbox_dir)
    sandbox_dir.mkdir(parents=True, exist_ok=True)
    for rel_path, content in FIXTURE_FILES.items():
        target = sandbox_dir / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return sandbox_dir
