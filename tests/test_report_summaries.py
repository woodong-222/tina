import asyncio
import unittest
from datetime import datetime
from unittest.mock import AsyncMock, Mock, call, patch

from cogs.rss_monitor import RSSMonitor
from cogs.scheduler import Scheduler
from utils.time_utils import KST


class ReportSummaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_weekly_report_uses_stored_penalty_totals_per_discord_account(self):
        bot = Mock()
        bot.get_guild.return_value = None
        scheduler = Scheduler(bot)
        scheduler._get_report_best_post = AsyncMock(return_value=None)
        channel = Mock(send=AsyncMock())
        scheduler._resolve_channel = AsyncMock(return_value=channel)
        week_start = "2026-11-23 09:00:00"
        week_end = "2026-11-30 08:59:59"
        members = [
            {"id": 10, "discord_id": "1", "discord_name": "은지"},
            {"id": 20, "discord_id": "1", "discord_name": "은지"},
            {"id": 30, "discord_id": "2", "discord_name": "정원"},
            {"id": 40, "discord_id": "3", "discord_name": "허준기"},
        ]

        async def penalty_totals(guild_id, since):
            # 실제 부과를 시도한 뒤 DB에서 조회한 금액을 사용해야 한다.
            add_penalty.assert_awaited_once_with(40, week_start, week_end, 7000)
            return {
                "1": {"weekly_penalty": 5000, "total_penalty": 30000},
                "3": {"weekly_penalty": 7000, "total_penalty": 7000},
            }

        with (
            patch("cogs.scheduler.get_last_week_range", return_value=(week_start, week_end)),
            patch("cogs.scheduler.db.get_all_members", AsyncMock(return_value=members)),
            patch("cogs.scheduler.db.get_setting", AsyncMock(side_effect=["", "7000", "0", ""])),
            patch("cogs.scheduler.db.get_posts_in_range", AsyncMock(side_effect=[[], [], [{}], []])),
            patch("cogs.scheduler.db.is_penalty_exists", AsyncMock(side_effect=[False, True, False])) as exists,
            patch("cogs.scheduler.db.add_penalty", AsyncMock(return_value=True)) as add_penalty,
            patch("cogs.scheduler.db.get_weekly_penalty_totals", AsyncMock(side_effect=penalty_totals)) as totals,
            patch("cogs.scheduler.db.get_streak", AsyncMock(return_value={"last_week": None, "best": 0})),
            patch("cogs.scheduler.db.upsert_streak", AsyncMock()),
        ):
            await scheduler._send_weekly_report("4", 0, 9, 0)

        self.assertEqual(
            [call.args for call in exists.await_args_list], [(10, week_start), (20, week_start), (40, week_start)],
        )
        totals.assert_awaited_once_with("4", week_start)
        channel.send.assert_awaited_once()
        embed = channel.send.await_args.kwargs["embed"]
        self.assertRegex(embed.description, r"\*\*미작성\*\*\n💰 (?:\*\*)?은지(?:\*\*)? — \*\*0편\(벌금 5000원\)\*\* · 총 30,000원")
        self.assertRegex(embed.description, r"\n💰 (?:\*\*)?허준기(?:\*\*)? — \*\*0편\(벌금 7000원\)\*\* · 총 7,000원")

    async def test_daily_retry_uses_each_guild_report_time_regardless_of_weekday(self):
        bot = Mock()
        scheduler = Scheduler(bot)
        scheduler._claim = AsyncMock(return_value=False)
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

        # 아직 오늘 시각이 오지 않은 서버는 어제 시각의 재시도를 놓치지 않도록 잡는다.
        self.assertEqual(bot.get_cog.return_value.schedule_summary_retry.call_args_list, [
            call("1", datetime(2026, 11, 25, 9, 45, tzinfo=KST)),
            call("2", datetime(2026, 11, 24, 9, 46, tzinfo=KST)),
        ])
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
            patch("cogs.scheduler.db.get_setting", AsyncMock(return_value="")),
            patch("cogs.scheduler.db.claim_setting", AsyncMock(return_value=True)),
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
