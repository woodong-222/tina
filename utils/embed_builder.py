from datetime import date, datetime
from urllib.parse import quote

import discord

from utils.time_utils import format_date_range, get_kst_now

_MAX_FIELD = 1024
# Discord link labels can contain bracket pairs and show escaped brackets with the backslash.
_LINK_LABEL_ESCAPE = str.maketrans({char: f"\\{char}" for char in r"\*_`~|"})
_LINK_URL_SAFE = ":/?#[]@!$&'*+,;=%"


def _truncate_field(value: str, *, limit: int = _MAX_FIELD) -> str:
    if len(value) <= limit:
        return value
    cutoff = value[: limit - 5].rfind('\n')
    if cutoff == -1:
        cutoff = limit - 5
    return value[:cutoff] + "\n..."


# 색상 상수 정의
COLOR_ERROR = 0xE74C3C    # 빨간색 (에러)
COLOR_SUCCESS = 0x2ECC71  # 초록색 (일반 명령어 성공)
COLOR_ADMIN = 0xF1C40F    # 노란색 (관리자 명령어 성공)
COLOR_INFO = 0x3498DB     # 파란색 (주기적 알림/정보)
COLOR_HELP = 0xFFB6C1     # 핑크색 (도움말)

# 아이콘 체계
_MEDALS = ("🥇", "🥈", "🥉")
_ICON_WROTE = "🔹"   # 4위 이하 작성자(편수>0)
_EMPTY_MSG = "아무도 없네요 저 티나랑 놀아주세요"


def _rank_lines(member_stats: list[dict]) -> str:
    """편수 내림차순 메달 순위 라인 생성."""
    if not member_stats:
        return _EMPTY_MSG

    # 편수 내림차순, 동점은 discord_id로 결정적 2차 정렬
    ranked = sorted(member_stats, key=lambda s: (-s["post_count"], str(s["discord_id"])))

    lines = []
    seen = 0          # 지금까지 배치한 작성자 수 (동점 등수 계산용)
    i = 0
    while i < len(ranked):
        count = ranked[i]["post_count"]
        # 같은 편수(동점) 묶기 → 한 줄에 이름 모두 나열
        group = []
        while i < len(ranked) and ranked[i]["post_count"] == count:
            group.append(ranked[i].get("discord_name", "알 수 없음"))
            i += 1
        names = ", ".join(f"**{n}**" for n in group)
        # seen은 동점자 그룹의 등수에서 1을 뺀 값이다.
        medal = f"{_MEDALS[seen]} " if count > 0 and seen < len(_MEDALS) else ""
        lines.append(f"{medal}{names} — **{count}편**")
        seen += len(group)
    return "\n".join(lines)


def _shared_rank_lines(items: list[tuple[str, int]], unit: str, max_rank: int = 3) -> list[str]:
    """동점 공유(competition ranking) 메달 라인. items는 value 내림차순 정렬 전제.
    같은 value 동점자는 한 메달 줄에 이름을 모두 나열하고, rank가 max_rank를 넘으면 중단."""
    lines = []
    seen = 0
    i = 0
    while i < len(items):
        val = items[i][1]
        group = []
        while i < len(items) and items[i][1] == val:
            group.append(items[i][0])
            i += 1
        rank = seen + 1
        if rank > max_rank:
            break
        medal = _MEDALS[rank - 1] if rank - 1 < len(_MEDALS) else _ICON_WROTE
        names = ", ".join(f"**{n}**" for n in group)
        lines.append(f"{medal} {names} — **{val}{unit}**")
        seen += len(group)
    return lines


def bot_welcome_embed() -> discord.Embed:
    """봇이 서버에 처음 입장했을 때 전송하는 환영 메시지"""
    embed = discord.Embed(
        title="안녕하세요! 저는 티나예요!",
        description=(
            "블로그 포스팅을 자동으로 감지하고 알려주는 봇이에요.\n\n"
            "**시작하려면 아래 명령어를 사용해주세요:**\n"
            "1. `/설정` — 알림 채널·초기화·벌금 설정 (관리자)\n"
            "2. `/멤버등록 @유저` — 멤버 블로그 등록 (관리자), 본인은 `/등록`\n"
            "3. `/도움말` — 전체 사용법 보기"
        ),
        color=COLOR_SUCCESS,
        timestamp=get_kst_now()
    )
    embed.set_footer(text="티나 • 블로그 포스팅 알림 봇")
    return embed


def _tags_text(tags: list[str] | None) -> str | None:
    """태그 리스트를 '#태그1 #태그2' 형태로. 없으면 None."""
    if not tags:
        return None
    return " ".join(f"#{t}" for t in tags)


def _best_post_line(best_post: dict | None) -> str | None:
    """'티나가 뽑은 글' 필드 값. 제목 링크와 선정 이유를 표시."""
    if not best_post:
        return None
    title = (best_post.get("title") or "").strip() or "제목 없음"
    title = title.replace("\\", "\\\\")
    title = title.replace("[", "\\[").replace("]", "\\]")
    if len(title) > 256:
        title = title[:255] + "…"
    link = quote(
        best_post.get("link") or "",
        safe=":/?#[]@!$&'*+,;=%",
    )
    reason = (best_post.get("recommendation_reason") or "").strip()[:120]
    reason_line = f"\n{reason}" if reason else ""
    linked = f"[{title}]({link}){reason_line}"
    return linked if link and len(linked) <= _MAX_FIELD else f"{title}{reason_line}"


