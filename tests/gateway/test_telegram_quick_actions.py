"""Tests for Telegram assistant-response Quick Actions."""

import json
import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def _ensure_telegram_mock():
    if "telegram" in sys.modules and hasattr(sys.modules["telegram"], "__file__"):
        return

    mod = MagicMock()
    mod.ext.ContextTypes.DEFAULT_TYPE = type(None)
    mod.constants.ParseMode.MARKDOWN = "Markdown"
    mod.constants.ParseMode.MARKDOWN_V2 = "MarkdownV2"
    mod.constants.ParseMode.HTML = "HTML"
    mod.constants.ChatType.PRIVATE = "private"
    mod.constants.ChatType.GROUP = "group"
    mod.constants.ChatType.SUPERGROUP = "supergroup"
    mod.constants.ChatType.CHANNEL = "channel"
    mod.error.NetworkError = type("NetworkError", (OSError,), {})
    mod.error.TimedOut = type("TimedOut", (OSError,), {})
    mod.error.BadRequest = type("BadRequest", (Exception,), {})

    for name in ("telegram", "telegram.ext", "telegram.constants", "telegram.request"):
        sys.modules.setdefault(name, mod)
    sys.modules.setdefault("telegram.error", mod.error)


_repo = str(Path(__file__).resolve().parents[2])
if _repo not in sys.path:
    sys.path.insert(0, _repo)
_ensure_telegram_mock()

from gateway.config import Platform, PlatformConfig
from gateway.platforms.base import MessageEvent, MessageType
from gateway.platforms.telegram import TelegramAdapter
import gateway.platforms.telegram as telegram_module
from gateway.session import SessionSource, build_session_key


def _make_adapter(extra=None):
    config = PlatformConfig(enabled=True, token="test-token", extra=extra or {})
    adapter = TelegramAdapter(config)
    adapter._bot = AsyncMock()
    adapter._app = MagicMock()
    return adapter


class _FakeInlineKeyboardButton:
    def __init__(self, text, callback_data=None, **kwargs):
        self.text = text
        self.callback_data = callback_data
        self.kwargs = kwargs


class _FakeInlineKeyboardMarkup:
    def __init__(self, inline_keyboard):
        self.inline_keyboard = inline_keyboard


def _patch_inline_keyboard(monkeypatch):
    monkeypatch.setattr(telegram_module, "InlineKeyboardButton", _FakeInlineKeyboardButton)
    monkeypatch.setattr(telegram_module, "InlineKeyboardMarkup", _FakeInlineKeyboardMarkup)


def _quick_action_metadata(*, contextual_action=None, source_override=None):
    payload = {
        "thread_id": "3220",
        "quick_actions": {
            "content": "오빠, 다음으로 quick action을 붙였어.",
            "version": 2,
            "mode": "mixed_fixed_contextual",
            "surface_type": "quick_action_candidate",
            "source": {
                "platform": "telegram",
                "chat_id": "12345",
                "chat_type": "supergroup",
                "chat_name": "Hermes Agent - Mina",
                "thread_id": "3220",
                "user_id": "111",
                "user_name": "Joohyun",
            },
        },
    }
    if source_override is not None:
        payload["quick_actions"]["source"] = source_override
    if contextual_action:
        payload["quick_actions"]["contextual_action"] = contextual_action
    return payload


