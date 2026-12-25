"""핫딜 품질 채점, 반응 가속도, 댓글 여론 판독, 수요·전환 가중치 알고리즘 모듈."""

from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

KST = timezone(timedelta(hours=9))

_POS_COMMENT_RE = re.compile(
    r"탑승|역대가|역대급|무지성|쟁임|쟁여|결제|구매\s*완료|구입\s*완료|싸네요|핫딜\s*맞|좋은\s*가격|개꿀",
    re.IGNORECASE,
)
_NEGATION_POS_RE = re.compile(
    r"역대가\s*아님|역대급\s*아님|안\s*싸|비싼",
    re.IGNORECASE,
)
_TRAP_COMMENT_RE = re.compile(
    r"바이럴|업자|광고\s*같|정가\s*장난|배송비\s*장난|택배비\s*장난|상시가|비싼데|안\s*싼데|할인\s*아님",
    re.IGNORECASE,
)
_REOPEN_COMMENT_RE = re.compile(
    r"재입고|다시\s*열|품절\s*풀|살아남|구매\s*가능",
    re.IGNORECASE,
)

_AUTONOMOUS_SOURCES = frozenset({
    "jirum",
    "dealbago",
    "dealbago_comm",
    "whatdeal",
    "ohmyget",
    "dealspot",
    "lowchart",
    "direct_tracker",
    "goldbox",
    "goldbox_auto",
    "rank_surge",
    "unit_anomaly",
})


def analyze_comment_sentiment(comment_texts: Optional[List[str]]) -> Dict[str, Any]:
    """댓글 목록에서 구매 긍정·바이럴/함정·재입고 신호를 집계해 보정 점수를 반환한다."""
    positive_hits = 0
    trap_hits = 0
    reopen_hits = 0

    for raw in comment_texts or []:
        text = str(raw or "").strip()
        if not text:
            continue
        if _POS_COMMENT_RE.search(text) and not _NEGATION_POS_RE.search(text):
            positive_hits += 1
        if _TRAP_COMMENT_RE.search(text):
            trap_hits += 1
        if _REOPEN_COMMENT_RE.search(text):
            reopen_hits += 1

    pos_pts = 6 if positive_hits >= 3 else (4 if positive_hits >= 1 else 0)
    trap_pen = 16 if trap_hits >= 2 else (8 if trap_hits == 1 else 0)
    sentiment_bonus = max(-18, min(8, pos_pts - trap_pen))
    return {
        "positive_hits": positive_hits,
        "trap_hits": trap_hits,
        "reopen_hits": reopen_hits,
        "sentiment_bonus": sentiment_bonus,
    }


def compute_reaction_velocity(
    votes: int,
    comments: int,
    pending_wait: Optional[Dict[str, Any]] = None,
    *,
    first_seen_iso: str = "",
    now_dt: Optional[datetime] = None,
) -> Dict[str, Any]:
    """최초 포착 시각 대비 추천·댓글 증가 속도(분당 반응률)와 단시간 급상승 여부를 계산한다."""
    cur_dt = now_dt or datetime.now(KST)
    if cur_dt.tzinfo is None:
        cur_dt = cur_dt.replace(tzinfo=KST)
    else:
        cur_dt = cur_dt.astimezone(KST)

    raw_first = str((pending_wait or {}).get("first_seen_at") or first_seen_iso or "").strip()
    age_minutes = 15.0
    if raw_first:
        try:
            first_dt = datetime.fromisoformat(raw_first)
            if first_dt.tzinfo is None:
                first_dt = first_dt.replace(tzinfo=KST)
            else:
                first_dt = first_dt.astimezone(KST)
            elapsed_sec = max(0.0, (cur_dt - first_dt).total_seconds())
            age_minutes = max(1.0, elapsed_sec / 60.0)
        except Exception:
            age_minutes = 15.0

    v_int = int(votes or 0)
    c_int = int(comments or 0)
    first_votes = int((pending_wait or {}).get("first_votes", 0) or 0)
    delta_votes = max(0, v_int - first_votes) if pending_wait else v_int
    votes_per_min = v_int / max(5.0, age_minutes)
    has_observed_jump = bool(pending_wait) and delta_votes >= 10
    is_fast_surge = (
        age_minutes <= 30.0
        and v_int >= 15
        and c_int >= 12
        and (has_observed_jump or (votes_per_min >= 0.65 and v_int >= 18))
    )
    return {
        "age_minutes": round(age_minutes, 1),
        "votes_per_min": round(votes_per_min, 3),
        "delta_votes": delta_votes,
        "is_fast_surge": bool(is_fast_surge),
    }


