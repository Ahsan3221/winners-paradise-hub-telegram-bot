"""Regression tests for the Facebook-onboarding broadcast workflow correction.

Verifies:
1. Customer-facing /optin and /optout commands are removed from command handlers,
   Telegram command menus, /help, and /privacy.
2. Duplicate Telegram consent prompts and mandatory manual enrollment are removed.
3. Existing and newly onboarded Facebook-consented customers (marketing_opt_in=False,
   marketing_opted_out=False) are eligible for broadcasts without repeating enrollment.
4. Previously withdrawn consent (marketing_opted_out=True), blocked customers
   (is_blocked=True), Telegram-unreachable customers (bot_blocked=True), and deleted
   customers remain excluded consistently across preview, confirmation, and delivery.
5. Owner manual unsubscribe (db.opt_in(uid, False)), customer deletion (/delete_data,
   db.delete_user), customer blocking (/block), and customer support remain preserved.
"""
import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import bot as bot_mod
from delivery_types import DeliveryOutcome, DeliveryResult
from delivery_workers import _check_eligibility_row, deliver_job

ROOT = Path(__file__).resolve().parents[1]
BOT_SRC = (ROOT / "bot.py").read_text(encoding="utf-8")
DB_SRC = (ROOT / "database.py").read_text(encoding="utf-8")


def _cfg():
    return SimpleNamespace(
        group_id=-100555,
        owner_ids={1},
        seed_staff=set(),
        privacy_url="",
        broadcast_draft_ttl_seconds=900,
        max_delivery_attempts=5,
        delivery_lease_seconds=120,
        telegram_api_call_timeout=10.0,
    )


def test_optin_and_optout_removed_from_handlers_menus_help_and_privacy():
    assert not hasattr(bot_mod, "optin")
    assert not hasattr(bot_mod, "optout")
    assert 'BotCommand("optin"' not in BOT_SRC
    assert 'BotCommand("optout"' not in BOT_SRC
    assert '("optin",' not in BOT_SRC
    assert '("optout",' not in BOT_SRC
    assert "/optin" not in BOT_SRC
    assert "/optout" not in BOT_SRC

    async def exercise():
        # /help excludes /optin and /optout while preserving support & deletion commands.
        help_msg = SimpleNamespace(reply_text=AsyncMock())
        help_update = SimpleNamespace(
            effective_chat=SimpleNamespace(id=701, type="private"),
            message=help_msg,
        )
        await bot_mod.help_command(help_update, SimpleNamespace())
        help_text = help_msg.reply_text.await_args.args[0]
        assert "/optin" not in help_text
        assert "/optout" not in help_text
        assert "/start" in help_text
        assert "/games" in help_text
        assert "/support" in help_text
        assert "/privacy" in help_text
        assert "/delete_data" in help_text

        # /privacy (without URL) excludes /optin and /optout while preserving /delete_data.
        priv_msg = SimpleNamespace(reply_text=AsyncMock())
        priv_update = SimpleNamespace(
            effective_chat=SimpleNamespace(id=701, type="private"),
            message=priv_msg,
        )
        state = SimpleNamespace(cfg=_cfg())
        ctx = SimpleNamespace(application=SimpleNamespace(bot_data={"state": state}))
        await bot_mod.privacy(priv_update, ctx)
        priv_text = priv_msg.reply_text.await_args.args[0]
        assert "/optin" not in priv_text
        assert "/optout" not in priv_text
        assert "affirmative" not in priv_text.lower()
        assert "/delete_data" in priv_text

        # /privacy (with configured URL) also excludes /optin and /optout.
        priv_msg.reply_text.reset_mock()
        state.cfg.privacy_url = "https://example.com/privacy"
        await bot_mod.privacy(priv_update, ctx)
        priv_url_text = priv_msg.reply_text.await_args.args[0]
        assert "https://example.com/privacy" in priv_url_text
        assert "/optin" not in priv_url_text
        assert "/optout" not in priv_url_text
        assert "/delete_data" in priv_url_text

    asyncio.run(exercise())


