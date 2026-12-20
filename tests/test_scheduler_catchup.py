import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from cogs import scheduler
from cogs.admin import Admin
from utils.time_utils import KST

GUILD = "1"


def kst(*args):
    return datetime(*args, tzinfo=KST)


class LatestMomentTests(unittest.TestCase):
    def test_latest_daily(self):
        self.assertEqual(scheduler.latest_daily(kst(2026, 12, 21, 9, 0, 30), 9, 0), kst(2026, 12, 21, 9, 0))
        self.assertEqual(scheduler.latest_daily(kst(2026, 12, 21, 8, 59), 9, 0), kst(2026, 12, 20, 9, 0))

    def test_latest_weekly(self):
        # 2026-12-21은 월요일
        self.assertEqual(scheduler.latest_weekly(kst(2026, 12, 21, 9, 0), 0, 9, 0), kst(2026, 12, 21, 9, 0))
        self.assertEqual(scheduler.latest_weekly(kst(2026, 12, 21, 8, 59), 0, 9, 0), kst(2026, 12, 14, 9, 0))
        self.assertEqual(scheduler.latest_weekly(kst(2026, 12, 23, 12, 0), 6, 9, 0), kst(2026, 12, 20, 9, 0))


class MainSchedulerCatchUpTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.settings: dict[str, str] = {}
        self.cog = scheduler.Scheduler(SimpleNamespace(get_cog=Mock(return_value=None)))
        self.cog._send_weekly_report = AsyncMock()
        self.cog._send_remind = AsyncMock()
        self.cog._send_monthly_report = AsyncMock()

    async def tick(self, now: datetime, reset=(0, 9, 0)):
        async def get_setting(key, default="", guild_id=None):
            return self.settings.get(key, default)

        async def set_setting(guild_id, key, value):
            self.settings[key] = value

        async def claim_setting(guild_id, key, value):
            if self.settings.get(key, "") < value:
                self.settings[key] = value
                return True
            return False

        db = scheduler.db
        with (
            patch.object(scheduler, "get_kst_now", return_value=now),
            patch.object(db, "get_all_guild_ids", AsyncMock(return_value=[GUILD])),
            patch.object(db, "get_reset_time", AsyncMock(return_value=reset)),
            patch.object(db, "get_setting", side_effect=get_setting),
            patch.object(db, "set_setting", side_effect=set_setting),
            patch.object(db, "claim_setting", side_effect=claim_setting),
        ):
            await self.cog.main_scheduler.coro(self.cog)

    async def test_sends_missed_weekly_report_once_after_downtime(self):
        self.settings[scheduler.WEEKLY_REPORT_KEY] = "2026-12-14 09:00:00"
        await self.tick(kst(2026, 12, 21, 9, 7))  # 09:00에 봇이 꺼져 있었음
        await self.tick(kst(2026, 12, 21, 9, 8))
        self.cog._send_weekly_report.assert_awaited_once_with(GUILD, 0, 9, 0)
        self.assertEqual(self.settings[scheduler.WEEKLY_REPORT_KEY], "2026-12-21 09:00:00")

    async def test_first_run_skips_past_schedule(self):
        await self.tick(kst(2026, 12, 21, 10, 0))
        self.cog._send_weekly_report.assert_not_awaited()
        await self.tick(kst(2026, 12, 28, 9, 0))
        self.cog._send_weekly_report.assert_awaited_once()

    async def test_first_run_at_scheduled_minute_sends(self):
        await self.tick(kst(2026, 12, 21, 9, 0, 20))
        self.cog._send_weekly_report.assert_awaited_once()

    async def test_remind_is_not_sent_after_deadline(self):
        self.settings[scheduler.REMIND_KEY] = "2026-12-13 09:00:00"
        await self.tick(kst(2026, 12, 21, 9, 30))  # 일요일 리마인드를 놓친 뒤 마감이 지남
        self.cog._send_remind.assert_not_awaited()
        await self.tick(kst(2026, 12, 20, 15, 0))  # 마감 전이면 늦게라도 보냄
        self.cog._send_remind.assert_awaited_once()

    async def test_missed_monthly_report_is_sent_within_month(self):
        self.settings[scheduler.MONTHLY_REPORT_KEY] = "2026-11-01 09:00:00"
        await self.tick(kst(2026, 12, 2, 12, 0))
        self.cog._send_monthly_report.assert_awaited_once()

    async def test_schedule_changed_to_past_time_does_not_resend(self):
        self.settings[scheduler.WEEKLY_REPORT_KEY] = "2026-12-21 10:00:00"  # 설정 변경 시각
        await self.tick(kst(2026, 12, 21, 10, 1), reset=(0, 9, 30))
        self.cog._send_weekly_report.assert_not_awaited()


class AdminErrorTests(unittest.IsolatedAsyncioTestCase):
    async def test_error_after_defer_uses_followup(self):
        interaction = SimpleNamespace(
            command=SimpleNamespace(name="벌금변경"),
            response=SimpleNamespace(is_done=Mock(return_value=True), send_message=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        with self.assertLogs("cogs.admin", level="ERROR"):
            await Admin(Mock()).cog_app_command_error(interaction, Exception("boom"))
        interaction.response.send_message.assert_not_awaited()
        interaction.followup.send.assert_awaited_once()
