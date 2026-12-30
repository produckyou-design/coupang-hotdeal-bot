"""네이버 쇼핑 검색 API 기반 내부 시장 최저가 교차 검증 모듈.

외부 캡션에는 네이버 가격/문구를 노출하지 않으며, 인증 키가 없거나 장애/429가 발생하면
조용히 fail-open(빈 dict 반환)하여 기존 쿠팡 검증 흐름에 영향을 주지 않는다.
"""
from __future__ import annotations

import os
import re
from statistics import median
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests

try:
    from rapidfuzz import fuzz as _rf_fuzz
    _RAPIDFUZZ_AVAILABLE = True
except ImportError:
    _rf_fuzz = None
    _RAPIDFUZZ_AVAILABLE = False

NAVER_SHOP_API_URL = "https://openapi.naver.com/v1/search/shop.json"
MAX_CALLS_PER_RUN = 20
TIMEOUT_SEC = 5

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_BRACKET_TAG_RE = re.compile(r"\[[^\]]*\]|\([^)]*(?:무배|무료|배송|특가|할인|쿠폰|와우|역대가|최저|종료)[^)]*\)")
_PRICE_TEXT_RE = re.compile(r"\b\d[\d,]*\s*원\b")
_PACK_COUNT_RE = re.compile(
    r"(\d{1,4})\s*(?:개입|개|입|봉지|봉|캔|병|팩|롤|매|정|포|세트|박스|묶음|마리|과|캡슐|켤레|장|통|ea|p)\b",
    re.I,
)
_EXPLICIT_PACK_TOKEN_RE = re.compile(
    r"(\d{1,4})\s*(개입|개|입|봉지|봉|캔|병|팩|롤|매|정|포|세트|박스|묶음|마리|과|캡슐|켤레|장|통|ea|p)\b",
    re.I,
)
_MULTI_COUNT_PRIORITY_UNITS = frozenset({
    "개입", "입", "봉지", "봉", "팩", "캔", "병", "마리", "과", "켤레", "롤", "통", "개", "박스", "세트", "묶음",
})
_MULTI_OPTION_TITLE_RE = re.compile(
    r"\d+(?:\.\d+)?\s*[~～-]\s*\d+(?:\.\d+)?\s*(?:kg|g|ml|l|개입?|입|봉지?|캔|병|팩|마리|과|캡슐|켤레|장|통|박스|롤|매|정|포)\b"
    r"|\d+\s*(?:개입?|입|봉지?|캔|병|팩|마리|과|캡슐|켤레|장|통|kg|g|ml|l)\s*/\s*\d+\s*(?:개입?|입|봉지?|캔|병|팩|마리|과|캡슐|켤레|장|통|kg|g|ml|l)"
    r"|옵션\s*선택|선택\s*가능|\(\s*선택\s*\)|\s선택$",
    re.I,
)
_UNIT_SIZE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(kg|g|ml|l)\b", re.I)
_STOP_TOKENS = frozenset({
    "무료배송", "무배", "로켓배송", "로켓프레시", "와우", "쿠팡", "특가", "할인", "세일",
    "정품", "공식", "당일발송", "초특가", "증정", "기획", "한정", "이벤트", "역대가",
})

_RUN_CACHE: Dict[str, Dict[str, Any]] = {}
_CALLS_THIS_RUN = 0
_CALL_BUDGET = MAX_CALLS_PER_RUN
_RATE_LIMITED = False


def is_configured() -> bool:
    return bool(
        str(os.getenv("NAVER_CLIENT_ID") or "").strip()
        and str(os.getenv("NAVER_CLIENT_SECRET") or "").strip()
    )


def reset_run_state() -> None:
    global _CALLS_THIS_RUN, _CALL_BUDGET, _RATE_LIMITED
    _RUN_CACHE.clear()
    _CALLS_THIS_RUN = 0
    _CALL_BUDGET = MAX_CALLS_PER_RUN
    _RATE_LIMITED = False


def reset_run_budget(max_calls: Optional[int] = None) -> int:
    """실행 중 시장 검증 호출 예산만 재설정한다(429 차단 플래그는 유지)."""
    global _CALLS_THIS_RUN, _CALL_BUDGET
    _CALLS_THIS_RUN = 0
    _CALL_BUDGET = max(0, int(MAX_CALLS_PER_RUN if max_calls is None else max_calls))
    return _CALL_BUDGET


