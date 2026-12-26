import asyncio
import json
import unittest
from decimal import Decimal
from functools import partial
from unittest.mock import AsyncMock, MagicMock, patch

from utils import summarizer


SCORE_BREAKDOWN = {
    "technical_accuracy": 28.2,
    "analysis_and_reasoning": 17.1,
    "verifiability": 17.2,
}
READABILITY_DETAILS = {
    "intro": {"points": 91, "reason": "첫 문장에서 비교할 지표를 밝힘."},
    "flow": {"points": 92, "reason": "동작 원리에서 구체적인 예시로 이어짐."},
    "interpretation": {"points": 95, "reason": "계산 예시로 지표의 의미를 풀어 줌."},
}
ESSAY_BREAKDOWN = {
    "specificity_and_honesty": 25.4,
    "depth_of_reflection": 16.3,
    "takeaway_and_next_action": 13.2,
}
MODEL_RESPONSE = {
    "post_type": "technical",
    "reader_path": {
        "pattern": "continuous",
        "thread": "동작 원리로 실제 결과 차이를 설명함.",
        "interruption": "없음",
        "late_link": "후반 측정 결과로 앞에서 설명한 가설을 확인함.",
    },
    "summary": "요약",
    "tags": ["파이썬"],
    "verification_reason": "같은 입력과 반복 횟수에서 측정한 결과를 제시했어요.",
    "score_breakdown": SCORE_BREAKDOWN,
    "readability_details": READABILITY_DETAILS,
    "recommendation_reason": "같은 조건에서 처리 시간을 비교했어요.",
}


