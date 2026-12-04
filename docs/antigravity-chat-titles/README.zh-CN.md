# Antigravity 对话标题

简体中文 | [English](README.md)

将 Antigravity 对话名称统一为简洁、适合侧栏浏览的中文标题：

```text
0903｜优化｜批次文字显示
0902｜功能｜整合快捷键提示页
0901｜修复｜ChatGPT 启动失败
```

Skill 始终先输出准确的“原名称 → 新名称”预览表。默认收到明确确认后才执行改名；如果初始请求明确写出“无需二次确认”或“预览后直接执行”，则可在同一轮预览、校验并改名。日期固定取每条对话的 `metadata.createTime`，并转换为 `Asia/Shanghai`。

## 范围与安全边界

- 使用本机 Antigravity language server 的 `ConversationService` 接口：`ListConversations`、`GetConversation` 和 `UpdateConversation`。
- 仅在需要判断模糊对话内容时，只读读取本机 Antigravity `brain` 目录下的 `transcript.jsonl` 提取有界正文。
- 不直接修改 Antigravity 状态文件、transcript、项目名称、对话内容、项目归属、排序、置顶、星标、标签、分组或归档状态。
- 默认处理所有项目中当前可见且未归档的对话；明确要求时可通过 `--include-archived` 纳入已归档对话，或通过 `--current-project` 仅处理当前项目。
- 无法可靠判断类型或主题时保留原名，不猜测。
- 中文与英文或数字的边界统一保留一个半角空格，英文标识符和品牌名内部保持原样。
- 通过 SHA-256 将确认内容绑定到预览映射；首次写入前重新核对旧标题和 `createdAt`。

## 环境要求

- Python 3.10+
- 在已运行的 Antigravity 会话中执行（Agent shell 会自动注入 `ANTIGRAVITY_LS_ADDRESS` 和 `ANTIGRAVITY_CSRF_TOKEN`）
- Agent 客户端支持 `SKILL.md` 和本地命令执行

不需要第三方 Python 包、API key、Hook 或后台服务。只有当本地 `transcript.jsonl` 不在默认的 `~/.gemini/antigravity/brain` 目录时，才需要设置 `ANTIGRAVITY_BRAIN_DIR` 或 `ANTIGRAVITY_APP_DATA_DIR`。

## 使用 CC Switch 安装

CC Switch 3.19.2+ 可以从本仓库发现此 Skill：

1. 在 CC Switch 中打开 **Skills**。
2. 打开右上角 **仓库管理**。
3. 添加 `https://github.com/sunfing/agent-skills`，Branch 选择 `main`。
4. 刷新 Skills，搜索 `antigravity-chat-titles`，然后安装并为 Gemini / Antigravity 客户端启用。
5. 确认 CC Switch 同步的目标目录与 Antigravity 读取的全局 Skills 目录一致（Windows 通常为 `%USERPROFILE%\.gemini\config\skills`）。

## 手工安装

将 `skills/antigravity-chat-titles` 目录复制到 Antigravity 的全局 Skills 目录，并保持目录名不变：

- Windows：`%USERPROFILE%\.gemini\config\skills\antigravity-chat-titles`
- macOS/Linux：`~/.gemini/config/skills/antigravity-chat-titles`

## 使用方式

显式调用 Skill：

```text
使用 antigravity-chat-titles 预览当前 Antigravity 所有项目下可见对话的规范化标题。
```

默认确认模式下，第一次响应只会显示预览表：

```markdown
| 原名称 | 新名称 |
| --- | --- |
| 优化批次文字显示 | 0903｜优化｜批次文字显示 |
```

默认模式下，明确确认前不会修改标题。确认后只应用该预览对应的映射，并报告成功、跳过和失败数量。

如需同一轮完成，可在初始请求中明确豁免二次确认：

```text
使用 antigravity-chat-titles 整理当前 Antigravity 所有项目下可见对话的标题，预览后直接执行。
```

这种豁免只适用于该请求生成的映射，不会延续到后续任务。两种模式都会保留 SHA-256、旧标题和 `createdAt` 校验。

## 兼容性检查

在 Antigravity Agent shell 中可手动执行只读导出检查：

```powershell
python "<skill-directory>\scripts\chat_titles.py" export --out "$env:TEMP\antigravity-chat-titles-export.json"
```

```shell
python3 "<skill-directory>/scripts/chat_titles.py" export --out "/tmp/antigravity-chat-titles-export.json"
```

脚本拒绝覆盖已有文件，因此每次应使用新的输出路径。
