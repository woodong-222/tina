import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from cogs import rss_monitor
from utils.embed_builder import new_post_embed
from utils import summarizer
from utils.blog_utils import _IGNORE_PATTERNS


class PostNotificationTests(unittest.IsolatedAsyncioTestCase):
    def test_hashtags_follow_summary_in_the_same_field(self):
        embed = new_post_embed(
            "작성자", "제목", "https://example.com/post", "2026-11-30 10:00:00",
            summary="요약 본문\n\n", tags=["파이썬", "디스코드"],
        )
        fields = embed.fields
        self.assertEqual([field.name for field in fields], ["작성자", "발행일", "내용"])
        self.assertEqual(fields[-1].value, "요약 본문\n**#파이썬 #디스코드**")
        self.assertIsNone(embed.thumbnail.url)

    def test_long_summary_keeps_the_hashtag_line_within_the_field_limit(self):
        embed = new_post_embed(
            "작성자", "제목", "https://example.com/post", "2026-11-30 10:00:00",
            summary="가" * 1200, tags=["파이썬"],
        )
        content = embed.fields[-1]
        self.assertEqual(content.name, "내용")
        self.assertLessEqual(len(content.value), 1024)
        self.assertTrue(content.value.endswith("...\n**#파이썬**"))

    async def test_manual_poll_sends_before_summary_and_edits_original_message(self):
        await self.check_notification(manual=True, api_key="test-key", success=True)

    async def test_automatic_poll_edits_failed_summary_status(self):
        await self.check_notification(manual=False, api_key="test-key", success=False)

    async def test_automatic_poll_edits_rate_limited_summary_status(self):
        await self.check_notification(manual=False, api_key="test-key", success=False, rate_limited=True)

    async def test_automatic_poll_sends_without_pending_status_when_ai_is_disabled(self):
        await self.check_notification(manual=False, api_key="", success=False)

    async def test_automatic_poll_sends_without_pending_status_when_body_is_missing(self):
        await self.check_notification(manual=False, api_key="test-key", success=False, body="", thumbnail_url=None)

    async def test_tistory_pages_are_not_treated_as_posts(self):
        monitor = rss_monitor.RSSMonitor(Mock())
        self.addCleanup(monitor.cog_unload)
        member = {"id": 1, "discord_id": "2", "discord_name": "작성자", "rss_url": "https://writer.tistory.com/rss"}
        post_link = "https://writer.tistory.com/entry/how-pages-work"
        monitor._fetch_feed = AsyncMock(return_value=SimpleNamespace(bozo=False, entries=[
            {"title": "개인정보처리방침", "link": "https://writer.tistory.com/pages/privacy", "summary": ""},
            {"title": "글", "link": post_link, "summary": ""},
        ]))
        channel = Mock(id=5, send=AsyncMock())
        channel.guild.get_member.return_value = None
        with (
            patch.object(rss_monitor, "fetch_post_thumbnail", AsyncMock(return_value=None)),
            patch.object(rss_monitor.db, "is_post_exists", AsyncMock(return_value=False)),
            patch.object(rss_monitor.db, "add_post", AsyncMock(return_value=True)) as add_post,
        ):
            self.assertEqual(await monitor._check_feed(member, channel), 1)
        self.assertEqual([call.kwargs["link"] for call in add_post.await_args_list], [post_link])
        self.assertTrue(any(p in "https://writer.tistory.com/pages/privacy" for p in _IGNORE_PATTERNS))

    async def check_notification(
        self, *, manual, api_key, success, body="본문", rate_limited=False,
        thumbnail_url: str | None = "https://example.com/cover.png",
    ):
        monitor = rss_monitor.RSSMonitor(Mock())
        self.addCleanup(monitor.cog_unload)
        member = {
            "id": 1, "discord_id": "2", "discord_name": "작성자",
            "rss_url": "https://example.com/rss",
        }
        entry = {
            "title": "제목", "link": "https://example.com/post", "summary": body,
        }
        message = SimpleNamespace(id=4, edit=AsyncMock())
        channel = Mock(id=5, send=AsyncMock(return_value=message))
        channel.guild.get_member.return_value = None
        monitor._fetch_feed = AsyncMock(return_value=SimpleNamespace(bozo=False, entries=[entry]))
        monitor._resolve_channel = AsyncMock(return_value=channel)
        update_post_ai = AsyncMock()
        queue_retry = AsyncMock()
        finish_retry = AsyncMock()
        release_summary = asyncio.Event()
        edited = asyncio.Event()

        async def summarize(title, content):
            channel.send.assert_awaited_once()
            await release_summary.wait()
            if rate_limited:
                raise summarizer.GeminiRateLimitExceeded
            if success:
                return {"summary": "요약 본문", "tags": ["파이썬"], "score": 90}
            return None

        async def edit(**kwargs):
            if success:
                update_post_ai.assert_awaited_once()
            else:
                update_post_ai.assert_not_awaited()
            edited.set()

        summarize_mock = AsyncMock(side_effect=summarize)
        fetch_thumbnail = AsyncMock(return_value=thumbnail_url)
        message.edit.side_effect = edit
        with (
            patch.object(rss_monitor.Config, "GEMINI_API_KEY", api_key),
            patch.object(rss_monitor, "fetch_post_thumbnail", fetch_thumbnail),
            patch.object(rss_monitor.db, "get_all_members", AsyncMock(return_value=[member])),
            patch.object(rss_monitor.db, "is_post_exists", AsyncMock(return_value=False)),
            patch.object(rss_monitor.db, "add_post", AsyncMock(return_value=True)),
            patch.object(rss_monitor.db, "update_post_ai", update_post_ai, create=True),
            patch.object(rss_monitor.db, "queue_summary_retry", queue_retry),
            patch.object(rss_monitor.db, "finish_summary_retry", finish_retry),
            patch.object(rss_monitor, "summarize", summarize_mock),
        ):
            poll = monitor.manual_poll("3") if manual else monitor._check_feed(member, channel)
            self.assertEqual(await asyncio.wait_for(poll, timeout=2), 1)
            channel.send.assert_awaited_once()
            fetch_thumbnail.assert_awaited_once_with(entry["link"])
            initial = channel.send.await_args.kwargs["embed"]
            self.assertEqual(initial.thumbnail.url, thumbnail_url)
            if not api_key or not body:
                self.assertNotIn("내용", [field.name for field in initial.fields])
                message.edit.assert_not_awaited()
                update_post_ai.assert_not_awaited()
                summarize_mock.assert_not_awaited()
                queue_retry.assert_not_awaited()
                return
            self.assertEqual(initial.fields[-1].name, "내용")
            self.assertIn("생성 중", initial.fields[-1].value)
            message.edit.assert_not_awaited()
            release_summary.set()
            await asyncio.wait_for(edited.wait(), timeout=2)
            await asyncio.gather(*list(monitor._summary_tasks))

        channel.send.assert_awaited_once()
        summarize_mock.assert_awaited_once_with("제목", "본문")
        queue_retry.assert_awaited_once_with(1, "https://example.com/post", 5, 4, "본문")
        message.edit.assert_awaited_once()
        final = message.edit.await_args.kwargs["embed"]
        self.assertEqual(final.thumbnail.url, thumbnail_url)
        if success:
            finish_retry.assert_awaited_once_with(1, "https://example.com/post")
            self.assertEqual(final.fields[-1].value, "요약 본문\n**#파이썬**")
        else:
            finish_retry.assert_not_awaited()
            self.assertEqual(final.fields[-1].name, "내용")
            expected = (
                "Gemini API 사용 한도에 도달해 AI 요약을 생성하지 못했어요."
                if rate_limited else "AI 요약을 불러오지 못했어요."
            )
            self.assertEqual(final.fields[-1].value, expected)
        self.assertEqual(final.timestamp, initial.timestamp)
