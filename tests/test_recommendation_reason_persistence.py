import json
import unittest
from datetime import datetime
from decimal import Decimal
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
    async def test_ai_migration_adds_columns_and_converts_legacy_scores_once(self):
        connection = SimpleNamespace(
            fetchval=AsyncMock(side_effect=[True, False]),
            execute=AsyncMock(),
            transaction=lambda: _Acquire(None),
        )
        pool = SimpleNamespace(acquire=lambda: _Acquire(connection))

        with patch.object(db, "_pool", pool):
            await db._migrate_post_ai_columns_if_needed()
            await db._migrate_post_ai_columns_if_needed()

        executed_sql = " ".join(
            call.args[0] for call in connection.execute.await_args_list
        )
        self.assertIn(
            "ADD COLUMN IF NOT EXISTS recommendation_reason TEXT",
            executed_sql,
        )
        self.assertIn("ADD COLUMN IF NOT EXISTS score_breakdown JSONB", executed_sql)
        self.assertEqual(executed_sql.count("ALTER COLUMN score TYPE NUMERIC(4,1)"), 1)

    async def test_completed_summary_saves_scores_and_readability_reasons(self):
        monitor = rss_monitor.RSSMonitor(Mock())
        self.addCleanup(monitor.cog_unload)
        message = SimpleNamespace(edit=AsyncMock())
        result = {
            "summary": "요약",
            "tags": ["파이썬", "성능"],
            "score": Decimal("91.4"),
            "score_breakdown": {
                "technical_accuracy": 28.7,
                "analysis_and_reasoning": 18.4,
                "verifiability": 17.5,
                "readability_and_structure": 26.8,
            },
            "readability_details": {
                "intro": {"score": 8.5, "reason": "도입에서 응답 지연을 설명합니다."},
                "flow": {"score": 9.1, "reason": "증상에서 측정과 개선 순으로 이어집니다."},
                "interpretation": {"score": 9.2, "reason": "측정값이 사용자에게 어떤 의미인지 설명합니다."},
            },
            "recommendation_reason": "측정 결과와 개선 근거가 구체적입니다.",
        }
        connection = SimpleNamespace(execute=AsyncMock())
        pool = SimpleNamespace(acquire=lambda: _Acquire(connection))

        with (
            patch.object(rss_monitor, "summarize", AsyncMock(return_value=result)),
            patch.object(db, "_pool", pool),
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

        connection.execute.assert_awaited_once()
        sql, summary, tags, score, reason, breakdown, member_id, link = connection.execute.await_args.args
        self.assertIn("score_breakdown = $5", sql)
        self.assertEqual(
            (summary, tags, score, reason, member_id, link),
            ("요약", "파이썬,성능", Decimal("91.4"), result["recommendation_reason"], 1, "https://example.com/post"),
        )
        self.assertEqual(
            json.loads(breakdown),
            {**result["score_breakdown"], "readability_details": result["readability_details"]},
        )
