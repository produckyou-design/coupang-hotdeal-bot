"""에누리(price.enuri.com) 공개 검색 SSR 기반 내부 시중 최저가 교차 검증 모듈.

robots.txt 기준 `/api/*`는 사용하지 않고 일반 검색 화면(`GET /search?keyword=...`)과
`Crawl-delay: 1`을 엄격히 준수한다. 외부 캡션에는 에누리 가격/문구를 노출하지 않으며,
차단·장애 시 fail-open(빈 dict 반환)하여 기존 쿠팡 검증 흐름에 영향을 주지 않는다.
"""
from __future__ import annotations

import json
import logging
import re
import time
from statistics import median
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests

import naver_market

logger = logging.getLogger(__name__)

ENURI_SEARCH_URL = "https://price.enuri.com/search"
MAX_CALLS_PER_RUN = 12
CRAWL_DELAY_SEC = 1.1
TIMEOUT_SEC = 6

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ko-KR,ko;q=0.9",
}
_NEXT_FLIGHT_RE = re.compile(r'self\.__next_f\.push\(\[1,"((?:\\.|[^"\\])*)"\]\)', re.S)
_OVERSEAS_OR_USED_RE = re.compile(
    r"\[해외\]|해외\s*직구|직구|병행\s*수입|병행|중고|리퍼|반품|전시\s*상품|전시품",
    re.I,
)
_COMBO_RE = re.compile(r"\+|콤보|combo", re.I)

_RUN_CACHE: Dict[str, Dict[str, Any]] = {}
_CALLS_THIS_RUN = 0
_CALL_BUDGET = MAX_CALLS_PER_RUN
_BLOCKED = False
_LAST_CALL_TS = 0.0
_HEALTH_CALLS = 0
_HEALTH_PARSED = 0
_HEALTH_BLOCKED = 0
_HEALTH_REDESIGN_HITS = 0
_HEALTH_EMPTY_STREAK = 0
_HEALTH_LAST_STATUS = 0


def reset_run_health() -> None:
    """에누리 실행 헬스 텔레메트리만 초기화한다."""
    global _HEALTH_CALLS, _HEALTH_PARSED, _HEALTH_BLOCKED, _HEALTH_REDESIGN_HITS, _HEALTH_EMPTY_STREAK, _HEALTH_LAST_STATUS
    _HEALTH_CALLS = 0
    _HEALTH_PARSED = 0
    _HEALTH_BLOCKED = 0
    _HEALTH_REDESIGN_HITS = 0
    _HEALTH_EMPTY_STREAK = 0
    _HEALTH_LAST_STATUS = 0


def get_run_health() -> Dict[str, Any]:
    """이번 실행의 에누리 호출·파싱·차단·구조변경 의심 지표를 반환한다."""
    return {
        "calls": _HEALTH_CALLS,
        "parsed": _HEALTH_PARSED,
        "blocked": _HEALTH_BLOCKED,
        "blocked_flag": bool(_BLOCKED),
        "redesign_hits": _HEALTH_REDESIGN_HITS,
        "empty_streak": _HEALTH_EMPTY_STREAK,
        "last_status": _HEALTH_LAST_STATUS,
    }


def reset_run_state() -> None:
    global _CALLS_THIS_RUN, _CALL_BUDGET, _BLOCKED
    _RUN_CACHE.clear()
    _CALLS_THIS_RUN = 0
    _CALL_BUDGET = MAX_CALLS_PER_RUN
    _BLOCKED = False
    reset_run_health()


def reset_run_budget(max_calls: Optional[int] = None) -> int:
    """실행 중 에누리 호출 예산만 재설정한다(403/429 차단 플래그·누적 헬스 지표는 유지)."""
    global _CALLS_THIS_RUN, _CALL_BUDGET
    _CALLS_THIS_RUN = 0
    _CALL_BUDGET = max(0, int(MAX_CALLS_PER_RUN if max_calls is None else max_calls))
    return _CALL_BUDGET


def reserve_toss_budget(extra_calls: int = 8) -> int:
    """쿠팡 호출 이후 토스 전용 최소 에누리 검색 예산을 보장한다(403/429 차단 플래그는 유지)."""
    global _CALL_BUDGET
    extra = max(0, int(extra_calls or 0))
    _CALL_BUDGET = max(_CALL_BUDGET, _CALLS_THIS_RUN + extra)
    return max(0, _CALL_BUDGET - _CALLS_THIS_RUN)