def test_broadcast_preview_confirmation_and_bcheck_reflect_corrected_workflow():
    async def exercise():
        db = SimpleNamespace(
            broadcast_draft=AsyncMock(
                return_value={
                    "id": 77,
                    "eligible_count": 145,
                    "duplicate": False,
                    "state": "draft",
                }
            ),
            broadcast_confirm=AsyncMock(side_effect=[145, 0]),
            broadcast_check=AsyncMock(
                side_effect=[
                    {
                        "user": {
                            "user_id": 801,
                            "name": "Facebook Customer",
                            "is_blocked": False,
                            "bot_blocked": False,
                            "marketing_opt_in": False,
                            "marketing_opted_out": False,
                        },
                        "delivery": None,
                    },
                    {
                        "user": {
                            "user_id": 802,
                            "name": "Withdrawn Customer",
                            "is_blocked": False,
                            "bot_blocked": False,
                            "marketing_opt_in": False,
                            "marketing_opted_out": True,
                        },
                        "delivery": None,
                    },
                ]
            ),
        )
        state = SimpleNamespace(
            db=db,
            cfg=_cfg(),
            roles={},
            revoked_roles=set(),
            broadcast_wakeup=MagicMock(),
            support_wakeup=MagicMock(),
        )
        msg = SimpleNamespace(
            text="/broadcast Weekend bonus live!",
            message_id=901,
            chat=SimpleNamespace(id=-100555),
            reply_text=AsyncMock(),
        )
        update = SimpleNamespace(
            message=msg,
            effective_message=msg,
            effective_user=SimpleNamespace(id=1),
            effective_chat=SimpleNamespace(id=-100555),
        )
        ctx = SimpleNamespace(
            args=["Weekend", "bonus", "live!"],
            application=SimpleNamespace(bot_data={"state": state}),
        )

        # Broadcast draft preview omits duplicate opt-in language.
        await bot_mod.broadcast(update, ctx)
        preview_text = msg.reply_text.await_args.args[0]
        assert "All eligible customers" in preview_text
        assert "Eligible recipients: 145" in preview_text
        assert "opted-in" not in preview_text.lower()

        # Broadcast confirmation messages omit duplicate opt-in language.
        q = SimpleNamespace(data="bc:yes:77", answer=AsyncMock(), edit_message_text=AsyncMock())
        click = SimpleNamespace(
            effective_chat=SimpleNamespace(id=-100555),
            effective_user=SimpleNamespace(id=1),
            callback_query=q,
            effective_message=msg,
        )
        await bot_mod.broadcast_callback(click, ctx)
        confirm_text = q.edit_message_text.await_args.args[0]
        assert "queued for 145 eligible customers" in confirm_text
        assert "opted-in" not in confirm_text.lower()

        q.edit_message_text.reset_mock()
        await bot_mod.broadcast_callback(click, ctx)
        zero_text = q.edit_message_text.await_args.args[0]
        assert "completed with 0 eligible recipients" in zero_text
        assert "opted-in" not in zero_text.lower()

        # /bcheck shows eligibility accurately for Facebook-onboarded & withdrawn customers.
        msg.reply_text.reset_mock()
        ctx.args = ["801"]
        await bot_mod.broadcast_check(update, ctx)
        fb_check = msg.reply_text.await_args.args[0]
        assert "Consent withdrawn: False" in fb_check
        assert "Broadcast eligible: True" in fb_check
        assert "Optional updates opt-in" not in fb_check

        msg.reply_text.reset_mock()
        ctx.args = ["802"]
        await bot_mod.broadcast_check(update, ctx)
        withdrawn_check = msg.reply_text.await_args.args[0]
        assert "Consent withdrawn: True" in withdrawn_check
        assert "Broadcast eligible: False" in withdrawn_check

    asyncio.run(exercise())