def new_post_embed(
    author_name: str,
    title: str,
    link: str,
    published_at: str,
    summary: str | None = None,
    tags: list[str] | None = None,
    summary_failed: bool = False,
    summary_pending: bool = False,
    timestamp: datetime | None = None,
    *,
    summary_rate_limited: bool = False,
    thumbnail_url: str | None = None,
) -> discord.Embed:
    """새 블로그 글 알림 Embed"""
    embed = discord.Embed(
        title=(title.strip() or "제목 없음")[:256],
        url=link,
        color=COLOR_INFO,
        timestamp=timestamp or get_kst_now()
    )
    if thumbnail_url:
        embed.set_thumbnail(url=thumbnail_url)
    embed.add_field(name="작성자", value=author_name, inline=True)
    embed.add_field(name="발행일", value=published_at, inline=True)

    summary = (summary or "").rstrip()
    tag_text = _tags_text(tags)
    if summary:
        tag_line = f"\n**{tag_text[:256]}**" if tag_text else ""
        content = _truncate_field(summary, limit=_MAX_FIELD - len(tag_line))
        embed.add_field(name="내용", value=content + tag_line, inline=False)
    elif summary_pending:
        embed.add_field(name="내용", value="AI 요약을 생성 중이에요…", inline=False)
    elif summary_rate_limited:
        embed.add_field(name="내용", value="Gemini API 사용 한도에 도달해 AI 요약을 생성하지 못했어요.", inline=False)
    elif summary_failed:
        embed.add_field(name="내용", value="AI 요약을 불러오지 못했어요.", inline=False)

    if tag_text and not summary:
        embed.add_field(name="\u200b", value=f"**{_truncate_field(tag_text, limit=_MAX_FIELD - 4)}**", inline=False)

    embed.set_footer(text="티나 • 블로그 포스팅 알림")

    return embed


def missed_post_embed(author_name: str, title: str, link: str, published_at: str) -> discord.Embed:
    """누락 감지 알림 Embed"""
    embed = discord.Embed(
        title="티나가 누락된 블로그 글을 찾아왔어요!",
        description="다행히 통계에 정상 반영되었으니 걱정마세요.",
        color=COLOR_INFO,
        timestamp=get_kst_now()
    )
    embed.add_field(name="제목", value=_truncate_field(f"[{title}]({link})"), inline=False)
    embed.add_field(name="작성자", value=author_name, inline=True)
    embed.add_field(name="발행일", value=published_at, inline=True)
    embed.set_footer(text="티나 • 누락 감지")

    return embed


def weekly_report_embed(
    week_start: str,
    week_end: str,
    member_stats: list[dict],
    is_paused: bool = False,
    best_post: dict | None = None,
    streaks: dict | None = None,
) -> discord.Embed:
    """주간 리포트 Embed"""
    embed = discord.Embed(
        title=f"주간 블로그 리포트 ({format_date_range(week_start, week_end)})",
        color=COLOR_INFO,
        timestamp=get_kst_now()
    )

    streaks = streaks or {}
    ranked = sorted(
        (
            (stat["post_count"], streaks.get(str(stat["discord_id"]), 0), stat)
            for stat in member_stats
            if stat["post_count"] > 0
        ),
        key=lambda item: (-item[0], -item[1], str(item[2]["discord_id"])),
    )
    lines = []
    previous_count = None
    rank = 0
    for position, (count, streak, stat) in enumerate(ranked, 1):
        if count != previous_count:
            rank = position
            previous_count = count
        medal = f"{_MEDALS[rank - 1]} " if rank <= len(_MEDALS) else ""
        name = stat.get("discord_name", "알 수 없음")
        streak_text = f" · {streak}주 연속" if streak >= 2 else ""
        lines.append(f"{medal}**{name}** — **{count}편**{streak_text}")

    sections = []
    if lines or not member_stats:
        ranking = _truncate_field("\n".join(lines) or _EMPTY_MSG)
        sections.append(f"**이번 주 작성 현황**\n{ranking}")

    non_writers = []
    for stat in member_stats:
        if stat["post_count"] != 0:
            continue
        name = stat.get("discord_name", "알 수 없음")
        weekly_penalty = stat.get("weekly_penalty", 0)
        if not is_paused and weekly_penalty > 0:
            total_penalty = stat.get("total_penalty", 0)
            non_writers.append(f"💰 {name} — **0편(벌금 {weekly_penalty}원)** · 총 {total_penalty:,}원")
        else:
            non_writers.append(f"{name} — **0편**")
    if non_writers:
        sections.append("**미작성**\n" + _truncate_field("\n".join(non_writers)))

    if is_paused:
        sections.append("**벌금 정지**\n이번 주는 벌금이 정지되었어요.")

    best_line = _best_post_line(best_post)
    if best_line:
        sections.append(f"**티나가 뽑은 이번 주의 글**\n🏆 {best_line}")

    embed.description = "\n\n".join(sections)
    embed.set_footer(text="티나 • 주간 리포트")

    return embed