class SummaryRetryTests(unittest.IsolatedAsyncioTestCase):
    async def test_retries_transient_http_error(self):
        with self.assertLogs(summarizer.logger, level="INFO") as logs:
            result, attempts, _ = await self.run_request(503, 200)
        self.assertEqual(attempts, 2)
        self.assertEqual(result, {
            **{key: value for key, value in MODEL_RESPONSE.items() if key not in ("post_type", "reader_path")},
            "score": Decimal("90.3"),
            "score_breakdown": {**SCORE_BREAKDOWN, "readability_and_structure": 27.8},
            "readability_details": {
                name: {"score": item["points"] / 10, "reason": item["reason"]}
                for name, item in READABILITY_DETAILS.items()
            },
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
        self.assertEqual(result["score"], Decimal("90.3"))
        self.assertIn("분석 성공", logs.output[-1])
        self.assertIn("backup-two", logs.output[-1])

    async def test_rate_limit_uses_backup_models_before_reporting_failure(self):
        primary = summarizer.Config.GEMINI_MODEL
        backups = summarizer.Config.GEMINI_FALLBACK_MODELS
        with self.assertLogs(summarizer.logger, level="INFO") as logs:
            result, attempts, _ = await self.run_request(
                429, 429, 429, 200,
                expected_models=(primary, primary, *backups),
            )

        self.assertEqual(attempts, 4)
        self.assertEqual(result["summary"], MODEL_RESPONSE["summary"])
        self.assertIn("분석 성공", logs.output[-1])
        self.assertIn(backups[-1], logs.output[-1])

    async def test_final_rate_limit_raises_after_all_attempts(self):
        for statuses in ((429, 429, 429, 429), (503, 503, 503, 429)):
            with (
                self.subTest(statuses=statuses),
                self.assertLogs(summarizer.logger, level="WARNING") as logs,
                self.assertRaises(summarizer.GeminiRateLimitExceeded),
            ):
                await self.run_request(*statuses)

            self.assertEqual(len(logs.output), 4)
            self.assertIn("최종 실패", logs.output[-1])
            self.assertIn("HTTP 429", logs.output[-1])
            self.assertIn(summarizer.Config.GEMINI_FALLBACK_MODELS[-1], logs.output[-1])

    async def test_earlier_rate_limit_does_not_hide_a_final_server_error(self):
        with self.assertLogs(summarizer.logger, level="WARNING") as logs:
            result, attempts, _ = await self.run_request(429, 429, 429, 503)
        self.assertEqual(attempts, 4)
        self.assertIsNone(result)
        self.assertIn("HTTP 503", logs.output[-1])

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
        self.assertIn("verification_reason", schema["required"])
        self.assertIn("score_breakdown", schema["required"])
        self.assertIn("readability_details", schema["required"])
        self.assertIn("reader_path", schema["required"])
        self.assertNotIn("score", schema["properties"])
        property_order = schema.get("propertyOrdering", list(schema["properties"]))
        self.assertLess(property_order.index("reader_path"), property_order.index("readability_details"))
        path_schema = schema["properties"]["reader_path"]
        self.assertEqual(set(path_schema["required"]), {"pattern", "thread", "interruption", "late_link"})
        self.assertEqual(set(path_schema["properties"]["pattern"]["enum"]), {"reference", "mixed", "continuous"})
        self.assertEqual(path_schema["properties"]["late_link"], {"type": "string"})
        self.assertEqual(property_order[0], "post_type")
        self.assertIn("post_type", schema["required"])
        self.assertEqual(schema["properties"]["post_type"]["enum"], ["technical", "essay"])
        self.assertEqual(schema["properties"]["score_breakdown"], {"anyOf": [
            {
                "type": "object",
                "properties": {
                    name: {"type": "number", "minimum": 0, "maximum": limit}
                    for name, limit in zip(breakdown, (30, 20, 20))
                },
                "required": list(breakdown),
            }
            for breakdown in (SCORE_BREAKDOWN, ESSAY_BREAKDOWN)
        ]})
        details_schema = schema["properties"]["readability_details"]
        self.assertEqual(set(details_schema["required"]), set(READABILITY_DETAILS))
        for category in READABILITY_DETAILS:
            item_schema = details_schema["properties"][category]
            self.assertEqual(set(item_schema["required"]), {"points", "reason"})
            self.assertEqual(item_schema["properties"]["points"], {
                "type": "integer", "minimum": 0, "maximum": 100,
            })
            self.assertEqual(item_schema["properties"]["reason"]["type"], "string")

    def test_essay_is_scored_with_its_own_criteria_on_the_same_scale(self):
        result = summarizer._parse_result(json.dumps({
            **MODEL_RESPONSE, "post_type": "essay", "score_breakdown": ESSAY_BREAKDOWN,
        }))
        self.assertEqual(result["score"], Decimal("82.7"))
        self.assertEqual(result["score_breakdown"], {**ESSAY_BREAKDOWN, "readability_and_structure": 27.8})
        for limits in summarizer._SCORE_LIMITS.values():
            self.assertEqual(sum(limits.values()), 70)

    def test_score_is_dropped_when_criteria_do_not_match_the_post_type(self):
        for post_type, breakdown in (
            ("essay", SCORE_BREAKDOWN), ("technical", ESSAY_BREAKDOWN),
            ("unknown", SCORE_BREAKDOWN), (None, SCORE_BREAKDOWN), ([], SCORE_BREAKDOWN),
        ):
            with self.subTest(post_type=post_type), self.assertLogs(summarizer.logger, level="WARNING"):
                result = summarizer._parse_result(json.dumps({
                    **MODEL_RESPONSE, "post_type": post_type, "score_breakdown": breakdown,
                }))
                self.assertEqual(result["summary"], MODEL_RESPONSE["summary"])
                self.assertIsNone(result["score"])

    def test_empty_recommendation_reason_does_not_discard_the_analysis(self):
        result = summarizer._parse_result(
            json.dumps({**MODEL_RESPONSE, "recommendation_reason": ""})
        )
        self.assertEqual(result["score"], Decimal("90.3"))
        self.assertIsNone(result["recommendation_reason"])

    def test_rounds_each_category_to_one_decimal_before_summing(self):
        result = summarizer._parse_result(json.dumps({
            **MODEL_RESPONSE,
            "score": 100,
            "score_breakdown": {
                "technical_accuracy": 26.25,
                "analysis_and_reasoning": 16.75,
                "verifiability": 14.74,
                "readability_and_structure": 30,
            },
            "readability_details": {
                "intro": {**READABILITY_DETAILS["intro"], "points": 73},
                "flow": {**READABILITY_DETAILS["flow"], "points": 76},
                "interpretation": {**READABILITY_DETAILS["interpretation"], "points": 71},
            },
        }))

        self.assertIsInstance(result["score"], Decimal)
        self.assertEqual(result["score"], Decimal("79.8"))
        self.assertEqual(result["score_breakdown"], {
            "technical_accuracy": 26.3,
            "analysis_and_reasoning": 16.8,
            "verifiability": 14.7,
            "readability_and_structure": 22.0,
        })
        self.assertEqual(result["readability_details"], {
            "intro": {"score": 7.3, "reason": READABILITY_DETAILS["intro"]["reason"]},
            "flow": {"score": 7.6, "reason": READABILITY_DETAILS["flow"]["reason"]},
            "interpretation": {"score": 7.1, "reason": READABILITY_DETAILS["interpretation"]["reason"]},
        })

    def test_caps_flow_by_reading_pattern_and_late_link(self):
        for pattern, late_link, expected_flow, expected_total in (
            ("reference", "앞 단계의 이유를 후반에서 설명함.", 6.4, "87.5"),
            ("mixed", "앞 단계의 이유를 후반에서 설명함.", 7.7, "88.8"),
            ("continuous", "  ", 7.7, "88.8"),
        ):
            with self.subTest(pattern=pattern, late_link=late_link):
                result = summarizer._parse_result(json.dumps({
                    **MODEL_RESPONSE,
                    "reader_path": {**MODEL_RESPONSE["reader_path"], "pattern": pattern, "late_link": late_link},
                }))
                self.assertEqual(result["readability_details"]["flow"]["score"], expected_flow)
                self.assertEqual(result["score"], Decimal(expected_total))

    def test_missing_or_invalid_categories_keep_summary_without_a_score(self):
        for fields in (
            {"score": 90},
            {"score_breakdown": {"technical_accuracy": 28.2}},
            {"score_breakdown": {**SCORE_BREAKDOWN, "verifiability": 20.1}},
            {"score_breakdown": {**SCORE_BREAKDOWN, "analysis_and_reasoning": True}},
        ):
            with self.subTest(fields=fields):
                response = {**MODEL_RESPONSE, "score_breakdown": None, **fields}
                with self.assertLogs(summarizer.logger, level="WARNING"):
                    result = summarizer._parse_result(json.dumps(response))
                self.assertEqual(result["summary"], MODEL_RESPONSE["summary"])
                self.assertIsNone(result["score"])
                self.assertIsNone(result["score_breakdown"])

    def test_missing_or_invalid_readability_keeps_summary_without_a_score(self):
        missing_readability = MODEL_RESPONSE.copy()
        del missing_readability["readability_details"]
        for response in (
            missing_readability,
            {**MODEL_RESPONSE, "readability_details": {"intro": READABILITY_DETAILS["intro"]}},
            {**MODEL_RESPONSE, "readability_details": {
                **READABILITY_DETAILS, "flow": {"points": 101, "reason": "전환을 설명함."},
            }},
            {**MODEL_RESPONSE, "readability_details": {
                **READABILITY_DETAILS, "intro": {"points": 71, "reason": "  "},
            }},
            {**MODEL_RESPONSE, "readability_details": {
                **READABILITY_DETAILS, "interpretation": {"points": True, "reason": "본문 예시를 설명함."},
            }},
            {**MODEL_RESPONSE, "readability_details": {
                **READABILITY_DETAILS, "flow": {"points": 75.5, "reason": "앞뒤 문단이 연결됨."},
            }},
            {**MODEL_RESPONSE, "readability_details": {
                **READABILITY_DETAILS, "intro": {"points": -1, "reason": "핵심을 초반에 설명함."},
            }},
        ):
            with self.subTest(response=response), self.assertLogs(summarizer.logger, level="WARNING"):
                result = summarizer._parse_result(json.dumps(response))
                self.assertEqual(result["summary"], MODEL_RESPONSE["summary"])
                self.assertIsNone(result["score"])
                self.assertIsNone(result["score_breakdown"])
                self.assertIsNone(result["readability_details"])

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
                    "text": json.dumps(MODEL_RESPONSE),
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
