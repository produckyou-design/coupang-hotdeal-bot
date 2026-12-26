"""토스쇼핑 쉐어링크(Open API) 10개 경로 수집·검증·링크발급·Option B 포맷 모듈.

안전 원칙:
- 미인증 계정이므로 상품 조회 API(`/openapi/products/*`)는 절대 호출하지 않는다.
- 토큰 갱신 결과는 `.env`가 아닌 `data/toss_token_cache.json`과 메모리에만 캐시한다.
- 이미지 파일 다운로드·크롭·합성·문구 오버레이를 하지 않고, 텔레그램 기본
  Option B 작은 미리보기(`prefer_small_media: True, show_above_text: False`)로 표시한다.
- 외부 시세(`enuri_market`/`naver_market`) 근거가 없으면 할인율(%)을 절대 표기하지 않는다.
- 토스 게시물에는 쿠팡 고지·와우·로켓·workers.dev·역대가·30일 최저가 문구를 절대 넣지 않는다.
"""
from __future__ import annotations

import email.utils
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
TOSS_TOKEN_CACHE_PATH = os.path.join("data", "toss_token_cache.json")

OFFICIAL_TOSS_SHARELINK_RE = re.compile(
    r"^https://(?:toss\.shopping|toss\.im)/(?:_m/[A-Za-z0-9_-]+|t/\d+\?.*referrer=affiliate)"
)
_TOSS_PRODUCT_ID_RE = re.compile(
    r"^https?://(?:www\.)?(?:toss\.shopping/t/(\d+)|shopping\.toss\.im/(?:products?|t)/(\d+))",
    re.I,
)
_TOSS_LINK_SCAN_RE = re.compile(
    r"https?://(?:www\.)?(?:toss\.shopping/(?:t/\d+|_m/[A-Za-z0-9_-]+)|shopping\.toss\.im/(?:products?|t)/\d+|toss\.im/_m/[A-Za-z0-9_-]+)[^\s\"'<>\\]*",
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
    r"^(?:\[[^\]]{1,16}\]\s*|선착순\s*특가\s*|초대박\s*딜\s*|대박\s*딜\s*|역대급\s*|역대가\s*|특가\s*|핫딜\s*|광고\s*)+",
    re.I,
)
_COUPANG_TERM_RE = re.compile(r"쿠팡이츠|쿠팡|로켓프레시|로켓와우|로켓배송|로켓|와우")

_MEM_ACCESS_TOKEN: str = ""
_MEM_TOKEN_EXPIRES_AT: float = 0.0
_ACCESS_DENIED_THIS_RUN: bool = False

_DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ko-KR,ko;q=0.9",
}
_TG_BOT_UA = {"User-Agent": "TelegramBot (like TwitterBot)", "Accept-Language": "ko-KR,ko;q=0.9"}


def reset_run_state() -> None:
    """테스트·회차 시작 시 런타임 차단 플래그 초기화."""
    global _ACCESS_DENIED_THIS_RUN
    _ACCESS_DENIED_THIS_RUN = False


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


def resolve_toss_taca_id(url: str, *, session: Any = None) -> Optional[int]:
    """직접 상품 URL 및 토스 단축링크(`_m/...`)를 최대 5홉 추적해 `tacaId` 추출."""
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
        return extract_toss_taca_id(final_u)
    return None