def post_list_embed(
    target_name: str,
    week_start: str,
    week_end: str,
    posts: list[dict],
) -> discord.Embed:
    """이번 주 포스팅 목록 Embed"""
    date_range = f"{_month_day(week_start)} ~ {_month_day(week_end)}"
    heading = f"{date_range} · **{len(posts):,}편**"
    lines = [f"- {_post_link_with_date(post)}" for post in posts]
    body = "\n".join(lines) if lines else "이번 주 작성한 글이 없어요."
    embed = discord.Embed(
        title=f"{target_name}님의 이번 주 글",
        description=f"{heading}\n\n{_truncate_field(body, limit=4096 - len(heading) - 2)}",
        color=COLOR_SUCCESS,
        timestamp=get_kst_now(),
    )
    embed.set_footer(text="티나 • 글 목록")
    return embed


def server_stats_embed(
    member_stats: list[dict],
    week_range: str,
    month_range: str
) -> discord.Embed:
    """전체 서버 멤버 통계 Embed"""
    embed = discord.Embed(
        title="전체 멤버 블로그 통계",
        description=f"우리 멤버들이 함께 작성한 포스팅 통계예요.\n\n이번 주: {week_range}\n이번 달: {month_range}",
        color=COLOR_ADMIN,
        timestamp=get_kst_now()
    )

    ranked = sorted(member_stats, key=lambda s: s["week_count"], reverse=True)
    lines = []
    for stat in ranked:
        name = stat.get("discord_name", "알 수 없음")
        week_c = stat["week_count"]
        month_c = stat["month_count"]
        pen = stat["total_penalty"]
        lines.append(f"**{name}** — 주 **{week_c}편** · 월 **{month_c}편** · 벌금 **{pen:,}원**")

    embed.add_field(
        name="멤버별 요약",
        value=_truncate_field("\n".join(lines)) if lines else _EMPTY_MSG,
        inline=False
    )
    embed.set_footer(text="티나 • 전체 통계")

    return embed


def status_embed(week_start: str, week_end: str, member_stats: list[dict]) -> discord.Embed:
    """이번 주 현황 Embed"""
    embed = discord.Embed(
        title=f"이번 주 현황 ({format_date_range(week_start, week_end)})",
        description="이번 주 블로그 작성 현황이에요.",
        color=COLOR_SUCCESS,
        timestamp=get_kst_now()
    )

    ranked = sorted(member_stats, key=lambda s: s["post_count"], reverse=True)
    lines = []
    for stat in ranked:
        count = stat["post_count"]
        name = stat.get("discord_name", "알 수 없음")
        icon = "🟢" if count > 0 else "🔴"
        lines.append(f"{icon} **{name}** — **{count}편**")

    embed.add_field(
        name="작성 현황",
        value=_truncate_field("\n".join(lines)) if lines else _EMPTY_MSG,
        inline=False
    )
    embed.set_footer(text="티나 • 현황")

    return embed


def _schedule_field_value(reset_day: str, reset_time: str, remind_day: str) -> str:
    return (
        f"• 주간 리포트: 매주 **{reset_day} {reset_time}**\n"
        f"• 마감 리마인드: 매주 **{remind_day} {reset_time}** (개인 DM)\n"
        f"• 월간 리포트: 매달 **1일 {reset_time}**"
    )


def rules_text(reset_day: str, reset_time: str, penalty_amount: int, start_date_str: str, members_line: str) -> str:
    """블로그 모임 규칙 전문(plain). 멤버 목록·초기화 시간·벌금·시작일만 서버 값으로 치환."""
    return (
        f"- 멤버: {members_line}\n"
        f"- 시작일: {start_date_str}\n"
        "\n"
        "🎈 규칙\n"
        f"1. 일주일에 최소 한 개 이상 기술 블로그 글을 올립니다. - 매주 {reset_day} {reset_time}마다 초기화\n"
        f"2. 1번 규칙을 지키지 못했을 경우 벌금 {penalty_amount:,}원 적립합니다.(벌금 정산은 디스코드 봇으로 기록을 계속해두고, 탈퇴/추가 인원이 있거나 벌금이 적당히 쌓였으면 정산 후 멤버들에게 재분배)\n"
        "3. 작성한 글의 주제는 가급적 기술적인 내용(공부 기록, 프로젝트 회고, 트러블 슈팅, 이론 정리 등)을 권장하지만, 세세하게 기술적인 내용이 아니더라도 트집은 잡지 않습니다.\n"
        "4. 같이 참여하는 멤버가 글 포스팅 했을 시 내용 읽어보고 단순한 인사보다는 질문이나 소감 등 관련된 내용으로 댓글 하나씩 써주기 권장합니다.\n"
        "5. 벌금이 많지 않는 만큼 몸 상태가 안좋아서 이번주는 쉬겠다, 이번 주에 시험기간이라 못쓴다 이런 핑계는 안받고 벌금으로 증명합니다.\n"
        "6. 취업이나 프로젝트로 인한 탈퇴는 자유롭게 받되, 탈퇴 후 다시 도전하려면 가입비 만원(신규 가입은 면제)\n"
        "\n"
        "🎈 기타\n"
        "- 참여하고 싶은 사람은 말해주면 바로 같이 참여 ㄱㄱ\n"
        "- 현재 티스토리, Velog 기반으로 세팅되어 있으나, 다른 플랫폼(Medium, 네이버 블로그 등)을 사용하더라도 참여 의지만 있다면 봇이 인식할 수 있도록 수정할게요."
    )


