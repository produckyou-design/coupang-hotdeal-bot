"""토스쇼핑 쉐어링크(Open API) 12개 경로 수집·검증·링크발급·Option B 포맷 모듈.

안전 원칙:
- 미인증 계정이므로 상품 조회 API(`/openapi/products/*`)는 절대 호출하지 않는다.
- 토큰 갱신 결과는 `.env`가 아닌 `data/toss_token_cache.json`과 메모리에만 캐시한다.
- 이미지 파일 다운로드·크롭·합성·문구 오버레이를 하지 않고, 텔레그램 기본
  Option B 작은 미리보기(`prefer_small_media: True, show_above_text: False`)로 표시한다.
- 외부 시세(`enuri_market`/`naver_market`) 근거가 없으면 할인율(%)을 절대 표기하지 않는다.
- 토스 게시물에는 쿠팡 고지·와우·로켓·workers.dev·역대가·30일 최저가 문구를 절대 넣지 않는다.
"""
from __future__ import annotations

import base64
import email.utils
import hashlib
import html
import io
import json
import logging
import os
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from urllib.parse import parse_qs, unquote, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup
from PIL import Image

import deal_discovery
import deal_quality
import enuri_market
import flyer_renderer
import naver_market
import price_history

logger = logging.getLogger(__name__)

KST = timezone(timedelta(hours=9))

TOSS_OFFICIAL_DISCLOSURE = (
    "이 콘텐츠는 토스쇼핑 쉐어링크 활동의 일환으로, 링크를 통한 구매가 발생하면 일정 수수료를 지급받습니다."
)
TOSS_TOP_DISCLOSURE_HTML = f"<blockquote><b>📢 {TOSS_OFFICIAL_DISCLOSURE}</b></blockquote>"

TOSS_TOKEN_URL = "https://oauth2.cert.toss.im/token"
TOSS_LINKS_URL = "https://sharelink.toss.im/openapi/links"
TOSS_PERFORMANCE_URL = "https://sharelink.toss.im/openapi/performance"
TOSS_SETTLEMENTS_URL = "https://sharelink.toss.im/openapi/settlements"
TOSS_ORDER_PRODUCTS_URL = "https://sharelink.toss.im/openapi/order-products"
TOSS_TOKEN_CACHE_PATH = os.path.join("data", "toss_token_cache.json")

OFFICIAL_TOSS_SHARELINK_RE = re.compile(
    r"^https://(?:toss\.shopping|toss\.im)/(?:_m/[A-Za-z0-9_-]+|t/\d+\?.*referrer=affiliate)"
)
_TOSS_PRODUCT_ID_RE = re.compile(
    r"^https?://(?:www\.)?(?:toss\.shopping/t/(\d+)|shopping\.toss\.im/(?:products?|t)/(\d+))",
    re.I,
)
_TOSS_LINK_SCAN_RE = re.compile(
    r"https?://(?:www\.)?(?:toss\.shopping/(?:[ti]/\d+|_m/[A-Za-z0-9_-]+)|shopping\.toss\.im/(?:products?|t)/\d+|toss\.im/_m/[A-Za-z0-9_-]+|get\.toss\.im/[A-Za-z0-9_/-]+|supertoss\.page\.link/[A-Za-z0-9_/-]+)[^\s\"'<>\\]*",
    re.I,
)
_TOSS_REDIRECT_HOSTS = frozenset({
    "toss.shopping",
    "www.toss.shopping",
    "shopping.toss.im",
    "toss.im",
    "www.toss.im",
    "get.toss.im",
    "supertoss.page.link",
})
_DEALBAGO_COMMUNITY_HOSTS = frozenset({
    "www.ppomppu.co.kr", "ppomppu.co.kr", "m.ppomppu.co.kr",
    "eomisae.co.kr", "www.eomisae.co.kr",
    "arca.live",
    "bbs.ruliweb.com", "m.ruliweb.com",
    "www.clien.net", "clien.net", "m.clien.net",
    "www.dealbada.com", "dealbada.com", "m.dealbada.com",
})
_DEALBAGO_CAT_PATHS = ("/food", "/living", "/digital", "/beauty", "/baby", "/car")

_CARD_REJECT_RE = re.compile(
    r"판매\s*종료|품절|종료됨|타겟\s*쿠폰|타겟쿠폰|타겟\)|타겟\s*할인|랜덤\s*쿠폰|랜덤|응모|추첨|이벤트\s*당첨|"
    r"상품권|기프티콘|쿠폰팩|메가딜|쿠팡이츠|배라|배스킨라빈스|스타벅스\s*e?카드|포인트\s*받기|"
    r"금융/적립|무료/혜택|\b0\s*원\b|\b100\s*원\b|\b1\s*원\b",
    re.I,
)
_HYPE_PREFIX_RE = re.compile(
    r"^(?:\[[^\]]{1,16}\]\s*|(?:선착순\s*특가|초대박\s*딜|대박\s*딜|역대급|역대가|최저가|초특가|특가|핫딜|광고)(?:[?!？！~:\-/·|,\)\s]+|$))+",
    re.I,
)
_TITLE_PRICE_CLAIM_RE = re.compile(
    r"(?:한번더\s*)?(?:\d+(?:\.\d+)?\s*(?:천|만)\s*원\s*(?:대|이하|미만|부터|초특가|특가)|만\s*원\s*(?:대|이하|미만))",
    re.I,
)
_CITY_PROMO_PREFIX_RE = re.compile(
    r"^(?:함께해서\s*즐거워지는\s*곳\s*[-–—|:]\s*)?(?:시티|CITY)\s*[-–—|:]?\s*",
    re.I,
)
_EMPTY_PROMO_ONLY_RE = re.compile(r"^(?:한번더|초특가|특가|핫딜|역대급|역대가|최저가|광고|시티|city)$", re.I)
_COUPANG_TERM_RE = re.compile(r"쿠팡이츠|쿠팡|로켓프레시|로켓와우|로켓배송|로켓|와우")

_MEM_ACCESS_TOKEN: str = ""
_MEM_TOKEN_EXPIRES_AT: float = 0.0
_ACCESS_DENIED_THIS_RUN: bool = False
_QUOTA_EXCEEDED_THIS_RUN: bool = False
_LAST_API_ERROR: str = ""
_LAST_LINK_ERROR_KIND: str = ""
TOSS_ROUNDUP_TITLE_RE = re.compile(
    r"(?:오늘의\s*핫딜\s*)?BEST\s*\d+|베스트\s*\d+|핫딜\s*모음|특가\s*모음|오늘의\s*핫딜\s*(?:정리|추천)",
    re.IGNORECASE,
)

RULIWEB_RSS_URL = "https://bbs.ruliweb.com/market/board/1020/rss"
HOTDEALMOEUM_BASE = "https://hotdealmoeum.com"
HOTDEALMOEUM_TOSS_URL = "https://hotdealmoeum.com/seller/toss"
HOTDEALMOEUM_RSS_URL = "https://hotdealmoeum.com/rss.xml"
CLOUD_SAFE_TOSS_SOURCES: Tuple[str, ...] = (
    "whatdeal",
    "dealbago",
    "ruliweb",
    "hotdealmoeum",
    "etoland",
    "eomisae",
)

OHMYGET_MAX_AGE_MINUTES = 720
DEALBAGO_TOSS_HISTORY_MAX_CALLS_PER_RUN = 4
_DEALBAGO_TOSS_HISTORY_CALLS: int = 0
_DEALBAGO_TOSS_HISTORY_BLOCKED: bool = False
_DEALBAGO_TOSS_HISTORY_CACHE: Dict[int, Dict[str, Any]] = {}

_DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ko-KR,ko;q=0.9",
}
_TG_BOT_UA = {"User-Agent": "TelegramBot (like TwitterBot)", "Accept-Language": "ko-KR,ko;q=0.9"}


def reset_run_state() -> None:
    """테스트·회차 시작 시 런타임 차단·한도 플래그 초기화."""
    global _ACCESS_DENIED_THIS_RUN, _QUOTA_EXCEEDED_THIS_RUN, _LAST_API_ERROR, _LAST_LINK_ERROR_KIND
    global _DEALBAGO_TOSS_HISTORY_CALLS, _DEALBAGO_TOSS_HISTORY_BLOCKED
    _ACCESS_DENIED_THIS_RUN = False
    _QUOTA_EXCEEDED_THIS_RUN = False
    _LAST_API_ERROR = ""
    _LAST_LINK_ERROR_KIND = ""
    _DEALBAGO_TOSS_HISTORY_CALLS = 0
    _DEALBAGO_TOSS_HISTORY_BLOCKED = False
    _DEALBAGO_TOSS_HISTORY_CACHE.clear()


def get_last_api_error() -> str:
    """이번 회차에서 감지된 토스 API 인증·한도 오류 코드('ACCESS_DENIED' | 'QUOTA_EXCEEDED' | '')."""
    return _LAST_API_ERROR


def get_last_link_error_kind() -> str:
    """직전 create_product_sharelink 호출의 실패 유형('' | 'run_stop' | 'product_rejected' | 'transient')."""
    return _LAST_LINK_ERROR_KIND


def _safe_resp_json(resp: Any) -> Dict[str, Any]:
    if not hasattr(resp, "json"):
        return {}
    try:
        data = resp.json()
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _extract_toss_error_code(body: Any) -> str:
    if not isinstance(body, dict):
        return ""
    fail_obj = body.get("fail")
    err_obj = body.get("error")
    raw = (
        body.get("errorCode")
        or (fail_obj.get("errorCode") if isinstance(fail_obj, dict) else "")
        or (fail_obj.get("code") if isinstance(fail_obj, dict) else "")
        or (fail_obj.get("reason") if isinstance(fail_obj, dict) else "")
        or (fail_obj if isinstance(fail_obj, str) else "")
        or (err_obj.get("errorCode") if isinstance(err_obj, dict) else "")
        or (err_obj.get("code") if isinstance(err_obj, dict) else "")
        or (err_obj.get("reason") if isinstance(err_obj, dict) else "")
        or (err_obj if isinstance(err_obj, str) else "")
        or ""
    )
    return str(raw).strip()


def _record_toss_api_error(err_code: str, status_code: int = 200) -> str:
    global _ACCESS_DENIED_THIS_RUN, _QUOTA_EXCEEDED_THIS_RUN, _LAST_API_ERROR
    code_u = str(err_code or "").upper()
    if "QUOTA_EXCEEDED" in code_u:
        _QUOTA_EXCEEDED_THIS_RUN = True
        _LAST_API_ERROR = "QUOTA_EXCEEDED"
        return "QUOTA_EXCEEDED"
    if "ACCESS_DENIED" in code_u or int(status_code or 0) in (401, 403):
        _ACCESS_DENIED_THIS_RUN = True
        _LAST_API_ERROR = "ACCESS_DENIED"
        return "ACCESS_DENIED"
    return ""


def _retry_after_seconds(resp: Any) -> float:
    headers = getattr(resp, "headers", None) or {}
    raw = str(headers.get("Retry-After") or headers.get("retry-after") or "").strip()
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return 1.0
    return max(0.5, min(3.0, val))


def is_configured() -> bool:
    """토스 쉐어링크 링크 발급에 필요한 최소 자격증명이 설정돼 있는지 확인."""
    return bool(
        str(os.getenv("TOSS_SHARELINK_ACCESS_KEY") or "").strip()
        and str(os.getenv("TOSS_SHARELINK_SECRET_KEY") or "").strip()
        and str(os.getenv("TOSS_SHARELINK_PUBLISHER_ID") or "").strip()
    )


def is_official_toss_sharelink(url: str) -> bool:
    """수익 추적이 가능한 공식 토스 쉐어링크(`shortUrl` 또는 `referrer=affiliate`)인지 검증."""
    return bool(OFFICIAL_TOSS_SHARELINK_RE.match(str(url or "").strip()))


def build_toss_link_preview_options(short_url: str) -> Dict[str, Any]:
    """Option B: 이미지 가공 0% · 제목 아래 작은 미리보기 카드."""
    return {
        "is_disabled": False,
        "url": str(short_url or "").strip(),
        "prefer_small_media": True,
        "show_above_text": False,
    }


def _unwrap_affiliate_redirect(url: str) -> str:
    """링크프라이스 등 경유 래퍼 URL에서 실제 토스 URL 파라미터만 추출."""
    raw = html.unescape(str(url or "").strip())
    if not raw:
        return ""
    try:
        parsed = urlsplit(raw)
        host = (parsed.hostname or "").lower()
        if "linkprice" in host or "ac.kr" in host:
            qs = parse_qs(parsed.query)
            for key in ("url", "tu", "u", "redirect", "target"):
                vals = qs.get(key) or []
                for v in vals:
                    cand = unquote(str(v or "")).strip()
                    if cand.startswith("http"):
                        return cand
        if host == "s.ppomppu.co.kr":
            qs = parse_qs(parsed.query)
            for v in (qs.get("target") or []):
                tok = unquote(str(v or "")).strip()
                if tok.startswith("http"):
                    return tok
                if tok and re.fullmatch(r"[A-Za-z0-9+/=_-]+", tok):
                    padded = tok.replace("-", "+").replace("_", "/")
                    padded += "=" * ((4 - len(padded) % 4) % 4)
                    try:
                        decoded = base64.b64decode(padded).decode("utf-8", errors="ignore").strip()
                    except Exception:
                        decoded = ""
                    if decoded.startswith(("http://", "https://")):
                        dec_host = (urlsplit(decoded).hostname or "").lower()
                        if dec_host in _TOSS_REDIRECT_HOSTS or "toss" in dec_host:
                            return decoded
    except Exception:
        pass
    return raw


def extract_toss_taca_id(url: str) -> Optional[int]:
    """토스쇼핑 상품 URL에서 양수 상품 ID(`tacaId`)만 추출."""
    raw = _unwrap_affiliate_redirect(url)
    m = _TOSS_PRODUCT_ID_RE.match(raw)
    if not m:
        return None
    val = m.group(1) or m.group(2) or ""
    if not val.isdigit():
        return None
    tid = int(val)
    return tid if tid > 0 else None


def toss_option_key(taca_id: int) -> str:
    """토스 상품 고유 식별용 가격 이력 키(쿠팡 버킷과 완전 분리)."""
    tid = int(taca_id or 0)
    if tid <= 0:
        return ""
    return f"toss:{tid}:cfg:sku"


def extract_toss_taca_id_from_ssr(raw_html: str) -> Optional[int]:
    """토스 SSR HTML/RSC 페이로드에서 양수 `tacaId`를 추출한다."""
    text = str(raw_html or "")
    if not text:
        return None
    m = re.search(r'\\?"tacaId\\?"\s*:\s*(\d+)', text)
    if not m:
        return None
    tid = int(m.group(1))
    return tid if tid > 0 else None


def resolve_toss_taca_id(url: str, *, session: Any = None) -> Optional[int]:
    """직접 상품 URL, `/i/{itemId}` 페이지 및 단축링크(`_m/...`)를 최대 5홉 추적해 `tacaId` 추출."""
    cur = _unwrap_affiliate_redirect(url)
    direct = extract_toss_taca_id(cur)
    if direct:
        return direct
    if not cur.startswith(("http://", "https://")):
        return None
    host = (urlsplit(cur).hostname or "").lower()
    if host not in _TOSS_REDIRECT_HOSTS:
        return None

    client = session if session is not None else requests
    for _ in range(5):
        try:
            resp = client.get(cur, headers=_DEFAULT_HEADERS, timeout=8, allow_redirects=False)
        except Exception:
            return None
        status = int(getattr(resp, "status_code", 0) or 0)
        headers = getattr(resp, "headers", None) or {}
        loc = str(headers.get("Location") or headers.get("location") or "").strip()
        if status in (301, 302, 303, 307, 308) and loc:
            nxt = urljoin(cur, loc)
            tid = extract_toss_taca_id(nxt)
            if tid:
                return tid
            nxt_host = (urlsplit(nxt).hostname or "").lower()
            if nxt_host not in _TOSS_REDIRECT_HOSTS:
                return None
            cur = nxt
            continue
        final_u = str(getattr(resp, "url", "") or "")
        return extract_toss_taca_id(final_u) or extract_toss_taca_id_from_ssr(
            str(getattr(resp, "text", "") or "")
        )
    return None


def _extract_rsc_text(soup: BeautifulSoup) -> str:
    """Next.js App Router `self.__next_f.push` 스크립트 조각을 원문 문자열로 복원."""
    chunks: List[str] = []
    for sc in soup.select("script"):
        st = sc.string or ""
        if "self.__next_f.push" not in st:
            continue
        for m in re.finditer(r'self\.__next_f\.push\(\[1,"(.*)"\]\)', st, re.S):
            raw_chunk = m.group(1)
            try:
                chunks.append(json.loads('"' + raw_chunk + '"'))
            except Exception:
                chunks.append(raw_chunk)
    return "".join(chunks)


def _parse_toss_ssr_detail(raw_html: str, soup: Optional[BeautifulSoup] = None) -> Dict[str, Any]:
    """토스 공식 SSR `detail` JSON 및 `deliveryText`에서 검증 가능한 필드만 추출."""
    parsed_soup = soup if soup is not None else BeautifulSoup(str(raw_html or ""), "html.parser")
    rsc = _extract_rsc_text(parsed_soup)
    if not rsc:
        return {}

    detail: Dict[str, Any] = {}
    m_det = re.search(r'"detail"\s*:\s*(\{"tacaId"\s*:)', rsc)
    if m_det:
        try:
            obj, _ = json.JSONDecoder().raw_decode(rsc[m_det.start(1):])
            if isinstance(obj, dict):
                detail = obj
        except Exception:
            detail = {}

    delivery_text = ""
    m_del = re.search(r'"deliveryText"\s*:\s*("(?:[^"\\]|\\.)*")', rsc)
    if m_del:
        try:
            delivery_text = _safe_caption_text(json.loads(m_del.group(1)))
        except Exception:
            delivery_text = ""

    if not detail and not delivery_text:
        return {}

    review = detail.get("review") if isinstance(detail.get("review"), dict) else {}
    cat_rank = detail.get("categoryRanking") if isinstance(detail.get("categoryRanking"), dict) else {}
    merchant = detail.get("merchant") if isinstance(detail.get("merchant"), dict) else {}
    del_info = detail.get("deliveryInfo") if isinstance(detail.get("deliveryInfo"), dict) else {}
    main_imgs = detail.get("mainImages") if isinstance(detail.get("mainImages"), list) else []
    img_url = _normalize_thumb_url(str(main_imgs[0])) if main_imgs else ""

    try:
        taca_id = int(detail.get("tacaId") or 0)
    except (TypeError, ValueError):
        taca_id = 0
    try:
        taca_item_id = int(detail.get("tacaItemId") or 0)
    except (TypeError, ValueError):
        taca_item_id = 0
    try:
        rev_count = int(review.get("count") or 0)
    except (TypeError, ValueError):
        rev_count = 0
    try:
        rev_score = float(review.get("rating") or 0.0)
    except (TypeError, ValueError):
        rev_score = 0.0
    try:
        rank_num = int(cat_rank.get("rank") or 0)
    except (TypeError, ValueError):
        rank_num = 0

    raw_name = str(detail.get("name") or "").strip()
    title = re.sub(r"\s*\|\s*토스쇼핑\s*$", "", raw_name).strip()
    if title == "토스쇼핑":
        title = ""

    return {
        "taca_id": taca_id,
        "taca_item_id": taca_item_id,
        "title": title,
        "review_count": rev_count,
        "review_score": rev_score,
        "img_url": img_url,
        "lowest_price_guaranteed": bool(detail.get("lowestPriceGuaranteed")),
        "category_name": str(cat_rank.get("categoryName") or "").strip(),
        "category_rank": rank_num if rank_num > 0 else 0,
        "merchant_name": str(merchant.get("name") or "").strip(),
        "is_authorized": bool(merchant.get("isAuthorized")),
        "is_best_seller": bool(merchant.get("isBestSeller")),
        "delivery_text": delivery_text,
        "arrival_guaranteed": str(del_info.get("arrivalType") or "").upper() == "GUARANTEED",
    }


def fetch_toss_official_meta(taca_id: int, *, session: Any = None) -> Dict[str, Any]:
    """`toss.shopping/t/{id}`의 공식 SSR `detail` JSON + OG 메타를 경량 조회."""
    if not isinstance(taca_id, int) or taca_id <= 0:
        return {}
    client = session if session is not None else requests
    try:
        resp = client.get(f"https://toss.shopping/t/{taca_id}", headers=_TG_BOT_UA, timeout=8)
        if int(getattr(resp, "status_code", 0) or 0) != 200:
            return {}
        text = str(getattr(resp, "text", "") or "")
        soup = BeautifulSoup(text, "html.parser")
        ssr = _parse_toss_ssr_detail(text, soup=soup)

        og_t = soup.select_one('meta[property="og:title"]')
        og_d = soup.select_one('meta[property="og:description"]')
        og_i = soup.select_one('meta[property="og:image"]')
        og_title = re.sub(r"\s*\|\s*토스쇼핑\s*$", "", str(og_t.get("content") if og_t else "")).strip()
        if og_title == "토스쇼핑":
            og_title = ""
        desc = str(og_d.get("content") if og_d else "").strip()
        review_count = 0
        review_score = 0.0
        m_rev = re.search(r"리뷰\s*([\d,]+)\s*개", desc)
        if m_rev:
            review_count = int(m_rev.group(1).replace(",", ""))
        m_sc = re.search(r"평점\s*(\d(?:\.\d)?)\s*점", desc)
        if m_sc:
            review_score = float(m_sc.group(1))
        og_img_url = _normalize_thumb_url(str(og_i.get("content") if og_i else ""))

        return {
            "taca_id": int(ssr.get("taca_id") or taca_id),
            "taca_item_id": int(ssr.get("taca_item_id") or 0),
            "title": str(ssr.get("title") or og_title),
            "description": desc,
            "review_count": max(int(ssr.get("review_count") or 0), review_count),
            "review_score": float(ssr.get("review_score") or review_score or 0.0),
            "img_url": str(ssr.get("img_url") or og_img_url),
            "lowest_price_guaranteed": bool(ssr.get("lowest_price_guaranteed")),
            "category_name": str(ssr.get("category_name") or "").strip(),
            "category_rank": int(ssr.get("category_rank") or 0),
            "merchant_name": str(ssr.get("merchant_name") or "").strip(),
            "is_authorized": bool(ssr.get("is_authorized")),
            "is_best_seller": bool(ssr.get("is_best_seller")),
            "delivery_text": str(ssr.get("delivery_text") or "").strip(),
            "arrival_guaranteed": bool(ssr.get("arrival_guaranteed")),
        }
    except Exception:
        return {}


