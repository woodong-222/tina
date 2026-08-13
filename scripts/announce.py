"""터미널에서 특정 서버(길드)의 공지 채널로 티나 공지(임베드)를 발송하는 스크립트.

사용법:
    python -m scripts.announce <길드ID> "메시지" ["제목"]

채널은 그 길드의 `notification_channel_id` 설정(=/설정에서 지정한 공지 채널)을
DB에서 자동으로 읽어 사용한다. 진짜 티나 봇 계정으로 발송된다.
"""

import argparse
import asyncio
import sys

from scripts.sender import send_payload
from utils.embed_builder import announce_embed


def main() -> None:
    parser = argparse.ArgumentParser(
        description="특정 서버(길드)의 공지 채널로 티나 공지(임베드) 발송"
    )
    parser.add_argument("guild_id", help="대상 서버(길드) ID")
    parser.add_argument("message", help="공지 본문")
    parser.add_argument(
        "title", nargs="?", default="📢 공지", help="공지 제목 (기본: 📢 공지)"
    )
    args = parser.parse_args()

    embed = announce_embed(args.message, args.title)
    payload = {"embeds": [embed.to_dict()]}
    sys.exit(asyncio.run(send_payload(args.guild_id, payload)))


if __name__ == "__main__":
    main()
