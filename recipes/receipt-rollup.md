# Receipt & Invoice Expense Rollup

Build a clean, deduplicated expense summary from receipts and invoices in the allowed folder:

1. Inspect the folder with `list_dir` and run `find_duplicates` so duplicate invoices/receipts are never double-counted.
2. Use `read_document` (for `.pdf`, `.docx`, `.xlsx`) and `read_text_file` (for `.txt`, `.md`, `.csv`) to read every receipt or invoice file.
3. Extract for each unique expense: `date`, `vendor`, `category`, `amount`, `source_file`.
4. Write a clean CSV report to `expenses_summary.csv` (using `write_text_file`) and present a Markdown table + grand total in your final response.
5. Do not move or delete any original files.
