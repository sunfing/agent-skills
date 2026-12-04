#!/usr/bin/env python3
"""Preview and apply Antigravity conversation titles via ConversationService."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import sys
from typing import Any
from urllib import error as urllib_error
from urllib import request as urllib_request
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


SCHEMA_VERSION = 1
TIMEZONE = "Asia/Shanghai"
TYPES = ("功能", "设计", "修复", "优化", "发布", "探索", "文档", "研究")
TITLE_RE = re.compile(
    rf"^(?P<date>\d{{4}})｜(?P<type>{'|'.join(TYPES)})｜(?P<topic>[^\r\n｜]+)$"
)
FENCE_RE = re.compile(r"```[\s\S]*?```|~~~[\s\S]*?~~~")
INLINE_CODE_RE = re.compile(r"`[^`\n]{1,300}`")
USER_REQUEST_RE = re.compile(r"<USER_REQUEST>\s*([\s\S]*?)\s*</USER_REQUEST>")
METADATA_TAG_RE = re.compile(
    r"<(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|EPHEMERAL_MESSAGE)>[\s\S]*?</(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|EPHEMERAL_MESSAGE)>"
)
RFC3339_RE = re.compile(
    r"^(?P<head>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(?P<frac>\d+))?(?P<tz>Z|[+-]\d{2}:\d{2})$"
)
CJK_ASCII_BOUNDARY_RE = re.compile(
    r"(?:"
    r"[\u3400-\u4dbf\u4e00-\u9fff](?P<cjk_spaces>[ \t]*)(?=[A-Za-z0-9])"
    r"|[A-Za-z0-9](?P<ascii_spaces>[ \t]*)(?=[\u3400-\u4dbf\u4e00-\u9fff])"
    r")"
)

try:
    SHANGHAI_TZ = ZoneInfo(TIMEZONE)
except ZoneInfoNotFoundError:
    # China has used UTC+08:00 without clock changes throughout the Antigravity era.
    SHANGHAI_TZ = timezone(timedelta(hours=8), TIMEZONE)


class ConversationServiceError(RuntimeError):
    pass


def _resolve_service_config() -> tuple[str, str]:
    address = (os.environ.get("ANTIGRAVITY_LS_ADDRESS") or "").strip()
    csrf = (os.environ.get("ANTIGRAVITY_CSRF_TOKEN") or "").strip()
    if not address:
        raise ConversationServiceError(
            "ANTIGRAVITY_LS_ADDRESS is not set. Run this script from an Antigravity agent shell."
        )
    if not csrf:
        raise ConversationServiceError(
            "ANTIGRAVITY_CSRF_TOKEN is not set. Run this script from an Antigravity agent shell."
        )
    return address, csrf


def _resolve_brain_dir() -> Path:
    configured = (os.environ.get("ANTIGRAVITY_BRAIN_DIR") or "").strip()
    if configured:
        return Path(configured).expanduser()
    app_data = (os.environ.get("ANTIGRAVITY_APP_DATA_DIR") or "").strip()
    if app_data:
        return Path(app_data).expanduser() / "brain"
    return Path.home() / ".gemini" / "antigravity" / "brain"


class ConversationServiceClient:
    def __init__(self, timeout: float = 30.0):
        self.timeout = timeout
        self.address, self.csrf_token = _resolve_service_config()

    def request(self, method: str, payload: dict[str, Any]) -> dict[str, Any]:
        url = f"http://{self.address}/product.v1.ConversationService/{method}"
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib_request.Request(
            url,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Connect-Protocol-Version": "1",
                "x-antigravity-csrf-token": self.csrf_token,
            },
        )
        try:
            with urllib_request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
        except urllib_error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace").strip()
            raise ConversationServiceError(
                f"{method} failed with HTTP {exc.code}: {detail or exc.reason}"
            ) from exc
        except (urllib_error.URLError, TimeoutError, OSError) as exc:
            raise ConversationServiceError(
                f"{method} request failed: {exc}"
            ) from exc
        if not raw.strip():
            return {}
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ConversationServiceError(
                f"{method} returned invalid JSON: {exc}"
            ) from exc
        if not isinstance(parsed, dict):
            raise ConversationServiceError(f"{method} returned a non-object JSON payload.")
        return parsed

    def close(self) -> None:
        return None

    def __enter__(self) -> "ConversationServiceClient":
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close()


def _parse_rfc3339_timestamp(value: Any) -> int | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    match = RFC3339_RE.fullmatch(text)
    if not match:
        return None
    head = match.group("head")
    frac = match.group("frac") or ""
    tz_part = match.group("tz")
    if tz_part == "Z":
        tz_part = "+00:00"
    if frac:
        micro = (frac[:6]).ljust(6, "0")
        iso = f"{head}.{micro}{tz_part}"
    else:
        iso = f"{head}{tz_part}"
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return None
    return int(dt.astimezone(timezone.utc).timestamp())


def _explicit_title(conversation: dict[str, Any]) -> str | None:
    annotations = conversation.get("annotations")
    if not isinstance(annotations, dict):
        return None
    title = annotations.get("title")
    if isinstance(title, str) and title:
        return title
    return None


def _summary_text(conversation: dict[str, Any]) -> str:
    state = conversation.get("state")
    if not isinstance(state, dict):
        return ""
    summary = state.get("summary")
    return summary if isinstance(summary, str) else ""


def _created_iso(timestamp: int) -> str:
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat().replace("+00:00", "Z")


def _mmdd(timestamp: int) -> str:
    return datetime.fromtimestamp(timestamp, timezone.utc).astimezone(SHANGHAI_TZ).strftime(
        "%m%d"
    )


def list_conversations(
    client: ConversationServiceClient,
    *,
    include_archived: bool,
    project_id: str | None = None,
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    page_token: str | None = None
    seen_tokens: set[str] = set()
    while True:
        payload: dict[str, Any] = {
            "pageSize": 100,
            "includeArchived": include_archived,
        }
        if project_id:
            payload["projectId"] = project_id
        if page_token:
            payload["pageToken"] = page_token
        result = client.request("ListConversations", payload)
        conversations = result.get("conversations", [])
        if isinstance(conversations, list):
            records.extend(item for item in conversations if isinstance(item, dict))
        next_token = result.get("nextPageToken")
        if not isinstance(next_token, str) or not next_token or next_token in seen_tokens:
            break
        seen_tokens.add(next_token)
        page_token = next_token
    return records


def build_export(
    client: ConversationServiceClient,
    *,
    include_archived: bool,
    project_id: str | None = None,
) -> dict[str, Any]:
    conversations = list_conversations(
        client,
        include_archived=include_archived,
        project_id=project_id,
    )
    items = []
    for conv in conversations:
        conv_id = conv.get("id")
        metadata = conv.get("metadata") if isinstance(conv.get("metadata"), dict) else {}
        annotations = conv.get("annotations") if isinstance(conv.get("annotations"), dict) else {}
        created_at = _parse_rfc3339_timestamp(metadata.get("createTime"))
        if not isinstance(conv_id, str) or not conv_id or created_at is None:
            continue
        explicit_name = _explicit_title(conv)
        preview = _summary_text(conv)
        display_name = explicit_name or preview or ""
        items.append(
            {
                "id": conv_id,
                "oldName": explicit_name,
                "displayName": display_name,
                "createdAt": created_at,
                "createdAtIso": _created_iso(created_at),
                "mmdd": _mmdd(created_at),
                "projectId": metadata.get("projectId"),
                "archived": bool(annotations.get("archived")),
                "preview": preview,
            }
        )
    items.sort(key=lambda entry: (entry["createdAt"], entry["id"]))
    return {
        "schemaVersion": SCHEMA_VERSION,
        "generatedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "timezone": TIMEZONE,
        "includeArchived": include_archived,
        "projectId": project_id,
        "items": items,
    }


def _compact_prose(text: str, limit: int) -> str:
    cleaned = METADATA_TAG_RE.sub(" ", text or "")
    cleaned = FENCE_RE.sub(" ", cleaned)
    cleaned = INLINE_CODE_RE.sub(" ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:limit]


def _extract_user_text(content: str) -> str:
    match = USER_REQUEST_RE.search(content)
    if match:
        return match.group(1)
    return content


def _read_transcript_parts(
    conversation_id: str, brain_dir: Path
) -> tuple[list[str], list[str]]:
    transcript_path = (
        brain_dir / conversation_id / ".system_generated" / "logs" / "transcript.jsonl"
    )
    if not transcript_path.is_file():
        return [], []
    user_parts: list[str] = []
    assistant_parts: list[str] = []
    try:
        with transcript_path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if not line.strip():
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(entry, dict):
                    continue
                entry_type = entry.get("type")
                content = entry.get("content")
                if not isinstance(content, str) or not content.strip():
                    continue
                if entry_type == "USER_INPUT":
                    user_parts.append(_extract_user_text(content))
                elif entry_type == "PLANNER_RESPONSE":
                    assistant_parts.append(content)
    except OSError:
        return [], []
    return user_parts, assistant_parts


def build_context(
    client: ConversationServiceClient,
    conversation_ids: list[str],
    *,
    brain_dir: Path | None = None,
) -> dict[str, Any]:
    resolved_brain = brain_dir if brain_dir is not None else _resolve_brain_dir()
    items = []
    for conv_id in conversation_ids:
        conv = client.request("GetConversation", {"conversationId": conv_id})
        user_parts, assistant_parts = _read_transcript_parts(conv_id, resolved_brain)
        items.append(
            {
                "id": conv_id,
                "name": _explicit_title(conv),
                "preview": _summary_text(conv),
                "userMessages": [
                    _compact_prose(text, 600) for text in user_parts[:3]
                ],
                "assistantWrapUp": [
                    _compact_prose(text, 700) for text in assistant_parts[-2:]
                ],
            }
        )
    return {"schemaVersion": SCHEMA_VERSION, "items": items}


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    if not path.parent.is_dir():
        raise ValueError(f"Output directory does not exist: {path.parent}")
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def _load_mapping(path: Path) -> tuple[dict[str, Any], str]:
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    payload = json.loads(raw.decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("Mapping root must be an object.")
    return payload, digest


def validate_title(title: str, created_at: int) -> None:
    match = TITLE_RE.fullmatch(title)
    if not match:
        raise ValueError(f"Invalid title format: {title}")
    if match.group("date") != _mmdd(created_at):
        raise ValueError(
            f"Title date {match.group('date')} does not match createdAt {_mmdd(created_at)}: {title}"
        )
    topic = match.group("topic").strip()
    if topic != match.group("topic") or len(topic) < 2 or len(topic) > 24:
        raise ValueError(f"Topic must contain 2-24 characters without edge spaces: {title}")
    for boundary in CJK_ASCII_BOUNDARY_RE.finditer(topic):
        spaces = boundary.group("cjk_spaces") or boundary.group("ascii_spaces") or ""
        if spaces != " ":
            raise ValueError(
                f"Topic must separate Chinese text from ASCII letters or digits with one space: {title}"
            )


def _validate_mapping_shape(payload: dict[str, Any]) -> list[dict[str, Any]]:
    if payload.get("schemaVersion") != SCHEMA_VERSION:
        raise ValueError(f"schemaVersion must be {SCHEMA_VERSION}.")
    if payload.get("timezone") != TIMEZONE:
        raise ValueError(f"timezone must be {TIMEZONE}.")
    items = payload.get("items")
    if not isinstance(items, list):
        raise ValueError("items must be an array.")
    seen: set[str] = set()
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError(f"items[{index}] must be an object.")
        if set(item) != {"id", "oldName", "createdAt", "newName"}:
            raise ValueError(
                f"items[{index}] must contain only id, oldName, createdAt, and newName."
            )
        conv_id = item["id"]
        if not isinstance(conv_id, str) or not conv_id:
            raise ValueError(f"items[{index}].id must be a non-empty string.")
        if conv_id in seen:
            raise ValueError(f"Duplicate conversation id: {conv_id}")
        seen.add(conv_id)
        if item["oldName"] is not None and not isinstance(item["oldName"], str):
            raise ValueError(f"items[{index}].oldName must be a string or null.")
        if not isinstance(item["createdAt"], int) or isinstance(item["createdAt"], bool):
            raise ValueError(f"items[{index}].createdAt must be an integer.")
        if not isinstance(item["newName"], str):
            raise ValueError(f"items[{index}].newName must be a string.")
        validate_title(item["newName"], item["createdAt"])
    return items


def _fresh_conversations(
    client: ConversationServiceClient,
) -> dict[str, dict[str, Any]]:
    return {
        item["id"]: item
        for item in list_conversations(client, include_archived=True)
        if isinstance(item.get("id"), str)
    }


def validate_mapping(
    client: ConversationServiceClient, payload: dict[str, Any]
) -> list[dict[str, Any]]:
    items = _validate_mapping_shape(payload)
    fresh = _fresh_conversations(client)
    errors = []
    for item in items:
        current = fresh.get(item["id"])
        if current is None:
            errors.append(f"Conversation not found: {item['id']}")
            continue
        if _explicit_title(current) != item["oldName"]:
            errors.append(f"Title changed since preview: {item['id']}")
        metadata = current.get("metadata") if isinstance(current.get("metadata"), dict) else {}
        current_created = _parse_rfc3339_timestamp(metadata.get("createTime"))
        if current_created != item["createdAt"]:
            errors.append(f"createdAt changed since preview: {item['id']}")
    if errors:
        raise ValueError("\n".join(errors))
    return items


def apply_mapping(
    client: ConversationServiceClient, items: list[dict[str, Any]]
) -> dict[str, Any]:
    changed = 0
    skipped = 0
    failures = []
    for item in items:
        if item["oldName"] == item["newName"]:
            skipped += 1
            continue
        try:
            client.request(
                "UpdateConversation",
                {
                    "conversationId": item["id"],
                    "annotations": {"title": item["newName"]},
                },
            )
            current = client.request(
                "GetConversation", {"conversationId": item["id"]}
            )
            if _explicit_title(current) != item["newName"]:
                raise ConversationServiceError("read-back title did not match")
            changed += 1
        except (ConversationServiceError, KeyError, TypeError, ValueError) as exc:
            failures.append(
                {"id": item["id"], "newName": item["newName"], "error": str(exc)}
            )
    return {
        "changed": changed,
        "skipped": skipped,
        "failed": len(failures),
        "failures": failures,
    }


def command_export(args: argparse.Namespace) -> None:
    project_id: str | None = None
    if args.current_project:
        project_id = (os.environ.get("ANTIGRAVITY_PROJECT_ID") or "").strip()
        if not project_id:
            raise ConversationServiceError(
                "--current-project requires ANTIGRAVITY_PROJECT_ID to be set."
            )
    with ConversationServiceClient(args.timeout) as client:
        payload = build_export(
            client,
            include_archived=args.include_archived,
            project_id=project_id,
        )
    _write_json(args.out, payload)
    print(
        json.dumps(
            {"out": str(args.out), "conversations": len(payload["items"])},
            ensure_ascii=False,
        )
    )


def command_context(args: argparse.Namespace) -> None:
    with ConversationServiceClient(args.timeout) as client:
        payload = build_context(client, args.id)
    _write_json(args.out, payload)
    print(
        json.dumps(
            {"out": str(args.out), "conversations": len(payload["items"])},
            ensure_ascii=False,
        )
    )


def command_validate(args: argparse.Namespace) -> None:
    payload, digest = _load_mapping(args.map)
    with ConversationServiceClient(args.timeout) as client:
        items = validate_mapping(client, payload)
    print(json.dumps({"valid": len(items), "sha256": digest}, ensure_ascii=False))


def command_apply(args: argparse.Namespace) -> None:
    if not args.confirm and not args.preauthorized:
        raise ValueError(
            "Apply requires --confirm after preview approval or --preauthorized "
            "when the user explicitly waived a second confirmation."
        )
    payload, digest = _load_mapping(args.map)
    if not hmac.compare_digest(digest, args.expected_sha256.lower()):
        raise ValueError("Mapping SHA-256 does not match the validated preview.")
    with ConversationServiceClient(args.timeout) as client:
        items = validate_mapping(client, payload)
        result = apply_mapping(client, items)
    print(json.dumps(result, ensure_ascii=False))
    if result["failed"]:
        raise SystemExit(1)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Preview and rename Antigravity conversations through ConversationService."
    )
    parser.add_argument("--timeout", type=float, default=30.0)
    subparsers = parser.add_subparsers(dest="command", required=True)

    export = subparsers.add_parser("export")
    export.add_argument("--out", type=Path, required=True)
    export.add_argument("--include-archived", action="store_true")
    export.add_argument("--current-project", action="store_true")
    export.set_defaults(func=command_export)

    context = subparsers.add_parser("context")
    context.add_argument("--id", action="append", required=True)
    context.add_argument("--out", type=Path, required=True)
    context.set_defaults(func=command_context)

    validate = subparsers.add_parser("validate")
    validate.add_argument("--map", type=Path, required=True)
    validate.set_defaults(func=command_validate)

    apply = subparsers.add_parser("apply")
    apply.add_argument("--map", type=Path, required=True)
    apply.add_argument("--expected-sha256", required=True)
    authorization = apply.add_mutually_exclusive_group()
    authorization.add_argument(
        "--confirm",
        action="store_true",
        help="Apply after the user confirms the displayed preview.",
    )
    authorization.add_argument(
        "--preauthorized",
        action="store_true",
        help="Apply when the initial request explicitly waived a second confirmation.",
    )
    apply.set_defaults(func=command_apply)
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    try:
        args.func(args)
    except (ConversationServiceError, OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