def rules_embed(reset_day: str, reset_time: str, penalty_amount: int, start_date_str: str, members_line: str) -> discord.Embed:
    """블로그 모임 규칙 Embed. 본문은 rules_text 그대로, 박스만 씌워 다른 명령어와 일관성 유지."""
    embed = discord.Embed(
        title="블로깅을 하자!",
        description=rules_text(reset_day, reset_time, penalty_amount, start_date_str, members_line),
        color=COLOR_HELP,
        timestamp=get_kst_now(),
    )
    embed.set_footer(text="티나 • 규칙")
    return embed


def announce_embed(message: str, title: str = "공지") -> discord.Embed:
    """터미널에서 발송하는 공지 Embed. 본문은 message 그대로."""
    embed = discord.Embed(
        title=title,
        description=message,
        color=COLOR_INFO,
        timestamp=get_kst_now(),
    )
    embed.set_footer(text="티나 • 공지")
    return embed


def help_embed(reset_day: str = "월요일", reset_time: str = "09:00", remind_day: str = "일요일") -> discord.Embed:
    """일반 도움말 Embed"""
    embed = discord.Embed(
        title="티나 도움말",
        description=f"티나는 여러분들의 블로그 활동을 응원해요! 화이팅! 💖\n\n이 서버는 매주 **{reset_day} {reset_time}**에 주간 정산이 진행됩니다.\n",
        color=COLOR_HELP,
        timestamp=get_kst_now()
    )

    embed.add_field(
        name="📊 일반 명령어",
        value=(
            "*(명령어 뒤에 `@유저`를 지정하지 않으면 전체를 보여줍니다)*\n"
            "`/등록` — 내 블로그 등록 (주소 입력 시 플랫폼 자동 인식)\n"
            "`/삭제` — 내 블로그 등록 해제\n"
            "`/멤버목록` — 등록된 멤버 목록 확인\n"
            "`/랭킹` — 명예의 전당 (누적 작성·한 주 최다 작성·최장 스트릭)\n"
            "`/프로필 @유저` — 블로그 활동과 이번 주 글 보기\n"
            "`/스트릭` — 서버 전체 연속 작성 현황\n"
            "`/통계` — 서버 전체 주간·월간 작성 통계\n"
            "`/조회` — 서버 전체 이번 주 작성 현황\n"
            "`/벌금 [@유저]` — 벌금 현황 조회\n"
            "`/새로고침 [@유저]` — 최신 글 즉시 확인\n"
            "`/규칙` — 블로그 모임 규칙 확인\n"
            "`/전체태그` — 등록된 블로그 멤버 전체 호출\n"
            "`/도움말` — 이 도움말 표시\n"
        ),
        inline=False
    )

    embed.add_field(
        name="⏰ 티나가 알려드려요!",
        value=_schedule_field_value(reset_day, reset_time, remind_day),
        inline=False
    )

    embed.add_field(
        name="🔧 관리자 전용",
        value="관리 명령어는 `/관리자도움말`을 이용해주세요!",
        inline=False
    )

    embed.set_footer(text="티나 • made by woo")
    return embed


def admin_help_embed(reset_day: str = "월요일", reset_time: str = "09:00", remind_day: str = "일요일") -> discord.Embed:
    """관리자 도움말 Embed"""
    embed = discord.Embed(
        title="티나 관리자 도움말",
        description="관리자 전용 명령어 목록이에요.",
        color=COLOR_ADMIN,
        timestamp=get_kst_now()
    )

    embed.add_field(
        name="관리 명령어",
        value=(
            "`/설정` — 통합 설정 패널 (알림 채널·초기화 요일/시간·벌금 금액·벌금 정지/재개)\n"
            "`/멤버등록 [@유저]` — 멤버 블로그 대리 등록 (플랫폼 선택)\n"
            "`/멤버삭제 [@유저]` — 멤버 블로그 대리 삭제\n"
            "`/벌금변경 [@유저] [금액]` — 벌금 수동 조정 (양수: 추가, 음수: 차감)\n"
            "`/벌금정리 [작업]` — 벌금 정산(누적 유지) 또는 초기화(완전 삭제)\n"
        ),
        inline=False
    )

    embed.add_field(
        name="⏰ 티나가 알려드려요!",
        value=_schedule_field_value(reset_day, reset_time, remind_day),
        inline=False
    )

    embed.set_footer(text="티나 • made by woo")
    return embed


