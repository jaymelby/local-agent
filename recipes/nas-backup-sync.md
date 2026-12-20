# NAS Primary vs Backup Folder Sync

Safely audit a primary folder against a backup folder and copy over only missing files:

1. Check the allowed roots listed in your system prompt (there should be two folders: a primary source and a backup destination). If only one folder is configured, tell the user to add both the Primary and Backup folders under **Allowed Folders** first.
2. Call `compare_directories` with `source` = primary folder and `destination` = backup folder.
3. Present a crisp Markdown report showing:
   - Total files & sizes on Primary vs. Backup, plus Backup free space
   - Every missing folder/item (with file count and size)
   - Any extra items that exist only in Backup (do NOT delete them)
   - Any size mismatches
4. If there are missing files and enough free space on Backup, call `copy_missing_files` to copy them over (never overwriting or deleting anything) so the user can review and click **Approve** in the approval card.
