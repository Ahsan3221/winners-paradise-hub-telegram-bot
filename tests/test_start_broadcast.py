"""Regression: customer-facing /optin and /optout are removed, /start preserves existing
flags without duplicate Telegram consent prompts, and broadcast eligibility recognizes
Facebook-onboarding consent while respecting withdrawn consent, blocks, and unreachability."""
import ast
import asyncio
import importlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

ROOT = Path(__file__).resolve().parents[1]
BOT = ROOT / "bot.py"
DB = ROOT / "database.py"


def test_python_source_is_valid():
    ast.parse(BOT.read_text(encoding="utf-8"))
    ast.parse(DB.read_text(encoding="utf-8"))


def test_optin_and_optout_removed_from_customer_interfaces():
    source = BOT.read_text(encoding="utf-8")
    assert 'BotCommand("optin"' not in source
    assert 'BotCommand("optout"' not in source
    assert '("optin",' not in source
    assert '("optout",' not in source
    assert "async def optin(" not in source
    assert "async def optout(" not in source
    assert "/optin" not in source
    assert "/optout" not in source
    # Account deletion remains available in customer menu, help, and privacy.
    assert 'BotCommand("delete_data"' in source
    assert '("delete_data", delete_data)' in source
    assert "/delete_data" in source


def test_customer_start_preserves_existing_flags_without_duplicate_enrollment():
    bot = importlib.import_module("bot")

    async def exercise():
        saved_row = {
            "user_id": 500,
            "name": "New Player",
            "username": "newplayer",
            "topic_id": 77,
            "topic_status": "open",
            "is_blocked": False,
            "profile_message_id": 99,
            "marketing_opt_in": False,
            "marketing_opted_out": False,
        }
        db = SimpleNamespace(
            user=AsyncMock(side_effect=[None, saved_row]),
            upsert_user=AsyncMock(return_value=saved_row),
            opt_in=AsyncMock(),
            profile_queue_enqueue=AsyncMock(return_value=True),
        )
        cfg = SimpleNamespace(group_id=-1001, telegram_api_call_timeout=10.0)
        s = bot.State(cfg, db)
        msg = SimpleNamespace(reply_text=AsyncMock())
        update = SimpleNamespace(
            effective_chat=SimpleNamespace(id=500, type="private"),
            effective_user=SimpleNamespace(id=500, full_name="New Player", first_name="New", username="newplayer"),
            effective_message=msg,
            message=msg,
        )
        ctx = SimpleNamespace(
            args=[],
            bot=SimpleNamespace(),
            application=SimpleNamespace(bot_data={"state": s}),
        )
        await bot.customer_start(update, ctx)
        db.opt_in.assert_not_awaited()
        msg.reply_text.assert_awaited_once()
        reply_text = msg.reply_text.await_args.args[0]
        assert "/optin" not in reply_text
        assert "/optout" not in reply_text

    asyncio.run(exercise())


def test_broadcast_eligibility_recognizes_facebook_consent_and_respects_exclusions():
    database = DB.read_text(encoding="utf-8")
    assert "marketing_opt_in = TRUE" not in database
    assert database.count("WHERE NOT is_blocked") >= 4
    assert "AND NOT bot_blocked" in database
    assert "AND NOT marketing_opted_out" in database
    assert "async def opt_in(" in database
    assert "marketing_opted_out=%s" in database
    # upsert_user must never unconditionally clear bot_blocked or overwrite opt-out.
    upsert_block = database[database.index("async def upsert_user("):database.index("async def register_and_enqueue_incoming(")]
    assert "clear_bot_blocked=False" in upsert_block
    assert "bot_blocked=FALSE" not in upsert_block
    assert "marketing_opted_out" not in upsert_block
