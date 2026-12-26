<div align="center">
  <img src="assets/tina-banner.png" alt="초승달이 뜬 밤, 책상 앞에 앉은 티나" width="100%">
  <h1>티나 (Tina)</h1>
  <p>기술 블로그 모임의 새 글, 마감, 작성 기록을 Discord에서 관리하는 봇</p>
  <p><a href="https://www.python.org/"><img src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&amp;logoColor=white" alt="Python 3.12"></a> <a href="https://discordpy.readthedocs.io/"><img src="https://img.shields.io/badge/discord.py-5865F2?logo=discord&amp;logoColor=white" alt="discord.py"></a> <a href="https://www.postgresql.org/"><img src="https://img.shields.io/badge/PostgreSQL-4169E1?logo=postgresql&amp;logoColor=white" alt="PostgreSQL"></a> <a href="#주요-기능"><img src="https://img.shields.io/badge/RSS-%ED%8B%B0%EC%8A%A4%ED%86%A0%EB%A6%AC%20%C2%B7%20%EB%B2%A8%EB%A1%9C%EA%B7%B8-C25919?logo=rss&amp;logoColor=white" alt="RSS · 티스토리 · 벨로그"></a></p>
  <p>
    <a href="#주요-기능">주요 기능</a> ·
    <a href="#명령어">명령어</a> ·
    <a href="#운영">운영</a>
  </p>
</div>

## 주요 기능

- **새 글 알림** · 티스토리와 벨로그의 RSS를 확인해 새 글의 제목과 원문 링크를 보냅니다. Gemini를 설정하면 요약과 해시태그가 준비된 뒤 같은 메시지에 추가합니다.
- **주간·월간 리포트** · 작성 편수와 기간별 추천 글을 공유합니다. 주간 리포트에서는 연속 작성 기록과 미작성 멤버도 확인할 수 있습니다.
- **마감과 벌금 관리** · 마감 24시간 전까지 글을 쓰지 않은 멤버에게 DM을 보냅니다. 관리자는 서버별로 마감 시각, 벌금 금액, 부과 정지 여부를 설정할 수 있습니다.
- **추천 글 선정** · 글 종류에 맞는 기준으로 100점 만점 평가합니다. 기술 글은 기술적 정확성, 판단 근거, 검증 가능성을, 회고·경험 글은 구체성과 솔직함, 성찰의 깊이, 배움과 다음 행동을 보며 가독성은 공통으로 봅니다. 두 종류가 함께 경쟁하고, 추천 글에는 선정 이유를 보여줍니다.

## 명령어

### 멤버 명령어

| 명령어 | 설명 |
| --- | --- |
| `/등록`, `/삭제` | 내 티스토리 또는 벨로그를 등록하거나 해제합니다. |
| `/조회` | 서버 전체의 이번 주 작성 현황을 확인합니다. |
| `/프로필 @유저` | 블로그 활동을 확인하고, **이번 주 글 보기** 버튼으로 해당 멤버의 글 목록을 볼 수 있습니다. |
| `/통계` | 서버 전체의 주간·월간 포스팅 통계를 확인합니다. |
| `/새로고침 [@유저]` | 전체 또는 특정 멤버의 RSS를 즉시 확인합니다. |
| `/랭킹`, `/스트릭` | 명예의 전당과 서버 전체 연속 작성 기록을 확인합니다. |
| `/벌금 [@유저]` | 전체 또는 개인의 벌금 현황을 확인합니다. |
| `/멤버목록`, `/전체태그` | 등록된 멤버를 확인하거나 디스코드에서 호출합니다. |
| `/규칙`, `/도움말` | 모임 규칙과 봇 사용법을 확인합니다. |

### 관리자 명령어

| 명령어 | 설명 |
| --- | --- |
| `/설정` | 알림 채널, 시작일, 주간 초기화, 벌금 금액과 부과 여부를 설정합니다. |
| `/멤버등록 @유저`, `/멤버삭제 @유저` | 해당 멤버의 블로그를 대신 등록하거나 해제합니다. |
| `/벌금변경 @유저 금액` | 양수로 벌금을 추가하거나 음수로 차감합니다. |
| `/벌금정리` | 벌금을 정산하거나 초기화합니다. |
| `/관리자도움말` | 관리자 전용 명령어를 확인합니다. |

## 운영

<details>
<summary>시작하기</summary>

1. Docker와 Docker Compose를 준비합니다.
2. Discord Developer Portal에서 봇을 만든 뒤 **Server Members Intent**와 **Message Content Intent**를 켭니다. 봇을 서버에 초대하고 알림 채널에 메시지 전송과 링크 임베드 권한을 부여합니다.
3. 저장소 루트에 `.env`를 만들고 다음 값을 채웁니다.

   ```dotenv
   DISCORD_TOKEN=디스코드_봇_토큰
   DATABASE_URL=postgresql://tina:tina_password@db:5432/tina
   BOT_MODE=prod
   GEMINI_API_KEY=
   ```

   `DATABASE_URL` 예시는 저장소의 Compose에 포함된 PostgreSQL을 사용합니다. 새로 설치할 때는 `.env`에 `POSTGRES_PASSWORD`를 넣고 `DATABASE_URL`의 비밀번호도 같은 값으로 바꾸세요. 이 값은 DB 볼륨을 처음 만들 때만 적용되므로 이미 운영 중인 서버에서는 바꾸지 않습니다. `BOT_MODE=test`로 실행하면 디버그 로그를 볼 수 있습니다. `GEMINI_API_KEY`는 선택 항목이며, 요약·해시태그·추천 글 평가에 사용합니다.

4. 저장소 폴더에서 컨테이너를 실행합니다.

   ```powershell
   docker compose up -d --build
   docker compose logs --tail 100 tina
   ```

5. Discord에서 관리자가 `/설정`으로 알림 채널과 마감 시각을 지정합니다. 멤버는 `/등록`으로 블로그를 연결하면 됩니다. 기본 마감은 월요일 오전 9시(KST)입니다.

</details>

<details>
<summary>Docker Hub 배포</summary>

빌드 머신에서는 이미지 빌드 후 Docker Hub에 올립니다.

```powershell
docker compose build tina
docker compose push tina
```

기존 배포 서버의 Compose 폴더에서는 새 이미지를 받아 봇 컨테이너를 교체합니다.

```powershell
docker compose pull tina
docker compose up -d --no-build --no-deps tina
docker compose logs --tail 100 tina
```

</details>

<details>
<summary>터미널에서 공지와 평문 메시지 보내기</summary>

`서버ID`를 대상 Discord 서버 ID로 바꿔 실행합니다. 공지에서 제목을 생략하면 `공지`로 표시됩니다.

```powershell
docker compose exec tina python -m scripts.announce 서버ID "공지 본문" "제목"
docker compose exec tina python -m scripts.say 서버ID "메시지"
```

평문 메시지는 멘션을 포함할 수 있습니다.

</details>

## 기술 스택

Python 3.12 · discord.py · PostgreSQL · Docker Compose · Gemini API