class TestTelegramQuickActionsSend:
    @pytest.mark.asyncio
    async def test_send_attaches_v2_fixed_quick_action_keyboard_and_persists_payload(self, monkeypatch, tmp_path):
        _patch_inline_keyboard(monkeypatch)
        adapter = _make_adapter()
        mock_msg = MagicMock()
        mock_msg.message_id = 888
        adapter._bot.send_message = AsyncMock(return_value=mock_msg)

        with patch("hermes_constants.get_hermes_home", return_value=tmp_path):
            result = await adapter.send(
                chat_id="12345",
                content="오빠, 다음으로 quick action을 붙였어.",
                metadata=_quick_action_metadata(),
            )

        assert result.success is True
        assert result.message_id == "888"
        kwargs = adapter._bot.send_message.call_args.kwargs
        assert kwargs["chat_id"] == 12345
        assert kwargs["message_thread_id"] == 3220
        assert kwargs["reply_markup"] is not None
        markup = kwargs["reply_markup"]
        assert [button.text for button in markup.inline_keyboard[0]] == ["이어서 해", "할 일로"]
        assert [button.callback_data for button in markup.inline_keyboard[0]] == [
            "qa:abc123def4:delegate".replace("abc123def4", next(iter(adapter._quick_action_state.keys()))),
            "qa:abc123def4:backlog".replace("abc123def4", next(iter(adapter._quick_action_state.keys()))),
        ]
        assert len(markup.inline_keyboard) == 1

        assert len(adapter._quick_action_state) == 1
        token, payload = next(iter(adapter._quick_action_state.items()))
        assert len(token) == 10
        assert payload["message_id"] == "888"
        assert payload["chat_id"] == "12345"
        assert payload["thread_id"] == "3220"
        assert payload["content"] == "오빠, 다음으로 quick action을 붙였어."
        assert payload["source"]["user_name"] == "Joohyun"
        assert payload["version"] == 2
        assert payload["mode"] == "mixed_fixed_contextual"
        assert payload["surface_type"] == "quick_action_candidate"
        assert payload.get("contextual_action") is None

        active_path = tmp_path / "telegram_quick_actions" / "active_actions.json"
        active = json.loads(active_path.read_text())
        assert token in active

    @pytest.mark.asyncio
    async def test_send_sanitizes_non_json_source_values_before_persisting_quick_action(self, monkeypatch, tmp_path):
        _patch_inline_keyboard(monkeypatch)
        adapter = _make_adapter()
        mock_msg = MagicMock()
        mock_msg.message_id = 893
        adapter._bot.send_message = AsyncMock(return_value=mock_msg)
        rich_source = {
            "user_name": "Joohyun",
            "log_path": Path("/tmp/backlog-mining.json"),
            "labels": {"backlog", "mining"},
        }

        with patch("hermes_constants.get_hermes_home", return_value=tmp_path):
            result = await adapter.send(
                chat_id="12345",
                content="오빠, backlog mining 후보 응답이야.",
                metadata=_quick_action_metadata(source_override=rich_source),
            )

        assert result.success is True
        token, payload = next(iter(adapter._quick_action_state.items()))
        assert payload["source"]["log_path"] == "/tmp/backlog-mining.json"
        assert payload["source"]["labels"] == ["backlog", "mining"]

        active_path = tmp_path / "telegram_quick_actions" / "active_actions.json"
        active = json.loads(active_path.read_text())
        assert active[token]["source"]["log_path"] == "/tmp/backlog-mining.json"
        assert active[token]["source"]["labels"] == ["backlog", "mining"]

    @pytest.mark.asyncio
    async def test_send_adds_single_contextual_slot_when_hint_present(self, monkeypatch, tmp_path):
        _patch_inline_keyboard(monkeypatch)
        adapter = _make_adapter()
        mock_msg = MagicMock()
        mock_msg.message_id = 892
        adapter._bot.send_message = AsyncMock(return_value=mock_msg)

        with patch("hermes_constants.get_hermes_home", return_value=tmp_path):
            result = await adapter.send(
                chat_id="12345",
                content="오빠, 검증 쪽 후속이 맞아.",
                metadata=_quick_action_metadata(contextual_action="verify"),
            )

        assert result.success is True
        kwargs = adapter._bot.send_message.call_args.kwargs
        markup = kwargs["reply_markup"]
        assert len(markup.inline_keyboard) == 2
        assert [button.text for button in markup.inline_keyboard[0]] == ["이어서 해", "할 일로"]
        assert [button.text for button in markup.inline_keyboard[1]] == ["검증해"]
        token, payload = next(iter(adapter._quick_action_state.items()))
        assert markup.inline_keyboard[1][0].callback_data == f"qa:{token}:verify"
        assert payload["contextual_action"] == "verify"

    @pytest.mark.asyncio
    async def test_send_records_retry_after_as_shared_flood_gate(self, tmp_path):
        adapter = _make_adapter()
        mock_msg = MagicMock()
        mock_msg.message_id = 890

        class RetryAfterError(Exception):
            retry_after = 0.0

        adapter._bot.send_message = AsyncMock(side_effect=[RetryAfterError("Flood control exceeded. Retry in 0 seconds"), mock_msg])
        adapter._wait_for_telegram_flood_gate = AsyncMock()

        with patch("hermes_constants.get_hermes_home", return_value=tmp_path):
            result = await adapter.send(
                chat_id="12345",
                content="rate limited once",
                metadata={"thread_id": "3220"},
            )

        assert result.success is True
        assert result.message_id == "890"
        assert adapter._bot.send_message.await_count == 2
        assert adapter._telegram_flood_block_until > 0
        assert adapter._wait_for_telegram_flood_gate.await_count >= 2

    @pytest.mark.asyncio
    async def test_send_without_quick_action_metadata_has_no_keyboard(self, tmp_path):
        adapter = _make_adapter()
        mock_msg = MagicMock()
        mock_msg.message_id = 889
        adapter._bot.send_message = AsyncMock(return_value=mock_msg)

        with patch("hermes_constants.get_hermes_home", return_value=tmp_path):
            result = await adapter.send(
                chat_id="12345",
                content="plain response",
                metadata={"thread_id": "3220"},
            )

        assert result.success is True
        kwargs = adapter._bot.send_message.call_args.kwargs
        assert "reply_markup" in kwargs
        assert kwargs["reply_markup"] is None
        assert adapter._quick_action_state == {}

    @pytest.mark.asyncio
    async def test_send_honors_explicit_telegram_reply_markup_metadata(self, tmp_path):
        adapter = _make_adapter()
        mock_msg = MagicMock()
        mock_msg.message_id = 891
        adapter._bot.send_message = AsyncMock(return_value=mock_msg)
        custom_markup = MagicMock(name="custom_markup")

        with patch("hermes_constants.get_hermes_home", return_value=tmp_path):
            result = await adapter.send(
                chat_id="12345",
                content="review candidates",
                metadata={"thread_id": "3220", "telegram_reply_markup": custom_markup},
            )

        assert result.success is True
        kwargs = adapter._bot.send_message.call_args.kwargs
        assert kwargs["reply_markup"] is custom_markup
        assert adapter._quick_action_state == {}

    @pytest.mark.asyncio
    async def test_background_assistant_reply_injects_quick_action_metadata_for_telegram(self, tmp_path):
        adapter = _make_adapter()
        mock_msg = MagicMock()
        mock_msg.message_id = 890
        adapter._bot.send_message = AsyncMock(return_value=mock_msg)

        async def handler(_event):
            return "assistant result"

        adapter.set_message_handler(handler)
        event = MessageEvent(
            text="do a thing",
            message_type=MessageType.TEXT,
            source=SessionSource(
                platform=Platform.TELEGRAM,
                chat_id="12345",
                chat_type="supergroup",
                chat_name="Hermes Agent - Mina",
                user_id="111",
                user_name="Joohyun",
                thread_id="3220",
            ),
            message_id="777",
        )

        with patch("hermes_constants.get_hermes_home", return_value=tmp_path):
            await adapter._process_message_background(event, build_session_key(event.source))

        kwargs = adapter._bot.send_message.call_args.kwargs
        assert kwargs["reply_markup"] is not None
        assert len(adapter._quick_action_state) == 1
        payload = next(iter(adapter._quick_action_state.values()))
        assert payload["content"] == "assistant result"
        assert payload["source"]["user_name"] == "Joohyun"
        assert payload["version"] == 2
        assert payload["mode"] == "mixed_fixed_contextual"
        assert payload["surface_type"] == "quick_action_candidate"


