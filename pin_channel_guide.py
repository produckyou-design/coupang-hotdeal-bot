"""@HOTpang911 채널 상단 고정 가이드 메시지 생성 및 게시·핀 고정 유틸리티."""

import argparse
import os
import sys
from typing import Any, Dict, List, Tuple

import requests
from dotenv import load_dotenv

load_dotenv()

BOT_USERNAME_DEFAULT = "coupang_deal_hub_bot"


def build_guide_payload(
    bot_username: str = BOT_USERNAME_DEFAULT,
    channel_username: str = "HOTpang911",
) -> Tuple[str, List[List[Dict[str, Any]]]]:
    """채널 상단 고정 안내 HTML 본문과 링크 복사 버튼 반환."""
    ch_slug = str(channel_username or "HOTpang911").strip().lstrip("@")
    ch_url = f"https://t.me/{ch_slug}"
    text = (
        "🍯 <b>오늘의 핫딜 안내 · 원하는 품목만 골라서 알림 받기</b>\n\n"
        "핫딜이 너무 많아 찾기 힘드셨죠?\n"
        "이제 <b>원하는 분야·품목만 버튼으로 체크</b>해 두면 그 핫딜만 개인 톡으로 보내드려요.\n\n"
        "① 아래 <b>🔔 원하는 품목만 알림 받기</b> 클릭 → <b>시작</b>\n"
        "② 14개 분야(식료품·가전·뷰티·자동차 등) 또는 <b>세부 품목 설정</b>에서 원하는 항목 터치 → 끝!\n\n"
        "✅ <b>채널 알림을 꺼두셔도</b> 체크한 품목만 바로 알려드립니다. (밤 11시~오전 8시 무음)\n"
        "채널 게시물은 새벽(00~07시)에 무음으로 올라옵니다.\n\n"
        f"🛡️ <b>사칭·사기 주의</b>: 공식 봇은 @{bot_username.lstrip('@')} 뿐이며, "
        "운영자·봇은 절대 먼저 개인 연락이나 금전·계좌·개인정보를 요구하지 않습니다."
    )
    buttons: List[List[Dict[str, Any]]] = [
        [{"text": "📱 지금 진행중 핫딜 전체 보기 ↗", "url": "https://hotpang-click.produckyou.workers.dev/deals"}],
        [{"text": "🔔 원하는 품목만 알림 받기", "url": f"https://t.me/{bot_username.lstrip('@')}?start=categories"}],
        [{"text": "🔗 채널 링크 복사", "copy_text": {"text": ch_url}}],
    ]
    return text, buttons


def send_and_pin_guide(
    chat_id: str,
    bot_token: str,
    bot_username: str = BOT_USERNAME_DEFAULT,
) -> int:
    """채널에 가이드 메시지를 발송하고 무음 핀 고정(message_id 반환)."""
    if not bot_token or not chat_id:
        raise ValueError("BOT_TOKEN 또는 CHANNEL_ID가 비어 있습니다.")

    text, buttons = build_guide_payload(bot_username=bot_username)
    base_api = f"https://api.telegram.org/bot{bot_token}"

    send_res = requests.post(
        f"{base_api}/sendMessage",
        json={
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
            "reply_markup": {"inline_keyboard": buttons},
        },
        timeout=10,
    ).json()
    if not send_res.get("ok"):
        raise RuntimeError(f"sendMessage 실패: {send_res}")

    message_id = int(send_res["result"]["message_id"])
    pin_res = requests.post(
        f"{base_api}/pinChatMessage",
        json={
            "chat_id": chat_id,
            "message_id": message_id,
            "disable_notification": True,
        },
        timeout=10,
    ).json()
    if not pin_res.get("ok"):
        raise RuntimeError(f"pinChatMessage 실패: {pin_res}")

    return message_id


def main() -> int:
    if sys.stdout is not None and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="채널 상단 고정 가이드 메시지 관리")
    parser.add_argument("--send", action="store_true", help="실제 채널에 게시 및 핀 고정")
    parser.add_argument("--dry-run", action="store_true", help="미리보기 출력 (기본)")
    args = parser.parse_args()

    text, buttons = build_guide_payload()
    if not args.send:
        print("=== DRY RUN PREVIEW ===")
        print(text)
        print("BUTTONS:", buttons)
        return 0

    tok = os.getenv("TELEGRAM_BOT_TOKEN", "")
    cid = os.getenv("TELEGRAM_PUBLIC_CHANNEL_ID", "@HOTpang911")
    mid = send_and_pin_guide(cid, tok)
    print(f"채널 가이드 게시 및 무음 핀 고정 완료: chat_id={cid}, message_id={mid}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