def test_consistent_eligibility_across_preview_confirm_and_delivery():
    # SQL preview, confirmation, and pre-send authorization never gate on marketing_opt_in = TRUE.
    draft_block = DB_SRC[DB_SRC.index("async def broadcast_draft("):DB_SRC.index("async def broadcast_confirm(")]
    confirm_block = DB_SRC[DB_SRC.index("async def broadcast_confirm("):]
    auth_block = DB_SRC[
        DB_SRC.index("async def outbox_authorize_and_mark_sending("):DB_SRC.index("async def outbox_mark_sending(")
    ]

    for block in (draft_block, confirm_block):
        assert "marketing_opt_in = TRUE" not in block
        assert block.count("WHERE NOT is_blocked") == 2
        assert block.count("AND NOT bot_blocked") == 2
        assert block.count("AND NOT marketing_opted_out") == 2

    assert "consent_not_confirmed" not in auth_block
    assert "marketing_opted_out" in auth_block
    assert "is_blocked" in auth_block
    assert "bot_blocked" in auth_block

    # Worker row eligibility matches SQL rules 1:1.
    assert _check_eligibility_row(
        {"is_blocked": False, "bot_blocked": False, "marketing_opt_in": False, "marketing_opted_out": False},
        "broadcast",
    ) is None
    assert _check_eligibility_row(
        {"is_blocked": False, "bot_blocked": False, "marketing_opt_in": True, "marketing_opted_out": True},
        "broadcast",
    ) == "customer_opted_out"
    assert _check_eligibility_row(
        {"is_blocked": True, "bot_blocked": False, "marketing_opt_in": True, "marketing_opted_out": False},
        "broadcast",
    ) == "customer_blocked"
    assert _check_eligibility_row(
        {"is_blocked": False, "bot_blocked": True, "marketing_opt_in": True, "marketing_opted_out": False},
        "broadcast",
    ) == "telegram_unreachable"
    assert _check_eligibility_row(None, "broadcast") == "customer_not_found"

    async def exercise():
        rows = {
            901: {
                "user_id": 901,
                "topic_id": 5001,
                "is_blocked": False,
                "bot_blocked": False,
                "marketing_opt_in": False,
                "marketing_opted_out": False,
            },
            902: {
                "user_id": 902,
                "topic_id": 5002,
                "is_blocked": False,
                "bot_blocked": False,
                "marketing_opt_in": True,
                "marketing_opted_out": True,
            },
            903: {
                "user_id": 903,
                "topic_id": 5003,
                "is_blocked": True,
                "bot_blocked": False,
                "marketing_opt_in": False,
                "marketing_opted_out": False,
            },
            904: {
                "user_id": 904,
                "topic_id": 5004,
                "is_blocked": False,
                "bot_blocked": True,
                "marketing_opt_in": False,
                "marketing_opted_out": False,
            },
        }

        async def fake_user(uid):
            return rows.get(uid)

        db = SimpleNamespace(user=AsyncMock(side_effect=fake_user))
        api = SimpleNamespace(
            send_message=AsyncMock(return_value=SimpleNamespace(message_id=7701)),
            copy_message=AsyncMock(return_value=SimpleNamespace(message_id=7702)),
        )
        state = SimpleNamespace(db=db, cfg=_cfg())
        app = SimpleNamespace(bot=api)

        # Facebook-onboarded customer (marketing_opt_in=False, marketing_opted_out=False) receives broadcast.
        res_fb = await deliver_job(app, state, {"user_id": 901, "direction": "broadcast", "body": "Promo"})
        assert res_fb == DeliveryResult(DeliveryOutcome.SENT, telegram_message_id=7701)
        api.send_message.assert_awaited_once_with(chat_id=901, text="Promo")

        # Previously withdrawn, blocked, unreachable, and deleted customers are all skipped cleanly.
        api.send_message.reset_mock()
        assert await deliver_job(app, state, {"user_id": 902, "direction": "broadcast", "body": "Promo"}) == DeliveryResult(
            DeliveryOutcome.SKIPPED, "customer_opted_out"
        )
        assert await deliver_job(app, state, {"user_id": 903, "direction": "broadcast", "body": "Promo"}) == DeliveryResult(
            DeliveryOutcome.SKIPPED, "customer_blocked"
        )
        assert await deliver_job(app, state, {"user_id": 904, "direction": "broadcast", "body": "Promo"}) == DeliveryResult(
            DeliveryOutcome.SKIPPED, "telegram_unreachable"
        )
        assert await deliver_job(app, state, {"user_id": 999, "direction": "broadcast", "body": "Promo"}) == DeliveryResult(
            DeliveryOutcome.SKIPPED, "customer_not_found"
        )
        api.send_message.assert_not_awaited()

        # Customer with withdrawn broadcast consent still receives normal customer support.
        res_support = await deliver_job(
            app,
            state,
            {
                "user_id": 902,
                "direction": "customer",
                "source_chat_id": 902,
                "source_message_id": 15,
            },
        )
        assert res_support == DeliveryResult(DeliveryOutcome.SENT, telegram_message_id=7702)
        api.copy_message.assert_awaited_once()

    asyncio.run(exercise())


