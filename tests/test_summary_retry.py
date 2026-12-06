import asyncio
import unittest
from functools import partial
from unittest.mock import AsyncMock, MagicMock, patch

from utils import summarizer


class SummaryRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_retries_transient_http_error(self):
        with self.assertLogs(summarizer.logger, level="INFO") as logs:
            result, attempts, _ = await self.run_request(503, 200)
        self.assertEqual(attempts, 2)
        self.assertEqual(result, {
            "summary": "요약", "tags": ["파이썬"], "score": 90,
            "recommendation_reason": "같은 조건에서 처리 시간을 비교했어요.",
        })
        self.assertIn("재시도", logs.output[0])
        self.assertIn("HTTP 503", logs.output[0])
        self.assertIn("분석 성공", logs.output[1])
        self.assertIn("시도 2/2", logs.output[1])
        self.assertTrue(all("제목" in line for line in logs.output))

    async def test_logs_timeout_as_the_final_failure_after_http_error(self):
        with self.assertLogs(summarizer.logger, level="INFO") as logs:
            result, attempts, _ = await self.run_request(
                503, TimeoutError(), 503, TimeoutError(),
            )
        self.assertEqual(attempts, 4)
        self.assertIsNone(result)
        self.assertIn("최종 실패", logs.output[-1])
        self.assertIn("시간 초과", logs.output[-1])
        self.assertIn("제목", logs.output[-1])
        self.assertIn("시도 1/1", logs.output[-1])

    async def test_tries_both_backup_models_in_order(self):
        primary = "primary-model"
        backups = ("backup-one", "backup-two")
        with (
            self.assertLogs(summarizer.logger, level="INFO") as logs,
            patch.object(summarizer.Config, "GEMINI_MODEL", primary),
            patch.object(summarizer.Config, "GEMINI_FALLBACK_MODELS", backups, create=True),
        ):
            result, attempts, _ = await self.run_request(
                503, TimeoutError(), 503, 200,
                expected_models=(primary, primary, *backups),
            )

        self.assertEqual(attempts, 4)
        self.assertEqual(result["score"], 90)
        self.assertIn("분석 성공", logs.output[-1])
        self.assertIn("backup-two", logs.output[-1])

    async def test_does_not_retry_invalid_credentials(self):
        result, attempts, _ = await self.run_request(403)
        self.assertEqual(attempts, 1)
        self.assertIsNone(result)

    async def test_stops_when_the_total_timeout_expires(self):
        with (
            self.assertLogs(summarizer.logger, level="WARNING") as logs,
            patch.object(summarizer, "_TOTAL_TIMEOUT", 0, create=True),
        ):
            result, _, _ = await self.run_request(200, yield_response=True)
        self.assertIsNone(result)
        self.assertIn("전체", logs.output[-1])
        self.assertIn("시간 초과", logs.output[-1])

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

    async def run_request(
        self, *statuses, content="본문", expected_models=None, yield_response=False,
    ):
        responses = []
        for status in statuses:
            if isinstance(status, Exception):
                responses.append(status)
                continue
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
            if yield_response:
                response.json = partial(asyncio.sleep, 0)
            responses.append(context)

        session = MagicMock()
        session.post.side_effect = responses
        session_context = MagicMock()
        session_context.__aenter__.return_value = session
        with (
            patch.object(summarizer.Config, "GEMINI_API_KEY", "test-key"),
            patch.object(summarizer.aiohttp, "ClientSession", return_value=session_context),
            patch.object(summarizer, "sleep", AsyncMock()) as wait,
        ):
            result = await summarizer.summarize("제목", content)
        if expected_models:
            urls = [call.args[0] for call in session.post.call_args_list]
            self.assertEqual(urls, [
                summarizer._ENDPOINT.format(model=model) for model in expected_models
            ])
            wait.assert_awaited_once()
            self.assertGreater(wait.await_args.args[0], 0)
        return result, session.post.call_count, session.post.call_args.kwargs["json"]
