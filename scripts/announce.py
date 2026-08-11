"""터미널에서 특정 서버(길드)의 공지 채널로 티나 공지를 발송하는 일회성 스크립트.

사용법:
    python -m scripts.announce <길드ID> "메시지" ["제목"]

채널은 그 길드의 `notification_channel_id` 설정(=/설정에서 지정한 공지 채널)을
DB에서 자동으로 읽어 사용한다. 진짜 티나 봇 계정으로 발송된다.
"""

import argparse
import asyncio
import sys

import aiohttp

import database as db
from config import Config
from utils.embed_builder import announce_embed

API_BASE = "https://discord.com/api/v10"


async def _run(guild_id: str, message: str, title: str) -> int:
    if not Config.DISCORD_TOKEN:
        print("오류: DISCORD_TOKEN 이 설정되어 있지 않습니다.", file=sys.stderr)
        return 1

    await db.init_db()
    try:
        channel_id = await db.get_setting(
            "notification_channel_id", default="", guild_id=guild_id
        )
        if not channel_id:
            print(
                f"오류: 길드 {guild_id} 에 공지 채널이 설정되어 있지 않습니다. "
                "(/설정에서 알림 채널을 먼저 지정하세요)",
                file=sys.stderr,
            )
            return 1

        embed = announce_embed(message, title)
        payload = {"embeds": [embed.to_dict()]}
        headers = {
            "Authorization": f"Bot {Config.DISCORD_TOKEN}",
            "Content-Type": "application/json",
        }

        async with aiohttp.ClientSession() as session:
            async with session.post(
                f"{API_BASE}/channels/{channel_id}/messages",
                json=payload,
                headers=headers,
            ) as resp:
                if resp.status // 100 == 2:
                    print(f"발송 완료 (길드 {guild_id}, 채널 {channel_id})")
                    return 0
                body = await resp.text()
                print(
                    f"발송 실패: HTTP {resp.status} {body}", file=sys.stderr
                )
                return 1
    finally:
        await db.close_db()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="특정 서버(길드)의 공지 채널로 티나 공지 발송"
    )
    parser.add_argument("guild_id", help="대상 서버(길드) ID")
    parser.add_argument("message", help="공지 본문")
    parser.add_argument(
        "title", nargs="?", default="📢 공지", help="공지 제목 (기본: 📢 공지)"
    )
    args = parser.parse_args()

    exit_code = asyncio.run(_run(args.guild_id, args.message, args.title))
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