def compute_demand_and_conversion_bonus(
    item: Dict[str, Any],
    *,
    demand_by_field: Optional[Dict[str, Any]] = None,
    alerts_cache: Optional[List[Dict[str, Any]]] = None,
    conversion_profile: Optional[Dict[str, Any]] = None,
) -> float:
    """구독자 분야/키워드 수요와 과거 실구매 전환 프로필을 종합해 0~10점 보너스를 계산한다."""
    bf = str(item.get("broad_field") or item.get("category") or "").strip().lower()
    title_l = str(item.get("clean_title") or "").strip().lower()
    norm_title = re.sub(r"\s+", "", title_l)

    demand_pts = 0.0
    if bf and isinstance(demand_by_field, dict):
        subs = int(demand_by_field.get(bf, 0) or 0)
        if subs > 0:
            demand_pts += min(3.0, math.log2(1 + subs) * 0.75)

    if alerts_cache and norm_title:
        for al in alerts_cache:
            if not isinstance(al, dict) or int(al.get("paused", 0) or 0) == 1:
                continue
            kw_low = str(al.get("keyword") or "").strip().lower()
            if not kw_low or len(kw_low) < 2 or kw_low.startswith(("pid:", "opt:")):
                continue
            norm_kw = re.sub(r"\s+", "", kw_low)
            if len(norm_kw) >= 2 and norm_kw in norm_title:
                demand_pts += 2.0
                break
    demand_pts = min(5.0, demand_pts)

    conv_pts = 0.0
    sale_p = int(item.get("sale_price", 0) or 0)
    is_major = bool(item.get("is_recognized_brand"))
    if 7_000 <= sale_p <= 35_000:
        conv_pts += 2.5
    elif (35_000 < sale_p <= 150_000) or (3_000 <= sale_p < 7_000):
        conv_pts += 1.5
    elif sale_p > 150_000 and is_major:
        conv_pts += 2.0

    if isinstance(conversion_profile, dict):
        top_fields = conversion_profile.get("top_fields") or ()
        pid = str(item.get("product_id") or "").strip()
        if bf and bf in top_fields:
            conv_pts += 1.0
        # 동일 상품 구매와 다른 상품 구매로 이어진 클릭은 별개다. 중복 가산하지 않는다.
        if pid and pid in (conversion_profile.get("direct_products") or ()):
            conv_pts += 2.0
        elif pid and pid in (conversion_profile.get("repeat_triggers") or ()):
            conv_pts += 1.0
    conv_pts = min(5.0, conv_pts)

    return round(min(10.0, max(0.0, demand_pts + conv_pts)), 2)


def compute_hotdeal_score(
    item: Dict[str, Any],
    *,
    demand_bonus: float = 0.0,
) -> Dict[str, Any]:
    """검증 시세·커뮤니티 신뢰도·브랜드·수요 및 업자 페널티를 종합해 0~100점과 거부 여부를 산출한다."""
    disc = int(item.get("discount_rate", 0) or 0)
    track = str(item.get("track") or "").strip()
    comp_lbl = str(item.get("comparison_label") or "").strip()
    is_low = bool(item.get("is_30d_low"))
    p10 = bool(item.get("unit_percentile_p10"))
    unit_ratio = float(item.get("unit_vs_median_ratio", 0.0) or 0.0)
    votes = int(item.get("votes", 0) or 0)
    comments = int(item.get("comments", 0) or 0)
    downvotes = int(item.get("downvotes", 0) or 0)
    cross_cnt = int(item.get("cross_source_count", 0) or 0)
    is_surge = bool(item.get("is_fast_surge"))
    pos_hits = int(item.get("positive_hits", 0) or 0)
    trap_hits = int(item.get("trap_hits", 0) or 0)
    is_major = bool(item.get("is_recognized_brand"))
    ship_lbl = str(item.get("shipping_label") or "")
    ship_type = str(item.get("shipping_type") or "").strip().lower()
    src = str(item.get("source") or "").strip().lower()
    price_cond = str(item.get("price_condition") or "")

    has_verified_base = bool(comp_lbl) or track in ("B", "B1", "B4") or is_low

    # ① 가격 매력도 (0~40)
    if has_verified_base:
        price_pts = min(25.0, max(0, disc) * 0.65) + (10.0 if is_low else 0.0) + (5.0 if (p10 or track == "B4") else 0.0)
    else:
        price_pts = min(16.0, max(0, disc) * 0.35)
    price_pts = min(40.0, price_pts)

    # ② 커뮤니티 신뢰도 (0~35)
    trust_pts = 0.0
    if src in _AUTONOMOUS_SOURCES:
        trust_pts += 8.0 if has_verified_base else 4.0
    trust_pts += min(14.0, max(0, votes) * 1.4 + max(0, comments) * 0.4)
    if is_surge:
        trust_pts += 4.0
    if cross_cnt >= 3:
        trust_pts += 18.0
    elif cross_cnt == 2:
        trust_pts += 12.0
    if pos_hits >= 3:
        trust_pts += 5.0
    elif pos_hits >= 1:
        trust_pts += 3.0
    trust_pts = min(35.0, trust_pts)

    # ③ 브랜드·배송 (0~15)
    has_free_ship = ("무료" in ship_lbl) or (ship_type in ("free", "wow_free"))
    brand_pts = (10.0 if is_major else 0.0) + (5.0 if has_free_ship else 0.0)

    # ④ 실구매·수요 보너스 (0~10)
    demand_pts = min(10.0, max(0.0, float(demand_bonus or 0.0)))

    # ⑤ 업자·바이럴·단가 역전 감점 (<=0)
    penalty_pts = 0.0
    if not is_major and not has_verified_base and (disc >= 45 or (disc >= 40 and "쿠폰" in price_cond)):
        penalty_pts -= 15.0
    if src not in _AUTONOMOUS_SOURCES and comments >= 8 and votes <= 1:
        penalty_pts -= 18.0
    if trap_hits >= 2:
        penalty_pts -= 16.0
    elif trap_hits == 1:
        penalty_pts -= 8.0
    if downvotes >= 2:
        penalty_pts -= 10.0 * min(2, downvotes)
    if unit_ratio >= 1.10:
        penalty_pts -= 25.0

    hard_veto = bool(not is_major and not has_verified_base and disc >= 45 and unit_ratio >= 1.15 and votes < 5)
    total = round(min(100.0, max(0.0, price_pts + trust_pts + brand_pts + demand_pts + penalty_pts)), 1)
    return {
        "score": total,
        "hard_veto": hard_veto,
        "veto_reason": "overpriced_unit_fake_msrp" if hard_veto else "",
        "breakdown": {
            "price": round(price_pts, 1),
            "trust": round(trust_pts, 1),
            "brand_ship": round(brand_pts, 1),
            "demand": round(demand_pts, 1),
            "penalty": round(penalty_pts, 1),
        },
    }
