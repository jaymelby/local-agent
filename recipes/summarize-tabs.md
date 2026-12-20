# Summarize Open Chrome Tabs to Local Notes

Read your Playwriter-attached Chrome tabs and synthesize a structured local Markdown note:

1. Call `list_browser_tabs` to see which Chrome tabs are attached to Playwriter. (If Playwriter isn't enabled or no tabs are attached, explain how to toggle Browser Tools on and attach tabs.)
2. Call `read_browser_tab` on the relevant tabs (skipping localhost `127.0.0.1` tabs unless the user asks for them).
3. Synthesize the key takeaways, comparison table (if comparing items/models/docs), and source URLs cleanly.
4. Save the Markdown summary to `notes/browser_research.md` (or a topic-specific filename inside `notes/`) using `write_text_file`, and present the summary in chat.