def fetch_toss_official_meta(taca_id: int, *, session: Any = None) -> Dict[str, Any]:
    """`toss.shopping/t/{id}`의 공식 OG 메타(상품명·평점·리뷰 수)를 경량 조회."""
    if not isinstance(taca_id, int) or taca_id <= 0:
        return {}
    client = session if session is not None else requests
    try:
        resp = client.get(f"https://toss.shopping/t/{taca_id}", headers=_TG_BOT_UA, timeout=8)
        if int(getattr(resp, "status_code", 0) or 0) != 200:
            return {}
        text = str(getattr(resp, "text", "") or "")
        soup = BeautifulSoup(text, "html.parser")
        og_t = soup.select_one('meta[property="og:title"]')
        og_d = soup.select_one('meta[property="og:description"]')
        og_i = soup.select_one('meta[property="og:image"]')
        title = re.sub(r"\s*\|\s*토스쇼핑\s*$", "", str(og_t.get("content") if og_t else "")).strip()
        if title == "토스쇼핑":
            title = ""
        desc = str(og_d.get("content") if og_d else "").strip()
        review_count = 0
        review_score = 0.0
        m_rev = re.search(r"리뷰\s*([\d,]+)\s*개", desc)
        if m_rev:
            review_count = int(m_rev.group(1).replace(",", ""))
        m_sc = re.search(r"평점\s*(\d(?:\.\d)?)\s*점", desc)
        if m_sc:
            review_score = float(m_sc.group(1))
        img_url = _normalize_thumb_url(str(og_i.get("content") if og_i else ""))
        return {
            "title": title,
            "description": desc,
            "review_count": review_count,
            "review_score": review_score,
            "img_url": img_url,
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
        if getattr(resp, "status_code", 0) != 200:
            logger.warning("토스 OAuth2 토큰 발급 실패 (HTTP %s)", getattr(resp, "status_code", "?"))
            return None
        body = resp.json() if hasattr(resp, "json") else {}
        tok = str(body.get("access_token") or "").strip()
        expires_in = float(body.get("expires_in") or 3600)
        if not tok:
            logger.warning("토스 OAuth2 응답에 access_token 없음")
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
    global _ACCESS_DENIED_THIS_RUN
    if _ACCESS_DENIED_THIS_RUN:
        return None
    if not isinstance(taca_id, int) or taca_id <= 0:
        return None
    publisher_id = str(os.getenv("TOSS_SHARELINK_PUBLISHER_ID") or "").strip()
    if not publisher_id:
        return None

    token = get_access_token(session=session, cache_path=cache_path)
    if not token:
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
        resp = client.post(
            TOSS_LINKS_URL,
            json=payload,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            timeout=10,
        )
        if getattr(resp, "status_code", 0) != 200:
            logger.warning("토스 쉐어링크 발급 실패 (HTTP %s)", getattr(resp, "status_code", "?"))
            return None
        body = resp.json() if hasattr(resp, "json") else {}
        if str(body.get("resultType") or "").upper() != "SUCCESS":
            err_code = str(body.get("errorCode") or (body.get("error") or {}).get("errorCode") or "").strip()
            if err_code == "SHARELINK_OPENAPI_ACCESS_DENIED":
                _ACCESS_DENIED_THIS_RUN = True
                logger.warning("토스 쉐어링크 ACCESS_DENIED 감지 — 이번 회차 추가 호출 중단")
            else:
                logger.warning("토스 쉐어링크 발급 거절 (code=%s)", err_code or "unknown")
            return None
        succ = body.get("success") or {}
        short_url = str(succ.get("shortUrl") or "").strip()
        origin_url = str(succ.get("originUrl") or "").strip()
        if not is_official_toss_sharelink(short_url):
            if is_official_toss_sharelink(origin_url):
                short_url = origin_url
            else:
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
    for _ in range(4):
        nxt = _HYPE_PREFIX_RE.sub("", t).strip()
        if nxt == t:
            break
        t = nxt
    t = re.sub(r"\b\d+\s*년\s*최저가\s*", " ", t)
    t = re.sub(r"\b\d+%\s*↓\s*", " ", t)
    t = re.sub(r"토스쇼핑\s*하루만|토스쇼핑|토스", " ", t)
    t = _COUPANG_TERM_RE.sub(" ", t)
    t = re.sub(r"\(\s*[\d,]+\s*원\s*(?:/\s*(?:무료|무배|배송비\s*[\d,]*\s*원?))?\s*\)\s*$", "", t)
    t = re.sub(r"\s{2,}", " ", t).strip(" -·/|:,")
    return t


def _short_toss_label(title: str, max_len: int = 24) -> str:
    cleaned = _clean_toss_title(title)
    if len(cleaned) <= max_len:
        return cleaned
    return deal_quality.headline(cleaned, limit=max_len) or (cleaned[: max_len - 1].rstrip() + "…")


def _parse_shipping(text: str) -> Tuple[str, int]:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    if "무료배송" in s or "무료 배송" in s or re.search(r"(?:/|\(|\s|^)(?:무료|무배)(?:\)|\s|/|$)", s):
        return "무료배송", 0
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
        if any(k in href.lower() for k in ("toss", "linkprice")):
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
    meta_fetcher: Optional[Callable[[int], Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    if not taca_id or taca_id <= 0 or sale_price < 2000 or not shipping_label or shipping_fee < 0:
        return None
    title = _clean_toss_title(clean_title)
    if not title or _CARD_REJECT_RE.search(title):
        return None

    # 공식 토스 OG 메타 보강 (리뷰/평점 비어 있을 때만 1회)
    if review_count <= 0 and meta_fetcher is not None:
        try:
            meta = meta_fetcher(int(taca_id)) or {}
            if meta.get("review_count"):
                review_count = int(meta["review_count"])
            if meta.get("review_score"):
                review_score = float(meta["review_score"])
            if not img_url and meta.get("img_url"):
                img_url = str(meta["img_url"])
        except Exception:
            pass

    total_price = int(sale_price) + int(shipping_fee)
    unit_info = flyer_renderer.format_intuitive_unit_label(
        title,
        int(sale_price),
        shipping_fee=int(shipping_fee),
    )
    return {
        "deal_id": f"toss_{int(taca_id)}",
        "product_id": str(int(taca_id)),
        "taca_id": int(taca_id),
        "mall": "toss",
        "source": source,
        "origin": origin,
        "is_today_deal": bool(is_today_deal),
        "clean_title": title,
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
        "category": price_history.classify_deal_category(title),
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
# 1. 지름알림 (/curation/toss, /, /trending/hot)
# ----------------------------------------------------------------------
def collect_jirum_toss_candidates(
    fetch: Callable[[str], Any],
    *,
    max_items: int = 12,
) -> List[Dict[str, Any]]:
    """지름알림 토스 큐레이션(/curation/toss)·홈·인기에서 활성 토스 후보 수집."""
    seen_ids: Set[str] = set()
    candidates: List[Dict[str, Any]] = []
    for path in ("/curation/toss", "/", "/trending/hot"):
        try:
            soup = BeautifulSoup(_to_html_text(fetch(deal_discovery.JIRUM + path)), "html.parser")
        except Exception:
            continue
        for a in soup.select('a[href^="/products/"], a[href^="/hotdeal/"]'):
            href = str(a.get("href") or "").strip()
            m = re.fullmatch(r"/(?:products|hotdeal)/(\d+)/?", href)
            if not m:
                continue
            cid = f"jirum_toss_{m.group(1)}"
            if cid in seen_ids:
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
            if len(candidates) >= max_items:
                return candidates
    return candidates


def parse_jirum_toss_detail(
    row: Dict[str, Any],
    fetch: Callable[[str], Any],
    *,
    resolver: Optional[Callable[[str], Optional[int]]] = None,
    meta_fetcher: Optional[Callable[[int], Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    """지름알림 토스 상세에서 상품 ID·가격·배송·평점·활성 여부 추출."""
    link = str(row.get("link") or "").strip()
    if not link:
        return None
    try:
        raw_html = _to_html_text(fetch(link))
    except Exception:
        return None
    if not raw_html or "local_rate_limited" in raw_html[:120]:
        return None

    soup = BeautifulSoup(raw_html, "html.parser")
    full_text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    if "이미지 사용 금지" in full_text:
        return None
    if deal_discovery._has_jirum_negative_warning(soup):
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
        return None

    is_today_deal = bool(row.get("is_today_deal"))
    ends_today = bool(re.search(r"오늘\s*밤\s*12시\s*종료|오늘\s*마감", full_text))
    recently_checked = bool(re.search(r"방금\s*전\s*확인|\d+\s*(?:분|시간)\s*전\s*확인", full_text))
    if is_today_deal and not (ends_today or recently_checked):
        return None

    raw_name = str(product_ld.get("name") or "").strip()
    if not raw_name:
        h1 = soup.select_one("h1")
        raw_name = h1.get_text(" ", strip=True) if h1 else str(row.get("label") or "")
    if _CARD_REJECT_RE.search(raw_name):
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
        return None

    ship_hint = ""
    for prop in (product_ld.get("additionalProperty") or []):
        if isinstance(prop, dict) and str(prop.get("name") or "").strip() == "배송":
            ship_hint = str(prop.get("value") or "").strip()
            break
    if not ship_hint:
        m_ship = re.search(r"배송비\s*(무료배송|무료 배송|[\d,]+\s*원)", full_text)
        if m_ship:
            ship_hint = "무료배송" if "무료" in m_ship.group(1) else f"배송비 {m_ship.group(1)}"
    shipping_label, shipping_fee = _parse_shipping(ship_hint)
    if not shipping_label or shipping_fee < 0:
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
        meta_fetcher=meta_fetcher,
    )


# ----------------------------------------------------------------------
# 2. 오마이겟 (/mall/toss) — 목록에서 직링크(u=)만 추출 (/go/, /api/ 호출 금지)
# ----------------------------------------------------------------------
def collect_ohmyget_toss_candidates(
    fetch: Callable[[str], Any],
    *,
    max_items: int = 10,
    resolver: Optional[Callable[[str], Optional[int]]] = None,
    meta_fetcher: Optional[Callable[[int], Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """오마이겟 /mall/toss 목록에서 직링크(u=) 기반 토스 딜을 바로 추출."""
    url = "https://ohmyget.com/mall/toss"
    try:
        soup = BeautifulSoup(_to_html_text(fetch(url)), "html.parser")
    except Exception:
        return []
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

    fn_res = resolver if resolver is not None else resolve_toss_taca_id
    out: List[Dict[str, Any]] = []
    for did, rec in groups.items():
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
            out.append(deal)
            if len(out) >= max_items:
                break
    return out


# ----------------------------------------------------------------------
# 3. 왓딜 RSS (whatdeal.kr/rss.xml)
# ----------------------------------------------------------------------
def collect_whatdeal_toss_candidates(
    fetch: Callable[[str], Any],
    *,
    max_items: int = 8,
    now: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """왓딜 RSS에서 최근 3시간 내 토스 딜 목록 추출."""
    try:
        xml_txt = _to_html_text(fetch("https://whatdeal.kr/rss.xml"))
        root = ET.fromstring(xml_txt)
    except Exception:
        return []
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
        m_price = re.search(r"([\d,]{3,9})\s*원", f"{desc} {title}")
        price = int(m_price.group(1).replace(",", "")) if m_price else 0
        out.append({
            "id": f"whatdeal_toss_{link.rsplit('/', 2)[-2] if '/share/' in link else hash(link)}",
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
) -> List[Dict[str, Any]]:
    paths = extra_paths if extra_paths is not None else select_dealbago_toss_paths()
    seen_ids: Set[str] = set()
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
            if cid in seen_ids:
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
) -> Optional[Dict[str, Any]]:
    link = str(row.get("link") or "").strip()
    if not link:
        return None
    try:
        raw_html = _to_html_text(fetch(link))
    except Exception:
        return None
    soup = BeautifulSoup(raw_html, "html.parser")
    body_txt = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    if re.search(r"판매\s*종료|품절|종료됨|이미지\s*사용\s*금지", body_txt):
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
                        body_txt = f"{body_txt} {re.sub(r'\\s+', ' ', sub_soup.get_text(' ', strip=True)[:600])}"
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
            return None
        sale_price = int(m_p.group(1).replace(",", ""))
    shipping_label, shipping_fee = _parse_shipping(f"{row.get('label', '')} {body_txt}")
    if not shipping_label or shipping_fee < 0:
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
) -> List[Dict[str, Any]]:
    list_url = "https://arca.live/b/hotdeal"
    try:
        soup = BeautifulSoup(_to_html_text(fetch(list_url)), "html.parser")
    except Exception:
        return []
    now_utc = datetime.now(timezone.utc)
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
        out.append({"id": f"arca_toss_{href.rsplit('/', 1)[-1]}", "source": "toss_arca", "origin": "아카", "label": row_txt, "link": href})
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
# 6. 어미새 (/os, /fs)
# ----------------------------------------------------------------------
def collect_eomisae_toss_candidates(
    fetch: Callable[[str], Any],
    *,
    max_items: int = 6,
) -> List[Dict[str, Any]]:
    seen_hrefs: Set[str] = set()
    out: List[Dict[str, Any]] = []
    for board_url in ("https://eomisae.co.kr/os", "https://eomisae.co.kr/fs"):
        try:
            soup = BeautifulSoup(_to_html_text(fetch(board_url)), "html.parser")
        except Exception:
            continue
        for a in soup.select('a[href^="/os/"], a[href^="/fs/"]'):
            href = urljoin(board_url, str(a.get("href") or "").split("?")[0])
            if not re.search(r"/(?:os|fs)/\d+$", href) or href in seen_hrefs:
                continue
            txt = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
            if "토스" not in txt or _CARD_REJECT_RE.search(txt):
                continue
            seen_hrefs.add(href)
            out.append({"id": f"eomisae_toss_{href.rsplit('/', 1)[-1]}", "source": "toss_eomisae", "origin": "어미새", "label": txt, "link": href})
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
# 7. 뽐뿌 RSS (rss.php?id=ppomppu)
# ----------------------------------------------------------------------
def collect_ppomppu_toss_candidates(
    fetch: Callable[[str], Any],
    *,
    max_items: int = 6,
    now: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    try:
        xml_txt = _to_html_text(fetch("https://www.ppomppu.co.kr/rss.php?id=ppomppu"))
        root = ET.fromstring(xml_txt)
    except Exception:
        return []
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    out: List[Dict[str, Any]] = []
    for it in root.findall(".//item"):
        title = html.unescape(str(it.findtext("title") or "").strip())
        link = str(it.findtext("link") or "").strip()
        pub = str(it.findtext("pubDate") or "").strip()
        if not link or "토스" not in title or _CARD_REJECT_RE.search(title):
            continue
        age_min = _parse_rfc822_age_minutes(pub, now_utc)
        if age_min is not None and age_min > 180:
            continue
        m_no = re.search(r"no=(\d+)", link)
        cid = f"ppomppu_toss_{m_no.group(1) if m_no else abs(hash(link))}"
        out.append({"id": cid, "source": "toss_ppomppu", "origin": "뽐뿌", "title": title, "label": title, "link": link})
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
# 8. 루리웹 (bbs.ruliweb.com/market/board/1020)
# ----------------------------------------------------------------------
def collect_ruliweb_toss_candidates(
    fetch: Callable[[str], Any],
    *,
    max_items: int = 6,
) -> List[Dict[str, Any]]:
    base = "https://bbs.ruliweb.com/market/board/1020"
    try:
        soup = BeautifulSoup(_to_html_text(fetch(base)), "html.parser")
    except Exception:
        return []
    seen_hrefs: Set[str] = set()
    out: List[Dict[str, Any]] = []
    for tr in soup.select("tr.table_body"):
        if "notice" in (tr.get("class") or []):
            continue
        a = tr.select_one("a.deco[href*='/read/']") or tr.select_one("a[href*='/read/']")
        if not a or not a.get("href"):
            continue
        href = urljoin(base, str(a["href"]).split("?")[0])
        if href in seen_hrefs:
            continue
        txt = re.sub(r"\s+", " ", tr.get_text(" ", strip=True))
        if "토스" not in txt or _CARD_REJECT_RE.search(txt):
            continue
        seen_hrefs.add(href)
        out.append({"id": f"ruliweb_toss_{href.rsplit('/', 1)[-1]}", "source": "toss_ruliweb", "origin": "루리웹", "title": a.get_text(" ", strip=True), "label": txt, "link": href})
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
) -> List[Dict[str, Any]]:
    base = "https://www.clien.net/service/board/jirum"
    try:
        soup = BeautifulSoup(_to_html_text(fetch(base)), "html.parser")
    except Exception:
        return []
    seen_hrefs: Set[str] = set()
    out: List[Dict[str, Any]] = []
    for item in soup.select("div.list_item"):
        a = item.select_one("a.list_subject[href], span.subject_fixed a[href], a[href*='/service/board/jirum/']")
        if not a or not a.get("href"):
            continue
        href = urljoin(base, str(a["href"]).split("?")[0])
        if href in seen_hrefs:
            continue
        txt = re.sub(r"\s+", " ", item.get_text(" ", strip=True))
        if "토스" not in txt or _CARD_REJECT_RE.search(txt):
            continue
        seen_hrefs.add(href)
        out.append({"id": f"clien_toss_{href.rsplit('/', 1)[-1]}", "source": "toss_clien", "origin": "클리앙", "title": a.get_text(" ", strip=True), "label": txt, "link": href})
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
) -> List[Dict[str, Any]]:
    base = "https://www.dealbada.com/bbs/board.php?bo_table=deal_domestic"
    try:
        soup = BeautifulSoup(_to_html_text(fetch(base)), "html.parser")
    except Exception:
        return []
    seen_hrefs: Set[str] = set()
    out: List[Dict[str, Any]] = []
    for a in soup.select('a[href*="wr_id="]'):
        href = urljoin(base, html.unescape(str(a.get("href") or "")))
        if "deal_domestic" not in href or href in seen_hrefs:
            continue
        txt = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
        if "토스" not in txt or _CARD_REJECT_RE.search(txt):
            continue
        seen_hrefs.add(href)
        m_id = re.search(r"wr_id=(\d+)", href)
        cid = f"dealbada_toss_{m_id.group(1) if m_id else abs(hash(href))}"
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
# 통합 수집기 (10개 소스 장애 격리 + taca_id 중복 제거)
# ----------------------------------------------------------------------
def collect_all_toss_deals(
    fetch: Callable[[str], Any],
    *,
    seen: Optional[Set[str]] = None,
    max_deals: int = 10,
    per_source_limit: int = 4,
    now: Optional[datetime] = None,
    resolver: Optional[Callable[[str], Optional[int]]] = None,
    meta_fetcher: Optional[Callable[[int], Dict[str, Any]]] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
    """10개 토스 경로를 우선순위대로 순회·격리 실행하고 taca_id 기준 중복 제거."""
    seen_ids = set(seen or ())
    seen_taca: Set[int] = set()
    deals: List[Dict[str, Any]] = []
    counts: Dict[str, int] = {}

    def _add_deal(d: Optional[Dict[str, Any]], src_key: str, row_id: str = "") -> bool:
        if not d:
            return False
        tid = int(d.get("taca_id") or 0)
        did = str(d.get("deal_id") or f"toss_{tid}")
        if not tid or tid in seen_taca or did in seen_ids or (row_id and row_id in seen_ids):
            return False
        seen_taca.add(tid)
        d["row_id"] = row_id
        deals.append(d)
        counts[src_key] = counts.get(src_key, 0) + 1
        return True

    source_specs = (
        ("jirum", lambda: collect_jirum_toss_candidates(fetch, max_items=per_source_limit + 4),
         lambda r: parse_jirum_toss_detail(r, fetch, resolver=resolver, meta_fetcher=meta_fetcher)),
        ("ohmyget", None, None),
        ("whatdeal", lambda: collect_whatdeal_toss_candidates(fetch, max_items=per_source_limit + 2, now=now),
         lambda r: parse_whatdeal_toss_detail(r, fetch, resolver=resolver, meta_fetcher=meta_fetcher)),
        ("eomisae", lambda: collect_eomisae_toss_candidates(fetch, max_items=per_source_limit + 2),
         lambda r: parse_eomisae_toss_detail(r, fetch, resolver=resolver, meta_fetcher=meta_fetcher)),
        ("ppomppu", lambda: collect_ppomppu_toss_candidates(fetch, max_items=per_source_limit + 2, now=now),
         lambda r: parse_ppomppu_toss_detail(r, fetch, resolver=resolver, meta_fetcher=meta_fetcher)),
        ("arca", lambda: collect_arca_toss_candidates(fetch, max_items=per_source_limit + 2),
         lambda r: parse_arca_toss_detail(r, fetch, resolver=resolver, meta_fetcher=meta_fetcher)),
        ("dealbago", lambda: collect_dealbago_toss_candidates(fetch, max_items=per_source_limit + 2),
         lambda r: parse_dealbago_toss_detail(r, fetch, resolver=resolver, meta_fetcher=meta_fetcher)),
        ("ruliweb", lambda: collect_ruliweb_toss_candidates(fetch, max_items=per_source_limit + 2),
         lambda r: parse_ruliweb_toss_detail(r, fetch, resolver=resolver, meta_fetcher=meta_fetcher)),
        ("clien", lambda: collect_clien_toss_candidates(fetch, max_items=per_source_limit + 2),
         lambda r: parse_clien_toss_detail(r, fetch, resolver=resolver, meta_fetcher=meta_fetcher)),
        ("dealbada", lambda: collect_dealbada_toss_candidates(fetch, max_items=per_source_limit + 2),
         lambda r: parse_dealbada_toss_detail(r, fetch, resolver=resolver, meta_fetcher=meta_fetcher)),
    )

    for src_key, list_fn, parse_fn in source_specs:
        counts.setdefault(src_key, 0)
        if len(deals) >= max_deals:
            continue
        try:
            if src_key == "ohmyget":
                direct_deals = collect_ohmyget_toss_candidates(
                    fetch,
                    max_items=per_source_limit,
                    resolver=resolver,
                    meta_fetcher=meta_fetcher,
                )
                for d in direct_deals:
                    _add_deal(d, src_key, str(d.get("deal_id") or ""))
                    if len(deals) >= max_deals:
                        break
                continue
            rows = list_fn()
            added_src = 0
            for r in rows:
                if len(deals) >= max_deals or added_src >= per_source_limit:
                    break
                rid = str(r.get("id") or "")
                if rid and rid in seen_ids:
                    continue
                if _add_deal(parse_fn(r), src_key, rid):
                    added_src += 1
        except Exception as exc:
            logger.debug("[토스/%s] 수집 격리 실패: %s", src_key, type(exc).__name__)
    return deals, counts


def enrich_toss_market_basis(
    deal: Dict[str, Any],
    *,
    enuri_query: Optional[Callable[[str, int], Dict[str, Any]]] = None,
    naver_query: Optional[Callable[[str, int], Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """외부 동일 옵션 시세(에누리·네이버)가 실측 검증될 때만 `시중가 대비 N%↓`를 부여."""
    out = dict(deal)
    out["discount_rate"] = 0
    out["orig_price"] = 0
    out["comparison_price"] = 0
    out["comparison_label"] = ""
    out.pop("market_rejected", None)

    title = str(out.get("clean_title") or "").strip()
    total_price = int(out.get("total_price") or (int(out.get("sale_price") or 0) + int(out.get("shipping_fee") or 0)))
    if not title or total_price < 2000:
        return out

    refs: List[int] = []
    if enuri_query is not None:
        em = enuri_query(title, total_price) or {}
    elif os.getenv("ENABLE_ENURI_MARKET", "1").strip().lower() not in ("0", "false", "no"):
        try:
            em = enuri_market.query_enuri_market(title, total_price) or {}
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

    if not refs:
        return out

    ref_price = min(refs)
    savings = ref_price - total_price
    disc = int(round((savings * 100.0) / ref_price)) if ref_price > 0 else 0
    if 10 <= disc <= 65 and savings >= 1000:
        out["comparison_price"] = int(ref_price)
        out["orig_price"] = int(ref_price)
        out["comparison_label"] = "시중가"
        out["discount_rate"] = int(disc)
    return out


def is_toss_deal_eligible(deal: Dict[str, Any]) -> Tuple[bool, str]:
    """발행 가능한 토스 딜인지 최소 품질·신뢰도 검증."""
    if not isinstance(deal, dict):
        return False, "invalid"
    if not int(deal.get("taca_id") or 0):
        return False, "missing_taca_id"
    if int(deal.get("sale_price") or 0) < 2000:
        return False, "price_too_low"
    if not str(deal.get("shipping_label") or "").strip():
        return False, "missing_shipping"
    if deal.get("market_rejected"):
        return False, str(deal["market_rejected"])

    reviews = int(deal.get("review_count") or 0)
    score = float(deal.get("review_score") or 0.0)
    if reviews >= 10 and 0 < score < 4.4:
        return False, "low_rating"

    has_market_disc = (
        str(deal.get("comparison_label") or "") == "시중가"
        and int(deal.get("discount_rate") or 0) >= 10
        and int(deal.get("orig_price") or 0) > int(deal.get("total_price") or deal.get("sale_price") or 0)
    )
    if has_market_disc:
        return True, "verified_market_discount"

    origin = str(deal.get("origin") or "")
    unit_info = str(deal.get("unit_info") or "").strip()
    views = int(deal.get("views") or 0)

    if origin != "토스쇼핑 하루만":
        if unit_info or reviews >= 30 or views >= 500:
            return True, "community_signal"
        return False, "insufficient_community_proof"

    if (reviews >= 30 and score >= 4.4) or views >= 1000:
        return True, "today_deal_trust"
    return False, "insufficient_today_deal_trust"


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
) -> Tuple[str, List[List[Dict[str, Any]]]]:
    """토스쇼핑 규정 준수 캡션(Option B 작은 미리보기용, 상단 토스 고지)과 최소 버튼 생성."""
    short_url = str(deal.get("deeplink") or deal.get("short_url") or "").strip()
    if not is_official_toss_sharelink(short_url):
        raise ValueError("공식 토스 쉐어링크가 아닌 URL은 게시할 수 없습니다.")

    full_t = _safe_caption_text(deal.get("clean_title") or "토스쇼핑 특가")
    short_t = _safe_caption_text(deal.get("short_title") or _short_toss_label(full_t, max_len=24))
    sale = int(deal.get("sale_price") or 0)
    ship_fee = int(deal.get("shipping_fee") or 0)
    ship_lbl = _safe_caption_text(deal.get("shipping_label") or ("무료배송" if ship_fee == 0 else f"배송비 {ship_fee:,}원"))
    unit_info = _safe_caption_text(deal.get("unit_info") or "")
    orig = int(deal.get("orig_price") or 0)
    disc = int(deal.get("discount_rate") or 0)
    comp = str(deal.get("comparison_label") or "").strip()
    has_market_disc = comp == "시중가" and 10 <= disc <= 65 and orig > (sale + ship_fee)

    score = float(deal.get("review_score") or 0.0)
    reviews = int(deal.get("review_count") or 0)
    ends_today = bool(deal.get("ends_today"))
    cur_dt = (now_dt or datetime.now(KST)).astimezone(KST) if (now_dt and now_dt.tzinfo) else (now_dt or datetime.now(KST))

    inline_unit = f" ({html.escape(unit_info, quote=False)})" if (unit_info and len(unit_info) <= 14) else ""
    if has_market_disc:
        header = f"💙 <b>[토스 · 시중가 대비 {disc}%↓] {html.escape(short_t, quote=False)} · {sale:,}원</b>"
        save = max(0, orig - (sale + ship_fee))
        unit_dot = f" · {html.escape(unit_info, quote=False)}" if unit_info else ""
        price_line = (
            f"   🏷️<b>{disc}%↓</b> 시중가 <s>{orig:,}원</s> → <b>{sale:,}원</b>"
            f" ({save:,}원 절약){unit_dot} · {html.escape(ship_lbl, quote=False)}"
        )
    else:
        header = f"💙 <b>[토스] {html.escape(short_t, quote=False)} · {sale:,}원{inline_unit}</b>"
        unit_dot = f" · {html.escape(unit_info, quote=False)}" if unit_info else ""
        price_line = f"   💵 <b>{sale:,}원</b>{unit_dot} · {html.escape(ship_lbl, quote=False)}"

    proof_parts: List[str] = []
    if reviews >= 10 and 0 < score <= 5:
        proof_parts.append(f"⭐{score:.1f} · 리뷰 {reviews:,}건")
    if ends_today:
        proof_parts.append("오늘 마감")
    proof_line = f"   {' · '.join(proof_parts)}" if proof_parts else ""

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
    if proof_line:
        lines.append(proof_line)
    lines.extend(["", f"🍯 실시간 핫딜 @HOTpang911{tag_part}", checked_line])

    caption = "\n".join(lines)
    if len(caption) > 980:
        shorter = full_t[:40].rstrip() + "…"
        lines[3] = f'<b>1️⃣ <a href="{html.escape(short_url, quote=True)}">{html.escape(shorter, quote=False)}</a></b>'
        caption = "\n".join(lines)

    bot_slug = str(bot_username or "coupang_deal_hub_bot").strip().lstrip("@")
    buttons: List[List[Dict[str, Any]]] = [
        [{"text": f"🛒 토스쇼핑 바로 보기 · {sale:,}원 ↗", "url": short_url, "style": "success"}],
        [{"text": "🔔 원하는 품목만 알림 받기", "url": f"https://t.me/{bot_slug}?start=categories"}],
    ]
    return caption, buttons
