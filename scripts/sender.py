"""터미널 발송 스크립트 공통부: 길드의 알림 채널(없으면 폴백)로 payload 전송.

announce.py(임베드)·say.py(평문)가 이 `send_payload`를 공유한다.
채널 해결 규칙은 봇 런타임 `_resolve_channel`과 동일:
설정된 `notification_channel_id` 우선, 미지정·삭제·권한없음이면
position 순 첫 전송 가능 텍스트 채널로 폴백한다.
"""

import sys

import aiohttp

import database as db
from config import Config

API_BASE = "https://discord.com/api/v10"

# 폴백 대상 텍스트 채널 타입: 0=일반 텍스트, 5=공지(뉴스)
_TEXT_CHANNEL_TYPES = {0, 5}


async def _post_message(session, channel_id, payload, headers):
    """채널에 payload 전송. (성공여부, status, body) 반환."""
    async with session.post(
        f"{API_BASE}/channels/{channel_id}/messages",
        json=payload,
        headers=headers,
    ) as resp:
        body = await resp.text()
        return resp.status // 100 == 2, resp.status, body


async def _fallback_channels(session, guild_id, headers):
    """길드의 텍스트 채널을 position 순으로 반환 (봇 런타임 폴백과 동일 정렬)."""
    async with session.get(
        f"{API_BASE}/guilds/{guild_id}/channels", headers=headers
    ) as resp:
        if resp.status // 100 != 2:
            body = await resp.text()
            print(
                f"오류: 채널 목록 조회 실패 HTTP {resp.status} {body}",
                file=sys.stderr,
            )
            return []
        channels = await resp.json()
    texts = [c for c in channels if c.get("type") in _TEXT_CHANNEL_TYPES]
    texts.sort(key=lambda c: c.get("position", 0))
    return texts


async def send_payload(guild_id: str, payload: dict) -> int:
    """지정 길드의 알림 채널(없으면 폴백)로 payload 발송. 종료 코드 반환."""
    if not Config.DISCORD_TOKEN:
        print("오류: DISCORD_TOKEN 이 설정되어 있지 않습니다.", file=sys.stderr)
        return 1

    await db.init_db()
    try:
        configured_id = await db.get_setting(
            "notification_channel_id", default="", guild_id=guild_id
        )
        headers = {
            "Authorization": f"Bot {Config.DISCORD_TOKEN}",
            "Content-Type": "application/json",
        }

        async with aiohttp.ClientSession() as session:
            # 1) 설정된 알림 채널 우선 시도
            if configured_id:
                ok, status, body = await _post_message(
                    session, configured_id, payload, headers
                )
                if ok:
                    print(f"발송 완료 (길드 {guild_id}, 채널 {configured_id})")
                    return 0
                if status not in (403, 404):
                    # 권한/삭제 외 오류(잘못된 payload 등)는 폴백해도 동일 실패
                    print(f"발송 실패: HTTP {status} {body}", file=sys.stderr)
                    return 1
                print(
                    f"알림 채널({configured_id}) 전송 불가(HTTP {status}) - 폴백 채널 탐색",
                    file=sys.stderr,
                )

            # 2) 폴백: position 순 첫 전송 가능 텍스트 채널
            for ch in await _fallback_channels(session, guild_id, headers):
                ok, status, _ = await _post_message(
                    session, ch["id"], payload, headers
                )
                if ok:
                    print(
                        f"발송 완료 (길드 {guild_id}, 폴백 채널 {ch['id']} "
                        f"#{ch.get('name', '?')})"
                    )
                    return 0
                if status not in (403, 404):
                    print(f"발송 실패: HTTP {status}", file=sys.stderr)
                    return 1

            print(
                f"오류: 길드 {guild_id} 에 전송 가능한 텍스트 채널이 없습니다.",
                file=sys.stderr,
            )
            return 1
    finally:
        await db.close_db()
