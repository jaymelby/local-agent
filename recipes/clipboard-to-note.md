# Clipboard to Clean Markdown Note

Turn whatever text is currently on the Windows clipboard into a clean, structured Markdown note:

1. Call `read_clipboard` to inspect the current clipboard text.
2. If the clipboard is empty, say so and stop without writing any files.
3. Clean up the formatting into crisp Markdown (clear heading, bullet points or table if tabular data, action items if meeting/task notes) without inventing facts.
4. Save the cleaned Markdown to `notes/clipboard_note.md` (or a descriptive filename inside `notes/` if the content has a clear topic) using `write_text_file`, and also offer to copy the cleaned Markdown back to the clipboard if helpful.