def _extract_balanced_json_object(text: str, start_idx: int) -> str:
    if start_idx < 0 or start_idx >= len(text) or text[start_idx] != "{":
        return ""
    depth = 0
    in_str = False
    esc = False
    for i in range(start_idx, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return text[start_idx : i + 1]
    return ""


def _decode_enuri_payload_text(html_text: str) -> str:
    decoded_parts: List[str] = []
    for chunk in _NEXT_FLIGHT_RE.findall(html_text):
        try:
            decoded_parts.append(json.loads(f'"{chunk}"'))
        except Exception:
            continue
    return "".join(decoded_parts) if decoded_parts else html_text


def parse_enuri_search_html(html_text: str) -> List[Dict[str, Any]]:
    """에누리 검색 SSR HTML의 Next.js Flight initProductList에서 상품 목록을 추출한다."""
    if not html_text:
        return []
    joined = _decode_enuri_payload_text(html_text)
    marker = '"initProductList":'
    idx = joined.find(marker)
    if idx < 0:
        return []
    obj_start = idx + len(marker)
    while obj_start < len(joined) and joined[obj_start] in " \t\r\n":
        obj_start += 1
    obj_text = _extract_balanced_json_object(joined, obj_start)
    if not obj_text:
        return []
    try:
        payload = json.loads(obj_text)
    except Exception:
        return []
    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return []

    rows: List[Dict[str, Any]] = []
    for raw in items:
        if not isinstance(raw, dict):
            continue
        price_info = raw.get("priceInfo") if isinstance(raw.get("priceInfo"), dict) else {}
        try:
            price = int(str(price_info.get("price") or "").replace(",", "").strip() or 0)
        except ValueError:
            price = 0
        try:
            mall_count = int(str(raw.get("mallCount") or "0").replace(",", "").strip() or 0)
        except ValueError:
            mall_count = 0
        thumb = raw.get("thumbnail") if isinstance(raw.get("thumbnail"), dict) else {}
        cat = raw.get("category") if isinstance(raw.get("category"), dict) else {}
        name = str(raw.get("name") or thumb.get("altText") or "").strip()
        if not name or price <= 0:
            continue
        rows.append(
            {
                "id": str(raw.get("id") or "").strip(),
                "type": str(raw.get("type") or "").strip(),
                "name": re.sub(r"\s+", " ", name),
                "price": price,
                "mall_count": mall_count,
                "category_name": str(cat.get("categoryName") or "").strip(),
            }
        )
    return rows


def _default_fetch(query: str) -> Tuple[int, str]:
    global _LAST_CALL_TS
    now_ts = time.monotonic()
    elapsed = now_ts - _LAST_CALL_TS
    if _LAST_CALL_TS > 0 and elapsed < CRAWL_DELAY_SEC:
        time.sleep(CRAWL_DELAY_SEC - elapsed)
    res = requests.get(
        ENURI_SEARCH_URL,
        headers=_HEADERS,
        params={"keyword": query},
        timeout=TIMEOUT_SEC,
    )
    _LAST_CALL_TS = time.monotonic()
    if res.status_code != 200:
        return res.status_code, ""
    return 200, res.text


def query_enuri_market(
    title: str,
    sale_price: int,
    *,
    fetch: Optional[Callable[[str], Tuple[int, str]]] = None,
    shipping_fee: Optional[int] = None,
    shipping_included_total: bool = False,
) -> Dict[str, Any]:
    """동일 규격 에누리 시중 최저가·중앙값과 과장 할인/강한 특가 여부를 반환한다."""
    global _CALLS_THIS_RUN, _BLOCKED
    global _HEALTH_CALLS, _HEALTH_PARSED, _HEALTH_BLOCKED, _HEALTH_REDESIGN_HITS, _HEALTH_EMPTY_STREAK, _HEALTH_LAST_STATUS
    if not isinstance(sale_price, int) or isinstance(sale_price, bool) or sale_price < 1000:
        return {}
    query = naver_market.build_naver_search_query(title)
    if not query:
        return {}
    cache_key = f"{query.lower()}::{sale_price}::{shipping_fee}::{int(bool(shipping_included_total))}"
    if cache_key in _RUN_CACHE:
        return dict(_RUN_CACHE[cache_key])
    if _BLOCKED or _CALLS_THIS_RUN >= _CALL_BUDGET:
        return {}

    _CALLS_THIS_RUN += 1
    _HEALTH_CALLS += 1
    try:
        status, html_text = (fetch or _default_fetch)(query)
    except Exception as exc:
        _HEALTH_EMPTY_STREAK += 1
        _HEALTH_LAST_STATUS = 0
        logger.warning("에누리 검색 요청 실패 (%s, query=%r)", type(exc).__name__, query[:40])
        return {}
    _HEALTH_LAST_STATUS = int(status or 0)
    if status in (403, 429):
        _BLOCKED = True
        _HEALTH_BLOCKED += 1
        _HEALTH_EMPTY_STREAK += 1
        logger.warning("에누리 검색 차단(HTTP %s) — 이번 실행 추가 호출 중단 (query=%r)", status, query[:40])
        return {}
    if status != 200 or not isinstance(html_text, str):
        _HEALTH_EMPTY_STREAK += 1
        logger.warning("에누리 검색 비정상 응답(HTTP %s, query=%r)", status, query[:40])
        return {}

    rows = parse_enuri_search_html(html_text)
    if not rows:
        _HEALTH_EMPTY_STREAK += 1
        if '"initProductList":' not in _decode_enuri_payload_text(html_text):
            _HEALTH_REDESIGN_HITS += 1
            logger.warning(
                "에누리 검색 HTML 구조 변경 의심(initProductList 누락, 누적 %d회, query=%r)",
                _HEALTH_REDESIGN_HITS,
                query[:40],
            )
        return {}
    _HEALTH_PARSED += 1
    _HEALTH_EMPTY_STREAK = 0

    prices: List[int] = []
    catalog_prices: List[int] = []
    max_mall_count = 0
    best_catalog_sim = 0.0
    q_has_overseas = bool(_OVERSEAS_OR_USED_RE.search(title))
    q_has_combo = bool(_COMBO_RE.search(title))
    q_wants_genuine = "정품" in str(title or "")
    for row in rows:
        item_name = str(row.get("name") or "")
        if not q_has_overseas and _OVERSEAS_OR_USED_RE.search(item_name):
            continue
        if not q_has_combo and _COMBO_RE.search(item_name):
            continue
        if q_wants_genuine and "정품" not in item_name:
            continue
        if not naver_market._items_compatible(title, item_name):
            continue
        price = int(row.get("price") or 0)
        if price < 1000 or not (sale_price * 0.35 <= price <= sale_price * 3.5):
            continue
        mall_cnt = int(row.get("mall_count") or 0)
        prices.append(price)
        if mall_cnt > max_mall_count:
            max_mall_count = mall_cnt
        if str(row.get("type") or "") == "model" and mall_cnt >= 10:
            catalog_prices.append(price)
            sim = naver_market.title_similarity_score(title, item_name)
            if sim > best_catalog_sim:
                best_catalog_sim = sim

    if not (
        len(prices) >= 2
        or (len(catalog_prices) >= 1 and max_mall_count >= 10 and best_catalog_sim >= 80.0)
    ):
        return {}

    ref_prices = catalog_prices if catalog_prices else prices
    min_p = min(ref_prices)
    med_p = int(median(ref_prices))
    # 2건일 때 최저가 1건 앵커 대신 중앙값을 써서 옵션 오매칭 오탐을 줄인다.
    fake_ref = med_p if len(ref_prices) >= 2 else min_p
    shipping_buffer = 0
    if shipping_included_total or shipping_fee is not None:
        raw_fee = int(shipping_fee or 0) if shipping_fee is not None else 0
        shipping_buffer = 3000 if raw_fee <= 0 else min(max(raw_fee, 3000), 6000)
    matched_count = len(ref_prices)
    out = {
        "matched_count": matched_count,
        "enuri_min_price": min_p,
        "enuri_median_price": med_p,
        "max_mall_count": max_mall_count,
        "is_cheaper_than_market": sale_price < min_p and (min_p - sale_price) >= 500,
        "is_fake_discount": (
            (len(prices) >= 2 or max_mall_count >= 10)
            and sale_price >= int(fake_ref * 1.05) + shipping_buffer
        ),
        "is_strong_market_deal": (
            (len(prices) >= 2 or max_mall_count >= 15)
            and med_p >= 1000
            and sale_price <= int(med_p * 0.85)
            and sale_price <= min_p
        ),
    }
    _RUN_CACHE[cache_key] = dict(out)
    return out
