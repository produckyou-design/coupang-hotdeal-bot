# 프로젝트 작업 규칙 (`coupang-hotdeal-bot`)

이 파일은 이 저장소(`c:\Project\coupang`)에서 작업하는 모든 AI 에이전트(Antigravity, Codex 등)가 **항상 준수해야 하는 절대 규칙**입니다.

## 1. 쿠팡 파트너스 링크 절대 래핑·교체 금지 (Affiliate Link Integrity)
- 사용자에게 노출되는 모든 쿠팡 상품 링크(`@HOTpang911` 채널, DM 알림, 봇 검색/수동 링크 등)는 반드시 쿠팡 파트너스 공식 링크(`https://link.coupang.com/a/...`, 또는 검증된 `https://link.coupang.com/re/AFFSDP?...`)를 **그대로** 사용한다.
- **절대 `https://hotpang-click.produckyou.workers.dev/r/<code>` 등 외부 워커 리다이렉트 주소로 쿠팡 링크를 교체하거나 래핑하지 않는다.**
  - `push_deals.py`의 `USE_CLICK_TRACKER_REDIRECT` 기본값은 `"0"`(`False`)으로 영구 고정하며, 사용자의 명시적 지시 없이 `"1"`로 변경하지 않는다.
- **리다이렉트(`/r/`)뿐 아니라 `/deals`, `/deal/...` 등 어떠한 `*.workers.dev` 외부 웹 URL도 `@HOTpang911` 채널 게시물·고정글·모음판 및 `@coupang_deal_hub_bot` 사용자 노출 버튼·메시지에 포함하지 않는다.**
  - 모든 사용자 대상 핫딜 탐색·필터링·맞춤 알림은 텔레그램 내부(`https://t.me/...`, 인라인 콜백 버튼, 공식 `https://link.coupang.com/a/...`)로만 처리한다.
- **쿠팡 파트너스 `[채널 아이디 관리]`에 사전 등록·실적 검증되지 않은 임의의 `subId`(`tgarca`, `tgppom`, `tglowchartnp`, `tgdealbago`, `tgjirum`, `tggoldbox`, `tgsearch`, `tgmanual`, `auto_*` 등)를 절대 붙이지 않는다.**
  - `COUPANG_SUB_ID` 기본값은 `""`(빈 값)으로 유지하며, `click_tracker_worker/src/telegram_bot.js` 및 `push_deals.py`에 임의 `subId`를 하드코딩하지 않는다.
- 기존 발행분 폴백 `/r/<code>` 리다이렉트(`click_tracker_worker/src/index.js`) 응답에 `Referrer-Policy: no-referrer`를 다시 추가하지 않는다.
- D1 `links` 등록(`register_tracked_link`)은 `/api/public/feed`·키워드 알림 매칭용 메타데이터 기록으로만 유지하며, 실제 송출 URL을 워커 주소로 치환하지 않는다.

## 2. 이미 송출된 `@HOTpang911` 채널 게시물 캡션 덮어쓰기 금지 (Channel Caption Preservation)
- 운영자가 채널 게시물 캡션을 수동 편집할 수 있으므로(예: `품절임박·N개남음`), 일괄 작업·마이그레이션·유지보수 시 `editMessageCaption`으로 기존 게시물 캡션을 임의로 덮어쓰지 않는다.
- 기존 게시물의 버튼 URL만 수정해야 하는 경우에는 반드시 `editMessageReplyMarkup`만 사용한다.
- **승인된 유일한 예외 (관리자 DM `#2714` 승인)**: 자동 발행 표식(`caption_template`)이 있는 게시물에서 원글의 명시적 종료·품절이 감지되어 게시물 전체가 마감(`all_closed`)된 경우에 한해, 기존 본문 내용은 보존한 채 첫 줄 맨 앞에 `<b>[마감]</b> `만 추가하고 회색 `[마감]` 버튼을 함께 유지하는 `editMessageCaption`을 허용한다. (`caption_template`이 없는 기존·수동 글, 부분 마감 묶음 글, 이미 `[마감]`이 붙은 글에는 적용하지 않는다.)

