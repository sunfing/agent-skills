# Antigravity Chat Titles

[简体中文](README.zh-CN.md) | English

Normalize Antigravity conversation names to concise Chinese sidebar titles:

```text
0903｜优化｜批次文字显示
0902｜功能｜整合快捷键提示页
0901｜修复｜ChatGPT 启动失败
```

The Skill always previews an exact old-to-new table. By default, it waits for confirmation before renaming anything; when the initial request explicitly waives a second confirmation, it can preview, validate, and apply in the same turn. Dates always come from each conversation's `metadata.createTime`, converted to `Asia/Shanghai`.

## Safety and scope

- Uses the local Antigravity language server `ConversationService` methods `ListConversations`, `GetConversation`, and `UpdateConversation`.
- Reads local `transcript.jsonl` files under the Antigravity `brain` directory only when bounded prose context is needed for unclear conversations.
- Never edits Antigravity state files, transcripts, project names, messages, project assignment, ordering, pin state, star state, tags, groups, or archive state.
- Includes visible, non-archived conversations across all projects by default. Archived conversations are included only with `--include-archived`, and current-project filtering is available with `--current-project`.
- Skips a conversation when its type or topic cannot be determined reliably.
- Uses one ASCII space at every boundary between Chinese text and ASCII letters or digits while preserving identifiers and brand names internally.
- Binds the approved preview to its mapping file with SHA-256 and rechecks the old title and `createdAt` before the first update.

## Requirements

- Python 3.10+
- An active Antigravity session whose agent shell provides `ANTIGRAVITY_LS_ADDRESS` and `ANTIGRAVITY_CSRF_TOKEN`
- An Agent client that supports `SKILL.md` and local command execution

No third-party Python packages, API keys, hooks, or background services are required. Set `ANTIGRAVITY_BRAIN_DIR` or `ANTIGRAVITY_APP_DATA_DIR` only when local transcripts are stored outside the default `~/.gemini/antigravity/brain` path.

## Install with CC Switch

CC Switch 3.19.2+ can discover this Skill from the repository:

1. Open **Skills** in CC Switch.
2. Open **Repository Manager**.
3. Add `https://github.com/sunfing/agent-skills` on branch `main`.
4. Refresh Skills, search for `antigravity-chat-titles`, then install and enable it for your Gemini/Antigravity client.
5. Make sure the target Skills directory synced by CC Switch matches the global directory Antigravity reads (for example `%USERPROFILE%\.gemini\config\skills` on Windows).

## Manual installation

Copy `skills/antigravity-chat-titles` into your Antigravity global Skills directory and preserve the directory name:

- Windows: `%USERPROFILE%\.gemini\config\skills\antigravity-chat-titles`
- macOS/Linux: `~/.gemini/config/skills/antigravity-chat-titles`

## Use

Invoke the Skill explicitly:

```text
Use antigravity-chat-titles to preview standardized titles for all my visible Antigravity conversations.
```

In the default confirmation mode, the first response is only the preview table:

```markdown
| 原名称 | 新名称 |
| --- | --- |
| 优化批次文字显示 | 0903｜优化｜批次文字显示 |
```

By default, no title changes occur until you explicitly confirm that table. After confirmation, the Skill applies only the approved mapping and reports changed, skipped, and failed counts.

To complete the operation in one turn, explicitly waive the second confirmation in the initial request:

```text
Use antigravity-chat-titles to normalize all my visible Antigravity conversation titles and apply directly after preview without a second confirmation.
```

The waiver applies only to the mapping generated for that request and does not carry over to later runs. Both modes retain the SHA-256, old-title, and `createdAt` checks.

## Compatibility check

Inside an Antigravity agent shell, verify read-only access manually:

```powershell
python "<skill-directory>\scripts\chat_titles.py" export --out "$env:TEMP\antigravity-chat-titles-export.json"
```

```shell
python3 "<skill-directory>/scripts/chat_titles.py" export --out "/tmp/antigravity-chat-titles-export.json"
```

Choose a new output path because the CLI refuses to overwrite existing files.