def reserve_toss_budget(extra_calls: int = 8) -> int:
    """쿠팡 호출 이후 토스 전용 최소 네이버 검색 예산을 보장한다(429 차단 플래그는 유지)."""
    global _CALL_BUDGET
    extra = max(0, int(extra_calls or 0))
    _CALL_BUDGET = max(_CALL_BUDGET, _CALLS_THIS_RUN + extra)
    return max(0, _CALL_BUDGET - _CALLS_THIS_RUN)


def _strip_html(text: str) -> str:
    return re.sub(r"\s+", " ", _HTML_TAG_RE.sub(" ", str(text or ""))).strip()


def build_naver_search_query(title: str) -> str:
    cleaned = _strip_html(title)
    cleaned = _BRACKET_TAG_RE.sub(" ", cleaned)
    cleaned = _PRICE_TEXT_RE.sub(" ", cleaned)
    cleaned = re.sub(r"[,/|·•]+", " ", cleaned)
    cleaned = re.sub(r"[^\w\s가-힣.]", " ", cleaned)
    tokens: List[str] = []
    for raw in cleaned.split():
        tok = raw.strip(".")
        if not tok or tok.lower() in _STOP_TOKENS:
            continue
        if len(tok) == 1 and not tok.isdigit():
            continue
        tokens.append(tok)
        if len(tokens) >= 6:
            break
    return " ".join(tokens)


def _extract_pack_signature(text: str) -> Tuple[Optional[int], Optional[Tuple[str, float]]]:
    s = _strip_html(text).lower()
    cnt: Optional[int] = None
    tokens = [
        (int(val), unit.lower())
        for val, unit in _EXPLICIT_PACK_TOKEN_RE.findall(s)
        if val.isdigit() and 1 <= int(val) <= 500
    ]
    if tokens:
        # "10개입 500g 1개"처럼 뒤에 붙는 포장 단위(1개/1박스/1세트)보다 명시적 복수 수량을 우선한다.
        priority_multi = [v for v, u in tokens if v >= 2 and u in _MULTI_COUNT_PRIORITY_UNITS]
        any_multi = [v for v, _ in tokens if v >= 2]
        if priority_multi:
            cnt = priority_multi[-1]
        elif any_multi:
            cnt = any_multi[-1]
        else:
            cnt = tokens[-1][0]
    unit: Optional[Tuple[str, float]] = None
    m_u = _UNIT_SIZE_RE.search(s)
    if m_u:
        try:
            qty = float(m_u.group(1))
            u = m_u.group(2).lower()
            if u == "kg":
                unit = ("g", qty * 1000.0)
            elif u == "g":
                unit = ("g", qty)
            elif u == "l":
                unit = ("ml", qty * 1000.0)
            elif u == "ml":
                unit = ("ml", qty)
        except ValueError:
            unit = None
    return cnt, unit


def _core_tokens(text: str) -> List[str]:
    s = _strip_html(text).lower()
    s = _BRACKET_TAG_RE.sub(" ", s)
    s = re.sub(r"[^\w\s가-힣]", " ", s)
    out = []
    for tok in s.split():
        if len(tok) < 2 or tok in _STOP_TOKENS:
            continue
        if _PACK_COUNT_RE.fullmatch(tok) or _UNIT_SIZE_RE.fullmatch(tok):
            continue
        if tok not in out:
            out.append(tok)
    return out


def title_similarity_score(query_title: str, item_title: str) -> float:
    q_norm = " ".join(_core_tokens(query_title))
    i_norm = " ".join(_core_tokens(item_title))
    if not q_norm or not i_norm:
        return 0.0
    if _RAPIDFUZZ_AVAILABLE and _rf_fuzz is not None:
        return float(_rf_fuzz.token_set_ratio(q_norm, i_norm))
    q_set = set(q_norm.split())
    i_set = set(i_norm.split())
    if not q_set:
        return 0.0
    return (len(q_set & i_set) * 100.0) / len(q_set)