## 3. 로컬 보호 파일 & Git 동기화 규칙
- 다음 로컬 파일/폴더는 사용자의 명시적 요청 없이 수정·삭제·스테이징·커밋·stash하지 않는다:
  - `bot.py`, `unit_compare.py`, `test_unit_compare.py`, `compare_pad.py`, `assets/hotdeal_banner_v3_*.webp`, `.env`, `docs/USER_GROWTH_PLAN.md`, `mockups/`
- Git 원격 동기화 시 `git pull --rebase` 대신 `git fetch origin` → `git merge origin/main --no-edit`를 사용한다.

## 4. 공개 채널·유저 UI 변경 전 관리자 DM 목업 테스트 필수 (Mandatory Mockup-First Gate)
- `@HOTpang911` 공개 채널에 새 메시지 포맷·고정글·모음판·배치 규칙·안내문을 적용하거나, 일반 유저에게 노출되는 꿀템봇 UI·웹페이지를 추가/변경할 때는 **반드시 먼저 관리자 DM(`TELEGRAM_ADMIN_CHAT_ID`)으로 실제와 동일한 목업/미리보기를 전송해 사용자의 명시적 승인을 받은 뒤에만** 공개 채널 및 프로덕션에 반영한다.
- **봇 UI(`@coupang_deal_hub_bot`) 및 채널(`@HOTpang911`) 변경 시** 관리자 DM으로 먼저 실제와 동일한 목업/미리보기를 전송해 명시적 승인을 받은 뒤에만 공개 반영한다.

## 5. 초간편 UX · 버튼 최소화 · 비동의 DM 금지 (Zero-Clutter Affiliate UX)
- **외부 리다이렉트·중간 웹페이지 경유 절대 금지**: 텔레그램에서 유저가 누르는 모든 상품 링크는 리다이렉트(`/r/<code>`)나 외부 모음 페이지(`/deals` 등) 없이 **무조건 쿠팡 파트너스 공식 링크(`https://link.coupang.com/a/...`)로 직행**한다.
- **버튼 주렁주렁 달기 금지**: 채널 게시물·고정글·봇 메시지 모두 꼭 필요한 최소 버튼(1~2개 수준)과 짧은 문구만 유지하며, 설명을 읽지 않아도 한 번의 터치로 바로 쓸 수 있는 **초간편 UX**를 최우선으로 한다.
- **원치 않는 DM 절대 금지**: 사용자가 직접 신청(분야 알림 체크·키워드 등록)한 알림이나 직접 입력에 대한 즉시 응답 외에, 일괄 푸시·체험 유도·재촉 DM을 임의로 발송하지 않는다.

## 6. 채널 핵심 컨셉 — "보고 · 클릭 · 구매" 원탭 핫딜 피드 (See-Click-Buy Only)
- **채널의 본질은 단 하나다**: 사용자는 채널에 뜨는 검증된 핫딜을 보고, 한 번 클릭해 쿠팡에서 바로 구매하는 것에만 집중한다.
- **원탭 편의는 유지, 직접 입력·복잡한 설정은 구현·제안 모두 금지**:
  - 기존 게시물 하단의 `🔔 원하는 품목만 알림 받기`(분야 알림 토글·간단 키워드 알림)처럼 **한 번 눌러 끝나는 가벼운 편의**는 그대로 유지한다.
  - 반면 **사용자가 가격·목표가·단가·세부 조건을 직접 입력하거나 계산·설정해야 하는 기능**(단가 알림, 목표가/기준가 기입, 조건 입력 폼, 다단계 필터·메뉴, 봇 체험 플로우 등 *"그냥 쿠팡에서 직접 찾고 말지"* 수준으로 번거로운 기능)은 구현은 물론 **개선안·고도화 아이디어를 제안·브레인스토밍할 때도 절대 포함하지 않는다.**
- **개선 제안·고도화의 유일한 판단 기준**: 모든 아이디어와 작업은 오직 ① 진짜 싼 딜 발굴·가짜 할인/옵션 오판 차단(시세·배송·실시간가 검증), ② 한눈에 신뢰가 가는 전단지·가격 차트·단가 표기, ③ 품절/가격복귀 정리 및 최적 타이밍 송출, ④ 클릭→구매 전환율 향상에만 집중한다.