def member_list_embed(members: list[dict]) -> discord.Embed:
    """멤버 목록 Embed"""
    embed = discord.Embed(
        title="등록된 멤버 목록",
        color=COLOR_SUCCESS,
        timestamp=get_kst_now()
    )

    if not members:
        embed.description = "아무도 없네요 저 티나랑 놀아주세요\n`/등록`으로 블로그를 추가해주세요!"
    else:
        embed.description = "티나와 함께 꾸준히 기록을 남기고 있는 멤버들이에요. 다들 앞으로도 잘 부탁드려요!\n"
        for i, member in enumerate(members, 1):
            platform_label = "티스토리" if member.get("platform") == "tistory" else "벨로그"
            embed.add_field(
                name=f"{i}. {member['discord_name']} ({platform_label})",
                value=f"{member['blog_url']}",
                inline=False
            )

    embed.set_footer(text=f"티나 • 총 {len(members)}명")

    return embed


def penalty_embed(target_name: str, penalties: list[dict], total: int) -> discord.Embed:
    """벌금 현황 Embed"""
    embed = discord.Embed(
        title=f"{target_name}님의 벌금 현황",
        color=COLOR_SUCCESS,
        timestamp=get_kst_now()
    )

    if not penalties:
        embed.description = "벌금 기록이 없습니다!"
    else:
        embed.description = "지금까지 쌓인 벌금 내역이에요. 다음 주부터는 꼭 제때 작성해서 벌금을 내지 않도록 해요!\n"
        recent = penalties[:10]
        lines = []
        for p in recent:
            lines.append(
                f"{format_date_range(p['week_start'], p['week_end'])} — **{p['amount']:,}원**"
            )
        embed.add_field(name="최근 벌금 내역", value="\n".join(lines), inline=False)

    embed.add_field(name="누적 벌금 합계", value=f"**{total:,}원**", inline=False)
    embed.set_footer(text="티나 • 벌금 현황")

    return embed


def server_penalty_embed(penalties_by_member: list[dict], total_guild_penalty: int) -> discord.Embed:
    """전체 서버 멤버 벌금 현황 Embed"""
    embed = discord.Embed(
        title="전체 멤버 벌금 현황",
        description="서버의 전체 벌금 현황이에요.\n벌금이 너무 많이 쌓이지 않도록 다 함께 파이팅해요!\n",
        color=COLOR_ADMIN,
        timestamp=get_kst_now()
    )

    lines = []
    for stat in penalties_by_member:
        name = stat.get("discord_name", "알 수 없음")
        total_p = stat["total_penalty"]
        if total_p > 0:
            lines.append(f"**{name}** - **{total_p:,}원**")

    embed.add_field(
        name="멤버별 누적 벌금",
        value="\n".join(lines) if lines else "벌금이 부과된 멤버가 없습니다!",
        inline=False
    )

    embed.add_field(name="서버 총 누적 벌금액", value=f"**{total_guild_penalty:,}원**", inline=False)
    embed.set_footer(text="티나 • 전체 벌금 현황")

    return embed


def penalty_settle_embed(member_count: int) -> discord.Embed:
    """벌금 정산 완료 Embed"""
    embed = discord.Embed(
        title="벌금 정산 완료",
        description=(
            "현재까지의 벌금이 정산 처리되었어요.\n"
            "누적 기록은 그대로 유지되며, 현재 미납 벌금은 **0원**으로 초기화되었어요."
        ),
        color=COLOR_ADMIN,
        timestamp=get_kst_now()
    )
    embed.add_field(name="정산 대상 멤버 수", value=f"**{member_count}명**", inline=True)
    embed.set_footer(text="티나 • 벌금 정산")
    return embed


def penalty_reset_embed(member_count: int) -> discord.Embed:
    """벌금 완전 초기화 완료 Embed"""
    embed = discord.Embed(
        title="벌금 완전 초기화 완료",
        description=(
            "모든 벌금 기록이 완전히 삭제되었어요.\n"
            "누적 기록을 포함한 모든 벌금이 **0원**으로 초기화되었어요."
        ),
        color=COLOR_ADMIN,
        timestamp=get_kst_now()
    )
    embed.add_field(name="초기화 대상 멤버 수", value=f"**{member_count}명**", inline=True)
    embed.set_footer(text="티나 • 벌금 초기화")
    return embed


def penalty_change_embed(member_name: str, amount: int, new_total: int) -> discord.Embed:
    """벌금 수동 조정 결과 Embed. member_name은 텍스트(멘션은 상단 content로 별도 전송)."""
    action = "추가" if amount > 0 else "차감"
    embed = discord.Embed(
        title=f"벌금 {action} 완료",
        description=f"**{member_name}**님의 벌금이 수동으로 조정되었어요.",
        color=COLOR_ADMIN,
        timestamp=get_kst_now()
    )
    embed.add_field(name="조정 금액", value=f"**{amount:+,}원**", inline=True)
    embed.add_field(name="변경 후 총 벌금", value=f"**{new_total:,}원**", inline=True)
    embed.set_footer(text="티나 • 벌금 관리")
    return embed


