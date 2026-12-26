"""아침 08:30 채널 다이제스트 빌더.

공개 채널(@HOTpang911) 발송은 관리자 DM 목업 승인(AGENTS.md 규칙 4) 후 활성화한다.
"""
from __future__ import annotations

import html
import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

import deal_quality
from price_history import KST

# 관리자 DM 목업 승인 전까지 운영 채널 자동 발송 비활성화.
ENABLE_MORNING_DIGEST = False

_OFFICIAL_COUPANG_URL_RE = re.compile(r"^https://link\.coupang\.com/(?:a/[A-Za-z0-9_-]+|re/AFFSDP\?)")


def should_run(now_dt: datetime, last_sent_date: str = "") -> bool:
    """08:25~09:05 KST 사이, 당일 미발송일 때만 True."""
    cur = now_dt.astimezone(KST)
    if last_sent_date == cur.date().isoformat():
        return False
    mins = cur.hour * 60 + cur.minute
    return (8 * 60 + 25) <= mins <= (9 * 60 + 5)


def _format_row(item: Dict[str, Any], link_url: str, *, views: int = 0) -> str:
    title = deal_quality.headline(str(item.get("clean_title") or ""), limit=24)
    if not title or not link_url:
        return ""
    price = int(item.get("sale_price") or 0)
    disc = int(item.get("discount_rate") or 0)
    parts = [f"{price:,}원"] if price >= 1000 else []
    if disc > 0:
        parts.append(f"{disc}%↓")
    if views > 0:
        parts.append(f"조회 {views:,}")
    meta = " · ".join(parts)
    safe_title = html.escape(title, quote=False)
    safe_url = html.escape(link_url, quote=True)
    return f'• <a href="{safe_url}">{safe_title}</a>' + (f" — <b>{html.escape(meta, quote=False)}</b>" if meta else "")


def build_digest_message(
    posts: List[Dict[str, Any]],
    views_by_mid: Optional[Dict[int, int]],
    now_dt: datetime,
    *,
    goldbox_items: Optional[List[Dict[str, Any]]] = None,
    channel_username: str = "HOTpang911",
    bot_username: str = "coupang_deal_hub_bot",
) -> Tuple[str, List[List[Dict[str, Any]]]]:
    """오늘 골드박스·진행 중 주요 특가·어제 조회 상위 3개 다이제스트를 생성한다.

    세 섹션 모두 비어 있으면 ("", [])를 반환해 빈 안내 글 발송을 막는다.
    """
    cur = now_dt.astimezone(KST)
    today = cur.date()
    yesterday = today - timedelta(days=1)
    ch_slug = str(channel_username or "HOTpang911").strip().lstrip("@")
    bot_slug = str(bot_username or "coupang_deal_hub_bot").strip().lstrip("@")
    views_map = views_by_mid or {}

    parsed_posts: List[Tuple[datetime, int, Dict[str, Any], Dict[str, Any]]] = []
    for post in posts or []:
        try:
            mid = int(post.get("message_id") or 0)
            posted = datetime.fromisoformat(str(post["posted_at"]).replace("Z", "+00:00")).astimezone(KST)
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        if mid <= 0 or posted > cur:
            continue
        for it in post.get("items") or []:
            if isinstance(it, dict):
                parsed_posts.append((posted, mid, post, it))

    # 1) 오늘 골드박스
    gb_lines: List[str] = []
    used_mids = set()
    used_pids = set()
    for it in goldbox_items or []:
        mid = int(it.get("message_id") or 0)
        link = f"https://t.me/{ch_slug}/{mid}" if mid > 0 else str(it.get("deeplink") or "").strip()
        if mid <= 0 and not _OFFICIAL_COUPANG_URL_RE.match(link):
            continue
        line = _format_row(it, link)
        if line:
            gb_lines.append(line)
            if mid > 0:
                used_mids.add(mid)
            if it.get("product_id"):
                used_pids.add(str(it["product_id"]))
        if len(gb_lines) >= 3:
            break
    if len(gb_lines) < 3:
        today_gb = [
            (posted, mid, it)
            for posted, mid, post, it in parsed_posts
            if not post.get("all_closed")
            and not it.get("closed")
            and posted.date() == today
            and str(it.get("source") or "").lower() in {"goldbox", "goldbox_auto"}
            and mid not in used_mids
            and str(it.get("product_id") or "") not in used_pids
        ]
        today_gb.sort(key=lambda r: (int(r[2].get("discount_rate") or 0), r[0]), reverse=True)
        for _posted, mid, it in today_gb:
            line = _format_row(it, f"https://t.me/{ch_slug}/{mid}")
            if line:
                gb_lines.append(line)
                used_mids.add(mid)
                if it.get("product_id"):
                    used_pids.add(str(it["product_id"]))
            if len(gb_lines) >= 3:
                break

    # 2) 진행 중 주요 특가 (최근 24시간, 미마감)
    active_cands = [
        (posted, mid, it)
        for posted, mid, post, it in parsed_posts
        if not post.get("all_closed")
        and not it.get("closed")
        and timedelta(0) <= cur - posted <= timedelta(hours=24)
        and mid not in used_mids
        and str(it.get("product_id") or "") not in used_pids
    ]
    active_cands.sort(key=lambda r: (int(r[2].get("discount_rate") or 0), r[0]), reverse=True)
    active_lines: List[str] = []
    seen_active_mid = set()
    for _posted, mid, it in active_cands:
        if mid in seen_active_mid:
            continue
        line = _format_row(it, f"https://t.me/{ch_slug}/{mid}")
        if line:
            active_lines.append(line)
            seen_active_mid.add(mid)
        if len(active_lines) >= 3:
            break

    # 3) 어제 조회 상위 3개
    y_best_by_mid: Dict[int, Dict[str, Any]] = {}
    for posted, mid, _post, it in parsed_posts:
        if posted.date() == yesterday and int(views_map.get(mid) or 0) > 0:
            prev = y_best_by_mid.get(mid)
            if prev is None or int(it.get("discount_rate") or 0) > int(prev.get("discount_rate") or 0):
                y_best_by_mid[mid] = it
    top_y = sorted(y_best_by_mid.items(), key=lambda kv: (int(views_map.get(kv[0]) or 0), kv[0]), reverse=True)[:3]
    top_lines = [
        _format_row(it, f"https://t.me/{ch_slug}/{mid}", views=int(views_map.get(mid) or 0))
        for mid, it in top_y
    ]
    top_lines = [ln for ln in top_lines if ln]

    sections: List[str] = []
    if gb_lines:
        sections.append("🌟 <b>오늘 골드박스</b>\n" + "\n".join(gb_lines))
    if active_lines:
        sections.append("🔥 <b>진행 중 주요 특가</b>\n" + "\n".join(active_lines))
    if top_lines:
        sections.append("👀 <b>어제 조회 상위 3개</b>\n" + "\n".join(top_lines))
    if not sections:
        return "", []

    text = (
        f"☀️ <b>핫팡 아침 요약 · {cur:%m/%d}</b>\n"
        "<blockquote><b>📢 이 포스팅은 쿠팡 파트너스 활동의 일환으로, 이에 따른 일정액의 수수료를 제공받습니다.</b></blockquote>\n\n"
        + "\n\n".join(sections)
        + f"\n\n확인 시각: {cur:%Y-%m-%d %H:%M} KST (가격이 바뀌거나 품절될 수 있습니다)"
    )
    buttons: List[List[Dict[str, Any]]] = [
        [{"text": "🔔 원하는 품목만 알림 받기", "url": f"https://t.me/{bot_slug}?start=categories"}],
    ]
    return text, buttons
