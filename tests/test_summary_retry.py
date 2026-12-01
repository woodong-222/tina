import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from utils import summarizer


class SummaryRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_retries_transient_http_error(self):
        result, attempts, _ = await self.run_request(503, 200)
        self.assertEqual(attempts, 2)
        self.assertEqual(result, {
            "summary": "요약", "tags": ["파이썬"], "score": 90,
            "recommendation_reason": "같은 조건에서 처리 시간을 비교했어요.",
        })

    async def test_does_not_retry_invalid_credentials(self):
        result, attempts, _ = await self.run_request(403)
        self.assertEqual(attempts, 1)
        self.assertIsNone(result)

    async def test_sends_the_entire_rss_body_for_scoring(self):
        content = "기술 설명 " * 2000 + "마지막 검증 결과"
        _, _, payload = await self.run_request(200, content=content)
        self.assertTrue(payload["contents"][0]["parts"][0]["text"].endswith(content))
        schema = payload["generationConfig"]["responseJsonSchema"]
        self.assertIn("recommendation_reason", schema["required"])

    def test_empty_recommendation_reason_does_not_discard_the_analysis(self):
        result = summarizer._parse_result(
            '{"summary":"요약","tags":["파이썬"],"score":22,"recommendation_reason":""}'
        )
        self.assertEqual(result["score"], 22)
        self.assertIsNone(result["recommendation_reason"])

    async def run_request(self, *statuses, content="본문"):
        responses = []
        for status in statuses:
            context = MagicMock()
            response = context.__aenter__.return_value
            response.status = status
            response.json = AsyncMock(return_value={
                "candidates": [{"content": {"parts": [{
                    "text": (
                        '{"summary":"요약","tags":["파이썬"],"score":90,'
                        '"recommendation_reason":"같은 조건에서 처리 시간을 비교했어요."}'
                    ),
                }]}}],
            })
            responses.append(context)

        session = MagicMock()
        session.post.side_effect = responses
        session_context = MagicMock()
        session_context.__aenter__.return_value = session
        with (
            patch.object(summarizer.Config, "GEMINI_API_KEY", "test-key"),
            patch.object(summarizer.aiohttp, "ClientSession", return_value=session_context),
        ):
            result = await summarizer.summarize("제목", content)
        return result, session.post.call_count, session.post.call_args.kwargs["json"]