def test_owner_unsubscribe_deletion_and_existing_withdrawal_records_preserved():
    # Programmatic / owner unsubscribe and deletion workflows remain intact.
    assert "async def opt_in(" in DB_SRC
    assert "async def delete_user(" in DB_SRC
    assert "async def set_blocked(" in DB_SRC
    assert hasattr(bot_mod, "delete_data")
    assert hasattr(bot_mod, "delete_callback")
    assert hasattr(bot_mod, "block_customer")
    assert hasattr(bot_mod, "unblock_customer")

    # Migrations must never reset existing consent withdrawal records.
    migrate_block = DB_SRC[DB_SRC.index("def migrate("):DB_SRC.index("async def upsert_user(")]
    assert "SET marketing_opted_out" not in migrate_block
    assert "SET marketing_opt_in" not in migrate_block


def test_manual_customer_removal_prevents_queued_notification_delivery():
    """Removing a customer after a broadcast job is queued/claimed skips send cleanly."""
    async def exercise():
        users = {
            950: {
                "user_id": 950,
                "topic_id": 5950,
                "is_blocked": False,
                "bot_blocked": False,
                "marketing_opt_in": False,
                "marketing_opted_out": False,
            }
        }
        job_state = {"state": "processing", "skip_reason": None}

        async def fake_user(uid):
            return users.get(uid)

        async def fake_authorize(job_id, claim_token, *, lease_seconds=120):
            if 950 not in users:
                job_state["state"] = "skipped"
                job_state["skip_reason"] = "customer_not_found"
                return {
                    "status": "skipped",
                    "skip_reason": "customer_not_found",
                    "already_recorded": True,
                }
            return {"status": "authorized", "skip_reason": None, "already_recorded": False}

        db = SimpleNamespace(
            user=AsyncMock(side_effect=fake_user),
            outbox_authorize_and_mark_sending=AsyncMock(side_effect=fake_authorize),
        )
        api = SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(message_id=9901)))

        class _RemoveDuringWaitLimiter:
            async def acquire(self, lane, shutdown_event=None, *, scope="global"):
                # Simulate owner/manual customer removal while job waits for rate limit.
                users.pop(950, None)
                return True

        state = SimpleNamespace(
            db=db,
            cfg=_cfg(),
            rate_limiter=_RemoveDuringWaitLimiter(),
            shutdown_event=None,
        )
        res = await deliver_job(
            SimpleNamespace(bot=api),
            state,
            {
                "id": 401,
                "claim_token": "tok-401",
                "user_id": 950,
                "direction": "broadcast",
                "body": "Weekend promo",
            },
        )
        assert res == DeliveryResult(
            DeliveryOutcome.SKIPPED,
            "customer_not_found",
            already_recorded=True,
        )
        assert job_state == {"state": "skipped", "skip_reason": "customer_not_found"}
        api.send_message.assert_not_awaited()

    asyncio.run(exercise())

