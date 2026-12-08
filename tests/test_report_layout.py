import unittest

from utils.embed_builder import (
    leaderboard_embed,
    monthly_report_embed,
    new_post_embed,
    weekly_report_embed,
)


class ReportLayoutTests(unittest.TestCase):
    def setUp(self):
        self.members = [
            {"discord_id": "1", "discord_name": "정원", "post_count": 1},
            {"discord_id": "2", "discord_name": "은지", "post_count": 0},
        ]
        self.best_post = {
            "title": "[iOS] AsyncImage 개선기",
            "link": "https://example.com/async-image",
            "tags": "iOS,Swift,성능최적화",
            "recommendation_reason": (
                "병목을 분석하고 개선 전후 시간을 수치로 검증한 점이 돋보였어요."
            ),
        }

    def test_weekly_report_groups_status_and_orders_ties_by_streak(self):
        counts = [
            ("동우", 4), ("은지", 3), ("준기", 2), ("정원", 2),
            ("동안", 1), ("현희", 0), ("예진", 0),
        ]
        members = [
            {"discord_id": str(i), "discord_name": name, "post_count": count}
            for i, (name, count) in enumerate(counts, 1)
        ]
        members[-2].update(weekly_penalty=5000, total_penalty=30000)
        members[-1].update(weekly_penalty=5000, total_penalty=5000)
        embed = weekly_report_embed(
            "2026-11-23 09:00:00",
            "2026-11-30 08:59:59",
            members,
            best_post=self.best_post,
            streaks={"1": 4, "2": 1, "3": 3, "4": 6, "5": 1},
        )
        self.assertEqual(
            embed.description,
            "**이번 주 작성 현황**\n"
            "🥇 **동우** — **4편** · 4주 연속\n"
            "🥈 **은지** — **3편**\n"
            "🥉 **정원** — **2편** · 6주 연속\n"
            "🥉 **준기** — **2편** · 3주 연속\n"
            "**동안** — **1편**\n\n"
            "**미작성**\n"
            "💰 현희 — **0편(벌금 5000원)** · 총 30,000원\n"
            "💰 예진 — **0편(벌금 5000원)** · 총 5,000원\n\n"
            "**티나가 뽑은 이번 주의 글**\n"
            "🏆 [\\[iOS\\] AsyncImage 개선기](https://example.com/async-image)\n"
            "병목을 분석하고 개선 전후 시간을 수치로 검증한 점이 돋보였어요.",
        )

    def test_weekly_report_skips_rank_after_tie_and_shows_paused_non_writers(self):
        members = [
            {"discord_id": "1", "discord_name": "정원", "post_count": 3},
            {"discord_id": "2", "discord_name": "은지", "post_count": 3},
            {"discord_id": "3", "discord_name": "동우", "post_count": 2},
            {"discord_id": "4", "discord_name": "예진", "post_count": 0},
        ]
        embed = weekly_report_embed(
            "2026-11-23 09:00:00",
            "2026-11-30 08:59:59",
            members,
            is_paused=True,
        )
        self.assertEqual(
            embed.description,
            "**이번 주 작성 현황**\n"
            "🥇 **정원** — **3편**\n🥇 **은지** — **3편**\n🥉 **동우** — **2편**\n\n"
            "**미작성**\n예진 — **0편**\n\n"
            "**벌금 정지**\n이번 주는 벌금이 정지되었어요.",
        )

    def test_leaderboard_shows_start_date_and_shared_total_ranks(self):
        total_entries = [
            {"discord_name": "은지", "post_count": 18},
            {"discord_name": "정원", "post_count": 18},
            {"discord_name": "동우", "post_count": 15},
            {"discord_name": "예진", "post_count": 12},
        ]
        embed = leaderboard_embed(
            total_entries[:1], [{"discord_name": "정원", "best": 4}],
            total_entries=total_entries, start_date="2026-05-11",
        )

        fields = {field.name: field.value for field in embed.fields}
        self.assertEqual(
            embed.description,
            "우리 서버의 자랑스러운 기록들이에요. 다들 대단해요!\n\n"
            "🏆 **누적 작성 편수** · 2026-05-11부터\n"
            "🥇 **은지**, **정원** — **18편**\n🥉 **동우** — **15편**",
        )
        self.assertIn("🏆 한 주 최다 작성", fields)
        self.assertIn("🏆 최장 연속 스트릭", fields)

    def test_leaderboard_without_configured_start_shows_oldest_counted_post_date(self):
        total_entries = [
            {"discord_name": "은지", "post_count": 18, "first_published_at": "2026-06-01 12:00:00"},
            {"discord_name": "정원", "post_count": 12, "first_published_at": "2026-05-11 09:00:00"},
        ]
        embed = leaderboard_embed([], total_entries=total_entries)

        self.assertIn("🏆 **누적 작성 편수** · 2026-05-11부터\n", embed.description)

    def test_monthly_report_shows_legacy_best_post_without_tags(self):
        legacy = dict(self.best_post, recommendation_reason=None)
        embed = monthly_report_embed(2026, 11, self.members, best_post=legacy)
        best = next(field for field in embed.fields if "티나가 뽑은" in field.name)

        self.assertEqual(
            best.value,
            "[\\[iOS\\] AsyncImage 개선기](https://example.com/async-image)",
        )
        self.assertNotIn("#iOS", best.value)

    def test_monthly_ranking_uses_only_medal_icons(self):
        counts = [
            ("정원", 6), ("은지", 5), ("이동우", 5),
            ("허준기", 4), ("김예진", 2), ("임현희", 0),
        ]
        members = [
            {"discord_id": str(i), "discord_name": name, "post_count": count}
            for i, (name, count) in enumerate(counts)
        ]
        ranking = monthly_report_embed(2026, 11, members).fields[0].value
        self.assertEqual(
            ranking,
            "🥇 **정원** — **6편**\n"
            "🥈 **은지**, **이동우** — **5편**\n"
            "**허준기** — **4편**\n"
            "**김예진** — **2편**\n"
            "**임현희** — **0편**",
        )

    def test_recommendation_encodes_parentheses_in_url_and_handles_empty_title(self):
        best_post = {
            "title": "",
            "link": "https://example.com/posts/a(b)",
            "recommendation_reason": "재현 절차가 구체적이에요.",
        }
        embed = monthly_report_embed(2026, 11, self.members, best_post=best_post)
        best = next(field for field in embed.fields if "티나가 뽑은" in field.name)

        self.assertEqual(
            best.value,
            "[제목 없음](https://example.com/posts/a%28b%29)\n"
            "재현 절차가 구체적이에요.",
        )

    def test_overlong_recommendation_link_falls_back_to_valid_plain_text(self):
        best_post = {
            "title": "긴 링크 글",
            "link": f"https://example.com/{'a' * 1100}",
            "recommendation_reason": "검증 과정이 명확해요.",
        }
        embed = monthly_report_embed(2026, 11, self.members, best_post=best_post)
        best = next(field for field in embed.fields if "티나가 뽑은" in field.name)

        self.assertLessEqual(len(best.value), 1024)
        self.assertEqual(best.value, "긴 링크 글\n검증 과정이 명확해요.")
        self.assertNotIn("](", best.value)

    def test_new_post_uses_linked_embed_title_without_redundant_title_field(self):
        embed = new_post_embed(
            "은지",
            "[iOS] AsyncImage 개선기",
            "https://example.com/async-image",
            "2026-11-29 15:29:08",
            summary="이미지 표시 시간을 단축했습니다.",
            tags=["iOS", "Swift"],
        )

        self.assertEqual(embed.title, "[iOS] AsyncImage 개선기")
        self.assertEqual(embed.url, "https://example.com/async-image")
        self.assertIsNone(embed.description)
        self.assertNotIn("제목", [field.name for field in embed.fields])
        self.assertEqual(
            [field.name for field in embed.fields[:3]],
            ["작성자", "발행일", "내용"],
        )
        self.assertEqual(embed.fields[-1].value, "이미지 표시 시간을 단축했습니다.\n**#iOS #Swift**")


if __name__ == "__main__":
    unittest.main()