def refresh_embed(target_str: str, new_count: int) -> discord.Embed:
    """새로고침 결과 Embed"""
    embed = discord.Embed(
        title="최신 글 확인 완료!",
        description=f"티나가 방금 {target_str}블로그를 꼼꼼히 확인하고 왔어요!\n새로 감지된 글은 총 **{new_count}편**이에요!",
        color=COLOR_INFO,
        timestamp=get_kst_now()
    )
    embed.set_footer(text="티나 • 새로고침")
    
    return embed


def info_embed(title: str, description: str, color: int = COLOR_INFO) -> discord.Embed:
    """일반 정보 알림 Embed"""
    embed = discord.Embed(
        title=title,
        description=description,
        color=color,
        timestamp=get_kst_now()
    )
    embed.set_footer(text="티나 • 알림")
    return embed


def error_embed(description: str) -> discord.Embed:
    """오류 알림 Embed"""
    embed = discord.Embed(
        title="앗! 문제가 생겼어요",
        description=description,
        color=COLOR_ERROR,
        timestamp=get_kst_now()
    )
    embed.set_footer(text="티나 • 오류")
    return embed


def settings_changed_embed(actor_name: str, detail: str) -> discord.Embed:
    """설정 변경 전체 공지 Embed"""
    embed = discord.Embed(
        title="설정이 변경되었어요",
        description=detail,
        color=COLOR_ADMIN,
        timestamp=get_kst_now()
    )
    embed.set_footer(text=f"티나 • {actor_name}님이 변경")
    return embed


def register_success_embed(
    user_name: str,
    blog_url: str,
    existing_count: int,
    week_count: int = 0,
    month_count: int = 0,
    is_admin: bool = False,
) -> discord.Embed:
    """등록 성공 알림 Embed. user_name은 텍스트(멘션은 상단 content로 별도 전송)."""
    embed = discord.Embed(
        title="등록 환영해요!" if not is_admin else "멤버 등록 완료!",
        description=f"**{user_name}**님의 블로그가 등록되었어요!\n지금부터 새 글이 올라오면 가장 먼저 달려와서 알려드릴게요!",
        color=COLOR_ADMIN if is_admin else COLOR_SUCCESS,
        timestamp=get_kst_now()
    )
    embed.add_field(name="블로그", value=blog_url, inline=False)
    embed.add_field(name="기존 포스팅", value=f"{existing_count}편", inline=True)
    embed.add_field(name="이번 주", value=f"{week_count}편", inline=True)
    embed.add_field(name="이번 달", value=f"{month_count}편", inline=True)
    embed.set_footer(text="티나 • 멤버 등록")
    return embed


def monthly_report_embed(year: int, month: int, member_stats: list[dict], best_post: dict | None = None) -> discord.Embed:
    """월간 리포트 Embed"""
    embed = discord.Embed(
        title=f"{year}년 {month}월 월간 블로그 리포트",
        description="지난 한 달 동안 모두 고생 많으셨어요! 이번 달 최종 순위를 확인해볼게요.",
        color=COLOR_INFO,
        timestamp=get_kst_now()
    )

    embed.add_field(
        name="작성 순위",
        value=_truncate_field(_rank_lines(member_stats)),
        inline=False,
    )

    best_line = _best_post_line(best_post)
    if best_line:
        embed.add_field(name="🏆 티나가 뽑은 이번 달의 글", value=_truncate_field(best_line), inline=False)

    embed.set_footer(text="티나 • 월간 리포트")
    return embed


def leaderboard_embed(
    entries: list[dict],
    streak_entries: list[dict] | None = None,
    *,
    total_entries: list[dict] | None = None,
    start_date: str = "",
) -> discord.Embed:
    """누적 작성, 한 주 최다 작성, 최장 연속 스트릭을 표시."""
    embed = discord.Embed(
        title="명예의 전당",
        description="우리 서버의 자랑스러운 기록들이에요. 다들 대단해요!",
        color=COLOR_ADMIN,
        timestamp=get_kst_now()
    )

    if not entries and not streak_entries and not total_entries:
        embed.add_field(name="순위", value="아직 기록이 없어요.", inline=False)
        embed.set_footer(text="티나 • 명예의 전당")
        return embed

    if total_entries:
        items = [(e.get("discord_name", "알 수 없음"), e["post_count"]) for e in total_entries]
        lines = _shared_rank_lines(items, "편")
        if not start_date:
            first_post = min(
                (e["first_published_at"] for e in total_entries if e.get("first_published_at")),
                default="",
            )
            start_date = first_post[:10]
        date_suffix = f" · {start_date}부터" if start_date else ""
        ranking = _truncate_field("\n".join(lines))
        embed.description = f"{embed.description}\n\n🏆 **누적 작성 편수**{date_suffix}\n{ranking}"

    # 한 주 최다 작성: 상위 3명, 동점 공유 없이(같은 편수는 먼저 달성한 사람이 위 = DB 정렬)
    if entries:
        lines = []
        for i, e in enumerate(entries[:3]):
            cnt = e["post_count"]
            name = e.get("discord_name", "알 수 없음")
            lines.append(f"{_MEDALS[i]} **{name}** — **{cnt}편**")
        embed.add_field(name="🏆 한 주 최다 작성", value=_truncate_field("\n".join(lines)), inline=False)

    # 최장 연속 스트릭: best 내림차순, 동점 공유
    if streak_entries:
        items = [(e.get("discord_name", "알 수 없음"), e["best"]) for e in streak_entries]
        slines = _shared_rank_lines(items, "주 연속")
        if slines:
            embed.add_field(name="🏆 최장 연속 스트릭", value=_truncate_field("\n".join(slines)), inline=False)

    embed.set_footer(text="티나 • 명예의 전당")
    return embed


