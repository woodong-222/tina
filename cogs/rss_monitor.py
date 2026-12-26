import asyncio
import html
import logging
import re
import ssl
from functools import partial
import feedparser
import aiohttp
import discord
from discord.ext import commands, tasks
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote
from utils.time_utils import get_kst_now, KST

import database as db
from config import Config
from utils.embed_builder import new_post_embed
from utils.blog_utils import extract_entry_content, fetch_post_thumbnail, fetch_retry_post_content
from utils.summarizer import GeminiRateLimitExceeded, summarize

logger = logging.getLogger(__name__)

FEED_TIMEOUT = aiohttp.ClientTimeout(total=15)
FEED_HEADERS = {"User-Agent": "TinaBot/1.0 (RSS Monitor)"}
FEED_MAX_RETRIES = 2
FAILED_SUMMARY_MESSAGES = {
    "AI 요약을 불러오지 못했어요.",
    "Gemini API 사용 한도에 도달해 AI 요약을 생성하지 못했어요.",
    "요약을 생성하지 못했어요.",
}
SUMMARY_FIELD_NAMES = {"내용", "내용 요약", "요약"}
RETRYABLE_SUMMARY_MESSAGES = FAILED_SUMMARY_MESSAGES | {"AI 요약을 생성 중이에요…"}


