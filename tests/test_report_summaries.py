import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, patch

from cogs.rss_monitor import RSSMonitor
from cogs.scheduler import Scheduler


class ReportSummaryTests(unittest.IsolatedAsyncioTestCase):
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
