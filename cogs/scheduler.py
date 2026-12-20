import logging
import discord
from discord.ext import commands, tasks
from datetime import datetime, time, timedelta
import aiohttp
import xml.etree.ElementTree as ET
import re

import database as db
from utils.time_utils import get_week_range, get_last_week_range, get_last_month_range, get_kst_now, KST
from utils.embed_builder import weekly_report_embed, remind_dm_embed, missed_post_embed, monthly_report_embed
from utils.blog_utils import parse_published_at_from_html, _IGNORE_PATTERNS

logger = logging.getLogger(__name__)

SCAN_TIME = time(hour=0, minute=0, tzinfo=KST)  # 매일 자정 스캔

# 마지막으로 실행한 일정 시각을 서버 설정에 저장하는 키
SCHEDULE_FORMAT = "%Y-%m-%d %H:%M:%S"
WEEKLY_REPORT_KEY = "last_weekly_report_at"
REMIND_KEY = "last_remind_at"
MONTHLY_REPORT_KEY = "last_monthly_report_at"
SCHEDULE_KEYS = (WEEKLY_REPORT_KEY, REMIND_KEY, MONTHLY_REPORT_KEY)


def latest_daily(now: datetime, hour: int, minute: int) -> datetime:
    """now 이전(포함) 가장 최근의 hour:minute."""
    moment = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return moment if moment <= now else moment - timedelta(days=1)


def latest_weekly(now: datetime, weekday: int, hour: int, minute: int) -> datetime:
    """now 이전(포함) 가장 최근의 weekday hour:minute."""
    moment = latest_daily(now, hour, minute)
    return moment - timedelta(days=(moment.weekday() - weekday) % 7)