def _items_compatible(query_title: str, item_title: str) -> bool:
    if not _MULTI_OPTION_TITLE_RE.search(str(query_title or "")) and _MULTI_OPTION_TITLE_RE.search(str(item_title or "")):
        return False
    q_cnt, q_unit = _extract_pack_signature(query_title)
    i_cnt, i_unit = _extract_pack_signature(item_title)
    if q_cnt is not None and i_cnt is not None and q_cnt != i_cnt:
        return False
    if q_cnt is not None and q_cnt >= 2 and i_cnt is None:
        return False
    if q_unit is not None and i_unit is not None and q_unit[0] == i_unit[0]:
        hi = max(q_unit[1], i_unit[1])
        lo = min(q_unit[1], i_unit[1])
        if hi > 0 and (hi - lo) / hi > 0.15:
            return False
    q_toks = _core_tokens(query_title)
    i_text = re.sub(r"\s+", "", _strip_html(item_title).lower())
    if not q_toks:
        return False
    hits = sum(1 for tok in q_toks if tok in i_text)
    if not (hits >= 2 or (hits * 2 >= len(q_toks) and hits >= 1)):
        return False
    if _RAPIDFUZZ_AVAILABLE and title_similarity_score(query_title, item_title) < 70.0:
        return False
    return True


def _default_fetch(query: str) -> Tuple[int, Any]:
    headers = {
        "X-Naver-Client-Id": str(os.getenv("NAVER_CLIENT_ID") or "").strip(),
        "X-Naver-Client-Secret": str(os.getenv("NAVER_CLIENT_SECRET") or "").strip(),
    }
    res = requests.get(
        NAVER_SHOP_API_URL,
        headers=headers,
        params={"query": query, "display": 15, "sort": "sim"},
        timeout=TIMEOUT_SEC,
    )
    if res.status_code != 200:
        return res.status_code, None
    return 200, res.json()


def query_naver_market(
    title: str,
    sale_price: int,
    *,
    fetch: Optional[Callable[[str], Tuple[int, Any]]] = None,
) -> Dict[str, Any]:
    """동일 규격 네이버 쇼핑 최저가·중앙값과 쿠팡가 대비 가짜 할인/강한 특가 여부를 반환한다."""
    global _CALLS_THIS_RUN, _RATE_LIMITED
    if fetch is None and not is_configured():
        return {}
    if not isinstance(sale_price, int) or isinstance(sale_price, bool) or sale_price < 1000:
        return {}
    query = build_naver_search_query(title)
    if not query:
        return {}
    cache_key = f"{query.lower()}::{sale_price}"
    if cache_key in _RUN_CACHE:
        return dict(_RUN_CACHE[cache_key])
    if _RATE_LIMITED or _CALLS_THIS_RUN >= _CALL_BUDGET:
        return {}

    _CALLS_THIS_RUN += 1
    try:
        status, payload = (fetch or _default_fetch)(query)
    except Exception:
        return {}
    if status == 429:
        _RATE_LIMITED = True
        return {}
    if status != 200 or not isinstance(payload, dict):
        return {}

    items = payload.get("items")
    if not isinstance(items, list):
        return {}

    prices: List[int] = []
    non_cp_prices: List[int] = []
    brand = ""
    category1 = ""
    for row in items:
        if not isinstance(row, dict):
            continue
        item_title = str(row.get("title") or "")
        if not _items_compatible(title, item_title):
            continue
        try:
            lprice = int(str(row.get("lprice") or "").strip())
        except ValueError:
            continue
        if lprice < 1000 or not (sale_price * 0.35 <= lprice <= sale_price * 3.5):
            continue
        prices.append(lprice)
        mall = str(row.get("mallName") or "").strip().lower()
        if "쿠팡" not in mall and "coupang" not in mall:
            non_cp_prices.append(lprice)
        if not brand and str(row.get("brand") or "").strip():
            brand = str(row.get("brand")).strip()
        if not category1 and str(row.get("category1") or "").strip():
            category1 = str(row.get("category1")).strip()

    if not prices:
        return {}
    min_p = min(prices)
    med_p = int(median(prices))
    non_cp_min = min(non_cp_prices) if non_cp_prices else 0
    matched_count = len(prices)
    out = {
        "matched_count": matched_count,
        "naver_min_price": min_p,
        "naver_median_price": med_p,
        "naver_non_coupang_min": non_cp_min,
        "brand": brand,
        "category1": category1,
        "is_cheaper_than_market": sale_price < min_p and (min_p - sale_price) >= 500,
        "is_fake_discount": (
            matched_count >= 2
            and non_cp_min >= 1000
            and sale_price >= int(non_cp_min * 1.05)
        ),
        "is_strong_market_deal": (
            matched_count >= 3
            and med_p >= 1000
            and sale_price <= int(med_p * 0.85)
            and (non_cp_min == 0 or sale_price <= non_cp_min)
        ),
    }
    _RUN_CACHE[cache_key] = dict(out)
    return out