def _month_day(value: str | None) -> str:
    if not value:
        return ""
    try:
        day = date.fromisoformat(value[:10])
    except ValueError:
        return ""
    return f"{day.month}월 {day.day}일"


def _post_link_with_date(post: dict) -> str:
    title = " ".join((post["title"] or "").split()) or "제목 없음"
    if len(title) > 256:
        title = title[:255] + "…"
    title = title.translate(_LINK_LABEL_ESCAPE)
    link = quote(post["link"] or "", safe=_LINK_URL_SAFE)
    published_date = _month_day(post["published_at"])
    date_suffix = f" · {published_date}" if published_date else ""
    linked = f"[{title}]({link}){date_suffix}"
    return linked if link and len(linked) <= _MAX_FIELD else f"{title}{date_suffix}"


def profile_embed(
    name: str,
    members: list[dict],
    *,
    week_count: int,
    month_count: int,
    records: dict,
    total_penalty: int,
    current: int,
    best: int,
    grid: list[bool],
) -> discord.Embed:
    platform_names = {"tistory": "티스토리", "velog": "벨로그"}
    blog_links = [
        f"[{platform_names[member['platform']]}]({quote(member['blog_url'], safe=_LINK_URL_SAFE)})"
        for member in members
    ]
    embed = discord.Embed(
        title=f"{name}님의 프로필",
        description=" · ".join(blog_links),
        color=COLOR_SUCCESS,
        timestamp=get_kst_now(),
    )

    start_date = _month_day(records["start_date"])
    start_suffix = f"({start_date}부터)" if start_date else ""
    embed.add_field(
        name="작성 기록",
        value=(f"- 이번 주 **{week_count:,}편**\n"
               f"- 이번 달 **{month_count:,}편**\n"
               f"- 총 누적 **{records['total_count']:,}편**{start_suffix}"),
        inline=False,
    )
    grass = " ".join("🟩" if wrote else "⬜" for wrote in grid)
    embed.add_field(name="연속 작성", value=f"현재 **{current}주 연속** · 최장 **{best}주 연속**\n{grass}", inline=False)
    embed.add_field(name="벌금", value=f"- {total_penalty:,}원" if total_penalty else "- 없음", inline=False)

    post = records["latest_post"]
    recent = _post_link_with_date(post) if post else "아직 작성한 글이 없어요."
    embed.add_field(name="최근 글", value=recent, inline=False)
    embed.set_footer(text="티나 • 블로그 프로필")
    return embed


def streak_embed(entries: list[dict]) -> discord.Embed:
    """연속 작성 스트릭 현황 Embed. entries: discord_name, current, best (current 내림차순 정렬됨)."""
    embed = discord.Embed(
        title="연속 작성 스트릭",
        description="한 주도 빠지지 않고 꾸준히 작성 중인 멤버들이에요!",
        color=COLOR_ADMIN,
        timestamp=get_kst_now()
    )

    active = [e for e in entries if e.get("current", 0) > 0]
    if not active:
        embed.add_field(name="현황", value="아직 진행 중인 스트릭이 없어요. 이번 주부터 시작해봐요!", inline=False)
        embed.set_footer(text="티나 • 스트릭")
        return embed

    lines = []
    for e in active:
        name = e.get("discord_name", "알 수 없음")
        cur = e.get("current", 0)
        best = e.get("best", 0)
        lines.append(f"🔥 **{name}** — **{cur}주 연속** (최고 {best}주)")

    embed.add_field(name="현황", value=_truncate_field("\n".join(lines)), inline=False)
    embed.set_footer(text="티나 • 스트릭")
    return embed


def remind_dm_embed(guild_name: str, reset_day: str, reset_time: str) -> discord.Embed:
    """마감 임박 개인 DM 리마인드 Embed"""
    embed = discord.Embed(
        title="블로그 마감 리마인드!",
        description=(
            f"**{guild_name}** 서버 알림이에요.\n"
            f"이번 주 아직 글을 안 쓰셨어요! 마감은 **{reset_day} {reset_time}**예요.\n"
            "오늘 안에 꼭 올려주세요. 티나가 응원할게요!"
        ),
        color=COLOR_INFO,
        timestamp=get_kst_now()
    )
    embed.set_footer(text="티나 • 마감 리마인드")
    return embed


