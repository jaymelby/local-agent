# Clean Downloads Folder

Organize loose root-level files in the allowed directory into clean, consistent category folders:

1. Call `list_dir` on `.` first.
2. For any ambiguous `.pdf`, `.docx`, `.xlsx`, `.pptx`, `.md`, or `.txt` file whose category isn't 100% obvious from its filename alone, inspect its first page or snippet with `read_document` / `read_text_file` before deciding where it goes.
3. Use these target folders (create only the ones needed):
   - `Software_Installers/` — `.exe`, `.msi`, and software binary installer archives
   - `Finance/` — receipts, invoices, bank statements, tax docs, budget CSVs/XLSX
   - `Legal_Insurance/` — insurance claims, contracts, formal letters, claim emails
   - `Documents/` — general PDFs, DOCX, PPTX, HTML reading docs, personal notes
   - `Media/` — images (`.png`, `.jpg`, `.webp`) and videos (`.mp4`, `.mov`)
   - `Projects/` — code files, project markdown docs, and source-code `.zip` archives
   - `Temp/` — scratch `.tmp` files
4. Leave existing non-category project folders untouched. Never delete or trash anything unless explicitly instructed.
5. Batch folder creations and file moves together so the user can review and approve them in a single table.