def _read_token_cache(cache_path: str) -> Tuple[str, float]:
    try:
        if not cache_path or not os.path.exists(cache_path):
            return "", 0.0
        with open(cache_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        tok = str(data.get("access_token") or "").strip()
        exp = float(data.get("expires_at") or 0.0)
        return tok, exp
    except Exception:
        return "", 0.0


def _write_token_cache(cache_path: str, token: str, expires_at: float) -> None:
    if not cache_path or not token:
        return
    try:
        parent = os.path.dirname(cache_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(cache_path, "w", encoding="utf-8") as fh:
            json.dump(
                {"access_token": token, "expires_at": float(expires_at)},
                fh,
                ensure_ascii=False,
            )
    except Exception:
        logger.debug("토스 토큰 캐시 저장 생략")


def get_access_token(
    now_ts: Optional[float] = None,
    *,
    session: Any = None,
    cache_path: Optional[str] = None,
) -> Optional[str]:
    """캐시 우선 OAuth2 액세스 토큰 반환. `.env` 파일은 절대 수정하지 않는다."""
    global _MEM_ACCESS_TOKEN, _MEM_TOKEN_EXPIRES_AT
    now = float(time.time() if now_ts is None else now_ts)
    cpath = TOSS_TOKEN_CACHE_PATH if cache_path is None else cache_path

    if _MEM_ACCESS_TOKEN and _MEM_TOKEN_EXPIRES_AT > now + 120:
        return _MEM_ACCESS_TOKEN

    cached_tok, cached_exp = _read_token_cache(cpath)
    if cached_tok and cached_exp > now + 120:
        _MEM_ACCESS_TOKEN = cached_tok
        _MEM_TOKEN_EXPIRES_AT = cached_exp
        return cached_tok

    env_tok = str(os.getenv("TOSS_SHARELINK_ACCESS_TOKEN") or "").strip()
    try:
        env_exp = float(str(os.getenv("TOSS_SHARELINK_TOKEN_EXPIRES_AT") or "0").strip() or "0")
    except ValueError:
        env_exp = 0.0
    if env_tok and env_exp > now + 120:
        _MEM_ACCESS_TOKEN = env_tok
        _MEM_TOKEN_EXPIRES_AT = env_exp
        return env_tok

    access_key = str(os.getenv("TOSS_SHARELINK_ACCESS_KEY") or "").strip()
    secret_key = str(os.getenv("TOSS_SHARELINK_SECRET_KEY") or "").strip()
    if not access_key or not secret_key:
        return None

    client = session if session is not None else requests
    try:
        resp = client.post(
            TOSS_TOKEN_URL,
            data={
                "grant_type": "client_credentials",
                "client_id": access_key,
                "client_secret": secret_key,
                "scope": "sharelink:read sharelink:write",
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=10,
        )
        status = int(getattr(resp, "status_code", 0) or 0)
        body = _safe_resp_json(resp)
        if status != 200:
            kind = _record_toss_api_error(_extract_toss_error_code(body), status)
            logger.warning("토스 OAuth2 토큰 발급 실패 (HTTP %s%s)", status, f", {kind}" if kind else "")
            return None
        tok = str(body.get("access_token") or "").strip()
        expires_in = float(body.get("expires_in") or 3600)
        if not tok:
            kind = _record_toss_api_error(_extract_toss_error_code(body), 200)
            logger.warning("토스 OAuth2 응답에 access_token 없음%s", f" ({kind})" if kind else "")
            return None
        exp = now + max(60.0, expires_in)
        _MEM_ACCESS_TOKEN = tok
        _MEM_TOKEN_EXPIRES_AT = exp
        _write_token_cache(cpath, tok, exp)
        return tok
    except Exception as exc:
        logger.warning("토스 OAuth2 토큰 발급 예외 (%s)", type(exc).__name__)
        return None


def create_product_sharelink(
    taca_id: int,
    *,
    sub_tag_id: str = "",
    session: Any = None,
    cache_path: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """`POST /openapi/links`로 공식 쉐어링크(`shortUrl`) 발급. 미추적 `productUrl` 반환 금지."""
    global _ACCESS_DENIED_THIS_RUN, _QUOTA_EXCEEDED_THIS_RUN, _LAST_LINK_ERROR_KIND
    _LAST_LINK_ERROR_KIND = ""
    if _ACCESS_DENIED_THIS_RUN or _QUOTA_EXCEEDED_THIS_RUN:
        _LAST_LINK_ERROR_KIND = "run_stop"
        return None
    if not isinstance(taca_id, int) or taca_id <= 0:
        _LAST_LINK_ERROR_KIND = "product_rejected"
        return None
    publisher_id = str(os.getenv("TOSS_SHARELINK_PUBLISHER_ID") or "").strip()
    if not publisher_id:
        _LAST_LINK_ERROR_KIND = "run_stop"
        return None

    token = get_access_token(session=session, cache_path=cache_path)
    if not token:
        _LAST_LINK_ERROR_KIND = "run_stop" if (_ACCESS_DENIED_THIS_RUN or _QUOTA_EXCEEDED_THIS_RUN) else "transient"
        return None

    payload: Dict[str, Any] = {
        "landingType": "PRODUCT",
        "publisherId": publisher_id,
        "tacaId": int(taca_id),
    }
    tag = str(sub_tag_id or os.getenv("TOSS_SHARELINK_SUB_TAG_ID") or "").strip()
    if tag and re.fullmatch(r"[A-Za-z0-9._-]{1,64}", tag):
        payload["subTagId"] = tag

    client = session if session is not None else requests
    try:
        resp = None
        for attempt in range(2):
            resp = client.post(
                TOSS_LINKS_URL,
                json=payload,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
                timeout=10,
            )
            if int(getattr(resp, "status_code", 0) or 0) == 429 and attempt == 0:
                time.sleep(_retry_after_seconds(resp))
                continue
            break
        status = int(getattr(resp, "status_code", 0) or 0)
        body = _safe_resp_json(resp)
        if status != 200:
            kind = _record_toss_api_error(_extract_toss_error_code(body), status)
            if kind:
                _LAST_LINK_ERROR_KIND = "run_stop"
            elif status in (400, 404, 422):
                _LAST_LINK_ERROR_KIND = "product_rejected"
            else:
                _LAST_LINK_ERROR_KIND = "transient"
            logger.warning("토스 쉐어링크 발급 실패 (HTTP %s%s)", status, f", {kind}" if kind else "")
            return None
        if str(body.get("resultType") or "").upper() != "SUCCESS":
            err_code = _extract_toss_error_code(body)
            kind = _record_toss_api_error(err_code, 200)
            if kind == "ACCESS_DENIED":
                _LAST_LINK_ERROR_KIND = "run_stop"
                logger.warning("토스 쉐어링크 ACCESS_DENIED 감지 — 이번 회차 추가 호출 중단")
            elif kind == "QUOTA_EXCEEDED":
                _LAST_LINK_ERROR_KIND = "run_stop"
                logger.warning("토스 쉐어링크 일일 발급 한도 초과(QUOTA_EXCEEDED) — 이번 회차 링크 발급 중단")
            else:
                _LAST_LINK_ERROR_KIND = "product_rejected"
                logger.warning("토스 쉐어링크 발급 거절 (code=%s)", err_code or "unknown")
            return None
        succ = body.get("success") or {}
        short_url = str(succ.get("shortUrl") or "").strip()
        origin_url = str(succ.get("originUrl") or "").strip()
        if not is_official_toss_sharelink(short_url):
            if is_official_toss_sharelink(origin_url):
                short_url = origin_url
            else:
                _LAST_LINK_ERROR_KIND = "product_rejected"
                logger.warning("토스 쉐어링크 응답 URL 검증 실패")
                return None
        return {
            "short_url": short_url,
            "origin_url": origin_url,
            "taca_id": int(taca_id),
            "taca_item_id": succ.get("tacaItemId"),
        }
    except Exception as exc:
        logger.warning("토스 쉐어링크 발급 예외 (%s)", type(exc).__name__)
        return None


def _parse_relative_minutes(text: str) -> Optional[int]:
    s = str(text or "")
    if "방금" in s:
        return 0
    m_min = re.search(r"(\d{1,3})\s*분\s*전", s)
    if m_min:
        return int(m_min.group(1))
    m_hr = re.search(r"(\d{1,2})\s*시간\s*전", s)
    if m_hr:
        return int(m_hr.group(1)) * 60
    m_day = re.search(r"(\d{1,2})\s*일\s*전", s)
    if m_day:
        return int(m_day.group(1)) * 1440
    return None


def _parse_view_count(text: str) -> int:
    s = str(text or "")
    m_man = re.search(r"(\d+(?:\.\d+)?)\s*만\s*명이\s*봤", s)
    if m_man:
        return int(round(float(m_man.group(1)) * 10000))
    m_num = re.search(r"([\d,]+)\s*명이\s*봤", s)
    if m_num:
        return int(m_num.group(1).replace(",", ""))
    return 0


def _clean_toss_title(raw_title: str) -> str:
    t = html.unescape(str(raw_title or "")).replace("\xa0", " ")
    t = re.sub(r"\s+", " ", t).strip()
    for _ in range(3):
        nxt = _CITY_PROMO_PREFIX_RE.sub("", t).strip()
        if nxt == t:
            break
        t = nxt
    for _ in range(4):
        nxt = _HYPE_PREFIX_RE.sub("", t).strip()
        if nxt == t:
            break
        t = nxt
    t = re.sub(r"\b\d+\s*년\s*최저가\s*", " ", t)
    t = re.sub(r"\b\d+%\s*↓\s*", " ", t)
    t = _TITLE_PRICE_CLAIM_RE.sub(" ", t)
    t = re.sub(r"\s+(?:한번더|초특가|역대급|역대가)$", "", t)
    t = re.sub(r"토스쇼핑\s*하루만|토스쇼핑|토스", " ", t)
    t = _COUPANG_TERM_RE.sub(" ", t)
    t = re.sub(r"\(\s*[\d,]+\s*원\s*(?:/\s*(?:무료|무배|배송비\s*[\d,]*\s*원?))?\s*\)\s*$", "", t)
    t = re.sub(r"\s+\d{1,3},\d{0,3}(?:\.{2,}|…)\s*$", "", t)
    t = re.sub(r"\s+[\d,]+\s*원(?:\s*/\s*(?:무료|무배|무료배송|배송비\s*[\d,]*\s*원?))?\s*$", "", t)
    t = re.sub(r"\s+\d{1,3},\d{3}\s*/\s*(?:무료|무배|무료배송)\s*$", "", t)
    t = re.sub(r"\s{2,}", " ", t).strip(" -·/|:,")
    if _EMPTY_PROMO_ONLY_RE.fullmatch(t) or len(re.sub(r"[^가-힣A-Za-z0-9]", "", t)) < 2:
        return ""
    return t


def _short_toss_label(title: str, max_len: int = 24) -> str:
    cleaned = _clean_toss_title(title)
    if not cleaned:
        return ""
    if deal_quality.is_quantified_plus_bundle(cleaned):
        return deal_quality.headline(cleaned, limit=max(max_len, 30)) or cleaned
    if len(cleaned) <= max_len:
        return cleaned
    return deal_quality.headline(cleaned, limit=max_len) or (cleaned[: max_len - 1].rstrip() + "…")


def _parse_shipping(text: str) -> Tuple[str, int]:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    if "무료배송" in s or "무료 배송" in s or re.search(r"(?:/|\(|\s|^)(?:무료|무배)(?:\)|\s|/|$)", s):
        return "무료배송", 0
    if re.search(r"배송비?\s*포함", s):
        return "배송비 포함", 0
    m_fee = re.search(r"배송비\s*([\d,]+)\s*원", s)
    if m_fee:
        fee = int(m_fee.group(1).replace(",", ""))
        if 0 < fee <= 20000:
            return f"배송비 {fee:,}원", fee
        if fee == 0:
            return "무료배송", 0
    return "", -1


def _safe_int_price(raw: Any) -> int:
    s = re.sub(r"[^\d]", "", str(raw or ""))
    return int(s) if s.isdigit() else 0


def _normalize_thumb_url(raw_url: str) -> str:
    u = str(raw_url or "").strip()
    if not u:
        return ""
    if u.startswith("//"):
        u = "https:" + u
    if not u.startswith("https://"):
        return ""
    return u


def _to_html_text(raw: Any) -> str:
    if isinstance(raw, bytes):
        head = raw[:1024].decode("ascii", errors="ignore").lower()
        if "euc-kr" in head or "ks_c_5601" in head or "cp949" in head:
            try:
                return raw.decode("cp949", errors="ignore")
            except Exception:
                pass
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return raw.decode("cp949", errors="ignore")
    return str(raw or "")


def _parse_rfc822_age_minutes(pub_date: str, now_utc: datetime) -> Optional[int]:
    if not pub_date:
        return None
    try:
        dt = email.utils.parsedate_to_datetime(pub_date.strip())
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int((now_utc - dt.astimezone(timezone.utc)).total_seconds() // 60)
    except Exception:
        return None


def _extract_taca_id_from_html(
    soup: BeautifulSoup,
    raw_html: str,
    *,
    resolver: Optional[Callable[[str], Optional[int]]] = None,
) -> Optional[int]:
    fn = resolver if resolver is not None else resolve_toss_taca_id
    candidates: List[str] = []
    for a in soup.find_all("a", href=True):
        href = str(a.get("href") or "").strip()
        if any(k in href.lower() for k in ("toss", "linkprice", "s.ppomppu.co.kr")):
            candidates.append(href)
    for m_u in _TOSS_LINK_SCAN_RE.finditer(raw_html):
        candidates.append(m_u.group(0).replace("\\u0026", "&").replace("\\/", "/"))

    seen_c: Set[str] = set()
    for c in candidates:
        c = _unwrap_affiliate_redirect(c)
        if not c or c in seen_c:
            continue
        seen_c.add(c)
        direct = extract_toss_taca_id(c)
        if direct:
            return direct
    for c in seen_c:
        resolved = fn(c)
        if resolved:
            return resolved
    return None


def _build_toss_deal(
    *,
    taca_id: int,
    source: str,
    origin: str,
    clean_title: str,
    sale_price: int,
    shipping_label: str,
    shipping_fee: int,
    source_url: str,
    img_url: str = "",
    is_today_deal: bool = False,
    review_score: float = 0.0,
    review_count: int = 0,
    views: int = 0,
    ends_today: bool = False,
    deal_end_at: str = "",
    meta_fetcher: Optional[Callable[[int], Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    if not taca_id or taca_id <= 0 or sale_price < 2000 or not shipping_label or shipping_fee < 0:
        return None
    title = _clean_toss_title(clean_title)
    if not title or _CARD_REJECT_RE.search(title) or TOSS_ROUNDUP_TITLE_RE.search(title):
        return None

    # 공식 토스 SSR 메타 보강 (1회 경량 조회로 순위·최저가보장·공식브랜드·배송·리뷰 통합 확보)
    meta: Dict[str, Any] = {}
    if meta_fetcher is not None:
        try:
            raw_meta = meta_fetcher(int(taca_id))
            if isinstance(raw_meta, dict):
                meta = raw_meta
        except Exception:
            meta = {}
    had_price_claim = bool(_TITLE_PRICE_CLAIM_RE.search(str(clean_title or "")))
    has_dirty_meta = bool(re.search(r"[\d,]{3,9}\s*원|무료배송|\|\s*\d+\s*(?:분|시간|일)\s*전", title))
    official_title = _clean_toss_title(str(meta.get("title") or ""))
    if (title.endswith(("...", "…")) or had_price_claim or has_dirty_meta or len(title) < 5) and len(official_title) >= 6:
        title = official_title
    meta_rev_cnt = int(meta.get("review_count") or 0)
    if meta_rev_cnt > review_count:
        review_count = meta_rev_cnt
        if meta.get("review_score"):
            review_score = float(meta["review_score"])
    elif review_score <= 0 and meta.get("review_score"):
        review_score = float(meta["review_score"])
    if not img_url and meta.get("img_url"):
        img_url = str(meta["img_url"])

    category_name = str(meta.get("category_name") or "").strip()
    category_rank = int(meta.get("category_rank") or 0)
    merchant_name = str(meta.get("merchant_name") or "").strip()
    lowest_price_guaranteed = bool(meta.get("lowest_price_guaranteed"))
    is_authorized = bool(meta.get("is_authorized"))
    is_best_seller = bool(meta.get("is_best_seller"))
    delivery_text = _safe_caption_text(str(meta.get("delivery_text") or ""))
    arrival_guaranteed = bool(meta.get("arrival_guaranteed"))
    taca_item_id = int(meta.get("taca_item_id") or 0)

    total_price = int(sale_price) + int(shipping_fee)
    unit_info = flyer_renderer.format_intuitive_unit_label(
        title,
        int(sale_price),
        shipping_fee=int(shipping_fee),
    )
    unit_basis_title = title
    if not unit_info and official_title:
        unit_info = flyer_renderer.format_intuitive_unit_label(
            official_title,
            int(sale_price),
            shipping_fee=int(shipping_fee),
        )
        unit_basis_title = official_title
    if unit_info and not price_history.verify_displayed_unit_price(unit_info, unit_basis_title, int(total_price)):
        unit_info = ""
    cat_hint = f"{official_title} {category_name}".strip()
    return {
        "deal_id": f"toss_{int(taca_id)}",
        "option_key": toss_option_key(int(taca_id)),
        "product_id": str(int(taca_id)),
        "taca_id": int(taca_id),
        "taca_item_id": taca_item_id,
        "mall": "toss",
        "source": source,
        "origin": origin,
        "is_today_deal": bool(is_today_deal),
        "clean_title": title,
        "official_title": official_title,
        "short_title": _short_toss_label(title, max_len=24),
        "sale_price": int(sale_price),
        "shipping_fee": int(shipping_fee),
        "total_price": int(total_price),
        "shipping_label": shipping_label,
        "unit_info": unit_info,
        "orig_price": 0,
        "comparison_price": 0,
        "comparison_label": "",
        "discount_rate": 0,
        "review_score": float(review_score or 0.0),
        "review_count": int(review_count or 0),
        "views": int(views or 0),
        "ends_today": bool(ends_today),
        "deal_end_at": str(deal_end_at or ""),
        "lowest_price_guaranteed": lowest_price_guaranteed,
        "category_name": category_name,
        "category_rank": category_rank,
        "merchant_name": merchant_name,
        "is_authorized": is_authorized,
        "is_best_seller": is_best_seller,
        "delivery_text": delivery_text,
        "arrival_guaranteed": arrival_guaranteed,
        "category": price_history.classify_deal_category(title, body_text=cat_hint),
        "img_url": _normalize_thumb_url(img_url),
        "source_url": source_url,
        "observed_at": time.time(),
    }


def _parse_generic_community_toss_detail(
    row: Dict[str, Any],
    fetch: Callable[[str], Any],
    *,
    source: str,
    origin: str,
    body_selectors: Tuple[str, ...] = (".article-body", ".article-content", ".board-contents", ".view_content", ".post_content", "#article-view", ".content"),
    title_selectors: Tuple[str, ...] = (".title-row .title", ".subject_text", ".post_subject", "h1", "h2.title"),
    resolver: Optional[Callable[[str], Optional[int]]] = None,
    meta_fetcher: Optional[Callable[[int], Dict[str, Any]]] = None,
    allow_default_toss_shipping: bool = False,
) -> Optional[Dict[str, Any]]:
    link = str(row.get("link") or "").strip()
    if not link:
        return None
    try:
        raw_html = _to_html_text(fetch(link))
    except Exception:
        return None
    if not raw_html:
        return None
    soup = BeautifulSoup(raw_html, "html.parser")
    body_el = None
    for sel in body_selectors:
        body_el = soup.select_one(sel)
        if body_el:
            break
    body_el = body_el or soup
    body_txt = re.sub(r"\s+", " ", body_el.get_text(" ", strip=True))
    if re.search(r"품절|판매\s*종료|이미지\s*사용\s*금지|종료됨", body_txt):
        return None

    taca_id = _extract_taca_id_from_html(body_el, raw_html, resolver=resolver)
    if not taca_id:
        return None

    raw_title = str(row.get("title") or "").strip()
    if not raw_title:
        for sel in title_selectors:
            t_el = soup.select_one(sel)
            if t_el:
                raw_title = t_el.get_text(" ", strip=True)
                if raw_title:
                    break
    if not raw_title:
        raw_title = str(row.get("label") or "")
    if _CARD_REJECT_RE.search(raw_title):
        return None

    label_all = f"{row.get('label', '')} {raw_title} {body_txt[:800]}"
    sale_price = int(row.get("listed_price") or 0)
    if sale_price < 2000:
        m_price = re.search(r"([\d,]{3,9})\s*원", label_all)
        if not m_price:
            return None
        sale_price = int(m_price.group(1).replace(",", ""))
    if sale_price < 2000:
        return None

    shipping_label, shipping_fee = _parse_shipping(label_all)
    if (not shipping_label or shipping_fee < 0) and allow_default_toss_shipping:
        shipping_label, shipping_fee = "무료배송", 0
    if not shipping_label or shipping_fee < 0:
        return None

    img_url = ""
    img_el = body_el.select_one("img[src]")
    if img_el:
        img_url = _normalize_thumb_url(str(img_el.get("src") or ""))
    if not img_url:
        og_img = soup.select_one('meta[property="og:image"]')
        if og_img and og_img.get("content"):
            img_url = _normalize_thumb_url(str(og_img["content"]))

    return _build_toss_deal(
        taca_id=taca_id,
        source=source,
        origin=origin,
        clean_title=raw_title,
        sale_price=sale_price,
        shipping_label=shipping_label,
        shipping_fee=shipping_fee,
        source_url=link,
        img_url=img_url,
        meta_fetcher=meta_fetcher,
    )


# ----------------------------------------------------------------------
# 1. 지름알림 (/, /curation/toss, /trending/hot)
# ----------------------------------------------------------------------
def collect_jirum_toss_candidates(
    fetch: Callable[[str], Any],
    *,
    max_items: int = 12,
    seen: Optional[Set[str]] = None,
) -> List[Dict[str, Any]]:
    """지름알림 홈(하루만·배송명시)·토스 큐레이션·인기 순으로 미확인 활성 토스 후보 수집."""
    seen_ids: Set[str] = set()
    external_seen: Set[str] = set(seen or ())
    candidates: List[Dict[str, Any]] = []
    # /curation/toss는 배송비 필드가 누락된 카드가 많아 앞세우면 홈(/) 하루만 딜이 굶는다.
    curation_cap = max(2, max_items // 2)
    curation_added = 0
    for path in ("/", "/curation/toss", "/trending/hot"):
        if path == "/curation/toss" and curation_added >= curation_cap:
            continue
        try:
            raw = fetch(deal_discovery.JIRUM + path)
            html_txt = _to_html_text(raw)
        except Exception as exc:
            err_s = str(exc)
            if "429" in err_s or "쿨다운" in err_s:
                break
            continue
        if "local_rate_limited" in html_txt[:120]:
            break
        if not html_txt:
            continue
        soup = BeautifulSoup(html_txt, "html.parser")
        for a in soup.select('a[href^="/products/"], a[href^="/hotdeal/"]'):
            href = str(a.get("href") or "").strip()
            m = re.fullmatch(r"/(?:products|hotdeal)/(\d+)/?", href)
            if not m:
                continue
            cid = f"jirum_toss_{m.group(1)}"
            if cid in seen_ids or cid in external_seen:
                continue
            label = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
            if "토스" not in label or _CARD_REJECT_RE.search(label):
                continue
            is_today_deal = "하루만" in label
            if not is_today_deal:
                age_min = _parse_relative_minutes(label)
                if age_min is not None and age_min > 180:
                    continue
            seen_ids.add(cid)
            origin = "토스쇼핑 하루만" if is_today_deal else "커뮤니티"
            if not is_today_deal:
                for name in deal_discovery.ORIGINS:
                    if name in label:
                        origin = name
                        break
            candidates.append(
                {
                    "id": cid,
                    "source": "toss_jirum",
                    "origin": origin,
                    "is_today_deal": is_today_deal,
                    "label": label,
                    "link": deal_discovery.JIRUM + href,
                    "views": _parse_view_count(label),
                }
            )
            if path == "/curation/toss":
                curation_added += 1
            if len(candidates) >= max_items:
                return candidates
            if path == "/curation/toss" and curation_added >= curation_cap:
                break
    return candidates


def parse_jirum_toss_detail(
    row: Dict[str, Any],
    fetch: Callable[[str], Any],
    *,
    resolver: Optional[Callable[[str], Optional[int]]] = None,
    meta_fetcher: Optional[Callable[[int], Dict[str, Any]]] = None,
    reject_out: Optional[Set[str]] = None,
    now_dt: Optional[datetime] = None,
) -> Optional[Dict[str, Any]]:
    """지름알림 토스 상세에서 상품 ID·가격·배송·평점·활성 여부 추출."""
    link = str(row.get("link") or "").strip()
    rid = str(row.get("id") or "").strip()
    if not link:
        return None
    try:
        raw_html = _to_html_text(fetch(link))
    except Exception:
        return None
    if not raw_html or "local_rate_limited" in raw_html[:120]:
        return None

    def _mark_reject() -> None:
        if reject_out is not None and rid:
            reject_out.add(rid)

    soup = BeautifulSoup(raw_html, "html.parser")
    full_text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    if "이미지 사용 금지" in full_text:
        _mark_reject()
        return None
    if deal_discovery._has_jirum_negative_warning(soup):
        _mark_reject()
        return None

    product_ld: Dict[str, Any] = {}
    for sc in soup.select('script[type="application/ld+json"]'):
        try:
            obj = json.loads(sc.get_text() or "{}")
        except ValueError:
            continue
        if isinstance(obj, dict) and obj.get("@type") == "Product":
            product_ld = obj
            break

    offer = product_ld.get("offers") if isinstance(product_ld.get("offers"), dict) else {}
    avail = str(offer.get("availability") or "").strip()
    if avail and "InStock" not in avail:
        _mark_reject()
        return None

    is_today_deal = bool(row.get("is_today_deal"))
    deal_end_at = _extract_jirum_deal_end_at(raw_html)
    if deal_end_at:
        try:
            cur_dt = (now_dt or datetime.now(KST)).astimezone(KST) if (now_dt and now_dt.tzinfo) else (now_dt or datetime.now(KST)).replace(tzinfo=KST)
            end_dt = datetime.fromisoformat(deal_end_at.replace("Z", "+00:00"))
            end_dt = end_dt.replace(tzinfo=KST) if end_dt.tzinfo is None else end_dt.astimezone(KST)
            if end_dt <= cur_dt:
                _mark_reject()
                return None
        except Exception:
            pass
    ends_today = bool(re.search(r"오늘\s*밤\s*12시\s*종료|오늘\s*마감", full_text))
    recently_checked = bool(re.search(r"방금\s*전\s*확인|\d+\s*(?:분|시간)\s*전\s*확인", full_text))
    if is_today_deal and not (ends_today or recently_checked or deal_end_at):
        return None

    raw_name = str(product_ld.get("name") or "").strip()
    if not raw_name:
        h1 = soup.select_one("h1")
        raw_name = h1.get_text(" ", strip=True) if h1 else str(row.get("label") or "")
    if _CARD_REJECT_RE.search(raw_name):
        _mark_reject()
        return None

    taca_id = _extract_taca_id_from_html(soup, raw_html, resolver=resolver)
    if not taca_id:
        return None

    sale_price = _safe_int_price(offer.get("price"))
    if sale_price <= 0:
        m_p = re.search(r"([\d,]{3,9})\s*원", str(row.get("label") or ""))
        if m_p:
            sale_price = int(m_p.group(1).replace(",", ""))
    if sale_price < 2000:
        _mark_reject()
        return None

    ship_hint = ""
    props = [p for p in (product_ld.get("additionalProperty") or []) if isinstance(p, dict)]
    for target_name in ("배송", "가격"):
        for prop in props:
            if str(prop.get("name") or "").strip() == target_name:
                val = str(prop.get("value") or "").strip()
                if val and _parse_shipping(val)[0]:
                    ship_hint = val
                    break
        if ship_hint:
            break
    if not ship_hint:
        m_ship = re.search(r"배송비\s*(무료배송|무료\s*배송|[\d,]+\s*원)", full_text)
        if m_ship:
            ship_hint = "무료배송" if "무료" in m_ship.group(1) else f"배송비 {m_ship.group(1)}"
        elif re.search(r"무료\s*배송", full_text):
            ship_hint = "무료배송"
    shipping_label, shipping_fee = _parse_shipping(ship_hint)
    if not shipping_label or shipping_fee < 0:
        _mark_reject()
        return None

    review_score = 0.0
    review_count = 0
    agg = product_ld.get("aggregateRating") if isinstance(product_ld.get("aggregateRating"), dict) else {}
    if agg:
        try:
            review_score = float(agg.get("ratingValue") or 0)
            review_count = int(float(agg.get("reviewCount") or agg.get("ratingCount") or 0))
        except ValueError:
            pass
    if review_count <= 0:
        m_rev = re.search(r"[★⭐]\s*(\d(?:\.\d)?)\s*\(([\d,]+)\)", full_text)
        if m_rev:
            review_score = float(m_rev.group(1))
            review_count = int(m_rev.group(2).replace(",", ""))

    img_url = ""
    ld_imgs = product_ld.get("image")
    if isinstance(ld_imgs, list) and ld_imgs:
        img_url = _normalize_thumb_url(str(ld_imgs[0]))
    elif isinstance(ld_imgs, str):
        img_url = _normalize_thumb_url(ld_imgs)
    if not img_url:
        og_img = soup.select_one('meta[property="og:image"]')
        if og_img and og_img.get("content"):
            img_url = _normalize_thumb_url(str(og_img["content"]))

    return _build_toss_deal(
        taca_id=taca_id,
        source="toss_jirum",
        origin=str(row.get("origin") or "토스쇼핑"),
        clean_title=raw_name,
        sale_price=sale_price,
        shipping_label=shipping_label,
        shipping_fee=shipping_fee,
        source_url=link,
        img_url=img_url,
        is_today_deal=is_today_deal,
        review_score=review_score,
        review_count=review_count,
        views=int(row.get("views") or 0),
        ends_today=ends_today,
        deal_end_at=deal_end_at,
        meta_fetcher=meta_fetcher,
    )


# ----------------------------------------------------------------------
# 2. 오마이겟 (/mall/toss) — 구형 직링크(u=) 및 신형 카드(/go/toss-deal-N) 지원
# ----------------------------------------------------------------------
_OHMYGET_GO_PATH_RE = re.compile(r"^https://ohmyget\.com/go/toss-deal-\d+$")


def _parse_iso_age_minutes(iso_str: str, now_utc: datetime) -> Optional[int]:
    raw = str(iso_str or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int((now_utc - dt.astimezone(timezone.utc)).total_seconds() // 60)
    except Exception:
        return None


def _resolve_ohmyget_go_redirect(go_url: str) -> Optional[str]:
    """ohmyget.com/robots.txt(Disallow: /go/) 준수를 위해 기본 HTTP 리다이렉트 추적은 비활성화한다."""
    _ = go_url
    return None


def _extract_ohmyget_embedded_deals(raw_html: str) -> Dict[str, Dict[str, Any]]:
    """HTML에 내장된 오마이겟 `toss-deal-N` JSON 메타를 id별로 파싱."""
    unesc = html.unescape(raw_html)
    decoder = json.JSONDecoder()
    found: Dict[str, Dict[str, Any]] = {}
    for m in re.finditer(r'\{"id"\s*:\s*"toss-deal-\d+"', unesc):
        try:
            obj, _ = decoder.raw_decode(unesc[m.start():])
        except ValueError:
            continue
        if isinstance(obj, dict):
            oid = str(obj.get("id") or "").strip()
            if oid and oid not in found:
                found[oid] = obj
    return found


def collect_ohmyget_toss_candidates(
    fetch: Callable[[str], Any],
    *,
    max_items: int = 10,
    seen: Optional[Set[str]] = None,
    now: Optional[datetime] = None,
    resolver: Optional[Callable[[str], Optional[int]]] = None,
    go_resolver: Optional[Callable[[str], Optional[str]]] = None,
    meta_fetcher: Optional[Callable[[int], Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """오마이겟 /mall/toss 목록에서 구형 직링크(u=) 및 신형(/go/toss-deal-N) 토스 딜 추출."""
    url = "https://ohmyget.com/mall/toss"
    try:
        raw_html = _to_html_text(fetch(url))
        soup = BeautifulSoup(raw_html, "html.parser")
    except Exception:
        return []
    external_seen: Set[str] = set(seen or ())
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    fn_res = resolver if resolver is not None else resolve_toss_taca_id
    fn_go = go_resolver if go_resolver is not None else _resolve_ohmyget_go_redirect
    out: List[Dict[str, Any]] = []

    # 2-A) 구형 `/go/out?id=...&u=...` 형식 (추가 요청 없음)
    groups: Dict[str, Dict[str, Any]] = {}
    for a in soup.select("a[href^='/go/out']"):
        href = str(a.get("href") or "")
        qs = parse_qs(urlsplit(href).query)
        target = str((qs.get("u") or [""])[0] or "").strip()
        did = str((qs.get("id") or [""])[0] or "").strip()
        if not did or not target or "toss" not in target.lower():
            continue
        rec = groups.setdefault(did, {"id": did, "target": target, "anchor": a, "texts": []})
        txt = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
        if txt and txt not in rec["texts"]:
            rec["texts"].append(txt)

    for did, rec in groups.items():
        row_id = f"ohmyget_toss_{did}"
        if row_id in external_seen:
            continue
        card = rec["anchor"]
        for _ in range(5):
            parent = card.parent
            if not parent or len(parent.get_text(" ", strip=True)) >= 500:
                break
            parent_ids = {
                str((parse_qs(urlsplit(str(pa.get("href") or "")).query).get("id") or [""])[0] or "").strip()
                for pa in parent.select("a[href^='/go/out']")
            }
            parent_ids.discard("")
            if len(parent_ids) > 1:
                break
            card = parent
        card_text = re.sub(r"\s+", " ", card.get_text(" | ", strip=True))
        if _CARD_REJECT_RE.search(card_text) or any(tok in card_text for tok in ("종료", "품절", "마감", "가격 확인")):
            continue
        age_min = _parse_relative_minutes(card_text)
        if age_min is not None and age_min > 180:
            continue
        m_price = re.search(r"(\d[\d,]{2,})\s*원", card_text)
        if not m_price:
            continue
        sale_price = int(m_price.group(1).replace(",", ""))
        if sale_price < 2000:
            continue
        shipping_label, shipping_fee = _parse_shipping(card_text)
        if not shipping_label or shipping_fee < 0:
            continue
        taca_id = extract_toss_taca_id(rec["target"]) or fn_res(rec["target"])
        if not taca_id:
            continue
        title_cands = [t for t in rec["texts"] if len(t) >= 4 and "바로" not in t]
        title = max(title_cands, key=len) if title_cands else ""
        if not title:
            continue
        origin = did.split("-", 1)[0] if "-" in did else "오마이겟"
        deal = _build_toss_deal(
            taca_id=taca_id,
            source="toss_ohmyget",
            origin=origin,
            clean_title=title,
            sale_price=sale_price,
            shipping_label=shipping_label,
            shipping_fee=shipping_fee,
            source_url=url,
            meta_fetcher=meta_fetcher,
        )
        if deal:
            deal["row_id"] = row_id
            out.append(deal)
            if len(out) >= max_items:
                return out

    # 2-B) 신형 `<article data-deal-id="toss-deal-N">` 카드 (배치 갱신 주기를 고려해 최대 720분, 180분 초과 건은 토스 SSR 실존 확인)
    embedded = _extract_ohmyget_embedded_deals(raw_html)
    for art in soup.select("article[data-deal-id^='toss-deal-']"):
        if len(out) >= max_items:
            break
        slot_id = str(art.get("data-deal-id") or "").strip()
        meta_obj = embedded.get(slot_id) or {}
        card_text = re.sub(r"\s+", " ", art.get_text(" | ", strip=True))
        if _CARD_REJECT_RE.search(card_text) or any(tok in card_text for tok in ("종료", "품절", "마감", "가격 확인")):
            continue
        posted_at = str(meta_obj.get("posted_at") or "").strip()
        age_min = _parse_iso_age_minutes(posted_at, now_utc) if posted_at else _parse_relative_minutes(card_text)
        if age_min is not None and age_min > OHMYGET_MAX_AGE_MINUTES:
            continue
        price_raw = str(meta_obj.get("price_label") or "")
        m_price = re.search(r"(\d[\d,]{2,})\s*원", price_raw or card_text)
        if not m_price:
            continue
        sale_price = int(m_price.group(1).replace(",", ""))
        if sale_price < 2000:
            continue
        shipping_label, shipping_fee = _parse_shipping(card_text)
        if not shipping_label or shipping_fee < 0:
            continue
        title = str(meta_obj.get("title") or "").strip()
        if not title:
            img_el = art.select_one("img[alt]")
            title = str(img_el.get("alt") or "").strip() if img_el else ""
        if len(title) < 4:
            continue
        # data-deal-id는 슬롯 번호이므로 재사용 충돌을 막기 위해 내용 기반 row_id를 쓴다.
        sig = hashlib.sha1(f"{title}|{sale_price}|{posted_at}".encode("utf-8")).hexdigest()[:12]
        row_id = f"ohmyget_toss_{sig}"
        if row_id in external_seen:
            continue
        a_go = art.select_one("a[href^='/go/toss-deal-']")
        go_path = str(meta_obj.get("go_url") or (a_go.get("href") if a_go else "") or "").strip()
        if not go_path.startswith("/go/toss-deal-"):
            continue
        go_url = urljoin("https://ohmyget.com", go_path)
        target_url = fn_go(go_url)
        if not target_url:
            continue
        taca_id = extract_toss_taca_id(target_url) or fn_res(target_url)
        if not taca_id:
            continue
        img_url = _normalize_thumb_url(str(meta_obj.get("thumbnail_url") or ""))
        if not img_url:
            img_el = art.select_one("img[src]")
            img_url = _normalize_thumb_url(str(img_el.get("src") if img_el else ""))
        ssr_state = {"ok": False}

        def _checked_meta_fetcher(tid: int, _state: Dict[str, bool] = ssr_state) -> Dict[str, Any]:
            if meta_fetcher is None:
                return {}
            res_m = meta_fetcher(tid) or {}
            if isinstance(res_m, dict) and (
                res_m.get("taca_id")
                or res_m.get("taca_item_id")
                or res_m.get("title")
                or int(res_m.get("review_count") or 0) > 0
            ):
                _state["ok"] = True
            return res_m if isinstance(res_m, dict) else {}

        deal = _build_toss_deal(
            taca_id=taca_id,
            source="toss_ohmyget",
            origin="오마이겟",
            clean_title=title,
            sale_price=sale_price,
            shipping_label=shipping_label,
            shipping_fee=shipping_fee,
            source_url=url,
            img_url=img_url,
            meta_fetcher=_checked_meta_fetcher if meta_fetcher is not None else None,
        )
        if age_min is not None and age_min > 180 and meta_fetcher is not None and not ssr_state["ok"]:
            continue
        if deal:
            deal["row_id"] = row_id
            out.append(deal)
    return out


# ----------------------------------------------------------------------
# 3. 왓딜 RSS (whatdeal.kr/rss.xml)
# ----------------------------------------------------------------------
def collect_whatdeal_toss_candidates(
    fetch: Callable[[str], Any],
    *,
    max_items: int = 8,
    seen: Optional[Set[str]] = None,
    now: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """왓딜 RSS에서 최근 3시간 내 토스 딜 목록 추출."""
    try:
        xml_txt = _to_html_text(fetch("https://whatdeal.kr/rss.xml"))
        root = ET.fromstring(xml_txt)
    except Exception:
        return []
    external_seen: Set[str] = set(seen or ())
    seen_ids: Set[str] = set()
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    out: List[Dict[str, Any]] = []
    for it in root.findall(".//item"):
        title = str(it.findtext("title") or "").strip()
        desc = str(it.findtext("description") or "").strip()
        link = str(it.findtext("link") or "").strip()
        pub = str(it.findtext("pubDate") or "").strip()
        if not link or ("토스" not in title and "토스" not in desc and "/toss_" not in link):
            continue
        if _CARD_REJECT_RE.search(f"{title} {desc}"):
            continue
        age_min = _parse_rfc822_age_minutes(pub, now_utc)
        if age_min is not None and age_min > 180:
            continue
        if "/share/" in link:
            cid_tail = link.rsplit("/", 2)[-2]
        else:
            cid_tail = hashlib.sha1(link.encode("utf-8")).hexdigest()[:12]
        cid = f"whatdeal_toss_{cid_tail}"
        if cid in seen_ids or cid in external_seen:
            continue
        seen_ids.add(cid)
        m_price = re.search(r"([\d,]{3,9})\s*원", f"{desc} {title}")
        price = int(m_price.group(1).replace(",", "")) if m_price else 0
        out.append({
            "id": cid,
            "source": "toss_whatdeal",
            "origin": "왓딜",
            "title": title,
            "label": f"{title} {desc}",
            "listed_price": price,
            "link": link,
        })
        if len(out) >= max_items:
            break
    return out


def parse_whatdeal_toss_detail(
    row: Dict[str, Any],
    fetch: Callable[[str], Any],
    *,
    resolver: Optional[Callable[[str], Optional[int]]] = None,
    meta_fetcher: Optional[Callable[[int], Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    return _parse_generic_community_toss_detail(
        row,
        fetch,
        source="toss_whatdeal",
        origin="왓딜",
        resolver=resolver,
        meta_fetcher=meta_fetcher,
    )


# ----------------------------------------------------------------------
# 4. 딜바고 커뮤니티 (카테고리 순환) — 상세에서 직링크 또는 원글 1홉 추적
# ----------------------------------------------------------------------
def select_dealbago_toss_paths(now: Optional[datetime] = None) -> Tuple[str, ...]:
    now_dt = (now or datetime.now(KST)).astimezone(KST) if (now and now.tzinfo) else (now or datetime.now(KST))
    idx = (now_dt.timetuple().tm_yday * 24 + now_dt.hour) % len(_DEALBAGO_CAT_PATHS)
    return (_DEALBAGO_CAT_PATHS[idx], _DEALBAGO_CAT_PATHS[(idx + 1) % len(_DEALBAGO_CAT_PATHS)])


def collect_dealbago_toss_candidates(
    fetch: Callable[[str], Any],
    *,
    extra_paths: Optional[Tuple[str, ...]] = None,
    max_items: int = 8,
    seen: Optional[Set[str]] = None,
) -> List[Dict[str, Any]]:
    paths = extra_paths if extra_paths is not None else select_dealbago_toss_paths()
    seen_ids: Set[str] = set()
    external_seen: Set[str] = set(seen or ())
    out: List[Dict[str, Any]] = []
    for path in paths:
        try:
            soup = BeautifulSoup(_to_html_text(fetch(deal_discovery.DEALBAGO + path)), "html.parser")
        except Exception:
            continue
        for a in soup.select('a[href^="/deal/"]'):
            href = str(a.get("href") or "").split("?")[0]
            m = re.fullmatch(r"/deal/(\d+)", href)
            if not m:
                continue
            cid = f"dealbago_toss_{m.group(1)}"
            if cid in seen_ids or cid in external_seen:
                continue
            label = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
            if "토스" not in label or _CARD_REJECT_RE.search(label):
                continue
            seen_ids.add(cid)
            m_price = re.search(r"([\d,]{3,9})\s*원", label)
            price = int(m_price.group(1).replace(",", "")) if m_price else 0
            out.append({
                "id": cid,
                "source": "toss_dealbago",
                "origin": "딜바고",
                "label": label,
                "listed_price": price,
                "link": deal_discovery.DEALBAGO + href,
            })
            if len(out) >= max_items:
                return out
    return out


def parse_dealbago_toss_detail(
    row: Dict[str, Any],
    fetch: Callable[[str], Any],
    *,
    resolver: Optional[Callable[[str], Optional[int]]] = None,
    meta_fetcher: Optional[Callable[[int], Dict[str, Any]]] = None,
    reject_out: Optional[Set[str]] = None,
) -> Optional[Dict[str, Any]]:
    link = str(row.get("link") or "").strip()
    rid = str(row.get("id") or "").strip()
    if not link:
        return None
    try:
        raw_html = _to_html_text(fetch(link))
    except Exception:
        return None
    if not raw_html:
        return None

    def _mark_reject() -> None:
        if reject_out is not None and rid:
            reject_out.add(rid)

    soup = BeautifulSoup(raw_html, "html.parser")
    body_txt = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    if re.search(r"판매\s*종료|품절|종료됨|이미지\s*사용\s*금지", body_txt):
        _mark_reject()
        return None

    taca_id = _extract_taca_id_from_html(soup, raw_html, resolver=resolver)
    if not taca_id:
        for a in soup.find_all("a", href=True):
            href = str(a.get("href") or "").strip()
            host = (urlsplit(href).hostname or "").lower()
            if host in _DEALBAGO_COMMUNITY_HOSTS:
                try:
                    sub_html = _to_html_text(fetch(href))
                    sub_soup = BeautifulSoup(sub_html, "html.parser")
                    taca_id = _extract_taca_id_from_html(sub_soup, sub_html, resolver=resolver)
                    if taca_id:
                        body_txt = f"{body_txt} {re.sub(r'\s+', ' ', sub_soup.get_text(' ', strip=True)[:600])}"
                        break
                except Exception:
                    continue
    if not taca_id:
        return None

    raw_title = str(row.get("label") or "")
    h1 = soup.select_one("h1")
    if h1 and h1.get_text(strip=True):
        raw_title = h1.get_text(" ", strip=True)
    sale_price = int(row.get("listed_price") or 0)
    if sale_price < 2000:
        m_p = re.search(r"([\d,]{3,9})\s*원", f"{row.get('label', '')} {body_txt}")
        if not m_p:
            _mark_reject()
            return None
        sale_price = int(m_p.group(1).replace(",", ""))
    shipping_label, shipping_fee = _parse_shipping(f"{row.get('label', '')} {body_txt}")
    if not shipping_label or shipping_fee < 0:
        _mark_reject()
        return None
    og_img = soup.select_one('meta[property="og:image"]')
    img_url = _normalize_thumb_url(str(og_img.get("content") if og_img else ""))
    return _build_toss_deal(
        taca_id=taca_id,
        source="toss_dealbago",
        origin="딜바고",
        clean_title=raw_title,
        sale_price=sale_price,
        shipping_label=shipping_label,
        shipping_fee=shipping_fee,
        source_url=link,
        img_url=img_url,
        meta_fetcher=meta_fetcher,
    )


# ----------------------------------------------------------------------
# 5. 아카라이브 (arca.live/b/hotdeal)
# ----------------------------------------------------------------------
def collect_arca_toss_candidates(
    fetch: Callable[[str], Any],
    *,
    max_items: int = 6,
    seen: Optional[Set[str]] = None,
) -> List[Dict[str, Any]]:
    list_url = "https://arca.live/b/hotdeal"
    try:
        soup = BeautifulSoup(_to_html_text(fetch(list_url)), "html.parser")
    except Exception:
        return []
    now_utc = datetime.now(timezone.utc)
    external_seen: Set[str] = set(seen or ())
    out: List[Dict[str, Any]] = []
    seen_hrefs: Set[str] = set()
    for row in soup.select("a.vrow.column, div.vrow.hybrid"):
        if "notice" in (row.get("class") or []):
            continue
        link_tag = row if row.name == "a" else row.select_one('a.title[href], a[href^="/b/hotdeal/"]')
        if not link_tag or not link_tag.get("href"):
            continue
        href = urljoin(list_url, str(link_tag["href"]).split("?")[0])
        if href in seen_hrefs or "/b/hotdeal/" not in href:
            continue
        cid = f"arca_toss_{href.rsplit('/', 1)[-1]}"
        if cid in external_seen:
            continue
        row_txt = re.sub(r"\s+", " ", row.get_text(" ", strip=True))
        if "토스" not in row_txt or _CARD_REJECT_RE.search(row_txt):
            continue
        time_el = row.select_one("time[datetime]")
        if time_el and time_el.get("datetime"):
            try:
                dt = datetime.fromisoformat(str(time_el["datetime"]).replace("Z", "+00:00"))
                if (now_utc - dt.astimezone(timezone.utc)).total_seconds() > 180 * 60:
                    continue
            except ValueError:
                pass
        seen_hrefs.add(href)
        out.append({"id": cid, "source": "toss_arca", "origin": "아카", "label": row_txt, "link": href})
        if len(out) >= max_items:
            break
    return out


def parse_arca_toss_detail(
    row: Dict[str, Any],
    fetch: Callable[[str], Any],
    *,
    resolver: Optional[Callable[[str], Optional[int]]] = None,
    meta_fetcher: Optional[Callable[[int], Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    return _parse_generic_community_toss_detail(
        row,
        fetch,
        source="toss_arca",
        origin="아카",
        body_selectors=(".article-body", ".article-content"),
        title_selectors=(".title-row .title", "h1"),
        resolver=resolver,
        meta_fetcher=meta_fetcher,
    )


# ----------------------------------------------------------------------
# 6. 어미새 (/os, /fs, /rt)
# ----------------------------------------------------------------------
def collect_eomisae_toss_candidates(
    fetch: Callable[[str], Any],
    *,
    max_items: int = 6,
    seen: Optional[Set[str]] = None,
) -> List[Dict[str, Any]]:
    seen_hrefs: Set[str] = set()
    external_seen: Set[str] = set(seen or ())
    out: List[Dict[str, Any]] = []
    for board_url in ("https://eomisae.co.kr/os", "https://eomisae.co.kr/fs", "https://eomisae.co.kr/rt"):
        try:
            soup = BeautifulSoup(_to_html_text(fetch(board_url)), "html.parser")
        except Exception:
            continue
        for a in soup.select('a[href^="/os/"], a[href^="/fs/"], a[href^="/rt/"]'):
            href = urljoin(board_url, str(a.get("href") or "").split("?")[0])
            if not re.search(r"/(?:os|fs|rt)/\d+$", href) or href in seen_hrefs:
                continue
            cid = f"eomisae_toss_{href.rsplit('/', 1)[-1]}"
            if cid in external_seen:
                continue
            txt = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
            if "토스" not in txt or _CARD_REJECT_RE.search(txt):
                continue
            seen_hrefs.add(href)
            out.append({"id": cid, "source": "toss_eomisae", "origin": "어미새", "label": txt, "link": href})
            if len(out) >= max_items:
                return out
    return out


def parse_eomisae_toss_detail(
    row: Dict[str, Any],
    fetch: Callable[[str], Any],
    *,
    resolver: Optional[Callable[[str], Optional[int]]] = None,
    meta_fetcher: Optional[Callable[[int], Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    return _parse_generic_community_toss_detail(
        row,
        fetch,
        source="toss_eomisae",
        origin="어미새",
        body_selectors=(".xe_content", ".rd_body", "article"),
        title_selectors=(".np_18px", "h1"),
        resolver=resolver,
        meta_fetcher=meta_fetcher,
    )


# ----------------------------------------------------------------------
# 7. 뽐뿌 게시판 목록 (zboard.php?id=ppomppu, 15건 RSS 대신 전체 목록 조회)
# ----------------------------------------------------------------------
def _parse_ppomppu_row_age_minutes(row_txt: str, now_kst: datetime) -> Optional[int]:
    m_hms = re.search(r"\b(\d{2}):(\d{2}):(\d{2})\b", row_txt)
    if m_hms:
        hh, mm, ss = int(m_hms.group(1)), int(m_hms.group(2)), int(m_hms.group(3))
        if 0 <= hh < 24 and 0 <= mm < 60 and 0 <= ss < 60:
            dt = now_kst.replace(hour=hh, minute=mm, second=ss, microsecond=0)
            if dt > now_kst + timedelta(minutes=5):
                dt -= timedelta(days=1)
            return int((now_kst - dt).total_seconds() // 60)
    m_ymd = re.search(r"\b(\d{2})/(\d{2})/(\d{2})\b", row_txt)
    if m_ymd:
        yy, mo, dd = int(m_ymd.group(1)), int(m_ymd.group(2)), int(m_ymd.group(3))
        try:
            dt = datetime(2000 + yy, mo, dd, 23, 59, 59, tzinfo=KST)
            if dt.date() < now_kst.date():
                return max(181, int((now_kst - dt).total_seconds() // 60))
        except ValueError:
            return None
    return None


def collect_ppomppu_toss_candidates(
    fetch: Callable[[str], Any],
    *,
    max_items: int = 6,
    seen: Optional[Set[str]] = None,
    now: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    list_url = "https://www.ppomppu.co.kr/zboard/zboard.php?id=ppomppu"
    try:
        raw_html = _to_html_text(fetch(list_url))
        soup = BeautifulSoup(raw_html, "html.parser")
    except Exception:
        return []
    now_kst = (now or datetime.now(KST)).astimezone(KST) if (now and now.tzinfo) else (now or datetime.now(KST))
    external_seen: Set[str] = set(seen or ())
    seen_ids: Set[str] = set()
    out: List[Dict[str, Any]] = []
    for tr in soup.select("tr.baseList"):
        classes = " ".join(tr.get("class") or []).lower()
        if "notice" in classes or "bBSNotice" in classes:
            continue
        a = tr.select_one("a.baseList-title[href]") or tr.select_one('a[href*="view.php"]')
        if not a or not a.get("href"):
            continue
        href = urljoin(list_url, html.unescape(str(a["href"]).strip()))
        qs = parse_qs(urlsplit(href).query)
        board_id = str((qs.get("id") or [""])[0] or "").strip().lower()
        # 광고(pmarket)·자유/쿠폰(social) 등 외부 게시판 혼입 차단
        if board_id != "ppomppu":
            continue
        row_txt = re.sub(r"\s+", " ", tr.get_text(" ", strip=True))
        title = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
        if not title or "토스" not in f"{title} {row_txt}" or _CARD_REJECT_RE.search(title):
            continue
        age_min = _parse_ppomppu_row_age_minutes(row_txt, now_kst)
        if age_min is not None and age_min > 180:
            continue
        no_val = str((qs.get("no") or [""])[0] or "").strip()
        cid_tail = no_val if no_val.isdigit() else hashlib.sha1(href.encode("utf-8")).hexdigest()[:12]
        cid = f"ppomppu_toss_{cid_tail}"
        if cid in seen_ids or cid in external_seen:
            continue
        seen_ids.add(cid)
        out.append({"id": cid, "source": "toss_ppomppu", "origin": "뽐뿌", "title": title, "label": f"{title} {row_txt}", "link": href})
        if len(out) >= max_items:
            break
    return out


def parse_ppomppu_toss_detail(
    row: Dict[str, Any],
    fetch: Callable[[str], Any],
    *,
    resolver: Optional[Callable[[str], Optional[int]]] = None,
    meta_fetcher: Optional[Callable[[int], Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    return _parse_generic_community_toss_detail(
        row,
        fetch,
        source="toss_ppomppu",
        origin="뽐뿌",
        body_selectors=(".board-contents", "td.board-contents", ".han"),
        title_selectors=(".view_title2", "font.view_title2", "h1"),
        resolver=resolver,
        meta_fetcher=meta_fetcher,
    )


# ----------------------------------------------------------------------
# 8. 루리웹 (bbs.ruliweb.com/market/board/1020 + RSS 폴백)
# ----------------------------------------------------------------------
def _ruliweb_toss_row_id(href: str) -> str:
    m_read = re.search(r"/read/(\d+)", href)
    tail = m_read.group(1) if m_read else hashlib.sha1(href.encode("utf-8")).hexdigest()[:12]
    return f"ruliweb_toss_{tail}"


def collect_ruliweb_toss_candidates(
    fetch: Callable[[str], Any],
    *,
    max_items: int = 6,
    seen: Optional[Set[str]] = None,
    now: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    base = "https://bbs.ruliweb.com/market/board/1020"
    seen_hrefs: Set[str] = set()
    external_seen: Set[str] = set(seen or ())
    out: List[Dict[str, Any]] = []
    table_rows: List[Any] = []
    try:
        raw_html = _to_html_text(fetch(base))
        if raw_html:
            soup = BeautifulSoup(raw_html, "html.parser")
            table_rows = soup.select("tr.table_body")
    except Exception:
        table_rows = []

    if table_rows:
        for tr in table_rows:
            if "notice" in (tr.get("class") or []):
                continue
            a = tr.select_one("a.deco[href*='/read/']") or tr.select_one("a[href*='/read/']")
            if not a or not a.get("href"):
                continue
            href = urljoin(base, str(a["href"]).split("?")[0])
            if href in seen_hrefs:
                continue
            cid = _ruliweb_toss_row_id(href)
            if cid in external_seen:
                continue
            txt = re.sub(r"\s+", " ", tr.get_text(" ", strip=True))
            if "토스" not in txt or _CARD_REJECT_RE.search(txt):
                continue
            seen_hrefs.add(href)
            out.append({"id": cid, "source": "toss_ruliweb", "origin": "루리웹", "title": a.get_text(" ", strip=True), "label": txt, "link": href})
            if len(out) >= max_items:
                break
        return out

    try:
        xml_txt = _to_html_text(fetch(RULIWEB_RSS_URL))
        if not xml_txt:
            return []
        root = ET.fromstring(xml_txt)
    except Exception:
        return []
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    for it in root.findall(".//item"):
        title = re.sub(r"\s+", " ", str(it.findtext("title") or "")).strip()
        raw_link = str(it.findtext("link") or "").strip()
        if not raw_link:
            continue
        desc_raw = str(it.findtext("description") or "").strip()
        if "<" in desc_raw:
            desc_txt = re.sub(r"\s+", " ", BeautifulSoup(desc_raw, "html.parser").get_text(" ", strip=True))
        else:
            desc_txt = re.sub(r"\s+", " ", desc_raw).strip()
        pub = str(it.findtext("pubDate") or "").strip()
        label = f"{title} {desc_txt}".strip()
        if "토스" not in label or _CARD_REJECT_RE.search(title) or _CARD_REJECT_RE.search(desc_txt):
            continue
        age_min = _parse_rfc822_age_minutes(pub, now_utc)
        if age_min is not None and age_min > 180:
            continue
        href = urljoin(base, raw_link.split("?")[0])
        if href in seen_hrefs:
            continue
        cid = _ruliweb_toss_row_id(href)
        if cid in external_seen:
            continue
        seen_hrefs.add(href)
        out.append({"id": cid, "source": "toss_ruliweb", "origin": "루리웹", "title": title, "label": label, "link": href})
        if len(out) >= max_items:
            break
    return out


def parse_ruliweb_toss_detail(
    row: Dict[str, Any],
    fetch: Callable[[str], Any],
    *,
    resolver: Optional[Callable[[str], Optional[int]]] = None,
    meta_fetcher: Optional[Callable[[int], Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    return _parse_generic_community_toss_detail(
        row,
        fetch,
        source="toss_ruliweb",
        origin="루리웹",
        body_selectors=(".view_content", ".board_main_view"),
        title_selectors=(".subject_text", ".subject_inner_text", "h1"),
        resolver=resolver,
        meta_fetcher=meta_fetcher,
    )


# ----------------------------------------------------------------------
# 9. 클리앙 알뜰구매 (clien.net/service/board/jirum)
# ----------------------------------------------------------------------
def collect_clien_toss_candidates(
    fetch: Callable[[str], Any],
    *,
    max_items: int = 6,
    seen: Optional[Set[str]] = None,
) -> List[Dict[str, Any]]:
    base = "https://www.clien.net/service/board/jirum"
    try:
        soup = BeautifulSoup(_to_html_text(fetch(base)), "html.parser")
    except Exception:
        return []
    seen_hrefs: Set[str] = set()
    external_seen: Set[str] = set(seen or ())
    out: List[Dict[str, Any]] = []
    for item in soup.select("div.list_item"):
        a = item.select_one("a.list_subject[href], span.subject_fixed a[href], a[href*='/service/board/jirum/']")
        if not a or not a.get("href"):
            continue
        href = urljoin(base, str(a["href"]).split("?")[0])
        if href in seen_hrefs:
            continue
        cid = f"clien_toss_{href.rsplit('/', 1)[-1]}"
        if cid in external_seen:
            continue
        txt = re.sub(r"\s+", " ", item.get_text(" ", strip=True))
        if "토스" not in txt or _CARD_REJECT_RE.search(txt):
            continue
        seen_hrefs.add(href)
        out.append({"id": cid, "source": "toss_clien", "origin": "클리앙", "title": a.get_text(" ", strip=True), "label": txt, "link": href})
        if len(out) >= max_items:
            break
    return out


def parse_clien_toss_detail(
    row: Dict[str, Any],
    fetch: Callable[[str], Any],
    *,
    resolver: Optional[Callable[[str], Optional[int]]] = None,
    meta_fetcher: Optional[Callable[[int], Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    return _parse_generic_community_toss_detail(
        row,
        fetch,
        source="toss_clien",
        origin="클리앙",
        body_selectors=(".post_article", ".post_content"),
        title_selectors=(".post_subject", "h3.post_subject", "h1"),
        resolver=resolver,
        meta_fetcher=meta_fetcher,
    )


# ----------------------------------------------------------------------
# 10. 딜바다 국내핫딜 (dealbada.com)
# ----------------------------------------------------------------------
def collect_dealbada_toss_candidates(
    fetch: Callable[[str], Any],
    *,
    max_items: int = 6,
    seen: Optional[Set[str]] = None,
) -> List[Dict[str, Any]]:
    base = "https://www.dealbada.com/bbs/board.php?bo_table=deal_domestic"
    try:
        soup = BeautifulSoup(_to_html_text(fetch(base)), "html.parser")
    except Exception:
        return []
    seen_hrefs: Set[str] = set()
    external_seen: Set[str] = set(seen or ())
    out: List[Dict[str, Any]] = []
    for a in soup.select('a[href*="wr_id="]'):
        href = urljoin(base, html.unescape(str(a.get("href") or "")))
        if "deal_domestic" not in href or href in seen_hrefs:
            continue
        txt = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
        if "토스" not in txt or _CARD_REJECT_RE.search(txt):
            continue
        m_id = re.search(r"wr_id=(\d+)", href)
        cid_tail = m_id.group(1) if m_id else hashlib.sha1(href.encode("utf-8")).hexdigest()[:12]
        cid = f"dealbada_toss_{cid_tail}"
        if cid in external_seen:
            continue
        seen_hrefs.add(href)
        out.append({"id": cid, "source": "toss_dealbada", "origin": "딜바다", "title": txt, "label": txt, "link": href})
        if len(out) >= max_items:
            break
    return out


def parse_dealbada_toss_detail(
    row: Dict[str, Any],
    fetch: Callable[[str], Any],
    *,
    resolver: Optional[Callable[[str], Optional[int]]] = None,
    meta_fetcher: Optional[Callable[[int], Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    return _parse_generic_community_toss_detail(
        row,
        fetch,
        source="toss_dealbada",
        origin="딜바다",
        body_selectors=("#bo_v_con", ".bo_v_con", ".view_content"),
        title_selectors=("#bo_v_title", ".bo_v_title", "h1"),
        resolver=resolver,
        meta_fetcher=meta_fetcher,
    )


# ----------------------------------------------------------------------
# 11. 이토랜드 핫딜 (etoland.co.kr/b/hotdeal/list) — 단건 & BEST 10 모음글 지원
# ----------------------------------------------------------------------
_ETOLAND_WR_ID_RE = re.compile(r"-(\d+)$")
_ETOLAND_LI_RANK_RE = re.compile(r"▶\s*\d+\s*위\s*(.+?)\s+([\d,]{3,9})\s*원")


_ETOLAND_CARD_META_RE = re.compile(
    r"\s*(?:[\d,]{3,9}\s*원\s*[·|].*|·\s*·\s*무료배송.*|\|\s*\d+\s*(?:분|시간|일)\s*전.*)$"
)
_ETOLAND_TRAILING_PRICE_RE = re.compile(r"\s+[\d,]{3,9}\s*원(?:\s*[·/]\s*.*)?$")


def _extract_jirum_deal_end_at(raw_html: str) -> str:
    """지름알림 하루만 특가 상세 HTML의 예정 종료 시각(dealEndAt)을 KST ISO로 파싱한다."""
    text = str(raw_html or "")
    if not text:
        return ""
    unesc = text.replace('\\"', '"')
    m = re.search(
        r'"dealEndAt"\s*:\s*"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:[+-]\d{2}:\d{2}|Z)?)"',
        unesc,
    )
    if not m:
        return ""
    raw_dt = m.group(1)
    try:
        dt = datetime.fromisoformat(raw_dt.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=KST)
        return dt.astimezone(KST).isoformat(timespec="seconds")
    except Exception:
        return ""


def _format_toss_deadline_labels(deal: Dict[str, Any], cur_dt: datetime) -> Tuple[str, str, str]:
    """확인된 예정 종료 시각(deal_end_at) 또는 ends_today만 기반으로 마감 문구를 반환한다(추정 금지)."""
    raw_end = str(deal.get("deal_end_at") or "").strip()
    if raw_end:
        try:
            end_dt = datetime.fromisoformat(raw_end.replace("Z", "+00:00"))
            end_dt = end_dt.replace(tzinfo=KST) if end_dt.tzinfo is None else end_dt.astimezone(KST)
            if end_dt <= cur_dt:
                return ("", "", "")
            cur_d = cur_dt.date()
            if (end_dt.date() == cur_d + timedelta(days=1) and end_dt.hour == 0 and end_dt.minute == 0) or (
                end_dt.date() == cur_d and end_dt.hour == 23 and end_dt.minute >= 55
            ):
                return (
                    f"🚨{cur_d.month}/{cur_d.day} 밤 12시 마감",
                    f"오늘({cur_d.month}/{cur_d.day}) 밤 12시까지 유효",
                    "🚨 오늘 밤 12시 마감",
                )
            if end_dt.date() == cur_d and end_dt > cur_dt:
                t_str = f"{end_dt:%H:%M}"
                return (
                    f"🚨오늘 {t_str} 마감",
                    f"오늘({end_dt.month}/{end_dt.day}) {t_str}까지 유효",
                    f"🚨 오늘 {t_str} 마감",
                )
            if cur_d < end_dt.date() <= cur_d + timedelta(days=7):
                if end_dt.hour == 0 and end_dt.minute == 0:
                    prev_d = end_dt.date() - timedelta(days=1)
                    return (
                        f"🚨{prev_d.month}/{prev_d.day} 밤 12시 마감",
                        f"{prev_d.month}/{prev_d.day} 밤 12시까지 유효",
                        f"🚨 {prev_d.month}/{prev_d.day} 밤 12시 마감",
                    )
                t_str = f"{end_dt:%H:%M}"
                return (
                    f"🚨{end_dt.month}/{end_dt.day} {t_str} 마감",
                    f"{end_dt.month}/{end_dt.day} {t_str}까지 유효",
                    f"🚨 {end_dt.month}/{end_dt.day} {t_str} 마감",
                )
        except Exception:
            pass
    if bool(deal.get("ends_today")):
        return (
            f"🚨{cur_dt.month}/{cur_dt.day} 밤 12시 마감",
            f"오늘({cur_dt.month}/{cur_dt.day}) 밤 12시까지 유효",
            "🚨 오늘 밤 12시 마감",
        )
    return ("", "", "")


def _clean_etoland_card_title(raw: str) -> str:
    """이토랜드 목록 앵커 텍스트에 붙는 가격·배송·작성시각·댓글수·잘린 괄호를 제거."""
    t = re.sub(r"\s+", " ", str(raw or "")).strip()
    if not t:
        return ""
    t = _ETOLAND_CARD_META_RE.sub("", t).strip()
    t = _ETOLAND_TRAILING_PRICE_RE.sub("", t).strip()
    t = re.sub(r"\s*\(\s*\d+\s*\)\s*$", "", t).strip()
    t = re.sub(r"\s*\(\s*\d*\s*$", "", t).strip()
    return t


def collect_etoland_toss_candidates(
    fetch: Callable[[str], Any],
    *,
    max_items: int = 6,
    seen: Optional[Set[str]] = None,
) -> List[Dict[str, Any]]:
    list_url = "https://etoland.co.kr/b/hotdeal/list"
    try:
        soup = BeautifulSoup(_to_html_text(fetch(list_url)), "html.parser")
    except Exception:
        return []
    external_seen: Set[str] = set(seen or ())
    seen_ids: Set[str] = set()
    out: List[Dict[str, Any]] = []
    for a in soup.select("a[href^='/b/hotdeal/view/']"):
        raw_href = str(a.get("href") or "").strip().split("?", 1)[0]
        if not raw_href.startswith("/b/hotdeal/view/"):
            continue
        # 이토랜드는 축약 슬러그 요청 시 HTTP 500을 반환하므로 전체 슬러그 URL을 보존한다.
        full_url = urljoin(list_url, raw_href)
        m_id = _ETOLAND_WR_ID_RE.search(unquote(raw_href))
        wr_id = m_id.group(1) if m_id else hashlib.sha1(raw_href.encode("utf-8")).hexdigest()[:12]
        cid = f"etoland_toss_{wr_id}"
        if cid in seen_ids or cid in external_seen:
            continue
        txt = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
        if "토스" not in txt or _CARD_REJECT_RE.search(txt):
            continue
        seen_ids.add(cid)
        is_roundup = bool(re.search(r"BEST\s*\d+|핫딜\s*모음|베스트\s*\d+", txt, re.I))
        clean_t = _clean_etoland_card_title(txt) or txt
        out.append({
            "id": cid,
            "wr_id": wr_id,
            "source": "toss_etoland",
            "origin": "이토랜드",
            "title": clean_t,
            "label": txt,
            "is_roundup": is_roundup,
            "link": full_url,
        })
        if len(out) >= max_items:
            break
    return out


def parse_etoland_toss_deals(
    row: Dict[str, Any],
    fetch: Callable[[str], Any],
    *,
    resolver: Optional[Callable[[str], Optional[int]]] = None,
    meta_fetcher: Optional[Callable[[int], Dict[str, Any]]] = None,
    seen: Optional[Set[str]] = None,
    max_items: int = 4,
) -> List[Dict[str, Any]]:
    """이토랜드 본문 영역(RSC 모음글 `<li>` 또는 해당 `wrId` 링크 행)에서만 토스 딜을 추출한다."""
    link = str(row.get("link") or "").strip()
    wr_id = str(row.get("wr_id") or "").strip()
    if not link:
        return []
    try:
        raw_html = _to_html_text(fetch(link))
    except Exception:
        return []
    if not raw_html:
        return []
    soup = BeautifulSoup(raw_html, "html.parser")
    external_seen: Set[str] = set(seen or ())
    fn_res = resolver if resolver is not None else resolve_toss_taca_id
    results: List[Dict[str, Any]] = []
    seen_taca: Set[int] = set()

    # 1) BEST 10 모음글: 사이드바 혼입 방지를 위해 디코딩된 RSC의 <li ...>▶ N위 ...</li> 조각만 파싱한다.
    rsc = _extract_rsc_text(soup)
    li_sources = rsc if rsc else ""
    if li_sources and "▶" in li_sources and "toss" in li_sources.lower():
        for m_li in re.finditer(r"<li\b[^>]*>(.*?)</li>", li_sources, re.I | re.S):
            frag = m_li.group(1)
            if "▶" not in frag or "toss" not in frag.lower():
                continue
            li_soup = BeautifulSoup(frag, "html.parser")
            li_txt = re.sub(r"\s+", " ", li_soup.get_text(" ", strip=True))
            if _CARD_REJECT_RE.search(li_txt):
                continue
            m_head = _ETOLAND_LI_RANK_RE.search(li_txt)
            if not m_head:
                continue
            item_title = m_head.group(1).strip()
            sale_price = int(m_head.group(2).replace(",", ""))
            if sale_price < 2000:
                continue
            shipping_label, shipping_fee = _parse_shipping(li_txt)
            if not shipping_label or shipping_fee < 0:
                continue
            taca_id = _extract_taca_id_from_html(li_soup, frag, resolver=fn_res)
            if not taca_id or taca_id in seen_taca:
                continue
            sub_row_id = f"etoland_toss_{wr_id or 'list'}_{taca_id}"
            if sub_row_id in external_seen:
                continue
            seen_taca.add(taca_id)
            deal = _build_toss_deal(
                taca_id=taca_id,
                source="toss_etoland",
                origin="이토랜드",
                clean_title=item_title,
                sale_price=sale_price,
                shipping_label=shipping_label,
                shipping_fee=shipping_fee,
                source_url=link,
                meta_fetcher=meta_fetcher,
            )
            if deal:
                deal["row_id"] = sub_row_id
                results.append(deal)
                if len(results) >= max_items:
                    return results
    if results or row.get("is_roundup"):
        return results

    # 2) 단건 글: 이 글의 정확한 wrId가 일치하는 /link/hotdeal 행 또는 명시 본문 컨테이너만 사용한다.
    body_container = None
    body_txt = ""
    taca_id = None
    if wr_id:
        meta_a = soup.select_one(f'main a[href="/link/hotdeal?wrId={wr_id}"], a[href="/link/hotdeal?wrId={wr_id}"]')
        if meta_a:
            a_txt = html.unescape(meta_a.get_text(" ", strip=True))
            taca_id = extract_toss_taca_id(a_txt) or (fn_res(a_txt) if _TOSS_LINK_SCAN_RE.search(a_txt) else None)
            card_root = meta_a
            for _ in range(4):
                parent = card_root.parent
                if not parent or len(parent.get_text(" ", strip=True)) > 1200:
                    break
                card_root = parent
            body_container = card_root
            body_txt = re.sub(r"\s+", " ", card_root.get_text(" ", strip=True))
    if not taca_id:
        for sel in (".board-view-content", "#bo_v_con", ".view-content", ".article-content", "[data-post-body]"):
            el = soup.select_one(sel)
            if el:
                body_container = el
                body_txt = re.sub(r"\s+", " ", el.get_text(" ", strip=True))
                taca_id = _extract_taca_id_from_html(el, str(el), resolver=fn_res)
                if taca_id:
                    break
    if not taca_id:
        return []
    if re.search(r"품절|판매\s*종료|이미지\s*사용\s*금지|종료됨", body_txt):
        return []
    h1_el = soup.select_one("main h1, h1")
    h1_title = _clean_etoland_card_title(h1_el.get_text(" ", strip=True)) if h1_el else ""
    raw_title = h1_title if len(h1_title) >= 4 else (_clean_etoland_card_title(str(row.get("title") or row.get("label") or "")) or str(row.get("title") or row.get("label") or "").strip())
    if _CARD_REJECT_RE.search(raw_title):
        return []
    label_all = f"{row.get('label', '')} {raw_title} {body_txt[:800]}"
    m_price = re.search(r"([\d,]{3,9})\s*원", label_all)
    if not m_price:
        return []
    sale_price = int(m_price.group(1).replace(",", ""))
    shipping_label, shipping_fee = _parse_shipping(label_all)
    if not shipping_label or shipping_fee < 0:
        return []
    img_url = ""
    if body_container is not None:
        img_el = body_container.select_one("img[src]")
        if img_el:
            img_url = _normalize_thumb_url(str(img_el.get("src") or ""))
    deal = _build_toss_deal(
        taca_id=taca_id,
        source="toss_etoland",
        origin="이토랜드",
        clean_title=raw_title,
        sale_price=sale_price,
        shipping_label=shipping_label,
        shipping_fee=shipping_fee,
        source_url=link,
        img_url=img_url,
        meta_fetcher=meta_fetcher,
    )
    if deal:
        deal["row_id"] = str(row.get("id") or f"etoland_toss_{wr_id or taca_id}")
        results.append(deal)
    return results


def parse_etoland_toss_detail(
    row: Dict[str, Any],
    fetch: Callable[[str], Any],
    *,
    resolver: Optional[Callable[[str], Optional[int]]] = None,
    meta_fetcher: Optional[Callable[[int], Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    items = parse_etoland_toss_deals(row, fetch, resolver=resolver, meta_fetcher=meta_fetcher, max_items=1)
    return items[0] if items else None


# ----------------------------------------------------------------------
# 12. 개드립 핫딜 (dogdrip.net/hotdeal) — table.ed.extra-value 직접 링크 지원
# ----------------------------------------------------------------------
def collect_dogdrip_toss_candidates(
    fetch: Callable[[str], Any],
    *,
    max_items: int = 6,
    seen: Optional[Set[str]] = None,
) -> List[Dict[str, Any]]:
    list_url = "https://www.dogdrip.net/hotdeal"
    try:
        soup = BeautifulSoup(_to_html_text(fetch(list_url)), "html.parser")
    except Exception:
        return []
    external_seen: Set[str] = set(seen or ())
    seen_ids: Set[str] = set()
    out: List[Dict[str, Any]] = []
    rows = soup.select("ul.ed.list > li")
    for li in rows:
        a = li.select_one("a.title-link[href]") or li.select_one("a[data-document-srl][href]") or li.select_one('a[href*="/hotdeal/"]')
        if not a or not a.get("href"):
            continue
        href = urljoin(list_url, str(a["href"]).split("?")[0])
        doc_srl = str(a.get("data-document-srl") or "").strip()
        if not doc_srl.isdigit():
            m_id = re.search(r"/(\d+)$", href)
            doc_srl = m_id.group(1) if m_id else ""
        if not doc_srl:
            continue
        cid = f"dogdrip_toss_{doc_srl}"
        if cid in seen_ids or cid in external_seen:
            continue
        row_txt = re.sub(r"\s+", " ", li.get_text(" ", strip=True))
        title = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
        if "토스" not in f"{title} {row_txt}" or _CARD_REJECT_RE.search(title):
            continue
        age_min = _parse_relative_minutes(row_txt)
        if age_min is not None and age_min > 180:
            continue
        seen_ids.add(cid)
        out.append({
            "id": cid,
            "source": "toss_dogdrip",
            "origin": "개드립",
            "title": title,
            "label": row_txt,
            "link": href,
        })
        if len(out) >= max_items:
            break
    return out


def parse_dogdrip_toss_detail(
    row: Dict[str, Any],
    fetch: Callable[[str], Any],
    *,
    resolver: Optional[Callable[[str], Optional[int]]] = None,
    meta_fetcher: Optional[Callable[[int], Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    link = str(row.get("link") or "").strip()
    if not link:
        return None
    try:
        raw_html = _to_html_text(fetch(link))
    except Exception:
        return None
    if not raw_html:
        return None
    soup = BeautifulSoup(raw_html, "html.parser")
    extra_tbl = soup.select_one("table.ed.extra-value")
    body_el = soup.select_one(".xe_content, .rhymix_content, .ed.article-content")

    # 사이드바 오매칭 방지를 위해 extra-value 표와 본문(.xe_content) 영역만 검사한다.
    scoped_html = "".join(str(el) for el in (extra_tbl, body_el) if el is not None)
    scoped_soup = BeautifulSoup(scoped_html, "html.parser") if scoped_html else soup
    body_txt = re.sub(r"\s+", " ", scoped_soup.get_text(" ", strip=True))
    if re.search(r"품절|판매\s*종료|이미지\s*사용\s*금지|종료됨", body_txt):
        return None

    extra_kv: Dict[str, str] = {}
    if extra_tbl is not None:
        for tr in extra_tbl.select("tr"):
            cells = [re.sub(r"\s+", " ", c.get_text(" ", strip=True)) for c in tr.select("th, td")]
            if len(cells) >= 2:
                extra_kv[cells[0]] = cells[-1]

    taca_id = _extract_taca_id_from_html(scoped_soup, scoped_html or raw_html, resolver=resolver)
    if not taca_id:
        return None

    raw_title = str(extra_kv.get("상품명") or row.get("title") or "").strip()
    if not raw_title:
        t_el = soup.select_one("h4.ed, h1")
        raw_title = t_el.get_text(" ", strip=True) if t_el else str(row.get("label") or "")
    if _CARD_REJECT_RE.search(raw_title):
        return None

    price_src = f"{extra_kv.get('가격', '')} {row.get('label', '')} {raw_title} {body_txt[:500]}"
    m_price = re.search(r"([\d,]{3,9})\s*원", price_src)
    if not m_price:
        return None
    sale_price = int(m_price.group(1).replace(",", ""))
    if sale_price < 2000:
        return None

    ship_src = f"{extra_kv.get('배송비', '')} {row.get('label', '')} {raw_title} {body_txt[:500]}"
    shipping_label, shipping_fee = _parse_shipping(ship_src)
    if not shipping_label or shipping_fee < 0:
        return None

    img_url = ""
    if body_el is not None:
        img_el = body_el.select_one("img[src]")
        if img_el:
            img_url = _normalize_thumb_url(str(img_el.get("src") or ""))
    if not img_url:
        og_img = soup.select_one('meta[property="og:image"]')
        if og_img and og_img.get("content"):
            img_url = _normalize_thumb_url(str(og_img["content"]))

    return _build_toss_deal(
        taca_id=taca_id,
        source="toss_dogdrip",
        origin="개드립",
        clean_title=raw_title,
        sale_price=sale_price,
        shipping_label=shipping_label,
        shipping_fee=shipping_fee,
        source_url=link,
        img_url=img_url,
        meta_fetcher=meta_fetcher,
    )


# ----------------------------------------------------------------------
# 13. 핫딜모음 (hotdealmoeum.com/seller/toss + /rss.xml, robots.txt 준수)
# ----------------------------------------------------------------------
def _has_disallowed_path_segment(path: str) -> bool:
    return any(seg in ("go", "api") for seg in str(path or "").lower().split("/") if seg)


def _is_allowed_hotdealmoeum_detail_url(raw_url: str) -> bool:
    raw = str(raw_url or "").strip()
    if not raw:
        return False
    try:
        parsed = urlsplit(raw)
    except Exception:
        return False
    if parsed.scheme.lower() not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    if host != "hotdealmoeum.com" and not host.endswith(".hotdealmoeum.com"):
        return False
    if _has_disallowed_path_segment(parsed.path):
        return False
    return str(parsed.path or "").startswith("/deal/")


def _is_safe_hotdealmoeum_origin_url(raw_url: str) -> bool:
    raw = html.unescape(str(raw_url or "").strip())
    if not raw:
        return False
    try:
        parsed = urlsplit(raw)
    except Exception:
        return False
    if parsed.scheme.lower() not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    if host == "hotdealmoeum.com" or host.endswith(".hotdealmoeum.com"):
        return False
    if host == "t.me" or host.endswith(".t.me"):
        return False
    if host == "dongnemart.com" or host.endswith(".dongnemart.com"):
        return False
    if _has_disallowed_path_segment(parsed.path):
        return False
    return True


def _hotdealmoeum_row_id(href_or_url: str) -> str:
    parsed = urlsplit(str(href_or_url or "").strip())
    path = parsed.path.split("?", 1)[0]
    m_id = re.search(r"/deal/(\d+)", path)
    tail = m_id.group(1) if m_id else hashlib.sha1(path.encode("utf-8")).hexdigest()[:12]
    return f"hotdealmoeum_toss_{tail}"


def _parse_hotdealmoeum_kst_age_minutes(text: str, now_utc: datetime) -> Optional[int]:
    m_dt = re.search(r"\b(20\d{2})-(\d{2})-(\d{2})\s+(\d{2}):(\d{2})\b", str(text or ""))
    if not m_dt:
        return _parse_relative_minutes(text)
    try:
        dt = datetime(
            int(m_dt.group(1)),
            int(m_dt.group(2)),
            int(m_dt.group(3)),
            int(m_dt.group(4)),
            int(m_dt.group(5)),
            tzinfo=KST,
        )
        return int((now_utc - dt.astimezone(timezone.utc)).total_seconds() // 60)
    except ValueError:
        return None


def collect_hotdealmoeum_toss_candidates(
    fetch: Callable[[str], Any],
    *,
    max_items: int = 8,
    seen: Optional[Set[str]] = None,
    now: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """핫딜모음 /seller/toss 및 /rss.xml에서 최근 토스 후보 수집(/api/, /go/ 경로 배제)."""
    external_seen: Set[str] = set(seen or ())
    seen_ids: Set[str] = set()
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    out: List[Dict[str, Any]] = []

    try:
        raw_html = _to_html_text(fetch(HOTDEALMOEUM_TOSS_URL))
        soup = BeautifulSoup(raw_html, "html.parser") if raw_html else None
    except Exception:
        soup = None

    if soup is not None:
        for a in soup.select("a[href^='/deal/'], a[href^='https://hotdealmoeum.com/deal/']"):
            raw_href = str(a.get("href") or "").strip()
            href_path = urlsplit(raw_href).path.split("?", 1)[0]
            if not href_path.startswith("/deal/") or len(href_path) <= 6 or _has_disallowed_path_segment(href_path):
                continue
            full_url = urljoin(HOTDEALMOEUM_BASE, href_path)
            if not _is_allowed_hotdealmoeum_detail_url(full_url):
                continue
            cid = _hotdealmoeum_row_id(href_path)
            if cid in seen_ids or cid in external_seen:
                continue
            card = a
            for _ in range(4):
                parent = card.parent
                if not parent or len(parent.get_text(" ", strip=True)) >= 500:
                    break
                unique_deals = {
                    urlsplit(str(pa.get("href") or "")).path.split("?", 1)[0]
                    for pa in parent.select("a[href^='/deal/'], a[href^='https://hotdealmoeum.com/deal/']")
                }
                if len(unique_deals) > 1:
                    break
                card = parent
            title = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
            card_text = re.sub(r"\s+", " ", card.get_text(" | ", strip=True))
            if not title or "가격 확인 필요" in card_text or _CARD_REJECT_RE.search(f"{title} {card_text}"):
                continue
            if any(tok in card_text for tok in ("판매 종료", "판매종료", "품절", "종료됨")):
                continue
            age_min = _parse_hotdealmoeum_kst_age_minutes(card_text, now_utc)
            if age_min is not None and age_min > 180:
                continue
            m_price = re.search(r"([\d,]{3,9})\s*원", card_text)
            listed_price = int(m_price.group(1).replace(",", "")) if m_price else 0
            seen_ids.add(cid)
            out.append({
                "id": cid,
                "source": "toss_hotdealmoeum",
                "origin": "핫딜모음",
                "title": title,
                "label": card_text,
                "listed_price": listed_price,
                "link": full_url,
            })
            if len(out) >= max_items:
                return out

    if len(out) < max_items:
        try:
            xml_txt = _to_html_text(fetch(HOTDEALMOEUM_RSS_URL))
            root = ET.fromstring(xml_txt) if xml_txt else None
        except Exception:
            root = None
        if root is not None:
            for it in root.findall(".//item"):
                title = re.sub(r"\s+", " ", str(it.findtext("title") or "")).strip()
                desc = re.sub(r"\s+", " ", str(it.findtext("description") or "")).strip()
                raw_link = str(it.findtext("link") or "").strip()
                pub = str(it.findtext("pubDate") or "").strip()
                if not raw_link or not title:
                    continue
                full_url = urljoin(HOTDEALMOEUM_BASE, raw_link.split("?", 1)[0])
                if not _is_allowed_hotdealmoeum_detail_url(full_url):
                    continue
                combined = f"{title} {desc}".strip()
                if "토스" not in combined or "가격 확인 필요" in combined or _CARD_REJECT_RE.search(combined):
                    continue
                if any(tok in combined for tok in ("판매 종료", "판매종료", "품절", "종료됨")):
                    continue
                age_min = _parse_rfc822_age_minutes(pub, now_utc)
                if age_min is not None and age_min > 180:
                    continue
                cid = _hotdealmoeum_row_id(full_url)
                if cid in seen_ids or cid in external_seen:
                    continue
                m_price = re.search(r"([\d,]{3,9})\s*원", f"{desc} {title}")
                listed_price = int(m_price.group(1).replace(",", "")) if m_price else 0
                seen_ids.add(cid)
                out.append({
                    "id": cid,
                    "source": "toss_hotdealmoeum",
                    "origin": "핫딜모음",
                    "title": title,
                    "label": combined,
                    "listed_price": listed_price,
                    "link": full_url,
                })
                if len(out) >= max_items:
                    break
    return out


def parse_hotdealmoeum_toss_detail(
    row: Dict[str, Any],
    fetch: Callable[[str], Any],
    *,
    resolver: Optional[Callable[[str], Optional[int]]] = None,
    meta_fetcher: Optional[Callable[[int], Dict[str, Any]]] = None,
    reject_out: Optional[Set[str]] = None,
) -> Optional[Dict[str, Any]]:
    """핫딜모음 /deal/<id>에서 안전한 원문 커뮤니티 링크를 따라 taca_id·검증가격·검증배송만 추출."""
    link = str(row.get("link") or "").strip()
    rid = str(row.get("id") or "").strip()
    if not link or not _is_allowed_hotdealmoeum_detail_url(link):
        return None
    try:
        raw_html = _to_html_text(fetch(link))
    except Exception:
        return None
    if not raw_html:
        return None

    def _mark_reject() -> None:
        if reject_out is not None and rid:
            reject_out.add(rid)

    soup = BeautifulSoup(raw_html, "html.parser")
    full_page_txt = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    head_txt = re.split(r"지금\s*올라온|비슷한\s+", full_page_txt, maxsplit=1)[0]
    if re.search(r"판매\s*종료|품절|종료됨|이미지\s*사용\s*금지", head_txt):
        _mark_reject()
        return None

    h1_el = soup.select_one("h1")
    h1_title = re.sub(r"\s+", " ", h1_el.get_text(" ", strip=True)) if h1_el else ""
    og_hm = soup.select_one('meta[property="og:image"]')
    hm_img_url = _normalize_thumb_url(str(og_hm.get("content") if og_hm else ""))

    primary_urls: List[str] = []
    other_urls: List[str] = []
    seen_orig: Set[str] = set()
    for a in soup.find_all("a", href=True):
        cand = html.unescape(str(a.get("href") or "").strip())
        if not _is_safe_hotdealmoeum_origin_url(cand) or cand in seen_orig:
            continue
        seen_orig.add(cand)
        a_txt = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
        if "원문" in a_txt:
            primary_urls.append(cand)
        else:
            other_urls.append(cand)
    origin_urls = (primary_urls + other_urls)[:3]
    if not origin_urls:
        return None

    fn_res = resolver if resolver is not None else resolve_toss_taca_id
    for orig_url in origin_urls:
        try:
            sub_html = _to_html_text(fetch(orig_url))
        except Exception:
            continue
        if not sub_html:
            continue
        sub_soup = BeautifulSoup(sub_html, "html.parser")
        extra_tbl = sub_soup.select_one("table.ed.extra-value")
        body_el = None
        for sel in (
            ".xe_content", ".rd_body", ".board-contents", "td.board-contents",
            "#bo_v_con", ".bo_v_con", ".article-body", ".article-content",
            ".view_content", ".post_article", ".post_content", ".board-view-content",
            "article", "main",
        ):
            body_el = sub_soup.select_one(sel)
            if body_el:
                break
        if extra_tbl is not None and body_el is not None:
            scoped_html = f"{extra_tbl}{body_el}"
            scoped_soup = BeautifulSoup(scoped_html, "html.parser")
        elif extra_tbl is not None:
            scoped_html = str(extra_tbl)
            scoped_soup = BeautifulSoup(scoped_html, "html.parser")
        elif body_el is not None:
            scoped_html = str(body_el)
            scoped_soup = body_el
        else:
            scoped_html = sub_html
            scoped_soup = sub_soup

        sub_body_txt = re.sub(r"\s+", " ", scoped_soup.get_text(" ", strip=True))
        if re.search(r"품절|판매\s*종료|이미지\s*사용\s*금지|종료됨", sub_body_txt):
            _mark_reject()
            return None

        taca_id = _extract_taca_id_from_html(scoped_soup, scoped_html, resolver=fn_res)
        if not taca_id:
            continue

        sub_title = ""
        for sel in (
            ".np_18px", ".view_title2", "font.view_title2", "#bo_v_title", ".bo_v_title",
            ".subject_text", ".post_subject", ".title-row .title", "h4.ed", "h1",
        ):
            t_el = sub_soup.select_one(sel)
            if t_el:
                sub_title = re.sub(r"\s+", " ", t_el.get_text(" ", strip=True))
                if sub_title:
                    break
        raw_title = h1_title if len(h1_title) >= 4 else (
            str(row.get("title") or "").strip() or sub_title or str(row.get("label") or "").strip()
        )
        if _CARD_REJECT_RE.search(raw_title):
            _mark_reject()
            return None

        sale_price = int(row.get("listed_price") or 0)
        if sale_price < 2000:
            m_price = re.search(r"([\d,]{3,9})\s*원", f"{row.get('label', '')} {raw_title} {head_txt[:400]} {sub_body_txt[:800]}")
            if not m_price:
                _mark_reject()
                return None
            sale_price = int(m_price.group(1).replace(",", ""))
        if sale_price < 2000:
            _mark_reject()
            return None

        # 배송비는 원문·상세 텍스트에 명시된 경우에만 인정한다(절대 무료배송 가정 금지).
        ship_src = f"{sub_title} {sub_body_txt[:1000]} {row.get('label', '')} {h1_title} {head_txt[:400]}"
        shipping_label, shipping_fee = _parse_shipping(ship_src)
        if not shipping_label or shipping_fee < 0:
            _mark_reject()
            return None

        img_url = ""
        img_el = scoped_soup.select_one("img[src]")
        if img_el:
            img_url = _normalize_thumb_url(str(img_el.get("src") or ""))
        if not img_url:
            og_sub = sub_soup.select_one('meta[property="og:image"]')
            if og_sub and og_sub.get("content"):
                img_url = _normalize_thumb_url(str(og_sub["content"]))
        if not img_url:
            img_url = hm_img_url

        return _build_toss_deal(
            taca_id=taca_id,
            source="toss_hotdealmoeum",
            origin="핫딜모음",
            clean_title=raw_title,
            sale_price=sale_price,
            shipping_label=shipping_label,
            shipping_fee=shipping_fee,
            source_url=link,
            img_url=img_url,
            meta_fetcher=meta_fetcher,
        )
    return None


# ----------------------------------------------------------------------
# 통합 수집기 (13개 소스 장애 격리 + taca_id 중복 제거)
# ----------------------------------------------------------------------
def collect_all_toss_deals(
    fetch: Callable[[str], Any],
    *,
    seen: Optional[Set[str]] = None,
    max_deals: int = 20,
    per_source_limit: int = 4,
    now: Optional[datetime] = None,
    resolver: Optional[Callable[[str], Optional[int]]] = None,
    meta_fetcher: Optional[Callable[[int], Dict[str, Any]]] = None,
    rejected_row_ids: Optional[Set[str]] = None,
    sources_allowlist: Optional[Set[str]] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
    """13개 토스 경로를 우선순위대로 순회·격리 실행하고 taca_id 기준 중복 제거."""
    seen_ids = set(seen or ())
    seen_taca: Set[int] = set()
    deals: List[Dict[str, Any]] = []
    counts: Dict[str, int] = {}
    allow_set = (
        {str(s).strip().lower() for s in sources_allowlist if str(s).strip()}
        if sources_allowlist is not None
        else None
    )

    def _add_deal(d: Optional[Dict[str, Any]], src_key: str, row_id: str = "") -> bool:
        if not d:
            return False
        tid = int(d.get("taca_id") or 0)
        did = str(d.get("deal_id") or f"toss_{tid}")
        eff_rid = str(row_id or d.get("row_id") or "")
        if not tid or tid in seen_taca or did in seen_ids or (eff_rid and eff_rid in seen_ids):
            return False
        seen_taca.add(tid)
        d["row_id"] = eff_rid
        deals.append(d)
        counts[src_key] = counts.get(src_key, 0) + 1
        return True

    source_specs = (
        ("jirum", lambda: collect_jirum_toss_candidates(fetch, max_items=per_source_limit + 8, seen=seen_ids),
         lambda r: parse_jirum_toss_detail(r, fetch, resolver=resolver, meta_fetcher=meta_fetcher, reject_out=rejected_row_ids)),
        ("ohmyget", None, None),
        ("whatdeal", lambda: collect_whatdeal_toss_candidates(fetch, max_items=per_source_limit + 2, seen=seen_ids, now=now),
         lambda r: parse_whatdeal_toss_detail(r, fetch, resolver=resolver, meta_fetcher=meta_fetcher)),
        ("eomisae", lambda: collect_eomisae_toss_candidates(fetch, max_items=per_source_limit + 2, seen=seen_ids),
         lambda r: parse_eomisae_toss_detail(r, fetch, resolver=resolver, meta_fetcher=meta_fetcher)),
        ("ppomppu", lambda: collect_ppomppu_toss_candidates(fetch, max_items=per_source_limit + 2, seen=seen_ids, now=now),
         lambda r: parse_ppomppu_toss_detail(r, fetch, resolver=resolver, meta_fetcher=meta_fetcher)),
        ("arca", lambda: collect_arca_toss_candidates(fetch, max_items=per_source_limit + 2, seen=seen_ids),
         lambda r: parse_arca_toss_detail(r, fetch, resolver=resolver, meta_fetcher=meta_fetcher)),
        ("dealbago", lambda: collect_dealbago_toss_candidates(fetch, max_items=per_source_limit + 2, seen=seen_ids),
         lambda r: parse_dealbago_toss_detail(r, fetch, resolver=resolver, meta_fetcher=meta_fetcher, reject_out=rejected_row_ids)),
        ("ruliweb", lambda: collect_ruliweb_toss_candidates(fetch, max_items=per_source_limit + 2, seen=seen_ids, now=now),
         lambda r: parse_ruliweb_toss_detail(r, fetch, resolver=resolver, meta_fetcher=meta_fetcher)),
        ("hotdealmoeum", lambda: collect_hotdealmoeum_toss_candidates(fetch, max_items=per_source_limit + 4, seen=seen_ids, now=now),
         lambda r: parse_hotdealmoeum_toss_detail(r, fetch, resolver=resolver, meta_fetcher=meta_fetcher, reject_out=rejected_row_ids)),
        ("clien", lambda: collect_clien_toss_candidates(fetch, max_items=per_source_limit + 2, seen=seen_ids),
         lambda r: parse_clien_toss_detail(r, fetch, resolver=resolver, meta_fetcher=meta_fetcher)),
        ("dealbada", lambda: collect_dealbada_toss_candidates(fetch, max_items=per_source_limit + 2, seen=seen_ids),
         lambda r: parse_dealbada_toss_detail(r, fetch, resolver=resolver, meta_fetcher=meta_fetcher)),
        ("etoland", lambda: collect_etoland_toss_candidates(fetch, max_items=per_source_limit + 2, seen=seen_ids),
         lambda r: parse_etoland_toss_deals(r, fetch, resolver=resolver, meta_fetcher=meta_fetcher, seen=seen_ids, max_items=per_source_limit)),
        ("dogdrip", lambda: collect_dogdrip_toss_candidates(fetch, max_items=per_source_limit + 2, seen=seen_ids),
         lambda r: parse_dogdrip_toss_detail(r, fetch, resolver=resolver, meta_fetcher=meta_fetcher)),
    )

    for src_key, list_fn, parse_fn in source_specs:
        if allow_set is not None and src_key not in allow_set:
            continue
        counts.setdefault(src_key, 0)
        if len(deals) >= max_deals:
            continue
        try:
            if src_key == "ohmyget":
                direct_deals = collect_ohmyget_toss_candidates(
                    fetch,
                    max_items=per_source_limit,
                    seen=seen_ids,
                    now=now,
                    resolver=resolver,
                    meta_fetcher=meta_fetcher,
                )
                for d in direct_deals:
                    _add_deal(d, src_key, str(d.get("row_id") or d.get("deal_id") or ""))
                    if len(deals) >= max_deals:
                        break
                continue
            rows = list_fn()
            added_src = 0
            fetched_src = 0
            max_detail_fetches = max(per_source_limit + 4, 8)
            for r in rows:
                if len(deals) >= max_deals or added_src >= per_source_limit or fetched_src >= max_detail_fetches:
                    break
                rid = str(r.get("id") or "")
                if rid and rid in seen_ids:
                    continue
                fetched_src += 1
                parsed = parse_fn(r)
                if isinstance(parsed, list):
                    for sub_d in parsed:
                        if len(deals) >= max_deals or added_src >= per_source_limit:
                            break
                        if _add_deal(sub_d, src_key, str(sub_d.get("row_id") or rid)):
                            added_src += 1
                elif _add_deal(parsed, src_key, rid):
                    added_src += 1
        except Exception as exc:
            logger.debug("[토스/%s] 수집 격리 실패: %s", src_key, type(exc).__name__)
    return deals, counts


def _default_fetch_dealbago_toss_page(url: str) -> Tuple[int, str]:
    resp = requests.get(url, headers=_DEFAULT_HEADERS, timeout=8)
    return int(getattr(resp, "status_code", 0) or 0), _to_html_text(getattr(resp, "content", b"") or getattr(resp, "text", ""))


def fetch_dealbago_toss_history(
    taca_id: int,
    fetch: Optional[Callable[[str], Any]] = None,
    *,
    max_calls: int = DEALBAGO_TOSS_HISTORY_MAX_CALLS_PER_RUN,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """딜바고 `/toss/{taca_id}`의 50일 가격 이력을 내부 검증 전용으로 조회(배송비 미추론·호출 상한 엄수)."""
    global _DEALBAGO_TOSS_HISTORY_CALLS, _DEALBAGO_TOSS_HISTORY_BLOCKED
    if not isinstance(taca_id, int) or isinstance(taca_id, bool) or taca_id <= 0:
        return {}
    if taca_id in _DEALBAGO_TOSS_HISTORY_CACHE:
        return dict(_DEALBAGO_TOSS_HISTORY_CACHE[taca_id])
    if _DEALBAGO_TOSS_HISTORY_BLOCKED or _DEALBAGO_TOSS_HISTORY_CALLS >= max(0, int(max_calls)):
        return {}

    _DEALBAGO_TOSS_HISTORY_CALLS += 1
    url = f"{deal_discovery.DEALBAGO}/toss/{int(taca_id)}"
    try:
        res = (fetch or _default_fetch_dealbago_toss_page)(url)
    except Exception as exc:
        err_s = str(exc)
        if "429" in err_s or "403" in err_s:
            _DEALBAGO_TOSS_HISTORY_BLOCKED = True
        return {}

    if isinstance(res, tuple) and len(res) == 2:
        status, raw = int(res[0] or 0), res[1]
        if status in (403, 429):
            _DEALBAGO_TOSS_HISTORY_BLOCKED = True
            return {}
        if status != 200:
            return {}
        raw_html = _to_html_text(raw)
    else:
        raw_html = _to_html_text(res)
    if not raw_html:
        return {}

    soup = BeautifulSoup(raw_html, "html.parser")
    rsc = _extract_rsc_text(soup)
    haystack = rsc if rsc else raw_html
    m_hist = re.search(r'"history"\s*:\s*(\[\s*\{)', haystack)
    if not m_hist:
        return {}
    try:
        hist_raw, _ = json.JSONDecoder().raw_decode(haystack[m_hist.start(1):])
    except Exception:
        return {}
    if not isinstance(hist_raw, list):
        return {}

    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cutoff_30d = now_utc - timedelta(days=30)
    by_day: Dict[str, Tuple[int, str]] = {}
    for row in hist_raw:
        if not isinstance(row, dict):
            continue
        try:
            price = int(row.get("price") or 0)
        except (TypeError, ValueError):
            continue
        obs = str(row.get("observedAt") or "").strip()
        if price < 1000 or not obs:
            continue
        try:
            obs_dt = datetime.fromisoformat(obs.replace("Z", "+00:00"))
            if obs_dt.tzinfo is None:
                obs_dt = obs_dt.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if obs_dt < cutoff_30d:
            continue
        day_key = obs_dt.astimezone(KST).strftime("%Y-%m-%d")
        by_day[day_key] = (price, obs_dt.isoformat())

    if not by_day:
        return {}
    ordered_days = sorted(by_day.keys())
    prices_30d = [by_day[k][0] for k in ordered_days]
    sorted_p = sorted(prices_30d)
    mid = len(sorted_p) // 2
    med_30d = sorted_p[mid] if len(sorted_p) % 2 == 1 else int((sorted_p[mid - 1] + sorted_p[mid]) / 2)
    latest_price, latest_obs = by_day[ordered_days[-1]]
    out = {
        "taca_id": int(taca_id),
        "point_count": len(prices_30d),
        "avg_30d": int(round(sum(prices_30d) / len(prices_30d))),
        "median_30d": int(med_30d),
        "min_30d": int(min(prices_30d)),
        "max_30d": int(max(prices_30d)),
        "latest_price": int(latest_price),
        "latest_observed_at": latest_obs,
    }
    _DEALBAGO_TOSS_HISTORY_CACHE[taca_id] = dict(out)
    return out


def enrich_toss_market_basis(
    deal: Dict[str, Any],
    *,
    enuri_query: Optional[Callable[[str, int], Dict[str, Any]]] = None,
    naver_query: Optional[Callable[[str, int], Dict[str, Any]]] = None,
    dealbago_history_query: Optional[Callable[[int], Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """외부 시세(에누리·네이버·딜바고 토스 이력)는 내부 검증용으로만 사용하고 외부 할인율(%)은 절대 채우지 않는다."""
    out = dict(deal)
    out["discount_rate"] = 0
    out["orig_price"] = 0
    out["comparison_price"] = 0
    out["comparison_label"] = ""
    out["market_verified_cheaper"] = False
    out["dealbago_oracle_verified"] = False
    out.pop("market_rejected", None)

    title = str(out.get("clean_title") or "").strip()
    shipping_fee = int(out.get("shipping_fee") or 0)
    total_price = int(out.get("total_price") or (int(out.get("sale_price") or 0) + shipping_fee))
    if not title or total_price < 2000:
        return out

    refs: List[int] = []
    if enuri_query is not None:
        em = enuri_query(title, total_price) or {}
    elif os.getenv("ENABLE_ENURI_MARKET", "1").strip().lower() not in ("0", "false", "no"):
        try:
            em = enuri_market.query_enuri_market(
                title,
                total_price,
                shipping_fee=shipping_fee,
                shipping_included_total=True,
            ) or {}
        except Exception:
            em = {}
    else:
        em = {}

    if em.get("is_fake_discount"):
        out["market_rejected"] = "market_overpriced"
        return out
    if int(em.get("matched_count") or 0) >= 2:
        med = int(em.get("enuri_median_price") or 0)
        low = int(em.get("enuri_min_price") or 0)
        ref = min(med, low) if (med > 0 and low > 0) else (med or low)
        if ref > 0:
            refs.append(ref)

    if naver_query is not None:
        nm = naver_query(title, total_price) or {}
    elif naver_market.is_configured():
        try:
            nm = naver_market.query_naver_market(title, total_price) or {}
        except Exception:
            nm = {}
    else:
        nm = {}

    if nm.get("is_fake_discount"):
        out["market_rejected"] = "market_overpriced"
        return out
    if int(nm.get("matched_count") or 0) >= 2:
        med = int(nm.get("naver_median_price") or 0)
        low = int(nm.get("naver_non_coupang_min") or nm.get("naver_min_price") or 0)
        ref = min(med, low) if (med > 0 and low > 0) else (med or low)
        if ref > 0:
            refs.append(ref)

    if refs:
        ref_price = min(refs)
        savings = ref_price - total_price
        disc = int(round((savings * 100.0) / ref_price)) if ref_price > 0 else 0
        if 10 <= disc <= 65 and savings >= 1000:
            out["market_verified_cheaper"] = True

    # 딜바고 50일 토스 이력 오라클: 이미 배송이 검증된 딜만 내부 급락 통과 신호로 활용(배송비 추론·외부 % 표기 금지)
    taca_id = int(out.get("taca_id") or 0)
    has_verified_shipping = bool(str(out.get("shipping_label") or "").strip()) and shipping_fee >= 0
    if not out["market_verified_cheaper"] and has_verified_shipping and taca_id > 0:
        db_hist: Dict[str, Any] = {}
        if dealbago_history_query is not None:
            try:
                db_hist = dealbago_history_query(taca_id) or {}
            except Exception:
                db_hist = {}
        elif (
            enuri_query is None
            and naver_query is None
            and os.getenv("ENABLE_DEALBAGO_TOSS_ORACLE", "1").strip().lower() not in ("0", "false", "no")
        ):
            try:
                db_hist = fetch_dealbago_toss_history(taca_id) or {}
            except Exception:
                db_hist = {}
        pts = int(db_hist.get("point_count") or 0)
        avg_30d = int(db_hist.get("avg_30d") or 0)
        min_30d = int(db_hist.get("min_30d") or 0)
        if (
            pts >= 10
            and avg_30d >= 2000
            and min_30d >= 2000
            and total_price <= int(avg_30d * 0.85)
            and total_price <= int(min_30d * 1.03)
        ):
            out["market_verified_cheaper"] = True
            out["dealbago_oracle_verified"] = True
    return out


def record_toss_price_observation(
    deal: Dict[str, Any],
    price_db: Any,
    *,
    now: Optional[datetime] = None,
) -> bool:
    """검증된 토스 딜 가격을 자체 price_history.db에 축적(쿠팡 단위 버킷과 완전 분리)."""
    if price_db is None or not isinstance(deal, dict) or deal.get("market_rejected"):
        return False
    taca_id = int(deal.get("taca_id") or 0)
    sale_price = int(deal.get("sale_price") or 0)
    shipping_fee = int(deal.get("shipping_fee") or 0)
    if taca_id <= 0 or sale_price < 2000 or shipping_fee < 0:
        return False
    opt_key = toss_option_key(taca_id)
    total_price = int(deal.get("total_price") or (sale_price + shipping_fee))
    stype = "free" if shipping_fee == 0 else "paid"
    try:
        price_db.record_observation(
            option_key=opt_key,
            product_id=f"toss_{taca_id}",
            total_price=total_price,
            sale_price=sale_price,
            shipping_fee=shipping_fee,
            orig_price=0,
            shipping_type=stype,
            category=str(deal.get("category") or "general"),
            source=str(deal.get("source") or "toss_unknown"),
            metric_type="",
            metric_value=None,
            unit_bucket="",
            now=now,
        )
        return True
    except Exception as exc:
        logger.debug("토스 가격 이력 기록 생략 (%s)", type(exc).__name__)
        return False


def attach_toss_own_price_history(
    deal: Dict[str, Any],
    price_db: Any,
    *,
    min_days: int = 7,
    min_samples: int = 10,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """자체 DB에 7일 이상·10회 이상(희소성은 14일 이상) 실측 이력이 쌓인 경우에만 내부 비교치를 채운다."""
    out = dict(deal)
    out["own_obs_days"] = 0
    out["own_median_price"] = 0
    out["own_min_price"] = 0
    out["own_discount_rate"] = 0
    out["own_comparison_label"] = ""
    out["own_short_basis"] = ""
    out["own_history_label"] = ""
    out["own_rarity_label"] = ""

    if price_db is None or out.get("market_rejected"):
        return out
    taca_id = int(out.get("taca_id") or 0)
    sale_price = int(out.get("sale_price") or 0)
    shipping_fee = int(out.get("shipping_fee") or 0)
    total_price = int(out.get("total_price") or (sale_price + shipping_fee))
    if taca_id <= 0 or total_price < 2000 or shipping_fee < 0:
        return out

    opt_key = toss_option_key(taca_id)
    stype = "free" if shipping_fee == 0 else "paid"
    req_days = max(7, int(min_days or 7))
    req_samples = max(10, int(min_samples or 10))
    try:
        stats = price_db.get_prior_price_stats(opt_key, shipping_type=stype, days=30, now=now)
    except Exception:
        stats = None
    if stats:
        obs_days = int(stats.get("distinct_days") or 0)
        obs_samples = int(stats.get("sample_count") or obs_days)
        if obs_days >= req_days and obs_samples >= req_samples:
            med = int(stats.get("median_price") or 0)
            min_p = int(stats.get("min_price") or 0)
            out["own_obs_days"] = obs_days
            out["own_median_price"] = med
            out["own_min_price"] = min_p
            if med > total_price and (med - total_price) >= 500:
                disc = int(round((med - total_price) * 100.0 / med))
                if 5 <= disc <= 65:
                    out["own_discount_rate"] = disc
                    if obs_days >= 21:
                        comp_label = "자체 3주 관측 중앙값"
                        short_basis = "자체 3주 관측"
                        out["own_history_label"] = f"자체 3주({obs_days}일) 관측 중앙값({med:,}원) 대비 {disc}%↓"
                    else:
                        comp_label = f"자체 {obs_days}일 관측 중앙값"
                        short_basis = f"자체 {obs_days}일 관측"
                        out["own_history_label"] = f"자체 {obs_days}일 관측 중앙값({med:,}원) 대비 {disc}%↓"
                    out["own_comparison_label"] = comp_label
                    out["own_short_basis"] = short_basis
                    out["comparison_label"] = comp_label
                    out["comparison_price"] = med
                    out["discount_rate"] = disc
        try:
            rarity = price_db.get_price_rarity(
                opt_key,
                shipping_type=stype,
                current_price=total_price,
                days=90,
                min_days=14,
                now=now,
            )
            if rarity and rarity.get("rarity_label"):
                out["own_rarity_label"] = str(rarity["rarity_label"])
        except Exception:
            pass
    return out


def rank_toss_candidates(deals: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """품질·신뢰도·실주문 전환 비중 순으로 토스 후보를 정렬한다(1회 1건 분산 송출 시 최우선 선별)."""

    def _sort_key(d: Dict[str, Any]) -> Tuple[int, int, int, int, int, int, float, int]:
        if not isinstance(d, dict):
            return (0, 0, 0, 0, 0, 0, 0.0, 0)
        official_trust = bool(
            d.get("is_authorized")
            or d.get("is_best_seller")
            or (1 <= int(d.get("category_rank") or 0) <= 5)
        )
        return (
            1 if d.get("market_verified_cheaper") else 0,
            1 if d.get("lowest_price_guaranteed") else 0,
            1 if int(d.get("own_discount_rate") or 0) >= 15 else 0,
            1 if official_trust else 0,
            1 if str(d.get("category") or "") in ("food", "living") else 0,
            min(int(d.get("review_count") or 0), 50000),
            round(float(d.get("review_score") or 0.0), 2),
            int(d.get("views") or 0),
        )

    return sorted(deals, key=_sort_key, reverse=True)


TOSS_RATING_TIERS: Tuple[Tuple[int, float], ...] = (
    (1000, 4.2),
    (100, 4.3),
    (10, 4.4),
    (1, 4.5),
)
TOSS_MIN_REVIEWS_TRUSTED = 20
TOSS_MIN_REVIEWS_GENERAL = 50


def toss_min_rating_for_reviews(reviews: int) -> float:
    """리뷰 수 구간별 최소 평점 기준(표본이 적을수록 엄격: 1~9건 4.5 → 10~99건 4.4 → 100~999건 4.3 → 1000건+ 4.2)."""
    cnt = int(reviews or 0)
    if cnt <= 0:
        return 0.0
    for min_rev, min_score in TOSS_RATING_TIERS:
        if cnt >= min_rev:
            return min_score
    return 4.5


def is_toss_deal_eligible(deal: Dict[str, Any]) -> Tuple[bool, str]:
    """발행 가능한 토스 딜인지 품질·리뷰수·신뢰배지 선별 검증(단가 표기 단독 통과 차단)."""
    if not isinstance(deal, dict):
        return False, "invalid"
    if not int(deal.get("taca_id") or 0):
        return False, "missing_taca_id"
    if int(deal.get("sale_price") or 0) < 2000:
        return False, "price_too_low"
    if not str(deal.get("shipping_label") or "").strip():
        return False, "missing_shipping"
    if TOSS_ROUNDUP_TITLE_RE.search(str(deal.get("clean_title") or "")):
        return False, "roundup_title"
    if deal.get("market_rejected"):
        return False, str(deal["market_rejected"])

    reviews = int(deal.get("review_count") or 0)
    score = float(deal.get("review_score") or 0.0)
    min_score = toss_min_rating_for_reviews(reviews)
    if min_score > 0 and 0 < score < min_score:
        return False, "low_rating"

    if deal.get("market_verified_cheaper") or int(deal.get("own_discount_rate") or 0) >= 15:
        return True, "verified_market_cheaper"

    origin = str(deal.get("origin") or "")
    views = int(deal.get("views") or 0)
    is_core_cat = str(deal.get("category") or "") in ("food", "living")
    strong_trust = bool(
        deal.get("lowest_price_guaranteed")
        or deal.get("is_authorized")
        or deal.get("is_best_seller")
        or (1 <= int(deal.get("category_rank") or 0) <= 5)
    )
    official_trust = bool(strong_trust or (1 <= int(deal.get("category_rank") or 0) <= 10))
    lowest_trusted_badge = bool(
        deal.get("lowest_price_guaranteed")
        and (deal.get("is_authorized") or deal.get("is_best_seller"))
        and (reviews == 0 or score >= 4.5)
    )

    if reviews < TOSS_MIN_REVIEWS_TRUSTED:
        if lowest_trusted_badge:
            return True, "toss_lowest_trusted_badge"
        return False, "low_review_count"
    if reviews < TOSS_MIN_REVIEWS_GENERAL:
        if lowest_trusted_badge:
            return True, "toss_lowest_trusted_badge"
        if strong_trust and score >= 4.6:
            return True, "trusted_brand_signal"
        return False, "low_review_count"

    if score < min_score:
        return False, "low_rating"
    if deal.get("lowest_price_guaranteed"):
        return True, "toss_lowest_guaranteed"
    if is_core_cat:
        if official_trust or reviews >= 100 or views >= 1000 or (reviews >= 50 and score >= 4.7):
            return True, "today_deal_trust" if origin == "토스쇼핑 하루만" else "community_signal"
    else:
        if (official_trust and reviews >= 100) or reviews >= 150 or (views >= 1500 and reviews >= 100):
            return True, "today_deal_trust" if origin == "토스쇼핑 하루만" else "community_signal"
    return False, "insufficient_today_deal_trust" if origin == "토스쇼핑 하루만" else "insufficient_community_proof"


def download_unedited_thumbnail(
    img_url: str,
    *,
    session: Any = None,
) -> Optional[Tuple[bytes, str, str]]:
    """원본 상품 썸네일을 무가공으로 내려받는다(WebP만 동일 해상도 무손실 PNG 변환)."""
    url = _normalize_thumb_url(img_url)
    if not url:
        return None
    client = session if session is not None else requests
    try:
        resp = client.get(url, headers=_DEFAULT_HEADERS, timeout=10)
        if getattr(resp, "status_code", 0) != 200:
            return None
        raw = bytes(getattr(resp, "content", b"") or b"")
        if len(raw) < 128 or len(raw) > 8 * 1024 * 1024:
            return None
        with Image.open(io.BytesIO(raw)) as im:
            w, h = im.size
            fmt = str(im.format or "").upper()
            if w < 120 or h < 120:
                return None
            if fmt == "JPEG":
                return raw, "toss_thumb.jpg", "image/jpeg"
            if fmt == "PNG":
                return raw, "toss_thumb.png", "image/png"
            if fmt == "WEBP":
                buf = io.BytesIO()
                out_im = im.convert("RGBA" if "A" in im.getbands() else "RGB")
                out_im.save(buf, format="PNG")
                return buf.getvalue(), "toss_thumb.png", "image/png"
            return None
    except Exception:
        return None


def _safe_caption_text(raw: str) -> str:
    return re.sub(r"\s+", " ", _COUPANG_TERM_RE.sub("", str(raw or ""))).strip()


def format_toss_caption_and_buttons(
    deal: Dict[str, Any],
    *,
    bot_username: str = "coupang_deal_hub_bot",
    now_dt: Optional[datetime] = None,
    show_official_badges: bool = True,
) -> Tuple[str, List[List[Dict[str, Any]]]]:
    """토스쇼핑 규정 준수 캡션(Option B 작은 미리보기용, 상단 토스 고지)과 최소 버튼 생성."""
    short_url = str(deal.get("deeplink") or deal.get("short_url") or "").strip()
    if not is_official_toss_sharelink(short_url):
        raise ValueError("공식 토스 쉐어링크가 아닌 URL은 게시할 수 없습니다.")

    full_t = _safe_caption_text(deal.get("clean_title") or "토스쇼핑 특가")
    official_t = _safe_caption_text(deal.get("official_title") or "")
    short_t = _safe_caption_text(deal.get("short_title") or _short_toss_label(full_t, max_len=24))
    sale = int(deal.get("sale_price") or 0)
    ship_fee = max(0, int(deal.get("shipping_fee") or 0))
    total_p = sale + ship_fee
    ship_lbl = _safe_caption_text(deal.get("shipping_label") or ("무료배송" if ship_fee == 0 else f"배송비 {ship_fee:,}원"))
    unit_info = _safe_caption_text(deal.get("unit_info") or "")
    if unit_info and not any(
        cand and price_history.verify_displayed_unit_price(unit_info, cand, total_p)
        for cand in (full_t, official_t, short_t)
    ):
        unit_info = ""
        deal["unit_info"] = ""

    score = float(deal.get("review_score") or 0.0)
    reviews = int(deal.get("review_count") or 0)
    cur_dt = (now_dt or datetime.now(KST)).astimezone(KST) if (now_dt and now_dt.tzinfo) else (now_dt or datetime.now(KST))
    deadline_hdr, deadline_body, deadline_btn = _format_toss_deadline_labels(deal, cur_dt)

    inline_unit = f" ({html.escape(unit_info, quote=False)})" if (unit_info and len(unit_info) <= 14) else ""
    own_disc = int(deal.get("own_discount_rate") or 0)
    own_days = int(deal.get("own_obs_days") or 0)
    own_med = int(deal.get("own_median_price") or 0)
    has_own_basis = bool(show_official_badges and own_disc >= 5 and own_days >= 7 and own_med > total_p)
    header_price = f"총 {total_p:,}원" if ship_fee > 0 else f"{sale:,}원"
    if has_own_basis and deadline_hdr:
        short_basis = _safe_caption_text(
            str(deal.get("own_short_basis") or ("자체 3주 관측" if own_days >= 21 else f"자체 {own_days}일 관측"))
        )
        header = f"💙 <b>[토스 · {html.escape(short_basis, quote=False)} 대비 {own_disc}%↓ · {html.escape(deadline_hdr, quote=False)}] {html.escape(short_t, quote=False)} · {header_price}{inline_unit}</b>"
    elif has_own_basis:
        short_basis = _safe_caption_text(
            str(deal.get("own_short_basis") or ("자체 3주 관측" if own_days >= 21 else f"자체 {own_days}일 관측"))
        )
        header = f"💙 <b>[토스 · {html.escape(short_basis, quote=False)} 대비 {own_disc}%↓] {html.escape(short_t, quote=False)} · {header_price}{inline_unit}</b>"
    elif deadline_hdr:
        header = f"💙 <b>[토스 · {html.escape(deadline_hdr, quote=False)}] {html.escape(short_t, quote=False)} · {header_price}{inline_unit}</b>"
    else:
        header = f"💙 <b>[토스] {html.escape(short_t, quote=False)} · {header_price}{inline_unit}</b>"
    unit_dot = f" · {html.escape(unit_info, quote=False)}" if unit_info else ""
    if ship_fee > 0:
        price_line = f"   💵 <b>총 {total_p:,}원</b> (상품 {sale:,}원 + {html.escape(ship_lbl, quote=False)}){unit_dot}"
    else:
        price_line = f"   💵 <b>{sale:,}원</b>{unit_dot} · {html.escape(ship_lbl, quote=False)}"
    deadline_line = f"   🚨 <b>특가 마감: {html.escape(deadline_body, quote=False)}</b>" if deadline_body else ""

    proof_parts: List[str] = []
    if reviews >= 10 and 0 < score <= 5:
        proof_parts.append(f"⭐{score:.1f} · 리뷰 {reviews:,}건")
    if show_official_badges:
        if deal.get("lowest_price_guaranteed"):
            proof_parts.append("토스 최저가보장")
        else:
            cat_name = _safe_caption_text(str(deal.get("category_name") or ""))
            cat_rank = int(deal.get("category_rank") or 0)
            if 1 <= cat_rank <= 5 and cat_name and len(cat_name) <= 14:
                proof_parts.append(f"{html.escape(cat_name, quote=False)} {cat_rank}위")
        if deal.get("is_authorized"):
            proof_parts.append("공식 브랜드")
        elif deal.get("is_best_seller"):
            proof_parts.append("베스트 판매자")
        delivery_text = _safe_caption_text(str(deal.get("delivery_text") or ""))
        if delivery_text in ("내일 도착 예정", "오늘 출발", "모레 도착 예정"):
            proof_parts.append(delivery_text)
        proof_parts = proof_parts[:4]
    proof_line = f"   {' · '.join(proof_parts)}" if proof_parts else ""

    own_line = ""
    if has_own_basis:
        comp_lbl = _safe_caption_text(
            str(deal.get("own_comparison_label") or ("자체 3주 관측 중앙값" if own_days >= 21 else f"자체 {own_days}일 관측 중앙값"))
        )
        save_amt = own_med - total_p
        shown_cur = f"총 {total_p:,}원" if ship_fee > 0 else f"{total_p:,}원"
        own_line = f"   📉 <b>{html.escape(comp_lbl, quote=False)}</b> <s>{own_med:,}원</s> → <b>{shown_cur}</b> ({save_amt:,}원 절약 · {own_disc}%↓)"
        rarity_txt = str(deal.get("own_rarity_label") or "").strip()
        if rarity_txt:
            own_line += f" · {html.escape(rarity_txt, quote=False)}"
    elif show_official_badges:
        own_txt = str(deal.get("own_rarity_label") or deal.get("own_history_label") or "").strip()
        if own_txt:
            own_line = f"   📉 {html.escape(own_txt, quote=False)}"

    tag = deal_quality.hashtag([{"clean_title": full_t}])
    tag_part = f" · {tag}" if tag else ""
    checked_line = f"확인 시각: {cur_dt:%Y-%m-%d %H:%M} KST (가격이 바뀌거나 품절될 수 있습니다)"

    lines = [
        header,
        TOSS_TOP_DISCLOSURE_HTML,
        "",
        f'<b>1️⃣ <a href="{html.escape(short_url, quote=True)}">{html.escape(full_t, quote=False)}</a></b>',
        price_line,
    ]
    if deadline_line:
        lines.append(deadline_line)
    if own_line:
        lines.append(own_line)
    if proof_line:
        lines.append(proof_line)
    lines.extend(["", f"🍯 실시간 핫딜 @HOTpang911{tag_part}", checked_line])

    caption = "\n".join(lines)
    if len(caption) > 980:
        shorter = full_t[:40].rstrip() + "…"
        lines[3] = f'<b>1️⃣ <a href="{html.escape(short_url, quote=True)}">{html.escape(shorter, quote=False)}</a></b>'
        caption = "\n".join(lines)

    bot_slug = str(bot_username or "coupang_deal_hub_bot").strip().lstrip("@")
    btn_price = f"총 {total_p:,}원" if ship_fee > 0 else f"{sale:,}원"
    if deadline_btn:
        buy_btn = {"text": f"{deadline_btn} · 토스쇼핑 바로 보기 {btn_price} ↗", "url": short_url, "style": "danger"}
    else:
        buy_btn = {"text": f"🛒 토스쇼핑 바로 보기 · {btn_price} ↗", "url": short_url, "style": "success"}
    buttons: List[List[Dict[str, Any]]] = [
        [buy_btn],
        [{"text": "🔔 원하는 품목만 알림 받기", "url": f"https://t.me/{bot_slug}?start=categories"}],
    ]
    return caption, buttons


# ----------------------------------------------------------------------
# 실적·정산·주문상품 조회 Open API (`sharelink:read`) 및 결산 포매터
# ----------------------------------------------------------------------
def _toss_api_get(
    url: str,
    params: Optional[Dict[str, Any]] = None,
    *,
    session: Any = None,
    cache_path: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """토스 쉐어링크 `sharelink:read` GET 공통 호출(ACCESS_DENIED 즉시 중단)."""
    global _ACCESS_DENIED_THIS_RUN
    if _ACCESS_DENIED_THIS_RUN:
        return None
    token = get_access_token(session=session, cache_path=cache_path)
    if not token:
        return None
    client = session if session is not None else requests
    try:
        resp = None
        for attempt in range(2):
            resp = client.get(
                url,
                params=params or None,
                headers={"Authorization": f"Bearer {token}"},
                timeout=10,
            )
            if int(getattr(resp, "status_code", 0) or 0) == 429 and attempt == 0:
                time.sleep(_retry_after_seconds(resp))
                continue
            break
        status = int(getattr(resp, "status_code", 0) or 0)
        body = _safe_resp_json(resp)
        if status != 200:
            kind = _record_toss_api_error(_extract_toss_error_code(body), status)
            logger.warning("토스 조회 API 실패 (HTTP %s%s)", status, f", {kind}" if kind else "")
            return None
        if str(body.get("resultType") or "").upper() != "SUCCESS":
            err_code = _extract_toss_error_code(body)
            kind = _record_toss_api_error(err_code, 200)
            if kind == "ACCESS_DENIED":
                logger.warning("토스 조회 API ACCESS_DENIED 감지 — 이번 회차 추가 호출 중단")
            elif kind == "QUOTA_EXCEEDED":
                logger.warning("토스 조회 API QUOTA_EXCEEDED 감지")
            else:
                logger.warning("토스 조회 API 거절 (code=%s)", err_code or "unknown")
            return None
        succ = body.get("success")
        return succ if isinstance(succ, dict) else None
    except Exception as exc:
        logger.warning("토스 조회 API 예외 (%s)", type(exc).__name__)
        return None


def fetch_toss_performance(
    from_date: str,
    to_date: str,
    *,
    session: Any = None,
    cache_path: Optional[str] = None,
    max_pages: int = 10,
) -> Optional[Dict[str, Any]]:
    """결제일 기준 잠정 실적(`GET /openapi/performance`, 최대 31일)을 전체 페이지 합산 조회."""
    try:
        d_from = datetime.strptime(str(from_date or "").strip(), "%Y-%m-%d").date()
        d_to = datetime.strptime(str(to_date or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        return None
    if d_from > d_to or (d_to - d_from).days > 31:
        return None

    cursor: Optional[str] = None
    summary_raw: Dict[str, Any] = {}
    all_items: List[Dict[str, Any]] = []
    for _ in range(max(1, int(max_pages or 1))):
        params: Dict[str, Any] = {
            "fromDate": d_from.isoformat(),
            "toDate": d_to.isoformat(),
            "size": 100,
        }
        if cursor:
            params["cursor"] = cursor
        succ = _toss_api_get(TOSS_PERFORMANCE_URL, params, session=session, cache_path=cache_path)
        if succ is None:
            return None
        if not summary_raw and isinstance(succ.get("summary"), dict):
            summary_raw = succ["summary"]
        items = succ.get("items")
        if isinstance(items, list):
            all_items.extend(it for it in items if isinstance(it, dict))
        if not succ.get("hasNext"):
            break
        next_cur = str(succ.get("nextCursor") or "").strip()
        if not next_cur:
            break
        cursor = next_cur

    return {
        "from_date": d_from.isoformat(),
        "to_date": d_to.isoformat(),
        "summary": {
            "click_count": int(summary_raw.get("clickCount") or 0),
            "sold_quantity": int(summary_raw.get("soldQuantity") or 0),
            "refunded_quantity": int(summary_raw.get("refundedQuantity") or 0),
            "sales_amount": int(summary_raw.get("salesAmount") or 0),
            "discount_amount": int(summary_raw.get("discountAmount") or 0),
            "net_payment_amount": int(summary_raw.get("netPaymentAmount") or 0),
            "expected_commission": int(summary_raw.get("expectedCommissionAmount") or 0),
            "confirmed_commission": int(summary_raw.get("confirmedCommissionAmount") or 0),
            "last_updated_at": str(summary_raw.get("lastUpdatedAt") or ""),
        },
        "items": all_items,
    }


def fetch_toss_settlement(
    settlement_month: str,
    *,
    session: Any = None,
    cache_path: Optional[str] = None,
    max_pages: int = 10,
) -> Optional[Dict[str, Any]]:
    """구매확정월 기준 확정 정산 내역(`GET /openapi/settlements/{YYYY-MM}`) 조회."""
    month_s = str(settlement_month or "").strip()
    if not re.fullmatch(r"\d{4}-(?:0[1-9]|1[0-2])", month_s):
        return None

    cursor: Optional[str] = None
    summary_raw: Dict[str, Any] = {}
    all_items: List[Dict[str, Any]] = []
    url = f"{TOSS_SETTLEMENTS_URL}/{month_s}"
    for _ in range(max(1, int(max_pages or 1))):
        params: Dict[str, Any] = {"size": 100}
        if cursor:
            params["cursor"] = cursor
        succ = _toss_api_get(url, params, session=session, cache_path=cache_path)
        if succ is None:
            return None
        if not summary_raw and isinstance(succ.get("summary"), dict):
            summary_raw = succ["summary"]
        items = succ.get("items")
        if isinstance(items, list):
            all_items.extend(it for it in items if isinstance(it, dict))
        if not succ.get("hasNext"):
            break
        next_cur = str(succ.get("nextCursor") or "").strip()
        if not next_cur:
            break
        cursor = next_cur

    return {
        "settlement_month": month_s,
        "summary": {
            "order_product_count": int(summary_raw.get("orderProductCount") or 0),
            "product_amount": int(summary_raw.get("productAmount") or 0),
            "promotion_cost": int(summary_raw.get("promotionCost") or 0),
            "settlement_base": int(summary_raw.get("settlementBase") or 0),
            "commission_amount": int(summary_raw.get("commissionAmount") or 0),
            "latest_confirmed_at": str(summary_raw.get("latestConfirmedAt") or ""),
        },
        "items": all_items,
    }


def fetch_toss_order_products(
    ordered_from: str,
    ordered_to: str,
    *,
    session: Any = None,
    cache_path: Optional[str] = None,
    max_pages: int = 10,
) -> Optional[List[Dict[str, Any]]]:
    """구매기간 기준 주문상품 목록(`GET /openapi/order-products`) 조회(ID는 문자열 보존)."""
    o_from = str(ordered_from or "").strip()
    o_to = str(ordered_to or "").strip()
    if not o_from or not o_to:
        return None

    cursor: Optional[str] = None
    all_items: List[Dict[str, Any]] = []
    for _ in range(max(1, int(max_pages or 1))):
        params: Dict[str, Any] = {
            "orderedFrom": o_from,
            "orderedTo": o_to,
            "size": 100,
        }
        if cursor:
            params["cursor"] = cursor
        succ = _toss_api_get(TOSS_ORDER_PRODUCTS_URL, params, session=session, cache_path=cache_path)
        if succ is None:
            return None
        items = succ.get("items")
        if isinstance(items, list):
            for raw in items:
                if not isinstance(raw, dict):
                    continue
                rec = dict(raw)
                for id_key in ("orderProductId", "orderId", "productId"):
                    if rec.get(id_key) is not None:
                        rec[id_key] = str(rec[id_key])
                all_items.append(rec)
        if not succ.get("hasNext"):
            break
        next_cur = str(succ.get("nextCursor") or "").strip()
        if not next_cur:
            break
        cursor = next_cur
    return all_items


def _toss_order_base_and_comm(item: Dict[str, Any]) -> Tuple[int, int]:
    base_raw = item.get("commissionBaseAmount")
    price_raw = item.get("priceAmount")
    base_amt = int(base_raw if base_raw is not None else (price_raw or 0))
    net_comm_raw = item.get("netExpectedCommissionAmount")
    exp_comm_raw = item.get("expectedCommissionAmount")
    exp_comm = int(net_comm_raw if net_comm_raw is not None else (exp_comm_raw or 0))
    return base_amt, exp_comm


def _format_toss_dt_short(iso_val: Any) -> str:
    raw = str(iso_val or "").strip()
    if not raw:
        return ""
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone(KST)
        return dt.strftime("%m/%d %H:%M")
    except ValueError:
        return raw[5:16].replace("-", "/").replace("T", " ") if len(raw) >= 16 else ""


def _toss_attribution_label(attr: Any) -> str:
    code = str(attr or "").strip().upper()
    if code == "DIRECT":
        return "직"
    if code == "INDIRECT":
        return "간"
    return "기타"


def _clean_short_toss_order_name(raw_name: str, max_len: int = 28) -> str:
    s = re.sub(r"\s+", " ", _safe_caption_text(str(raw_name or "토스쇼핑 상품"))).strip()
    if len(s) <= max_len:
        return s
    cut = s[: max_len - 1].rstrip(" ,·/|-([{")
    if cut.count("(") > cut.count(")"):
        cut = re.sub(r"\s*\([^)]*$", "", cut).rstrip(" ,·/|-")
    if cut.count("[") > cut.count("]"):
        cut = re.sub(r"\s*\[[^\]]*$", "", cut).rstrip(" ,·/|-")
    return (cut or s[: max_len - 1].rstrip()) + "…"


def _format_toss_order_lines(
    orders: List[Dict[str, Any]],
    *,
    max_items: int = 20,
    max_chars: int = 2400,
) -> List[str]:
    ordered = sorted(
        [it for it in (orders or []) if isinstance(it, dict)],
        key=lambda it: (str(it.get("orderedAt") or ""), _toss_order_base_and_comm(it)[0]),
        reverse=True,
    )
    lines: List[str] = []
    used = 0
    for idx, it in enumerate(ordered[: max(1, int(max_items or 20))], 1):
        ts_lbl = _format_toss_dt_short(it.get("orderedAt"))
        attr_lbl = _toss_attribution_label(it.get("attribution"))
        short_name = _clean_short_toss_order_name(str(it.get("productName") or "토스쇼핑 상품"), 28)
        qty = int(it.get("quantity") or 0)
        refunded = int(it.get("refundedQuantity") or 0)
        base_amt, exp_comm = _toss_order_base_and_comm(it)
        qty_part = f" ×{qty}" if qty >= 2 else ""
        ref_tag = f"·환불{refunded}" if refunded > 0 else ""
        head_parts = [p for p in (ts_lbl, attr_lbl) if p]
        head_txt = "·".join(head_parts)
        line = (
            f"  {idx}. [{head_txt}] {html.escape(short_name, quote=False)}"
            f"{qty_part}{ref_tag} · <b>{base_amt:,}원</b> (+{exp_comm:,}원)"
        )
        if lines and used + len(line) + 1 > max_chars:
            break
        lines.append(line)
        used += len(line) + 1
    rem = len(ordered) - len(lines)
    if rem > 0:
        lines.append(f"  외 {rem:,}건 추가")
    return lines


def format_toss_new_orders_message(
    new_orders: List[Dict[str, Any]],
    *,
    today_perf: Optional[Dict[str, Any]] = None,
    month_perf: Optional[Dict[str, Any]] = None,
    now_dt: Optional[datetime] = None,
) -> str:
    """토스쇼핑 실시간 새 주문 알림 HTML 메시지(쿠팡 문구·수치 완전 분리)."""
    cur_dt = (now_dt or datetime.now(KST)).astimezone(KST) if (now_dt and now_dt.tzinfo) else (now_dt or datetime.now(KST))
    item_lines = _format_toss_order_lines(new_orders, max_items=20, max_chars=2400)
    batch_base = sum(_toss_order_base_and_comm(it)[0] for it in new_orders)
    batch_comm = sum(_toss_order_base_and_comm(it)[1] for it in new_orders)

    stat_lines: List[str] = []
    if isinstance(today_perf, dict) and isinstance(today_perf.get("summary"), dict):
        ts = today_perf["summary"]
        t_sold = int(ts.get("sold_quantity") or 0)
        t_ref = int(ts.get("refunded_quantity") or 0)
        ref_part = f"·환불 {t_ref:,}" if t_ref > 0 else ""
        stat_lines.append(
            f"📊 <b>오늘({cur_dt.month}/{cur_dt.day}) 합계</b>: {t_sold:,}개{ref_part} · "
            f"<b>{int(ts.get('net_payment_amount') or 0):,}원</b> "
            f"(예상 <b>{int(ts.get('expected_commission') or 0):,}원</b> · 클릭 {int(ts.get('click_count') or 0):,})"
        )
    if isinstance(month_perf, dict) and isinstance(month_perf.get("summary"), dict):
        ms = month_perf["summary"]
        stat_lines.append(
            f"🗓️ <b>{cur_dt.month}월 누적</b>: <b>{int(ms.get('net_payment_amount') or 0):,}원</b> "
            f"(예상 <b>{int(ms.get('expected_commission') or 0):,}원</b> · "
            f"확정 <b>{int(ms.get('confirmed_commission') or 0):,}원</b> · 클릭 {int(ms.get('click_count') or 0):,})"
        )

    sections = [
        f"💙 <b>토스쇼핑 새 주문 집계</b> (+{len(new_orders)}품목 · <b>{batch_base:,}원</b> / 예상 <b>+{batch_comm:,}원</b>)",
        "\n".join(item_lines),
    ]
    if stat_lines:
        sections.append("\n".join(stat_lines))
    sections.append("<i>※ 결제일 기준 약 30분 주기 집계 (원천징수 전 예상 수익)</i>")
    return "\n\n".join(sections)


def format_toss_daily_report_message(
    *,
    today_perf: Optional[Dict[str, Any]],
    month_perf: Optional[Dict[str, Any]],
    month_settlement: Optional[Dict[str, Any]] = None,
    prev_settlement: Optional[Dict[str, Any]] = None,
    prev_month_num: int = 0,
    today_orders: Optional[List[Dict[str, Any]]] = None,
    now_dt: Optional[datetime] = None,
) -> str:
    """토스쇼핑 밤 23시 일일·월간 매출 결산 HTML 메시지(쿠팡 결산과 별도 발송)."""
    cur_dt = (now_dt or datetime.now(KST)).astimezone(KST) if (now_dt and now_dt.tzinfo) else (now_dt or datetime.now(KST))
    summary_lines: List[str] = []

    if isinstance(today_perf, dict) and isinstance(today_perf.get("summary"), dict):
        ts = today_perf["summary"]
        t_ref = int(ts.get("refunded_quantity") or 0)
        ref_part = f"·환불 {t_ref:,}" if t_ref > 0 else ""
        summary_lines.append(
            f"• <b>📅 {cur_dt.month}/{cur_dt.day} 오늘 실적</b>: 결제 <b>{int(ts.get('net_payment_amount') or 0):,}원</b> / "
            f"예상수익 <b>{int(ts.get('expected_commission') or 0):,}원</b> "
            f"(수량 {int(ts.get('sold_quantity') or 0):,}{ref_part} · 클릭 {int(ts.get('click_count') or 0):,}회)"
        )
    if isinstance(month_perf, dict) and isinstance(month_perf.get("summary"), dict):
        ms = month_perf["summary"]
        m_ref = int(ms.get("refunded_quantity") or 0)
        ref_part = f"·환불 {m_ref:,}" if m_ref > 0 else ""
        summary_lines.append(
            f"• <b>{cur_dt.month}월 누적 ({cur_dt.month}/1~{cur_dt.month}/{cur_dt.day})</b>: "
            f"결제 <b>{int(ms.get('net_payment_amount') or 0):,}원</b> / "
            f"예상수익 <b>{int(ms.get('expected_commission') or 0):,}원</b> "
            f"(수량 {int(ms.get('sold_quantity') or 0):,}{ref_part} · 클릭 {int(ms.get('click_count') or 0):,}회)"
        )
    if isinstance(month_settlement, dict) and isinstance(month_settlement.get("summary"), dict):
        ss = month_settlement["summary"]
        summary_lines.append(
            f"• <b>{cur_dt.month}월 구매확정 정산</b>: 정산기준 <b>{int(ss.get('settlement_base') or 0):,}원</b> / "
            f"확정수익 <b>{int(ss.get('commission_amount') or 0):,}원</b> "
            f"(주문상품 {int(ss.get('order_product_count') or 0):,}건)"
        )
    if (
        prev_month_num > 0
        and isinstance(prev_settlement, dict)
        and isinstance(prev_settlement.get("summary"), dict)
    ):
        ps = prev_settlement["summary"]
        if int(ps.get("order_product_count") or 0) > 0 or int(ps.get("commission_amount") or 0) > 0:
            summary_lines.append(
                f"• <b>{prev_month_num}월 확정 마감</b>: 정산기준 <b>{int(ps.get('settlement_base') or 0):,}원</b> / "
                f"확정수익 <b>{int(ps.get('commission_amount') or 0):,}원</b> "
                f"(주문상품 {int(ps.get('order_product_count') or 0):,}건)"
            )
    if not summary_lines:
        summary_lines.append("• 집계된 실적 없음")

    orders_list = [it for it in (today_orders or []) if isinstance(it, dict)]
    md_lbl = f"{cur_dt.month:02d}/{cur_dt.day:02d}"
    if orders_list:
        ord_base = sum(_toss_order_base_and_comm(it)[0] for it in orders_list)
        ord_comm = sum(_toss_order_base_and_comm(it)[1] for it in orders_list)
        ord_lines = _format_toss_order_lines(orders_list, max_items=25, max_chars=2200)
        orders_block = (
            f"🧾 <b>[{md_lbl} 오늘 주문 품목]</b> ({len(orders_list):,}건 · {ord_base:,}원 / 예상수익 {ord_comm:,}원)\n"
            + "\n".join(ord_lines)
        )
    else:
        orders_block = f"🧾 <b>[{md_lbl} 오늘 주문 품목]</b>\n• 오늘 결제된 주문 품목 없음"

    top_block = ""
    perf_items = (month_perf or {}).get("items") if isinstance(month_perf, dict) else None
    if isinstance(perf_items, list) and perf_items:
        sorted_top = sorted(
            [it for it in perf_items if isinstance(it, dict)],
            key=lambda it: (int(it.get("expectedCommissionAmount") or 0), int(it.get("netPaymentAmount") or 0)),
            reverse=True,
        )[:5]
        top_lines: List[str] = []
        for idx, it in enumerate(sorted_top, start=1):
            p_name = _safe_caption_text(str(it.get("productName") or "토스쇼핑 상품"))
            p_short = (p_name[:25].rstrip() + "…") if len(p_name) > 26 else p_name
            attr_lbl = _toss_attribution_label(it.get("attribution"))
            top_lines.append(
                f"{idx}. [{attr_lbl}] {html.escape(p_short, quote=False)} · "
                f"수량 {int(it.get('soldQuantity') or 0):,} · "
                f"{int(it.get('netPaymentAmount') or 0):,}원 (예상 {int(it.get('expectedCommissionAmount') or 0):,}원)"
            )
        top_block = f"🏆 <b>[{cur_dt.month}월 누적 주요 상품 TOP {len(top_lines)}]</b>\n" + "\n".join(top_lines)

    sections = [
        f"💙 <b>[토스쇼핑 일일·월간 매출 결산]</b>\n📅 리포트 일자: {cur_dt.strftime('%Y년 %m월 %d일')}",
        "💰 <b>실적·정산 요약</b>\n" + "\n".join(summary_lines),
        orders_block,
    ]
    if top_block:
        sections.append(top_block)
    sections.append(
        "※ <i>잠정 실적은 결제일 기준(약 30분 주기), 확정 정산은 구매확정일 기준(익월 25일 지급·원천징수 전)입니다.</i>"
    )
    return "\n\n".join(sections)


def format_toss_daily_summary_message(
    *,
    today_perf: Optional[Dict[str, Any]],
    month_perf: Optional[Dict[str, Any]],
    month_settlement: Optional[Dict[str, Any]] = None,
    prev_settlement: Optional[Dict[str, Any]] = None,
    prev_month_num: int = 0,
    today_orders: Optional[List[Dict[str, Any]]] = None,
    now_dt: Optional[datetime] = None,
) -> str:
    """토스쇼핑 밤 23시 일일·월간 매출 결산 간결 요약 메시지(상세 버튼 토글용)."""
    cur_dt = (now_dt or datetime.now(KST)).astimezone(KST) if (now_dt and now_dt.tzinfo) else (now_dt or datetime.now(KST))
    orders_list = [it for it in (today_orders or []) if isinstance(it, dict)]
    lines: List[str] = []

    if isinstance(today_perf, dict) and isinstance(today_perf.get("summary"), dict):
        ts = today_perf["summary"]
        ord_cnt = len(orders_list) if orders_list else int(ts.get("sold_quantity") or 0)
        t_ref = int(ts.get("refunded_quantity") or 0)
        ref_part = f"·환불 {t_ref:,}" if t_ref > 0 else ""
        lines.append(
            f"• <b>오늘({cur_dt.month}/{cur_dt.day})</b>: 주문 <b>{ord_cnt:,}건</b>{ref_part} · "
            f"결제 <b>{int(ts.get('net_payment_amount') or 0):,}원</b> / "
            f"예상수익 <b>{int(ts.get('expected_commission') or 0):,}원</b> "
            f"(클릭 {int(ts.get('click_count') or 0):,}회)"
        )
    if isinstance(month_perf, dict) and isinstance(month_perf.get("summary"), dict):
        ms = month_perf["summary"]
        m_ref = int(ms.get("refunded_quantity") or 0)
        m_ref_part = f"·환불 {m_ref:,}" if m_ref > 0 else ""
        lines.append(
            f"• <b>{cur_dt.month}월 누적</b>: 수량 <b>{int(ms.get('sold_quantity') or 0):,}</b>{m_ref_part} · "
            f"결제 <b>{int(ms.get('net_payment_amount') or 0):,}원</b> / "
            f"예상수익 <b>{int(ms.get('expected_commission') or 0):,}원</b> "
            f"(클릭 {int(ms.get('click_count') or 0):,}회)"
        )
    if isinstance(month_settlement, dict) and isinstance(month_settlement.get("summary"), dict):
        ss = month_settlement["summary"]
        lines.append(
            f"• <b>{cur_dt.month}월 구매확정 정산</b>: {int(ss.get('order_product_count') or 0):,}건 · "
            f"확정수익 <b>{int(ss.get('commission_amount') or 0):,}원</b>"
        )
    if (
        prev_month_num > 0
        and isinstance(prev_settlement, dict)
        and isinstance(prev_settlement.get("summary"), dict)
    ):
        ps = prev_settlement["summary"]
        if int(ps.get("order_product_count") or 0) > 0 or int(ps.get("commission_amount") or 0) > 0:
            lines.append(
                f"• <b>{prev_month_num}월 확정 마감</b>: {int(ps.get('order_product_count') or 0):,}건 · "
                f"확정수익 <b>{int(ps.get('commission_amount') or 0):,}원</b>"
            )
    if not lines:
        lines.append("• 집계된 실적 없음")

    return (
        f"💙 <b>[토스쇼핑 일일·월간 매출 결산]</b> ({cur_dt:%m/%d})\n\n"
        + "\n".join(lines)
        + "\n\n<i>※ 약 30분 지연 잠정 실적(원천징수 전) · 품목/TOP5는 아래 버튼에서 확인</i>"
    )
