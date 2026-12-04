from __future__ import annotations

from contextlib import redirect_stderr
from datetime import datetime, timezone
import importlib.util
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


SCRIPT_PATH = (
    Path(__file__).parents[1]
    / "skills"
    / "antigravity-chat-titles"
    / "scripts"
    / "chat_titles.py"
)
SPEC = importlib.util.spec_from_file_location("antigravity_chat_titles_cli", SCRIPT_PATH)
assert SPEC and SPEC.loader
cli = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cli)


def timestamp(value: str) -> int:
    return int(datetime.fromisoformat(value).replace(tzinfo=timezone.utc).timestamp())


class FakeClient:
    def __init__(self, responses=None):
        self.responses = responses or {}
        self.calls = []
        self.titles = {}

    def request(self, method, payload):
        self.calls.append((method, payload))
        response = self.responses.get(method)
        if callable(response):
            return response(payload)
        if isinstance(response, list):
            return response.pop(0)
        if response is not None:
            return response
        if method == "UpdateConversation":
            conv_id = payload["conversationId"]
            self.titles[conv_id] = payload["annotations"]["title"]
            return {"id": conv_id, "annotations": {"title": self.titles[conv_id]}}
        if method == "GetConversation":
            conv_id = payload["conversationId"]
            return {"id": conv_id, "annotations": {"title": self.titles.get(conv_id)}}
        raise AssertionError(f"Unexpected request: {method} {payload}")


class TitleValidationTests(unittest.TestCase):
    def test_created_at_uses_asia_shanghai_date(self):
        created_at = timestamp("2026-09-02T16:30:00")
        cli.validate_title("0903｜优化｜批次文字显示", created_at)

    def test_rejects_wrong_date(self):
        created_at = timestamp("2026-09-02T16:30:00")
        with self.assertRaisesRegex(ValueError, "does not match createdAt"):
            cli.validate_title("0902｜优化｜批次文字显示", created_at)

    def test_rejects_unknown_type_and_ascii_separator(self):
        created_at = timestamp("2026-09-03T02:00:00")
        for title in ("0903｜测试｜批次文字显示", "0903|优化|批次文字显示"):
            with self.subTest(title=title), self.assertRaisesRegex(
                ValueError, "Invalid title format"
            ):
                cli.validate_title(title, created_at)

    def test_accepts_spaces_between_chinese_and_ascii(self):
        created_at = timestamp("2026-09-03T02:00:00")
        for title in (
            "0903｜修复｜ChatGPT 启动失败",
            "0903｜功能｜配置 WebDAV 同步",
            "0903｜设计｜P3 安全方案",
            "0903｜研究｜SS2022 UDP 默认行为",
        ):
            with self.subTest(title=title):
                cli.validate_title(title, created_at)

    def test_rejects_missing_spaces_between_chinese_and_ascii(self):
        created_at = timestamp("2026-09-03T02:00:00")
        for title in (
            "0903｜修复｜ChatGPT启动失败",
            "0903｜功能｜配置WebDAV同步",
            "0903｜设计｜P3安全方案",
            "0903｜研究｜生成3个版本",
            "0903｜修复｜ChatGPT  启动失败",
            "0903｜功能｜配置\tWebDAV 同步",
        ):
            with self.subTest(title=title), self.assertRaisesRegex(
                ValueError, "separate Chinese text"
            ):
                cli.validate_title(title, created_at)


