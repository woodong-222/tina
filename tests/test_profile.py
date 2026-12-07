import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from cogs.commands import Commands
from utils.embed_builder import post_list_embed, profile_embed


class ProfileTests(unittest.IsolatedAsyncioTestCase):
    def test_command_options(self):
        commands = {command.name: command for command in Commands(None).get_app_commands()}
        self.assertEqual(commands["통계"].parameters, [])
        self.assertEqual(commands["스트릭"].parameters, [])
        self.assertTrue(commands["프로필"].parameters[0].required)
        self.assertEqual(commands["조회"].parameters, [])

    def test_empty_profile_without_a_start_date(self):
        embed = profile_embed(
            "이동우", [{"platform": "tistory", "blog_url": "https://example.tistory.com"}],
            week_count=0, month_count=0, records={"total_count": 0, "start_date": "", "latest_post": None},
            total_penalty=0, current=0, best=0, grid=[False] * 12,
        )
        fields = {field.name: field.value for field in embed.fields}
        self.assertTrue(fields["작성 기록"].endswith("- 총 누적 **0편**"))
        self.assertEqual(fields["현재 미납 벌금"], "없음")
        self.assertEqual(fields["최근 글"], "아직 작성한 글이 없어요.")

    def test_weekly_post_list_shows_empty_week(self):
        embed = post_list_embed("이동우", "2026-12-07 09:00:00", "2026-12-14 08:59:59", [])
        self.assertEqual(embed.description, "12월 7일 ~ 12월 14일 · **0편**\n\n이번 주 작성한 글이 없어요.")

    async def test_status_keeps_the_server_weekly_totals(self):
        cog = Commands(None)
        command = next(command for command in cog.get_app_commands() if command.name == "조회")
        interaction = SimpleNamespace(
            guild_id=10,
            guild=SimpleNamespace(get_member=lambda _: None),
            response=SimpleNamespace(defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        members = [
            {"id": 1, "discord_id": "20", "discord_name": "이동우"},
            {"id": 2, "discord_id": "20", "discord_name": "이동우"},
        ]
        with (
            patch("cogs.commands.db.get_all_members", return_value=members),
            patch("cogs.commands.db.get_reset_time", return_value=(2, 10, 30)),
            patch("cogs.commands.db.get_post_count_in_range", side_effect=[1, 2]),
        ):
            await command.callback(cog, interaction)

        embed = interaction.followup.send.await_args.kwargs["embed"]
        self.assertIn("이번 주 현황", embed.title)
        self.assertIn("**이동우** — **3편**", embed.fields[0].value)

    async def test_unregistered_user_gets_a_private_error(self):
        cog = Commands(None)
        interaction = SimpleNamespace(
            guild_id=10,
            response=SimpleNamespace(defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        with patch("cogs.commands.db.get_members_by_discord_id", return_value=[]):
            await cog.profile.callback(cog, interaction, SimpleNamespace(id=20, display_name="이동우"))

        self.assertTrue(interaction.followup.send.await_args.kwargs["ephemeral"])

    async def test_profile_combines_registered_blogs_and_formats_recent_post_date(self):
        cog = Commands(None)
        interaction = SimpleNamespace(
            guild_id=10,
            response=SimpleNamespace(defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        user = SimpleNamespace(id=20, display_name="이동우")
        members = [
            {"id": 1, "platform": "tistory", "blog_url": "https://example.tistory.com"},
            {"id": 2, "platform": "velog", "blog_url": "https://velog.io/@example"},
        ]
        records = {
            "total_count": 16,
            "start_date": "2026-05-11",
            "latest_post": {
                "title": "최근 글 [예시]", "link": "https://example.tistory.com/1",
                "published_at": "2026-12-07 13:00:00",
            },
        }
        with (
            patch("cogs.commands.get_week_range", return_value=("2026-12-07 09:00:00", "2026-12-14 08:59:59")),
            patch("cogs.commands.get_month_range", return_value=("2026-12-01 00:00:00", "2026-12-31 23:59:59")),
            patch("cogs.commands.db.get_members_by_discord_id", return_value=members),
            patch("cogs.commands.db.get_reset_time", return_value=(0, 9, 0)),
            patch("cogs.commands.db.get_setting", return_value="2026-05-11"),
            patch("cogs.commands.db.get_profile_post_records", return_value=records) as get_records,
            patch("cogs.commands.db.get_post_count_in_range", side_effect=[1, 2, 0, 1]),
            patch("cogs.commands.db.get_total_penalty", side_effect=[5000, 0]),
            patch("cogs.commands.db.get_posts_in_range", side_effect=[[], [records["latest_post"]]]),
            patch("cogs.commands.db.get_streak", return_value={"current": 5, "best": 8}),
        ):
            await cog.profile.callback(cog, interaction, user)

        get_records.assert_awaited_once_with("10", "20", "2026-05-11")
        embed = interaction.followup.send.await_args.kwargs["embed"]
        fields = {field.name: field.value for field in embed.fields}
        self.assertEqual(embed.title, "이동우님의 프로필")
        self.assertIn("[티스토리](https://example.tistory.com)", embed.description)
        self.assertIn("[벨로그](https://velog.io/@example)", embed.description)
        self.assertEqual(fields["작성 기록"], "- 이번 주 **1편**\n- 이번 달 **3편**\n- 총 누적 **16편**(5월 11일부터)")
        self.assertEqual(fields["현재 미납 벌금"], "**5,000원**")
        self.assertEqual(fields["연속 작성"], "현재 **5주 연속** · 최장 **8주 연속**\n" + "⬜ " * 11 + "🟩")
        self.assertIn(r"[최근 글 \[예시\]](https://example.tistory.com/1) · 12월 7일", fields["최근 글"])

        view = interaction.followup.send.await_args.kwargs["view"]
        button = view.children[0]
        self.assertEqual(button.label, "이번 주 글 보기")
        click = SimpleNamespace(
            guild_id=10,
            user=SimpleNamespace(id=30),
            response=SimpleNamespace(defer=AsyncMock()),
            edit_original_response=AsyncMock(),
        )
        older_post = {
            "title": "이전 글", "link": "https://velog.io/@example/older",
            "published_at": "2026-12-07 10:00:00",
        }
        week_start, week_end = "2026-12-07 09:00:00", "2026-12-14 08:59:59"
        with (
            patch("utils.components.db.get_members_by_discord_id", return_value=members) as get_members,
            patch("utils.components.db.get_reset_time", return_value=(0, 9, 0)),
            patch("utils.components.get_week_range", return_value=(week_start, week_end)) as get_range,
            patch("utils.components.db.get_posts_in_range", side_effect=[[older_post], [records["latest_post"]]]) as get_posts,
        ):
            await button.callback(click)

        click.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
        get_members.assert_awaited_once_with("10", "20")
        get_range.assert_called_once_with(reset_weekday=0, reset_hour=9, reset_minute=0)
        self.assertEqual([call.args for call in get_posts.await_args_list], [(1, week_start, week_end), (2, week_start, week_end)])
        posts_embed = click.edit_original_response.await_args.kwargs["embed"]
        self.assertEqual(posts_embed.title, "이동우님의 이번 주 글")
        self.assertIn("**2편**", posts_embed.description)
        self.assertIn(r"[최근 글 \[예시\]](https://example.tistory.com/1) · 12월 7일", posts_embed.description)
        self.assertLess(posts_embed.description.index("최근 글"), posts_embed.description.index("이전 글"))

        await view.on_timeout()
        self.assertTrue(button.disabled)
        view.message.edit.assert_awaited_once_with(view=view)