class Scheduler(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._retry_moments: dict[str, datetime] = {}

    @commands.Cog.listener()
    async def on_ready(self):
        if not self.main_scheduler.is_running():
            self.main_scheduler.start()
            logger.info("메인 스케줄러 루프 시작 (1분 단위 체크)")

        if not self.daily_sitemap_scan.is_running():
            self.daily_sitemap_scan.start()
            logger.info("일일 누락 방지 스캔 스케줄러 시작 (매일 %s)", SCAN_TIME)

    def cog_unload(self):
        self.main_scheduler.cancel()
        self.daily_sitemap_scan.cancel()

    async def _resolve_channel(self, guild_id: str) -> discord.TextChannel | None:
        """알림 채널 반환. 설정된 채널이 없거나 삭제됐으면 position 순 첫 번째 채널로 폴백."""
        guild = self.bot.get_guild(int(guild_id))
        if not guild:
            return None

        channel_id = await db.get_setting("notification_channel_id", guild_id=guild_id)
        if channel_id:
            channel = self.bot.get_channel(int(channel_id))
            if not channel:
                try:
                    channel = await self.bot.fetch_channel(int(channel_id))
                except discord.NotFound:
                    logger.warning("알림 채널이 삭제됨 - 폴백 채널 탐색 [Guild: %s]", guild_id)
                    channel = None
                except Exception as e:
                    logger.warning("알림 채널 접근 실패 - 폴백 채널 탐색 [Guild: %s]: %s", guild_id, e)
                    channel = None
            if channel:
                return channel

        fallback = next(
            (c for c in guild.text_channels if c.permissions_for(guild.me).send_messages),
            None,
        )
        if fallback:
            logger.info("폴백 채널로 알림 발송 [Guild: %s, Channel: #%s]", guild_id, fallback.name)
        else:
            logger.error("알림 발송 가능한 채널 없음 [Guild: %s]", guild_id)
        return fallback

    async def _claim(self, guild_id: str, key: str, moment: datetime, now: datetime) -> bool:
        """예정 시각(moment)의 작업을 한 번만 실행하도록 선점. 봇이 꺼져 있던 동안 놓친 일정도 잡는다."""
        marker = moment.strftime(SCHEDULE_FORMAT)
        if not await db.get_setting(key, guild_id=guild_id) and now - moment >= timedelta(minutes=1):
            # 기록이 없는 첫 실행에서는 이미 지난 일정을 다시 보내지 않는다.
            await db.set_setting(guild_id, key, marker)
            return False
        return await db.claim_setting(guild_id, key, marker)

    @tasks.loop(minutes=1)
    async def main_scheduler(self):
        """각 서버의 설정 시각에 요약 재시도와 예정된 리포트·리마인드를 실행. 놓친 일정은 다음 확인 때 실행."""
        now = get_kst_now()
        guild_ids = await db.get_all_guild_ids()

        for guild_id in guild_ids:
            try:
                r_day, r_hour, r_min = await db.get_reset_time(guild_id)

                rss_monitor = self.bot.get_cog("RSSMonitor")
                retry_at = latest_daily(now, r_hour, r_min)
                if rss_monitor is not None and self._retry_moments.get(guild_id) != retry_at:
                    self._retry_moments[guild_id] = retry_at
                    rss_monitor.schedule_summary_retry(guild_id, retry_at)

                # 1. 주간 리포트 (다음 초기화 전까지 놓친 리포트를 보낸다)
                report_at = latest_weekly(now, r_day, r_hour, r_min)
                if await self._claim(guild_id, WEEKLY_REPORT_KEY, report_at, now):
                    logger.info("주간 리포트 발송 조건 충족 [Guild: %s]", guild_id)
                    await self._send_weekly_report(guild_id, r_day, r_hour, r_min)

                # 2. 마감 리마인드 (초기화 24시간 전, 마감 전까지만)
                remind_at = latest_weekly(now, (r_day - 1) % 7, r_hour, r_min)
                if now < remind_at + timedelta(days=1) and await self._claim(guild_id, REMIND_KEY, remind_at, now):
                    logger.info("마감 리마인드 발송 조건 충족 [Guild: %s]", guild_id)
                    await self._send_remind(guild_id, r_day, r_hour, r_min)

                # 3. 월간 리포트 (매달 1일 초기화 시간, 그 달 안에서만)
                monthly_at = now.replace(day=1, hour=r_hour, minute=r_min, second=0, microsecond=0)
                if monthly_at <= now and await self._claim(guild_id, MONTHLY_REPORT_KEY, monthly_at, now):
                    logger.info("월간 리포트 발송 조건 충족 [Guild: %s]", guild_id)
                    await self._send_monthly_report(guild_id, now)

            except Exception as e:
                logger.error("메인 스케줄러 오류 [Guild: %s]: %s", guild_id, e)

    async def _get_report_best_post(self, guild_id: str, start: str, end: str) -> dict | None:
        rss_monitor = self.bot.get_cog("RSSMonitor")
        if rss_monitor is not None:
            await rss_monitor.wait_for_summaries(guild_id, start, end)
        return await db.get_top_scored_post(guild_id, start, end)

    async def _send_weekly_report(self, guild_id: str, r_day: int, r_hour: int, r_min: int):
        channel = await self._resolve_channel(guild_id)
        if not channel:
            return

        week_start, week_end = get_last_week_range(reset_weekday=r_day, reset_hour=r_hour, reset_minute=r_min)
        members = await db.get_all_members(guild_id)

        # 시작일 이전에 완전히 끝난 주는 벌금/스트릭 집계 대상이 아니다(미설정이면 게이트 없음).
        before_start = False
        start_date_str = await db.get_setting("start_date", default="", guild_id=guild_id)
        if start_date_str:
            try:
                start_dt = datetime.strptime(start_date_str, "%Y-%m-%d")
                week_end_dt = datetime.strptime(week_end, "%Y-%m-%d %H:%M:%S")
                before_start = week_end_dt < start_dt
            except Exception:
                before_start = False

        penalty_amount_str = await db.get_setting("penalty_amount", default="5000", guild_id=guild_id)
        penalty_amount = int(penalty_amount_str)

        is_paused = await db.get_setting("penalty_paused", default="0", guild_id=guild_id) == "1"

        if not is_paused:
            paused_until_str = await db.get_setting("penalty_paused_until", default="", guild_id=guild_id)
            if paused_until_str:
                try:
                    paused_until = datetime.strptime(paused_until_str, "%Y-%m-%d %H:%M:%S").replace(tzinfo=KST)
                    if get_kst_now() <= paused_until:
                        is_paused = True
                    else:
                        await db.set_setting(guild_id, "penalty_paused_until", "")
                except Exception:
                    pass

        # discord_id별로 포스팅 집계 (멀티 플랫폼 합산)
        guild = self.bot.get_guild(int(guild_id))
        stats_by_discord = {}
        for member in members:
            did = member["discord_id"]
            posts = await db.get_posts_in_range(member["id"], week_start, week_end)
            if did not in stats_by_discord:
                gm = guild.get_member(int(did)) if guild else None
                stats_by_discord[did] = {
                    "discord_id": did,
                    "discord_name": gm.display_name if gm else member["discord_name"],
                    "member_ids": [],
                    "posts": [],
                    "post_count": 0,
                }
            stats_by_discord[did]["member_ids"].append(member["id"])
            stats_by_discord[did]["posts"].extend(posts)
            stats_by_discord[did]["post_count"] += len(posts)

        member_stats = list(stats_by_discord.values())

        non_writers = [stat for stat in member_stats if stat["post_count"] == 0]
        if non_writers and not is_paused and not before_start:
            # 벌금은 Discord 계정별로 부과하고, 실제 기록의 미납액을 리포트에 사용한다.
            for stat in non_writers:
                for member_id in stat["member_ids"]:
                    if await db.is_penalty_exists(member_id, week_start):
                        break
                else:
                    if await db.add_penalty(stat["member_ids"][0], week_start, week_end, penalty_amount):
                        logger.info("벌금 부과: %s (%s원)", stat["discord_name"], penalty_amount)

            penalty_totals = await db.get_weekly_penalty_totals(guild_id, week_start)
            for stat in non_writers:
                stat.update(penalty_totals.get(stat["discord_id"], {}))

        # 스트릭 갱신. 이번 주 이미 처리됐으면 재증가 안 함(idempotent).
        # 연속은 직전 주(정확히 1주 전)에 갱신됐을 때만 이어지고, 공백이 있으면 새로 시작.
        prev_week_start = (
            datetime.strptime(week_start, "%Y-%m-%d %H:%M:%S") - timedelta(days=7)
        ).strftime("%Y-%m-%d %H:%M:%S")
        streaks = {}
        for stat in member_stats:
            if before_start:
                break
            did = stat["discord_id"]
            s = await db.get_streak(guild_id, did)
            if s["last_week"] == week_start:
                current = s["current"]  # 이미 이번 주 처리됨
            else:
                if stat["post_count"] == 0:
                    current = 0
                elif s["last_week"] == prev_week_start:
                    current = s["current"] + 1  # 직전 주에 이어서 연속
                else:
                    current = 1  # 공백 후 새 연속 시작
                best_streak = max(s["best"], current)
                await db.upsert_streak(guild_id, did, current, best_streak, week_start)
            streaks[did] = current

        best = await self._get_report_best_post(guild_id, week_start, week_end)
        embed = weekly_report_embed(
            week_start, week_end, member_stats,
            is_paused=is_paused, best_post=best, streaks=streaks,
        )
        mentions = " ".join(f"<@{s['discord_id']}>" for s in member_stats)
        try:
            await channel.send(content=mentions or None, embed=embed)
        except discord.HTTPException:
            # content(참여자 멘션)가 2000자 초과 등으로 실패해도 리포트는 반드시 전송
            await channel.send(embed=embed)
        logger.info("주간 리포트 발송 완료 [Guild: %s]", guild_id)

    @main_scheduler.before_loop
    async def before_main_scheduler(self):
        await self.bot.wait_until_ready()

    async def _send_remind(self, guild_id: str, r_day: int, r_hour: int, r_min: int):
        guild = self.bot.get_guild(int(guild_id))
        if not guild:
            return

        week_start, week_end = get_week_range(reset_weekday=r_day, reset_hour=r_hour, reset_minute=r_min)
        members = await db.get_all_members(guild_id)

        # discord_id별로 합산 후 0편인 사람만 추출
        counts_by_discord = {}
        for member in members:
            did = member["discord_id"]
            count = await db.get_post_count_in_range(member["id"], week_start, week_end)
            counts_by_discord[did] = counts_by_discord.get(did, 0) + count

        without = [did for did, c in counts_by_discord.items() if c == 0]
        if not without:
            return

        days = ["월", "화", "수", "목", "금", "토", "일"]
        reset_day_str = f"{days[r_day]}요일"
        reset_time_str = f"{r_hour:02d}:{r_min:02d}"

        sent = 0
        for did in without:
            gm = guild.get_member(int(did))
            if not gm:
                continue
            try:
                await gm.send(embed=remind_dm_embed(guild.name, reset_day_str, reset_time_str))
                sent += 1
            except (discord.Forbidden, discord.HTTPException) as e:
                logger.info("마감 리마인드 DM 실패(차단/오류) [%s]: %s", did, e)

        logger.info("마감 리마인드 DM 발송 [Guild: %s] (%d/%d명)", guild_id, sent, len(without))

    @tasks.loop(time=SCAN_TIME)
    async def daily_sitemap_scan(self):
        """매일 자정에 사이트맵을 스캔하여 누락된 포스팅을 DB에 추가하고 알림"""
        logger.debug("일일 누락 방지 사이트맵 스캔 태스크 작동 확인됨")
        guild_ids = await db.get_all_guild_ids()

        async with aiohttp.ClientSession() as session:
            for guild_id in guild_ids:
                try:
                    await self._scan_sitemap_for_guild(session, guild_id)
                except Exception as e:
                    logger.error("사이트맵 스캔 실패 [Guild: %s]: %s", guild_id, e)

    async def _scan_sitemap_for_guild(self, session: aiohttp.ClientSession, guild_id: str):
        channel = await self._resolve_channel(guild_id)
        if not channel:
            return

        members = await db.get_all_members(guild_id)
        for member in members:
            blog_url = member["blog_url"].rstrip("/")
            sitemap_url = f"{blog_url}/sitemap.xml"

            try:
                logger.debug("사이트맵 스캔 중: [%s] %s", member["discord_name"], sitemap_url)
                async with session.get(sitemap_url, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                    if resp.status != 200:
                        continue
                    xml_data = await resp.text()
                    root = ET.fromstring(xml_data)
                    
                    NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
                    url_elems = [
                        elem for elem in root.findall(f"{NS}url")
                        if (loc := elem.findtext(f"{NS}loc"))
                        and not any(p in loc for p in _IGNORE_PATTERNS)
                        and "/m/" not in loc
                        and loc != blog_url
                    ]

                    for url_elem in url_elems:
                        link = url_elem.findtext(f"{NS}loc")
                        if await db.is_post_exists(link, member["id"]):
                            logger.debug("이미 저장된 글 건너뜀: [%s] %s", member["discord_name"], link)
                            continue

                        # 페이지에서 제목과 실제 작성일을 함께 추출
                        title = "누락된 블로그 포스팅"
                        published_str = None
                        try:
                            async with session.get(link, timeout=aiohttp.ClientTimeout(total=5)) as post_resp:
                                if post_resp.status == 200:
                                    html = await post_resp.text()
                                    title_match = re.search(r'<meta\s+property="og:title"\s+content="([^"]+)"', html, re.IGNORECASE)
                                    if title_match:
                                        title = title_match.group(1).replace('&#39;', "'").replace('&quot;', '"')
                                    published_str = parse_published_at_from_html(html)
                        except Exception:
                            pass

                        if not published_str:
                            # 페이지 fetch 실패 시 lastmod로 폴백 (get_kst_now() 대신)
                            lastmod = url_elem.findtext(f"{NS}lastmod")
                            try:
                                published_str = datetime.fromisoformat(lastmod).strftime("%Y-%m-%d %H:%M:%S") if lastmod else get_kst_now().strftime("%Y-%m-%d %H:%M:%S")
                            except Exception:
                                published_str = get_kst_now().strftime("%Y-%m-%d %H:%M:%S")
                        
                        # is_initial=False 로 저장해야 이번 주 통계에 카운트됨
                        saved = await db.add_post(
                            member_id=member["id"],
                            title=title,
                            link=link,
                            published_at=published_str,
                            is_initial=False
                        )

                        if saved:
                            gm = channel.guild.get_member(int(member["discord_id"]))
                            author_display = gm.display_name if gm else member["discord_name"]
                            embed = missed_post_embed(
                                author_name=author_display,
                                title=title,
                                link=link,
                                published_at=published_str
                            )
                            await channel.send(content=f"<@{member['discord_id']}>", embed=embed)
                            logger.info("누락 글 감지 및 추가: [%s] %s", member["discord_name"], title)
            except Exception as e:
                logger.error("사이트맵 파싱 오류 [%s]: %s", member["discord_name"], e)

    @daily_sitemap_scan.before_loop
    async def before_daily_sitemap_scan(self):
        await self.bot.wait_until_ready()

    async def _send_monthly_report(self, guild_id: str, now):
        channel = await self._resolve_channel(guild_id)
        if not channel:
            return

        month_start, month_end = get_last_month_range()
        # 지난 달 (1일 기준 → 전달)
        prev_month = now.month - 1 if now.month > 1 else 12
        prev_year = now.year if now.month > 1 else now.year - 1

        members = await db.get_all_members(guild_id)
        guild = self.bot.get_guild(int(guild_id))
        stats_by_discord = {}
        for member in members:
            did = member["discord_id"]
            count = await db.get_post_count_in_range(member["id"], month_start, month_end)
            if did not in stats_by_discord:
                gm = guild.get_member(int(did)) if guild else None
                stats_by_discord[did] = {
                    "discord_id": did,
                    "discord_name": gm.display_name if gm else member["discord_name"],
                    "post_count": 0,
                }
            stats_by_discord[did]["post_count"] += count
        member_stats = list(stats_by_discord.values())

        best = await self._get_report_best_post(guild_id, month_start, month_end)
        embed = monthly_report_embed(prev_year, prev_month, member_stats, best_post=best)
        mentions = " ".join(f"<@{s['discord_id']}>" for s in member_stats)
        try:
            await channel.send(content=mentions or None, embed=embed)
        except discord.HTTPException:
            await channel.send(embed=embed)
        logger.info("월간 리포트 발송 완료 [Guild: %s] (%d년 %d월)", guild_id, prev_year, prev_month)


async def setup(bot: commands.Bot):
    await bot.add_cog(Scheduler(bot))