def unregister_success_embed(user_name: str, platform_name: str = "") -> discord.Embed:
    """등록 해제 성공 알림 Embed"""
    platform_str = f" {platform_name}" if platform_name else ""
    return info_embed(
        "삭제 완료",
        f"**{user_name}**님의{platform_str} 블로그 등록이 해제되었어요.\n\n이제 못 보게 되어 슬프지만...\n마음이 바뀌면 언제든 다시 돌아와 주실 거죠? 기다리고 있을게요!",
        color=COLOR_SUCCESS
    )


def already_registered_embed(user_name: str = None) -> discord.Embed:
    """이미 등록된 경우 알림 Embed"""
    msg = f"**{user_name}**님은 이미 등록된 멤버예요!" if user_name else "이미 등록되어 있는 것 같아요!"
    return info_embed("등록 안내", msg, color=COLOR_SUCCESS)


def admin_only_embed() -> discord.Embed:
    """관리자 권한 부족 알림 Embed"""
    return error_embed("이 명령어는 **서버 관리자** 권한이 필요해요.")


def command_error_embed(error_msg: str) -> discord.Embed:
    """명령어 오류 알림 Embed"""
    return error_embed(f"오류가 발생했어요: {error_msg}")


def not_registered_embed(user_name: str = None) -> discord.Embed:
    """등록되지 않은 경우 알림 Embed"""
    msg = f"**{user_name}**님은 아직 등록되지 않은 상태예요." if user_name else "아직 등록되지 않은 상태예요. 티나와 함께하고 싶다면 먼저 등록해 주세요!"
    return error_embed(msg)


def not_registered_platform_embed(platform_name: str) -> discord.Embed:
    """특정 플랫폼에 등록되지 않은 경우 알림 Embed"""
    return error_embed(f"{platform_name} 블로그가 등록되어 있지 않아요.")


def invalid_tistory_url_embed() -> discord.Embed:
    """잘못된 티스토리 URL 알림 Embed"""
    return error_embed(
        "유효한 티스토리 주소를 입력해주세요!\n"
        "예: `https://아이디.tistory.com` 혹은 `아이디.tistory.com`"
    )


def invalid_velog_url_embed() -> discord.Embed:
    """잘못된 벨로그 URL 알림 Embed"""
    return error_embed(
        "유효한 벨로그 주소를 입력해주세요!\n"
        "예: `https://velog.io/@아이디` 혹은 `velog.io/@아이디`"
    )


def invalid_blog_url_embed() -> discord.Embed:
    """플랫폼을 인식할 수 없는 URL 알림 Embed"""
    return error_embed(
        "주소를 확인해주세요! 티나는 **티스토리**와 **벨로그**만 지원해요.\n"
        "예: `https://아이디.tistory.com` 또는 `https://velog.io/@아이디`"
    )


def no_members_embed(is_status: bool = False) -> discord.Embed:
    """멤버가 없을 때 알림 Embed"""
    title = "현황 안내" if is_status else "알림"
    desc = "아무도 없네요 저 티나랑 놀아주세요"
    if is_status:
        desc += "\n`/등록`으로 블로그를 추가해주세요!"
    return info_embed(title, desc)


def system_error_embed() -> discord.Embed:
    """시스템 오류 알림 Embed"""
    return error_embed("블로그 감지 시스템에 일시적인 오류가 있어요.\n잠시 후 다시 시도해 주세요!")


def connection_error_embed(blog_url: str, status_code: int = None) -> discord.Embed:
    """블로그 접속 실패 알림 Embed"""
    if status_code:
        desc = f"입력하신 블로그 주소에 접속할 수 없어요. (HTTP {status_code})\n{blog_url}"
    else:
        desc = f"블로그에 연결할 수 없어요. 오타가 없는지 확인해주세요!\n{blog_url}"
    return error_embed(desc)


def welcome_embed(user_name: str, reset_day: str = "월요일", reset_time: str = "09:00") -> discord.Embed:
    """새 멤버 환영 Embed. user_name은 텍스트 닉네임(멘션은 상단 content로 별도 전송)."""
    embed = discord.Embed(
        title="반가워요",
        description=(
            f"안녕하세요! 저는 티나라고 해요.\n"
            f"티나는 **{user_name}**님의 블로그 활동을 도와드려요.\n\n"
            f"이 서버는 매주 **{reset_day} {reset_time}**에 주간 정산이 진행됩니다.\n"
            f"앞으로 같이 열심히 블로그 포스팅을 해봐요!"
        ),
        color=COLOR_SUCCESS,
        timestamp=get_kst_now()
    )
    embed.add_field(
        name="시작하기",
        value="`/등록` 명령어로 본인의 블로그를 등록해 보세요!\n티나가 꼼꼼하게 새 글을 감시해 드릴게요.",
        inline=False
    )
    embed.add_field(
        name="도움말", 
        value="다른 기능이 궁금하다면 언제든 `/도움말`을 입력해 주세요!", 
        inline=False
    )
    embed.set_footer(text="티나 • 인사")
    return embed
