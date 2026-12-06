import asyncio
import unittest
from datetime import datetime
from unittest.mock import AsyncMock, Mock, patch

from cogs.rss_monitor import RSSMonitor
from cogs.scheduler import Scheduler
from utils.time_utils import KST


class ReportSummaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_daily_retry_uses_each_guild_report_time_regardless_of_weekday(self):
        bot = Mock()
        scheduler = Scheduler(bot)
        scheduler._send_weekly_report = AsyncMock()
        scheduler._send_monthly_report = AsyncMock()
        scheduler._send_remind = AsyncMock()
        now = datetime(2026, 11, 25, 9, 45, 37, 123456, tzinfo=KST)  # 수요일

        with (
            patch("cogs.scheduler.get_kst_now", return_value=now),
            patch("cogs.scheduler.db.get_all_guild_ids", AsyncMock(return_value=["1", "2"])),
            patch("cogs.scheduler.db.get_reset_time", AsyncMock(side_effect=[(0, 9, 45), (0, 9, 46)])),
        ):
            await scheduler.main_scheduler.coro(scheduler)

        bot.get_cog.assert_called_once_with("RSSMonitor")
        bot.get_cog.return_value.schedule_summary_retry.assert_called_once_with(
            "1", datetime(2026, 11, 25, 9, 45, tzinfo=KST),
        )
        scheduler._send_weekly_report.assert_not_awaited()
        scheduler._send_monthly_report.assert_not_awaited()
        scheduler._send_remind.assert_not_awaited()

    async def test_daily_retry_enqueues_without_replacing_scheduled_reports(self):
        bot = Mock()
        scheduler = Scheduler(bot)
        scheduler._send_weekly_report = AsyncMock()
        scheduler._send_monthly_report = AsyncMock()
        scheduler._send_remind = AsyncMock()
        now = datetime(2026, 6, 1, 9, tzinfo=KST)  # 월요일이면서 월초

        with (
            patch("cogs.scheduler.get_kst_now", return_value=now),
            patch("cogs.scheduler.db.get_all_guild_ids", AsyncMock(return_value=["1"])),
            patch("cogs.scheduler.db.get_reset_time", AsyncMock(return_value=(0, 9, 0))),
        ):
            await scheduler.main_scheduler.coro(scheduler)

        bot.get_cog.return_value.schedule_summary_retry.assert_called_once_with("1", now)
        scheduler._send_weekly_report.assert_awaited_once_with("1", 0, 9, 0)
        scheduler._send_monthly_report.assert_awaited_once_with("1", now)
        scheduler._send_remind.assert_not_awaited()

    async def test_recommendation_waits_only_for_summaries_in_its_guild_and_period(self):
        bot = Mock()
        monitor = RSSMonitor(bot)
        bot.get_cog.return_value = monitor
        scheduler = Scheduler(bot)
        release_summary = asyncio.Event()
        summary = asyncio.create_task(release_summary.wait())
        unrelated = asyncio.create_task(asyncio.Event().wait())
        outdated = asyncio.create_task(asyncio.Event().wait())
        monitor._summary_tasks = {
            summary: ("1", "2026-11-23 09:00:00"),
            unrelated: ("2", "2026-11-23 09:00:00"),
            outdated: ("1", "2026-11-23 08:59:59"),
        }

        with patch("cogs.scheduler.db.get_top_scored_post", new_callable=AsyncMock) as best_post:
            report = asyncio.create_task(scheduler._get_report_best_post(
                "1", "2026-11-23 09:00:00", "2026-11-30 08:59:59",
            ))
            try:
                await asyncio.sleep(0)
                best_post.assert_not_awaited()
                release_summary.set()
                self.assertIs(await asyncio.wait_for(report, timeout=2), best_post.return_value)
                best_post.assert_awaited_once_with(
                    "1", "2026-11-23 09:00:00", "2026-11-30 08:59:59",
                )
            finally:
                for task in (report, summary, unrelated, outdated):
                    task.cancel()
                await asyncio.gather(report, summary, unrelated, outdated, return_exceptions=True)