class TestTelegramQuickActionsCallback:
    @pytest.mark.asyncio
    async def test_wiki_candidate_callback_records_candidate_removes_buttons_and_active_state(self, tmp_path):
        adapter = _make_adapter()
        payload = {
            "token": "abc123def4",
            "chat_id": "12345",
            "thread_id": "3220",
            "message_id": "888",
            "content": "saved response",
            "source": {"user_name": "Joohyun"},
            "version": 2,
            "mode": "mixed_fixed_contextual",
            "surface_type": "quick_action_candidate",
        }
        adapter._quick_action_state["abc123def4"] = payload

        query = MagicMock()
        query.data = "qa:abc123def4:wiki_candidate"
        query.from_user.id = 111
        query.from_user.first_name = "Joohyun"
        query.message.chat_id = 12345
        query.message.message_thread_id = 3220
        query.message.chat.type = "supergroup"
        query.answer = AsyncMock()
        query.edit_message_reply_markup = AsyncMock()

        update = MagicMock()
        update.callback_query = query

        with patch("hermes_constants.get_hermes_home", return_value=tmp_path):
            with patch.dict(os.environ, {"TELEGRAM_ALLOWED_USERS": ""}):
                await adapter._handle_callback_query(update, MagicMock())

        query.answer.assert_called_once_with(text="📝 위키후보 저장")
        query.edit_message_reply_markup.assert_called_once_with(reply_markup=None)
        adapter._bot.send_message.assert_called_once()
        confirm_kwargs = adapter._bot.send_message.call_args.kwargs
        assert confirm_kwargs["chat_id"] == 12345
        assert confirm_kwargs["message_thread_id"] == 3220
        assert confirm_kwargs["reply_to_message_id"] == 888
        assert "위키후보" in confirm_kwargs["text"]
        assert "brain_sync_wiki_candidate" in confirm_kwargs["text"]
        assert "abc123def4" not in adapter._quick_action_state

        records_path = tmp_path / "telegram_quick_actions" / "actions.jsonl"
        records = [json.loads(line) for line in records_path.read_text().splitlines()]
        assert len(records) == 1
        record = records[0]
        assert record["token"] == "abc123def4"
        assert record["action"] == "wiki_candidate"
        assert record["user_id"] == "111"
        assert record["user_name"] == "Joohyun"
        assert record["chat_id"] == "12345"
        assert record["thread_id"] == "3220"
        assert record["message_id"] == "888"
        assert record["content"] == "saved response"

        routing_path = tmp_path / "telegram_quick_actions" / "routing_candidates.jsonl"
        routing = [json.loads(line) for line in routing_path.read_text().splitlines()]
        assert len(routing) == 1
        assert routing[0]["action"] == "wiki_candidate"
        assert routing[0]["status"] == "candidate"
        assert routing[0]["recommended_targets"] == ["brain_sync_wiki_candidate"]
        assert routing[0]["source_key"] == "telegram:12345:3220:888"

    @pytest.mark.asyncio
    async def test_backlog_callback_loads_persisted_payload_after_restart(self, tmp_path):
        sending_adapter = _make_adapter()
        payload = {
            "token": "abc123def4",
            "chat_id": "12345",
            "thread_id": "3220",
            "message_id": "888",
            "content": "todo response",
            "source": {},
            "version": 2,
            "mode": "mixed_fixed_contextual",
            "surface_type": "quick_action_candidate",
        }
        with patch("hermes_constants.get_hermes_home", return_value=tmp_path):
            sending_adapter._save_active_quick_action("abc123def4", payload)

        restarted_adapter = _make_adapter()
        query = MagicMock()
        query.data = "qa:abc123def4:backlog"
        query.from_user.id = 111
        query.from_user.first_name = "Joohyun"
        query.message.chat_id = 12345
        query.message.message_thread_id = 3220
        query.message.chat.type = "supergroup"
        query.answer = AsyncMock()
        query.edit_message_reply_markup = AsyncMock()

        update = MagicMock()
        update.callback_query = query

        with patch("hermes_constants.get_hermes_home", return_value=tmp_path):
            with patch.dict(os.environ, {"TELEGRAM_ALLOWED_USERS": ""}):
                await restarted_adapter._handle_callback_query(update, MagicMock())

        query.answer.assert_called_once_with(text="📥 할 일로 저장")
        restarted_adapter._bot.send_message.assert_called_once()
        confirm_kwargs = restarted_adapter._bot.send_message.call_args.kwargs
        assert confirm_kwargs["chat_id"] == 12345
        assert confirm_kwargs["message_thread_id"] == 3220
        assert confirm_kwargs["reply_to_message_id"] == 888
        assert "할 일" in confirm_kwargs["text"]
        assert "cortex_todo" in confirm_kwargs["text"]
        active_path = tmp_path / "telegram_quick_actions" / "active_actions.json"
        active = json.loads(active_path.read_text())
        assert "abc123def4" not in active
        routing = [
            json.loads(line)
            for line in (tmp_path / "telegram_quick_actions" / "routing_candidates.jsonl").read_text().splitlines()
        ]
        assert len(routing) == 1
        assert routing[0]["action"] == "backlog"
        assert routing[0]["recommended_targets"] == ["cortex_todo", "kanban_candidate"]
        assert routing[0]["todo"]["project"] == "hermes"
        assert routing[0]["todo"]["category"] == "dev"
        assert routing[0]["todo"]["source_type"] == "manual"

    @pytest.mark.asyncio
    async def test_verify_callback_reenters_follow_up_without_recording_candidate(self, tmp_path):
        adapter = _make_adapter()
        adapter.handle_message = AsyncMock()
        payload = {
            "token": "abc123def4",
            "chat_id": "12345",
            "thread_id": "3220",
            "message_id": "888",
            "content": "검증 필요한 주장 정리",
            "source": {
                "user_id": "111",
                "user_name": "Joohyun",
                "chat_type": "supergroup",
                "chat_name": "Hermes Agent - Mina",
            },
            "version": 2,
            "mode": "mixed_fixed_contextual",
            "surface_type": "quick_action_candidate",
            "contextual_action": "verify",
        }
        adapter._quick_action_state["abc123def4"] = payload

        query = MagicMock()
        query.data = "qa:abc123def4:verify"
        query.from_user.id = 111
        query.from_user.first_name = "Joohyun"
        query.message.chat_id = 12345
        query.message.message_thread_id = 3220
        query.message.chat.type = "supergroup"
        query.answer = AsyncMock()
        query.edit_message_reply_markup = AsyncMock()

        update = MagicMock(callback_query=query)

        with patch("hermes_constants.get_hermes_home", return_value=tmp_path):
            with patch.dict(os.environ, {"TELEGRAM_ALLOWED_USERS": ""}):
                await adapter._handle_callback_query(update, MagicMock())

        query.answer.assert_called_once_with(text="🔎 검증해")
        query.edit_message_reply_markup.assert_called_once_with(reply_markup=None)
        adapter._bot.send_message.assert_not_called()
        adapter.handle_message.assert_awaited_once()
        forwarded_event = adapter.handle_message.await_args.args[0]
        assert "Telegram Quick Action: verify a follow-up" in forwarded_event.text
        assert "Previous assistant reply:" in forwarded_event.text
        assert "검증 필요한 주장 정리" in forwarded_event.text
        assert not (tmp_path / "telegram_quick_actions" / "actions.jsonl").exists()

    @pytest.mark.asyncio
    async def test_review_callback_promotes_candidate_by_line_number(self, monkeypatch, tmp_path):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path))
        qa_dir = tmp_path / "telegram_quick_actions"
        qa_dir.mkdir(parents=True)
        candidate = {
            "token": "tok123",
            "action": "wiki_candidate",
            "status": "candidate",
            "title": "Candidate title",
            "content": "Useful content",
            "recommended_targets": ["brain_sync_wiki_candidate"],
            "captured_at": "2026-05-09T00:00:00+00:00",
        }
        (qa_dir / "routing_candidates.jsonl").write_text(json.dumps(candidate) + "\n", encoding="utf-8")

        adapter = _make_adapter()
        query = MagicMock()
        query.data = "qcp:1:w"
        query.from_user.id = 111
        query.from_user.first_name = "Joohyun"
        query.message.chat_id = 12345
        query.message.message_thread_id = 3220
        query.message.chat.type = "supergroup"
        query.answer = AsyncMock()
        query.edit_message_reply_markup = AsyncMock()
        query.edit_message_text = AsyncMock()
        update = MagicMock(callback_query=query)

        with patch.dict(os.environ, {"TELEGRAM_ALLOWED_USERS": ""}):
            await adapter._handle_callback_query(update, MagicMock())

        query.answer.assert_called_once()
        assert "Promoted tok123" in query.answer.call_args.kwargs["text"]
        query.edit_message_text.assert_called_once()
        text = query.edit_message_text.call_args.kwargs["text"]
        assert "Queue is clear" in text
        assert "Promoted `tok123`" in text
        assert query.edit_message_text.call_args.kwargs["reply_markup"] is None
        query.edit_message_reply_markup.assert_not_called()
        adapter._bot.send_message.assert_not_called()
        rows = [json.loads(line) for line in (qa_dir / "routing_candidates.jsonl").read_text().splitlines()]
        assert rows[0]["status"] == "promoted"
        assert rows[0]["promoted_to"] == "brain_sync_wiki_candidate"
        promotions = [json.loads(line) for line in (qa_dir / "promotions.jsonl").read_text().splitlines()]
        assert promotions[0]["candidate_id"] == "tok123"
        assert promotions[0]["status"] == "pending_execution"

    @pytest.mark.asyncio
    async def test_review_callback_promotes_candidate_from_inline_button(self, tmp_path):
        adapter = _make_adapter()
        qa_dir = tmp_path / "telegram_quick_actions"
        qa_dir.mkdir(parents=True, exist_ok=True)
        (qa_dir / "routing_candidates.jsonl").write_text(
            "\n".join(
                [
                    json.dumps(
                        {
                            "token": "tok123",
                            "action": "backlog",
                            "status": "candidate",
                            "title": "Candidate title",
                            "recommended_targets": ["cortex_todo", "kanban_candidate"],
                        },
                        ensure_ascii=False,
                    ),
                    json.dumps(
                        {
                            "token": "tok456",
                            "action": "wiki_candidate",
                            "status": "candidate",
                            "title": "Still queued",
                            "recommended_targets": ["brain_sync_wiki_candidate"],
                        },
                        ensure_ascii=False,
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )

        query = MagicMock()
        query.data = "qcp:1:t"
        query.from_user.id = 111
        query.from_user.first_name = "Joohyun"
        query.message.chat_id = 12345
        query.message.message_thread_id = 3220
        query.message.chat.type = "supergroup"
        query.answer = AsyncMock()
        query.edit_message_reply_markup = AsyncMock()
        query.edit_message_text = AsyncMock()

        update = MagicMock()
        update.callback_query = query

        with patch("hermes_constants.get_hermes_home", return_value=tmp_path):
            with patch.dict(os.environ, {"HERMES_HOME": str(tmp_path), "TELEGRAM_ALLOWED_USERS": ""}):
                await adapter._handle_callback_query(update, MagicMock())

        query.answer.assert_called_once_with(text="✅ Promoted tok123 → cortex_todo")
        query.edit_message_text.assert_called_once()
        refreshed = query.edit_message_text.call_args.kwargs["text"]
        assert "Still queued" in refreshed
        assert "Candidate title" not in refreshed
        assert query.edit_message_text.call_args.kwargs["reply_markup"] is not None
        query.edit_message_reply_markup.assert_not_called()
        adapter._bot.send_message.assert_not_called()
        rows = [json.loads(line) for line in (qa_dir / "routing_candidates.jsonl").read_text().splitlines()]
        assert rows[0]["status"] == "promoted"
        assert rows[1]["status"] == "candidate"
        assert rows[0]["promoted_to"] == "cortex_todo"
        assert rows[0]["promoted_by"] == "telegram:Joohyun"
        promotions = [json.loads(line) for line in (qa_dir / "promotions.jsonl").read_text().splitlines()]
        assert promotions[0]["candidate_id"] == "tok123"
        assert promotions[0]["target"] == "cortex_todo"

    @pytest.mark.asyncio
    async def test_callback_rejects_unauthorized_user(self, tmp_path):
        adapter = _make_adapter()
        adapter._quick_action_state["abc123def4"] = {"token": "abc123def4", "content": "secret"}

        query = MagicMock()
        query.data = "qa:abc123def4:wiki_candidate"
        query.from_user.id = 222
        query.from_user.first_name = "Other"
        query.message.chat_id = 12345
        query.message.message_thread_id = 3220
        query.message.chat.type = "supergroup"
        query.answer = AsyncMock()
        query.edit_message_reply_markup = AsyncMock()

        update = MagicMock()
        update.callback_query = query

        with patch("hermes_constants.get_hermes_home", return_value=tmp_path):
            with patch.dict(os.environ, {"TELEGRAM_ALLOWED_USERS": "111"}):
                await adapter._handle_callback_query(update, MagicMock())

        query.answer.assert_called_once_with(text="⛔ You are not authorized to use this quick action.")
        query.edit_message_reply_markup.assert_not_called()
        assert not (tmp_path / "telegram_quick_actions" / "actions.jsonl").exists()
