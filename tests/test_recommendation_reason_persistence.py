import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import database as db
from cogs import rss_monitor


class _Acquire:
    def __init__(self, connection):
        self.connection = connection

    async def __aenter__(self):
        return self.connection

    async def __aexit__(self, exc_type, exc, tb):
        return False


class RecommendationReasonPersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_ai_migration_adds_reason_to_existing_posts_table(self):
        connection = SimpleNamespace(
            fetchval=AsyncMock(return_value=True),
            execute=AsyncMock(),
        )
        pool = SimpleNamespace(acquire=lambda: _Acquire(connection))

        with patch.object(db, "_pool", pool):
            await db._migrate_post_ai_columns_if_needed()

        executed_sql = " ".join(
            call.args[0] for call in connection.execute.await_args_list
        )
        self.assertIn(
            "ADD COLUMN IF NOT EXISTS recommendation_reason TEXT",
            executed_sql,
        )

    async def test_completed_summary_saves_recommendation_reason(self):
        monitor = rss_monitor.RSSMonitor(Mock())
        self.addCleanup(monitor.cog_unload)
        message = SimpleNamespace(edit=AsyncMock())
        result = {
            "summary": "요약",
            "tags": ["파이썬", "성능"],
            "score": 91,
            "recommendation_reason": "측정 결과와 개선 근거가 구체적입니다.",
        }
        update_post_ai = AsyncMock()

        with (
            patch.object(rss_monitor, "summarize", AsyncMock(return_value=result)),
            patch.object(rss_monitor.db, "update_post_ai", update_post_ai),
            patch.object(rss_monitor, "new_post_embed", Mock(return_value=Mock())),
        ):
            await monitor._complete_summary(
                {"id": 1, "discord_name": "작성자"},
                message,
                "제목",
                "https://example.com/post",
                "2026-12-01 09:00:00",
                "본문",
                "작성자",
                datetime.now(),
            )

        update_post_ai.assert_awaited_once_with(
            1,
            "https://example.com/post",
            "요약",
            "파이썬,성능",
            91,
            "측정 결과와 개선 근거가 구체적입니다.",
        )
