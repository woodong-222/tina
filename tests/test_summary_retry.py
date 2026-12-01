import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from utils import summarizer


class SummaryRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_retries_transient_http_error(self):
        result, attempts = await self.run_request(503, 200)
        self.assertEqual(attempts, 2)
        self.assertEqual(result, {"summary": "요약", "tags": ["파이썬"], "score": 90})

    async def test_does_not_retry_invalid_credentials(self):
        result, attempts = await self.run_request(403)
        self.assertEqual(attempts, 1)
        self.assertIsNone(result)

    async def run_request(self, *statuses):
        responses = []
        for status in statuses:
            context = MagicMock()
            response = context.__aenter__.return_value
            response.status = status
            response.json = AsyncMock(return_value={
                "candidates": [{"content": {"parts": [{
                    "text": '{"summary":"요약","tags":["파이썬"],"score":90}',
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
            result = await summarizer.summarize("제목", "본문")
        return result, session.post.call_count
