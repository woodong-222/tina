import asyncio
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord

from cogs import rss_monitor
from utils.embed_builder import new_post_embed
from utils.time_utils import KST


class DailySummaryRetryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = Mock()
        self.bot.user.id = 100
        self.monitor = rss_monitor.RSSMonitor(self.bot)
        self.scheduled_at = datetime(2026, 12, 8, 9, tzinfo=KST)
        self.start = self.scheduled_at - timedelta(days=1)
        self.link = "https://example.tistory.com/1"
        self.post = {
            "id": 10, "member_id": 1, "title": "제목", "link": self.link,
            "published_at": "2026-12-07 01:00:00", "discord_name": "DB 이름",
            "rss_url": "https://example.tistory.com/rss", "summary": None, "tags": None,
            "summary_channel_id": 2, "summary_message_id": 3, "summary_retry_content": "보관한 본문",
        }
        self.old_embed = new_post_embed(
            "기존 표시 이름", self.post["title"], self.link, self.post["published_at"], summary_failed=True,
        )
        self.old_embed.set_thumbnail(url="https://example.com/cover.png")
        self.message = SimpleNamespace(id=3, author=self.bot.user, embeds=[self.old_embed], edit=AsyncMock())
        self.channel = Mock(id=2, fetch_message=AsyncMock(return_value=self.message), send=AsyncMock())
        self.channel.guild.id = 4
        self.bot.get_channel.return_value = self.channel

    async def test_success_saves_analysis_and_edits_only_original(self):
        result = {
            "summary": "재시도 요약", "tags": ["RSS"], "score": 80,
            "score_breakdown": {"technical_accuracy": 24.0},
        }
        with (
            patch.object(rss_monitor.db, "claim_daily_summary_retry", AsyncMock(return_value=True)),
            patch.object(rss_monitor.db, "expire_summary_retries", AsyncMock()) as expire,
            patch.object(rss_monitor.db, "has_untracked_summary_posts", AsyncMock(return_value=False)) as has_untracked,
            patch.object(rss_monitor.db, "get_summary_retries", AsyncMock(return_value=[self.post])) as retries,
            patch.object(rss_monitor.db, "update_post_ai", AsyncMock()) as save,
            patch.object(rss_monitor.db, "finish_summary_retry", AsyncMock()) as finish,
            patch.object(rss_monitor, "summarize", AsyncMock(return_value=result)) as summarize,
        ):
            await self.monitor._retry_failed_summaries("4", self.scheduled_at)

        expire.assert_awaited_once_with("4", self.start)
        has_untracked.assert_awaited_once_with("4", self.start, self.scheduled_at)
        retries.assert_awaited_once_with("4", self.start, self.scheduled_at)
        summarize.assert_awaited_once_with("제목", "보관한 본문")
        save.assert_awaited_once_with(
            1, self.link, "재시도 요약", "RSS", 80, None,
            score_breakdown=result["score_breakdown"], readability_details=None,
        )
        self.channel.fetch_message.assert_awaited_once_with(3)
        self.channel.send.assert_not_awaited()
        edited = self.message.edit.await_args.kwargs["embed"]
        self.assertEqual(edited.fields[0].value, "기존 표시 이름")
        self.assertEqual(edited.fields[-1].value, "재시도 요약\n**#RSS**")
        self.assertEqual(edited.timestamp, self.old_embed.timestamp)
        self.assertEqual(edited.thumbnail.url, self.old_embed.thumbnail.url)
        finish.assert_awaited_once_with(1, self.link)

    async def test_rate_limit_keeps_queue_and_leaves_existing_message_alone(self):
        with (
            patch.object(rss_monitor.db, "claim_daily_summary_retry", AsyncMock(return_value=True)),
            patch.object(rss_monitor.db, "expire_summary_retries", AsyncMock()),
            patch.object(rss_monitor.db, "has_untracked_summary_posts", AsyncMock(return_value=False)),
            patch.object(rss_monitor.db, "get_summary_retries", AsyncMock(return_value=[self.post, self.post])),
            patch.object(rss_monitor.db, "update_post_ai", AsyncMock()) as save,
            patch.object(rss_monitor.db, "finish_summary_retry", AsyncMock()) as finish,
            patch.object(rss_monitor, "summarize", AsyncMock(side_effect=rss_monitor.GeminiRateLimitExceeded)) as summarize,
        ):
            await self.monitor._retry_failed_summaries("4", self.scheduled_at)

        summarize.assert_awaited_once()
        save.assert_not_awaited()
        finish.assert_not_awaited()
        self.message.edit.assert_not_awaited()
        self.channel.send.assert_not_awaited()

    async def test_saved_summary_can_repair_message_without_another_gemini_request(self):
        with (
            patch.object(rss_monitor.db, "claim_daily_summary_retry", AsyncMock(return_value=True)),
            patch.object(rss_monitor.db, "expire_summary_retries", AsyncMock()),
            patch.object(rss_monitor.db, "has_untracked_summary_posts", AsyncMock(return_value=False)),
            patch.object(rss_monitor.db, "get_summary_retries", AsyncMock(return_value=[dict(self.post, summary="저장된 요약")])),
            patch.object(rss_monitor.db, "finish_summary_retry", AsyncMock()) as finish,
            patch.object(rss_monitor, "summarize", AsyncMock()) as summarize,
        ):
            await self.monitor._retry_failed_summaries("4", self.scheduled_at)

        summarize.assert_not_awaited()
        self.assertEqual(self.message.edit.await_args.kwargs["embed"].fields[-1].value, "저장된 요약")
        finish.assert_awaited_once_with(1, self.link)

    async def test_retry_does_not_edit_a_message_for_another_post(self):
        self.old_embed.url = "https://example.tistory.com/2"
        await self.monitor._edit_retry_notification("4", self.post, "재시도 요약", [])
        self.message.edit.assert_not_awaited()
        self.channel.send.assert_not_awaited()

    async def test_deleted_message_does_not_send_a_replacement(self):
        self.channel.fetch_message.side_effect = discord.NotFound(
            SimpleNamespace(status=404, reason="Not Found"), "Unknown Message",
        )
        await self.monitor._edit_retry_notification("4", self.post, "재시도 요약", [])
        self.message.edit.assert_not_awaited()
        self.channel.send.assert_not_awaited()

    async def test_daily_claim_prevents_repeating_the_same_run(self):
        with (
            patch.object(rss_monitor.db, "claim_daily_summary_retry", AsyncMock(return_value=False)) as claim,
            patch.object(rss_monitor.db, "get_summary_retries", AsyncMock()) as retries,
        ):
            await self.monitor._retry_failed_summaries("4", self.scheduled_at)

        claim.assert_awaited_once_with("4", "2026-12-08")
        retries.assert_not_awaited()

    async def test_initial_summary_at_end_of_window_is_settled_before_selecting_failures(self):
        loop = asyncio.get_running_loop()
        near_end = loop.create_future()
        next_window = loop.create_future()
        other_guild = loop.create_future()
        self.monitor._active_summaries = {
            near_end: ("4", self.scheduled_at - timedelta(seconds=1), (1, self.link)),
            next_window: ("4", self.scheduled_at, (1, f"{self.link}/new")),
            other_guild: ("5", self.scheduled_at - timedelta(seconds=1), (2, self.link)),
        }
        claimed = asyncio.Event()

        async def claim(*_):
            claimed.set()
            return True

        result = {"summary": "재시도 성공", "tags": [], "score": 80}
        with (
            patch.object(rss_monitor.db, "claim_daily_summary_retry", AsyncMock(side_effect=claim)),
            patch.object(rss_monitor.db, "expire_summary_retries", AsyncMock()),
            patch.object(rss_monitor.db, "has_untracked_summary_posts", AsyncMock(return_value=False)),
            patch.object(rss_monitor.db, "get_summary_retries", AsyncMock(return_value=[self.post])) as retries,
            patch.object(rss_monitor.db, "update_post_ai", AsyncMock()),
            patch.object(rss_monitor.db, "finish_summary_retry", AsyncMock()),
            patch.object(rss_monitor, "summarize", AsyncMock(return_value=result)),
        ):
            task = asyncio.create_task(self.monitor._retry_failed_summaries("4", self.scheduled_at))
            try:
                await asyncio.wait_for(claimed.wait(), timeout=2)
                retries.assert_not_awaited()
                self.monitor._finish_active_summary(near_end)
                await asyncio.wait_for(task, timeout=2)
            finally:
                self.monitor._finish_active_summary(next_window)
                self.monitor._finish_active_summary(other_guild)
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

        retries.assert_awaited_once_with("4", self.start, self.scheduled_at)
        self.message.edit.assert_awaited_once()
        self.channel.send.assert_not_awaited()

    async def test_legacy_history_detects_bot_failure_in_old_embed_format(self):
        older_embed = discord.Embed(title="새 글")
        older_embed.add_field(name="제목", value=f"[제목]({self.link})")
        older_embed.add_field(name="내용 요약", value="요약을 생성하지 못했어요.")
        success = new_post_embed("작성자", "제목", self.link, self.post["published_at"], summary="완료")

        async def history(**kwargs):
            self.assertEqual(kwargs["after"].id, discord.utils.time_snowflake(self.start) - 1)
            self.assertEqual(kwargs["before"], self.scheduled_at)
            self.assertTrue(kwargs["oldest_first"])
            yield SimpleNamespace(id=5, author=SimpleNamespace(id=101), embeds=[older_embed])
            yield SimpleNamespace(id=6, author=self.bot.user, embeds=[success])
            yield SimpleNamespace(id=7, author=self.bot.user, embeds=[older_embed])

        self.channel.history = history
        with (
            patch.object(self.monitor, "_resolve_channel", AsyncMock(return_value=self.channel)),
            patch.object(rss_monitor.db, "has_untracked_summary_posts", AsyncMock(return_value=True)),
            patch.object(rss_monitor.db, "queue_legacy_summary_retry", AsyncMock()) as attach,
        ):
            await self.monitor._discover_legacy_failures("4", self.start, self.scheduled_at)

        attach.assert_awaited_once_with("4", self.link, 2, 7, self.start, self.scheduled_at)