class ConversationDataTests(unittest.TestCase):
    def test_parse_rfc3339_supports_nanoseconds_and_offsets(self):
        expected = timestamp("2026-12-04T07:06:22")
        self.assertEqual(
            expected,
            cli._parse_rfc3339_timestamp("2026-12-04T07:06:22.179327800Z"),
        )
        self.assertEqual(
            expected,
            cli._parse_rfc3339_timestamp("2026-12-04T15:06:22+08:00"),
        )
        self.assertIsNone(cli._parse_rfc3339_timestamp("not-a-timestamp"))

    def test_list_conversations_follows_next_page_token_and_project_filter(self):
        client = FakeClient(
            {
                "ListConversations": [
                    {"conversations": [{"id": "one"}], "nextPageToken": "tok-2"},
                    {"conversations": [{"id": "two"}], "nextPageToken": ""},
                ]
            }
        )
        records = cli.list_conversations(
            client, include_archived=False, project_id="proj-1"
        )
        self.assertEqual(["one", "two"], [item["id"] for item in records])
        self.assertEqual("proj-1", client.calls[0][1]["projectId"])
        self.assertNotIn("pageToken", client.calls[0][1])
        self.assertEqual("tok-2", client.calls[1][1]["pageToken"])

    def test_build_export_sorts_by_created_at_and_falls_back_to_summary(self):
        conversations = [
            {
                "id": "conv-2",
                "metadata": {
                    "createTime": "2026-09-03T02:00:00.500000000Z",
                    "projectId": "proj-1",
                },
                "annotations": {"title": "", "archived": False},
                "state": {"summary": "帮我排查登录超时问题"},
            },
            {
                "id": "conv-1",
                "metadata": {
                    "createTime": "2026-09-02T16:30:00.123456789Z",
                    "projectId": "proj-2",
                },
                "annotations": {"title": "优化批次文字显示", "archived": False},
                "state": {"summary": "优化列表中的批次文字"},
            },
        ]
        client = FakeClient({"ListConversations": {"conversations": conversations}})
        payload = cli.build_export(client, include_archived=False)
        self.assertEqual(["conv-1", "conv-2"], [item["id"] for item in payload["items"]])
        first, second = payload["items"]
        self.assertEqual("0903", first["mmdd"])
        self.assertEqual("优化批次文字显示", first["oldName"])
        self.assertEqual("优化批次文字显示", first["displayName"])
        self.assertIsNone(second["oldName"])
        self.assertEqual("帮我排查登录超时问题", second["displayName"])

    def test_build_context_extracts_transcript_prose_and_strips_code(self):
        with tempfile.TemporaryDirectory() as directory:
            brain_dir = Path(directory)
            log_dir = brain_dir / "conv-1" / ".system_generated" / "logs"
            log_dir.mkdir(parents=True)
            entries = [
                {
                    "type": "USER_INPUT",
                    "content": (
                        "<USER_REQUEST>\n请分析崩溃。```python\nraise Error\n```\n"
                        "</USER_REQUEST>\n<ADDITIONAL_METADATA>\nlocal time\n</ADDITIONAL_METADATA>"
                    ),
                },
                {
                    "type": "GENERIC",
                    "content": "tool output should be ignored",
                },
                {
                    "type": "PLANNER_RESPONSE",
                    "thinking": "internal thinking only",
                    "tool_calls": [{"name": "read_file"}],
                },
                {
                    "type": "PLANNER_RESPONSE",
                    "content": "已经定位初始化错误。`raise Error`",
                },
            ]
            (log_dir / "transcript.jsonl").write_text(
                "\n".join(json.dumps(e, ensure_ascii=False) for e in entries) + "\n",
                encoding="utf-8",
            )
            client = FakeClient(
                {
                    "GetConversation": {
                        "id": "conv-1",
                        "annotations": {"title": "Untitled"},
                        "state": {"summary": "请修复崩溃"},
                    }
                }
            )
            item = cli.build_context(client, ["conv-1"], brain_dir=brain_dir)["items"][0]
            self.assertEqual(["请分析崩溃。"], item["userMessages"])
            self.assertEqual(["已经定位初始化错误。"], item["assistantWrapUp"])

    def test_build_context_handles_missing_transcript(self):
        with tempfile.TemporaryDirectory() as directory:
            client = FakeClient(
                {
                    "GetConversation": {
                        "id": "conv-missing",
                        "annotations": {"title": "旧标题"},
                        "state": {"summary": "摘要"},
                    }
                }
            )
            item = cli.build_context(
                client, ["conv-missing"], brain_dir=Path(directory)
            )["items"][0]
            self.assertEqual([], item["userMessages"])
            self.assertEqual([], item["assistantWrapUp"])
            self.assertEqual("旧标题", item["name"])


