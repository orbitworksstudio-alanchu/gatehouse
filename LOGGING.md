# Coding-session logs

Use fresh CLI sessions opened at this repository root. Avoid importing unrelated chats, files or images. Keep a private session index with agent, client/version, session label or ID, role, start/end and time zone, purpose, spec revision, starting and final SHA, export file and export status. Include writer, review and specialist sessions.

## Capture and verify

- **Codex CLI.** After the turn is finished, run `/export .hh-local/codex-01.md`. In the interactive menu choose Save to file when needed. Use a fresh filename for each snapshot. For a headless session, save `codex exec --json` stdout separately and keep session persistence enabled. The event stream is supplemental evidence until organizers confirm acceptance.
- **Claude Code CLI.** Run `/export .hh-local/claude-01.txt` in the active interactive session. Use a fresh filename. For a headless session, preserve its output and native session identity and test interactive resume/export. A command response or console screen alone is insufficient evidence of a complete conversation.
- Export at checkpoints, before compaction or switching tools, after significant changes and after the last coding turn. Preserve raw originals with restricted local permissions. Check file size, correct session, first and final known turns, key milestones, and whether the exported format includes the organizer's required content. Compare later snapshots with earlier ones when the chat was compacted or resumed.
- Record SHA-256 with `shasum -a 256 <export>` and document any export gaps. Save raw evidence outside publication history. Record native and human-readable evidence together if needed and approved.

## Publish only approved copies

Ask the organizers whether native CLI exports satisfy the rule, what tool output or attachments they require, and what exact redaction process they accept. Inspect all candidates for personal identifiers, private paths, tokens, environment values, proprietary material, connection details and unrelated work. Keep originals privately intact. If organizers authorize redaction, use specific placeholders, retain chronology and record what classes were removed. Do not omit relevant work or fabricate missing turns. If an export contains sensitive material and the process is unclear, resolve it with the contestant and organizer before publication. Link the approved files and session index from the README.

[Codex CLI export documentation](https://learn.chatgpt.com/docs/developer-commands?surface=cli) · [Claude Code command reference](https://code.claude.com/docs/en/commands)