class RSSMonitor(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._summary_tasks: dict[asyncio.Task[None], tuple[str, str]] = {}
        self._retry_tasks: dict[str, asyncio.Task[None]] = {}
        self._active_summaries: dict[asyncio.Future[None], tuple[str, datetime, tuple[int, str]]] = {}
        self._summary_semaphore = asyncio.Semaphore(3)

    @commands.Cog.listener()
    async def on_ready(self):
        await self.bot.wait_until_ready()
        
        # 시작 시 현재 DB 상태 출력
        await self._log_initial_state()
        
        if not self.poll_rss.is_running():
            self.poll_rss.start()
            logger.info("RSS 폴링 루틴 시작 (간격: %d분)", Config.RSS_POLL_INTERVAL)

    def cog_unload(self):
        self.poll_rss.cancel()
        for task in self._summary_tasks:
            task.cancel()
        for task in self._retry_tasks.values():
            task.cancel()

    async def wait_for_summaries(self, guild_id: str, start: str, end: str) -> None:
        """집계 대상 글 중 진행 중인 AI 요약 작업이 끝날 때까지 대기."""
        pending = [
            task for task, (task_guild_id, published_at) in self._summary_tasks.items()
            if task_guild_id == guild_id and start <= published_at <= end
        ]
        if pending:
            await asyncio.wait(pending)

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

        return next(
            (c for c in guild.text_channels if c.permissions_for(guild.me).send_messages),
            None,
        )

    @tasks.loop(minutes=Config.RSS_POLL_INTERVAL)
    async def poll_rss(self):
        """등록된 모든 서버의 멤버 RSS 피드를 확인하여 새 글을 감지"""
        guild_ids = await db.get_all_guild_ids()
        
        if not guild_ids:
            return  # 등록된 멤버가 있는 서버가 없으면 아무것도 하지 않음
            
        logger.debug("RSS 폴링 동작 확인 중... (총 %d개 서버 스캔)", len(guild_ids))

        for guild_id in guild_ids:
            channel = await self._resolve_channel(guild_id)
            if not channel:
                continue

            members = await db.get_all_members(guild_id)
            if not members:
                logger.debug("서버(%s): 아무도 없네요 저 티나랑 놀아주세요", guild_id)
                continue

            logger.debug("서버(%s) 멤버 %d명 스캔 시작...", guild_id, len(members))
            for member in members:
                try:
                    new_count = await self._check_feed(member, channel)
                    if new_count == 0:
                        logger.debug("   - 스캔 완료: %s 님의 블로그 (변경사항 없음)", member["discord_name"])
                    else:
                        logger.debug("   - 스캔 완료: %s 님의 블로그 (새 글 %d편 감지!)", member["discord_name"], new_count)
                except Exception as e:
                    logger.error("RSS 확인 실패 [%s]: %s", member["discord_name"], e)

    @poll_rss.before_loop
    async def before_poll_rss(self):
        await self.bot.wait_until_ready()

    async def _fetch_feed(self, url: str, name: str) -> feedparser.FeedParserDict | None:
        """aiohttp로 RSS XML을 가져온 뒤 feedparser로 파싱. 실패 시 재시도."""
        ssl_ctx = ssl.create_default_context()

        for attempt in range(1, FEED_MAX_RETRIES + 1):
            try:
                async with aiohttp.ClientSession(timeout=FEED_TIMEOUT) as session:
                    async with session.get(url, headers=FEED_HEADERS, ssl=ssl_ctx) as resp:
                        if resp.status != 200:
                            logger.warning("RSS HTTP %d [%s] (시도 %d/%d)", resp.status, name, attempt, FEED_MAX_RETRIES)
                            await asyncio.sleep(2 * attempt)
                            continue
                        xml = await resp.text()
                return feedparser.parse(xml)
            except (aiohttp.ClientError, ssl.SSLError, asyncio.TimeoutError) as e:
                logger.warning("RSS 가져오기 실패 [%s] (시도 %d/%d): %s", name, attempt, FEED_MAX_RETRIES, e)
                if attempt < FEED_MAX_RETRIES:
                    await asyncio.sleep(2 * attempt)

        logger.error("RSS 최종 실패 [%s]: %d회 재시도 후 포기", name, FEED_MAX_RETRIES)
        return None

    async def _check_feed(self, member: dict, channel: discord.TextChannel) -> int:
        """개별 멤버의 RSS 피드를 파싱하여 새 글을 찾고 알림. 감지한 새 글 수를 반환."""
        feed = await self._fetch_feed(member["rss_url"], member["discord_name"])
        new_count = 0

        if feed is None or (feed.bozo and not feed.entries):
            return 0

        is_velog = "v2.velog.io" in member["rss_url"]
        for entry in feed.entries:
            raw = entry.get("link", "").strip()
            link = unquote(raw) if is_velog else raw
            # 티스토리는 개인정보처리방침 같은 페이지도 RSS에 넣는다.
            if not link or "/pages/" in link:
                continue

            logger.debug("RSS 항목 확인: [%s] %s", member["discord_name"], link)

            if await db.is_post_exists(link, member["id"]):
                logger.debug("이미 저장된 글 건너뜀: [%s] %s", member["discord_name"], link)
                continue

            title = html.unescape(entry.get("title", "제목 없음")).strip()

            try:
                if entry.get("published_parsed"):
                    utc_dt = datetime(*entry.published_parsed[:6], tzinfo=timezone.utc)
                    published_str = utc_dt.astimezone(KST).strftime("%Y-%m-%d %H:%M:%S")
                else:
                    published_str = get_kst_now().strftime("%Y-%m-%d %H:%M:%S")
            except Exception:
                published_str = get_kst_now().strftime("%Y-%m-%d %H:%M:%S")

            content = extract_entry_content(entry)
            should_summarize = bool(Config.GEMINI_API_KEY) and bool(content)
            post_key = (member["id"], link)
            completion = asyncio.get_running_loop().create_future() if should_summarize else None
            if completion is not None:
                self._active_summaries[completion] = (str(channel.guild.id), get_kst_now(), post_key)
            try:
                saved = await db.add_post(
                    member_id=member["id"], title=title, link=link, published_at=published_str,
                )
                if not saved:
                    continue
                try:
                    thumbnail_url = await fetch_post_thumbnail(link)
                except Exception as e:
                    logger.warning("대표 이미지 조회 실패 [%s] %s: %s", member["discord_name"], title, e)
                    thumbnail_url = None
                gm = channel.guild.get_member(int(member["discord_id"]))
                author_display = gm.display_name if gm else member["discord_name"]
                embed = new_post_embed(
                    author_name=author_display,
                    title=title,
                    link=link,
                    published_at=published_str,
                    summary_pending=should_summarize,
                    thumbnail_url=thumbnail_url,
                )
                message = await channel.send(embed=embed)
                if completion is not None:
                    queued = False
                    try:
                        await db.queue_summary_retry(*post_key, channel.id, message.id, content)
                        queued = True
                    except Exception:
                        logger.exception("AI 요약 재시도 정보 저장 실패 [글: %s]", title)
                    task = asyncio.create_task(
                        self._complete_summary(
                            member, message, title, link, published_str, content,
                            author_display, embed.timestamp,
                            thumbnail_url=thumbnail_url, queued=queued,
                        )
                    )
                    self._summary_tasks[task] = (str(channel.guild.id), published_str)
                    task.add_done_callback(partial(self._summary_task_done, completion))
                    completion = None  # 작업 완료 콜백이 진행 상태를 정리한다.
                logger.info("새 글 감지: [%s] %s", member["discord_name"], title)
                new_count += 1
            finally:
                if completion is not None:
                    self._finish_active_summary(completion)

        return new_count

    async def manual_poll(self, guild_id: str, target_discord_id: str = None) -> int:
        """수동 폴링 (명령어에서 호출). 감지한 새 글 수를 반환."""
        logger.info("수동 폴링 시작 [Guild: %s] (대상: %s)", guild_id, target_discord_id or "전체")
        members = await db.get_all_members(guild_id)
        if target_discord_id:
            members = [m for m in members if m["discord_id"] == target_discord_id]

        new_count = 0

        channel = await self._resolve_channel(guild_id)
        if not channel:
            return 0

        for member in members:
            try:
                logger.debug("수동 폴링 중: [%s] %s", member["discord_name"], member["rss_url"])
                new_count += await self._check_feed(member, channel)
            except Exception as e:
                logger.error("수동 폴링 실패 [%s]: %s", member["discord_name"], e)

        return new_count

    async def _complete_summary(
        self, member: dict, message: discord.Message, title: str, link: str,
        published_at: str, content: str, author_display: str, timestamp: datetime,
        *, thumbnail_url: str | None = None, queued: bool = False,
    ):
        """AI 분석을 완료하고 저장한 뒤 처음 보낸 알림을 수정."""
        try:
            rate_limited = False
            try:
                async with self._summary_semaphore:
                    result = await summarize(title, content)
            except GeminiRateLimitExceeded:
                result = None
                rate_limited = True

            saved = False
            if result:
                try:
                    await self._save_summary(member["id"], link, result)
                    saved = True
                except Exception as e:
                    logger.warning(
                        "AI 요약 DB 저장 실패 [%s] %s: %s",
                        member["discord_name"], title, e,
                    )
                embed = new_post_embed(
                    author_display, title, link, published_at,
                    summary=result["summary"], tags=result["tags"], timestamp=timestamp,
                    thumbnail_url=thumbnail_url,
                )
            else:
                embed = new_post_embed(
                    author_display, title, link, published_at,
                    summary_failed=not rate_limited,
                    summary_rate_limited=rate_limited,
                    timestamp=timestamp,
                    thumbnail_url=thumbnail_url,
                )

            await message.edit(embed=embed)
            if queued and saved:
                await db.finish_summary_retry(member["id"], link)
        except Exception as e:
            logger.warning("AI 요약 완료 처리 실패 [%s] %s: %s", member["discord_name"], title, e)

    def _summary_task_done(self, completion: asyncio.Future[None], task: asyncio.Task[None]) -> None:
        self._summary_tasks.pop(task, None)
        self._finish_active_summary(completion)

    def _finish_active_summary(self, completion: asyncio.Future[None]) -> None:
        self._active_summaries.pop(completion, None)
        if not completion.done():
            completion.set_result(None)

    @staticmethod
    async def _save_summary(member_id: int, link: str, result: dict) -> None:
        await db.update_post_ai(
            member_id, link, result["summary"], ",".join(result["tags"]) or None,
            result["score"], result.get("recommendation_reason"),
            score_breakdown=result.get("score_breakdown"),
            readability_details=result.get("readability_details"),
        )

    def schedule_summary_retry(self, guild_id: str, scheduled_at: datetime) -> None:
        """리포트 발송을 기다리게 하지 않고 해당 서버의 일일 재시도를 시작."""
        if not Config.GEMINI_API_KEY or guild_id in self._retry_tasks:
            return
        task = asyncio.create_task(self._retry_failed_summaries(guild_id, scheduled_at))
        self._retry_tasks[guild_id] = task
        task.add_done_callback(lambda _: self._retry_tasks.pop(guild_id, None))

    async def _retry_failed_summaries(self, guild_id: str, scheduled_at: datetime) -> None:
        start = scheduled_at - timedelta(days=1)
        try:
            if not await db.claim_daily_summary_retry(guild_id, scheduled_at.date().isoformat()):
                return

            pending = [
                completion for completion, (active_guild, started_at, _) in self._active_summaries.items()
                if active_guild == guild_id and start <= started_at < scheduled_at
            ]
            if pending:
                await asyncio.wait(pending)
            await db.expire_summary_retries(guild_id, start)
            try:
                await self._discover_legacy_failures(guild_id, start, scheduled_at)
            except Exception:
                logger.exception("이전 요약 실패 알림 복구 중 오류 [Guild: %s]", guild_id)
            feed_cache: dict[str, dict[str, str]] = {}
            for post in await db.get_summary_retries(guild_id, start, scheduled_at):
                post_key = (post["member_id"], post["link"])
                if any(key == post_key for _, _, key in self._active_summaries.values()):
                    continue
                try:
                    summary = post["summary"]
                    tags = post["tags"].split(",") if post["tags"] else []
                    if not summary:
                        content = post["summary_retry_content"] or await self._get_retry_content(post, feed_cache)
                        if not content:
                            continue
                        async with self._summary_semaphore:
                            result = await summarize(post["title"], content)
                        if not result:
                            continue
                        await self._save_summary(*post_key, result)
                        summary, tags = result["summary"], result["tags"]

                    await self._edit_retry_notification(guild_id, post, summary, tags)
                    await db.finish_summary_retry(*post_key)
                    logger.info("일일 요약 재시도 처리 완료 [Guild: %s, 글: %s]", guild_id, post["id"])
                except GeminiRateLimitExceeded:
                    logger.warning("Gemini 사용 한도로 일일 요약 재시도 중단 [Guild: %s]", guild_id)
                    break
                except Exception:
                    logger.exception("일일 요약 재시도 실패 [Guild: %s, 글: %s]", guild_id, post["id"])
        except Exception:
            logger.exception("일일 요약 재시도 작업 실패 [Guild: %s]", guild_id)

    async def _discover_legacy_failures(self, guild_id: str, start: datetime, end: datetime) -> None:
        if not await db.has_untracked_summary_posts(guild_id, start, end):
            return
        channel = await self._resolve_channel(guild_id)
        if channel is None or self.bot.user is None:
            return
        # Discord history의 after는 제외 경계이므로 시작 시각의 메시지 ID도 포함시킨다.
        after = discord.Object(id=discord.utils.time_snowflake(start) - 1)
        try:
            async for message in channel.history(limit=None, after=after, before=end, oldest_first=True):
                if message.author.id != self.bot.user.id or len(message.embeds) != 1:
                    continue
                embed = message.embeds[0]
                url = self._notification_link(embed)
                if url and any(
                    field.name in SUMMARY_FIELD_NAMES and field.value in FAILED_SUMMARY_MESSAGES
                    for field in embed.fields
                ):
                    if "velog.io/@" in url:
                        url = unquote(url)
                    await db.queue_legacy_summary_retry(guild_id, url, channel.id, message.id, start, end)
        except discord.HTTPException:
            logger.warning("이전 요약 실패 알림 조회 실패 [Guild: %s, 채널: %s]", guild_id, channel.id)

    async def _get_retry_content(self, post: dict, feed_cache: dict[str, dict[str, str]]) -> str:
        rss_url = post["rss_url"]
        if rss_url not in feed_cache:
            feed = await self._fetch_feed(rss_url, post["discord_name"])
            feed_cache[rss_url] = {
                unquote(entry.get("link", "").strip()): extract_entry_content(entry)
                for entry in feed.entries
            } if feed is not None else {}
        return feed_cache[rss_url].get(unquote(post["link"])) or await fetch_retry_post_content(post["link"])

    async def _edit_retry_notification(self, guild_id: str, post: dict, summary: str, tags: list[str]) -> None:
        channel_id = post["summary_channel_id"]
        try:
            channel = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
            if str(channel.guild.id) != guild_id:
                return
            message = await channel.fetch_message(post["summary_message_id"])
        except discord.NotFound:
            return  # 원래 알림이나 채널이 삭제되었으면 DB 분석 결과만 남김

        if self.bot.user is None or message.author.id != self.bot.user.id or len(message.embeds) != 1:
            return
        previous = message.embeds[0]
        if unquote(self._notification_link(previous)) != unquote(post["link"]):
            return
        if not any(
            field.name in SUMMARY_FIELD_NAMES and field.value in RETRYABLE_SUMMARY_MESSAGES
            for field in previous.fields
        ):
            return

        author = next((field.value for field in previous.fields if field.name == "작성자"), post["discord_name"])
        embed = new_post_embed(
            author, post["title"], post["link"], post["published_at"],
            summary=summary, tags=tags, timestamp=previous.timestamp or message.created_at,
            thumbnail_url=getattr(previous.thumbnail, "url", None),
        )
        await message.edit(embed=embed)

    @staticmethod
    def _notification_link(embed: discord.Embed) -> str:
        if embed.url:
            return embed.url
        # 예전 알림은 임베드 제목 대신 '제목' 필드에 글 링크를 넣었다.
        title_field = next((field.value for field in embed.fields if field.name == "제목"), "")
        match = re.search(r"\]\((https?://\S+)\)$", title_field)
        return match.group(1) if match else ""

    async def _log_initial_state(self):
        """현재 DB에 등록된 서버와 멤버 현황을 로그로 출력"""
        guild_ids = await db.get_all_guild_ids()
        
        if not guild_ids:
            logger.info("현재 등록된 멤버가 있는 서버가 없습니다.")
            return

        logger.info("┌──────────────────────────────────────────┐")
        logger.info("│           현재 봇 운영 현황              │")
        logger.info("├──────────────────────────────────────────┤")
        
        for guild_id in guild_ids:
            guild = self.bot.get_guild(int(guild_id))
            guild_name = guild.name if guild else f"알 수 없는 서버({guild_id})"
            
            channel_id = await db.get_setting("notification_channel_id", guild_id=guild_id)
            channel = self.bot.get_channel(int(channel_id)) if channel_id else None
            channel_name = f"#{channel.name}" if channel else "미설정"
            
            members = await db.get_all_members(guild_id)
            member_names = [m['discord_name'] for m in members]
            
            logger.info(" 서버 : %s", guild_name)
            logger.info(" 채널 : %s", channel_name)
            logger.info(" 멤버 : %s (%d명)", ", ".join(member_names) if member_names else "없음", len(members))
            logger.info("├──────────────────────────────────────────┤")
            
        logger.info("└──────────────────────────────────────────┘")


async def setup(bot: commands.Bot):
    await bot.add_cog(RSSMonitor(bot))
