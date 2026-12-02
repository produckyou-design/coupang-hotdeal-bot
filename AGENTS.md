# 프로젝트 작업 규칙 (`coupang-hotdeal-bot`)

이 파일은 이 저장소(`c:\Project\coupang`)에서 작업하는 모든 AI 에이전트(Antigravity, Codex 등)가 **항상 준수해야 하는 절대 규칙**입니다.

## 1. 쿠팡 파트너스 링크 절대 래핑·교체 금지 (Affiliate Link Integrity)
- 사용자에게 노출되는 모든 쿠팡 상품 링크(`@HOTpang911` 채널, DM 알림, 봇 검색/수동 링크 등)는 반드시 쿠팡 파트너스 공식 링크(`https://link.coupang.com/a/...`, 또는 검증된 `https://link.coupang.com/re/AFFSDP?...`)를 **그대로** 사용한다.
- **절대 `https://hotpang-click.produckyou.workers.dev/r/<code>` 등 외부 워커 리다이렉트 주소로 쿠팡 링크를 교체하거나 래핑하지 않는다.**
  - `push_deals.py`의 `USE_CLICK_TRACKER_REDIRECT` 기본값은 `"0"`(`False`)으로 영구 고정하며, 사용자의 명시적 지시 없이 `"1"`로 변경하지 않는다.
- **쿠팡 파트너스 `[채널 아이디 관리]`에 사전 등록·실적 검증되지 않은 임의의 `subId`(`tgarca`, `tgppom`, `tglowchartnp`, `tgdealbago`, `tgjirum`, `tggoldbox`, `tgsearch`, `tgmanual`, `auto_*` 등)를 절대 붙이지 않는다.**
  - `COUPANG_SUB_ID` 기본값은 `""`(빈 값)으로 유지하며, `click_tracker_worker/src/telegram_bot.js` 및 `push_deals.py`에 임의 `subId`를 하드코딩하지 않는다.
- 기존 발행분 폴백 `/r/<code>` 리다이렉트(`click_tracker_worker/src/index.js`) 응답에 `Referrer-Policy: no-referrer`를 다시 추가하지 않는다.
- D1 `links` 등록(`register_tracked_link`)은 `/api/public/feed`·키워드 알림 매칭용 메타데이터 기록으로만 유지하며, 실제 송출 URL을 워커 주소로 치환하지 않는다.

## 2. 이미 송출된 `@HOTpang911` 채널 게시물 캡션 덮어쓰기 금지 (Channel Caption Preservation)
- 운영자가 채널 게시물 캡션을 수동 편집할 수 있으므로(예: `품절임박·N개남음`), 일괄 작업·마이그레이션·유지보수 시 `editMessageCaption`으로 기존 게시물 캡션을 임의로 덮어쓰지 않는다.
- 기존 게시물의 버튼 URL만 수정해야 하는 경우에는 반드시 `editMessageReplyMarkup`만 사용한다.

## 3. 로컬 보호 파일 & Git 동기화 규칙
- 다음 로컬 파일/폴더는 사용자의 명시적 요청 없이 수정·삭제·스테이징·커밋·stash하지 않는다:
  - `bot.py`, `unit_compare.py`, `test_unit_compare.py`, `compare_pad.py`, `assets/hotdeal_banner_v3_*.webp`, `.env`, `docs/USER_GROWTH_PLAN.md`, `mockups/`
- Git 원격 동기화 시 `git pull --rebase` 대신 `git fetch origin` → `git merge origin/main --no-edit`를 사용한다.