class MappingTests(unittest.TestCase):
    def setUp(self):
        self.created_iso = "2026-09-03T02:00:00.000000000Z"
        self.created_at = timestamp("2026-09-03T02:00:00")
        self.payload = {
            "schemaVersion": 1,
            "timezone": "Asia/Shanghai",
            "items": [
                {
                    "id": "conv-1",
                    "oldName": "旧标题",
                    "createdAt": self.created_at,
                    "newName": "0903｜修复｜启动时崩溃",
                }
            ],
        }

    def test_validate_mapping_checks_live_old_name_and_created_at(self):
        fresh = {
            "conv-1": {
                "id": "conv-1",
                "metadata": {"createTime": self.created_iso},
                "annotations": {"title": "旧标题"},
            }
        }
        with patch.object(cli, "_fresh_conversations", return_value=fresh):
            items = cli.validate_mapping(FakeClient(), self.payload)
        self.assertEqual("0903｜修复｜启动时崩溃", items[0]["newName"])

    def test_validate_mapping_rejects_title_changed_after_preview(self):
        fresh = {
            "conv-1": {
                "id": "conv-1",
                "metadata": {"createTime": self.created_iso},
                "annotations": {"title": "另一个标题"},
            }
        }
        with patch.object(cli, "_fresh_conversations", return_value=fresh), self.assertRaisesRegex(
            ValueError, "Title changed since preview"
        ):
            cli.validate_mapping(FakeClient(), self.payload)

    def test_apply_uses_only_update_title_and_verifies_read_back(self):
        client = FakeClient()
        result = cli.apply_mapping(client, self.payload["items"])
        self.assertEqual(
            {"changed": 1, "skipped": 0, "failed": 0, "failures": []}, result
        )
        self.assertEqual(
            ["UpdateConversation", "GetConversation"],
            [method for method, _ in client.calls],
        )
        self.assertEqual(
            {
                "conversationId": "conv-1",
                "annotations": {"title": "0903｜修复｜启动时崩溃"},
            },
            client.calls[0][1],
        )

    def test_apply_rejects_changed_mapping_hash_before_connecting(self):
        with tempfile.TemporaryDirectory() as directory:
            mapping = Path(directory) / "map.json"
            mapping.write_text(
                json.dumps(self.payload, ensure_ascii=False), encoding="utf-8"
            )
            args = SimpleNamespace(
                map=mapping,
                expected_sha256="0" * 64,
                confirm=True,
                preauthorized=False,
                timeout=1,
            )
            with self.assertRaisesRegex(ValueError, "SHA-256"), patch.object(
                cli, "ConversationServiceClient"
            ) as client_class:
                cli.command_apply(args)
            client_class.assert_not_called()

    def test_apply_requires_explicit_confirm(self):
        args = SimpleNamespace(
            map=Path("unused.json"),
            expected_sha256="0" * 64,
            confirm=False,
            preauthorized=False,
            timeout=1,
        )
        with self.assertRaisesRegex(ValueError, "requires --confirm.*--preauthorized"):
            cli.command_apply(args)

    def test_apply_accepts_explicit_preauthorization(self):
        digest = "a" * 64
        args = SimpleNamespace(
            map=Path("unused.json"),
            expected_sha256=digest,
            confirm=False,
            preauthorized=True,
            timeout=1,
        )
        result = {"changed": 1, "skipped": 0, "failed": 0, "failures": []}
        with patch.object(
            cli, "_load_mapping", return_value=(self.payload, digest)
        ), patch.object(cli, "ConversationServiceClient") as client_class, patch.object(
            cli, "validate_mapping", return_value=self.payload["items"]
        ), patch.object(cli, "apply_mapping", return_value=result), patch(
            "sys.stdout", new_callable=io.StringIO
        ) as stdout:
            cli.command_apply(args)
        client_class.assert_called_once_with(1)
        self.assertEqual(result, json.loads(stdout.getvalue()))

    def test_apply_flags_are_mutually_exclusive(self):
        parser = cli.build_parser()
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            parser.parse_args(
                [
                    "apply",
                    "--map",
                    "map.json",
                    "--expected-sha256",
                    "0" * 64,
                    "--confirm",
                    "--preauthorized",
                ]
            )


if __name__ == "__main__":
    unittest.main()
