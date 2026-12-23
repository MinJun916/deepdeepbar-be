import asyncio
from datetime import UTC, date, datetime, timedelta, timezone
from unittest import IsolatedAsyncioTestCase
from unittest.mock import call, patch
from uuid import uuid4

from app import main
from app.clients.discord_bot_client import DiscordBotError
from app.schemas.table_session_schema import (
    CloseAllTablesResponse,
    ClosingResult,
    DiscordClosingResult,
)
from app.services import auto_close_service as scheduler


class AutoCloseTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.factory = self.enterContext(patch.object(scheduler, "AsyncSessionLocal"))
        self.claim = self.enterContext(
            patch.object(scheduler, "claim_auto_close_crud", side_effect=[True, False])
        )
        self.close = self.enterContext(
            patch.object(
                scheduler, "close_all_tables", return_value=CloseAllTablesResponse()
            )
        )
        self.enterContext(
            patch.object(scheduler.settings, "discord_auto_close_channel_id", "123")
        )
        self.send = self.enterContext(patch.object(scheduler, "create_discord_message"))
        self.start = datetime(2027, 1, 1, 1, tzinfo=UTC)

    async def test_claimed_korean_ten_am_sends_previous_day_summary(self):
        self.close.return_value = CloseAllTablesResponse(
            orders=ClosingResult(succeeded=15),
            sessions=ClosingResult(succeeded=8),
            discord=DiscordClosingResult(succeeded=23),
        )
        await scheduler.run_auto_close_if_due(self.start - timedelta(seconds=1))
        await scheduler.run_auto_close_if_due(self.start + timedelta(minutes=1))
        self.factory.assert_not_called()

        await scheduler.run_auto_close_if_due(
            self.start.astimezone(timezone(timedelta(hours=-5)))
        )
        await scheduler.run_auto_close_if_due(self.start + timedelta(seconds=59))

        db = self.factory.return_value.__aenter__.return_value
        self.assertEqual(self.claim.await_args_list, [call(db, date(2027, 1, 1))] * 2)
        self.close.assert_awaited_once_with(db, admin_id=None)
        self.send.assert_awaited_once_with(
            "123",
            {
                "content": (
                    "**✅ 2026.12.31 일괄 마감 완료**\n"
                    "🧾 포스 등록 15건\n"
                    "🪑 테이블 체크아웃 8건\n"
                    "💬 Discord 메시지 갱신 23건\n"
                    "❌ 실패 0건"
                ),
                "allowed_mentions": {"parse": []},
            },
        )

    async def test_summary_counts_failures_from_all_groups(self):
        self.close.return_value = CloseAllTablesResponse(
            orders=ClosingResult(failed_ids=[uuid4()]),
            sessions=ClosingResult(failed_ids=[uuid4(), uuid4()]),
            discord=DiscordClosingResult(
                failed_orders=[uuid4()], failed_sessions=[uuid4()]
            ),
        )

        await scheduler.run_auto_close_if_due(self.start)

        self.send.assert_awaited_once()
        content = self.send.await_args.args[1]["content"]
        self.assertTrue(content.startswith("**⚠️ 2026.12.31"))
        self.assertTrue(content.endswith("❌ 실패 5건"))

    async def test_missing_summary_channel_does_not_prevent_close(self):
        with patch.object(scheduler.settings, "discord_auto_close_channel_id", None):
            await scheduler.run_auto_close_if_due(self.start)

        self.close.assert_awaited_once()
        self.send.assert_not_called()

    async def test_summary_send_error_does_not_escape_or_retry(self):
        self.send.side_effect = DiscordBotError("Discord unavailable")

        await scheduler.run_auto_close_if_due(self.start)
        await scheduler.run_auto_close_if_due(self.start)

        self.close.assert_awaited_once()
        self.send.assert_awaited_once()

    async def test_close_exception_sends_abort_summary_and_propagates(self):
        error = RuntimeError("close failed")
        self.close.side_effect = error

        with self.assertRaises(RuntimeError) as raised:
            await scheduler.run_auto_close_if_due(self.start)

        self.assertIs(raised.exception, error)
        self.send.assert_awaited_once_with(
            "123",
            {
                "content": "**❌ 2026.12.31 일괄 마감 중단**",
                "allowed_mentions": {"parse": []},
            },
        )

    async def test_scheduler_lifetime_follows_enabled_app(self):
        started = asyncio.Event()
        stopped = asyncio.Event()

        async def run():
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        with patch.object(main, "run_auto_close_scheduler", run):
            for enabled in (False, True):
                with patch.object(main.settings, "auto_close_enabled", enabled):
                    async with main.app.router.lifespan_context(main.app):
                        await asyncio.sleep(0)
                        self.assertEqual(started.is_set(), enabled)
                    self.assertEqual(stopped.is_set(), enabled)
