"""터미널에서 특정 서버(길드)의 알림 채널로 티나가 평문(임베드 없음)을 말하는 스크립트.

사용법:
    python -m scripts.say <길드ID> "메시지"

채널 해결 규칙은 announce와 동일(설정된 알림 채널 우선, 없으면 폴백).
멘션(@everyone, <@id> 등)은 억제하지 않으므로 실제로 핑이 울린다.
평문 content는 Discord 제한상 최대 2000자.
"""

import argparse
import asyncio
import sys

from scripts.sender import send_payload


def main() -> None:
    parser = argparse.ArgumentParser(
        description="특정 서버(길드)의 알림 채널로 티나 평문 메시지 발송 (멘션 허용)"
    )
    parser.add_argument("guild_id", help="대상 서버(길드) ID")
    parser.add_argument("message", help="보낼 메시지 (최대 2000자)")
    args = parser.parse_args()

    payload = {"content": args.message}
    sys.exit(asyncio.run(send_payload(args.guild_id, payload)))


if __name__ == "__main__":
    main()
