"""공개 상품 목록에서 후보를 찾고 동일 옵션의 가격 기록을 대조한다."""
import email.utils
import html as _html
import json
import re
import statistics
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup, Comment
from price_history import is_cold_chain_food_title, is_rocket_fresh_api_row


JIRUM = "https://jirum-alarm.com"
DEALBAGO = "https://dealbago.com"
LOWCHART = "https://www.lowchart.com"
DEALSPOT = "https://deal.korea-inc.com"
DEALSPOT_LIST_PATH = "/deals/?view=drop"
DEALSPOT_CATEGORY_PATHS = (
    "/deals/?category=it",
    "/deals/?category=beauty",
    "/deals/?category=health",
    "/deals/?category=auto",
)
DEALSPOT_MAX_STALE_HOURS = 24
DEALSPOT_API_RESCUE_MAX_STALE_HOURS = 72
OHMYGET = "https://ohmyget.com"
OHMYGET_LIST_URL = "https://ohmyget.com/mall/coupang"
OHMYGET_RSS_URL = "https://ohmyget.com/rss.xml"
OHMYGET_MAX_AGE_MINUTES = 360
HOTDEALMOEUM = "https://hotdealmoeum.com"
HOTDEALMOEUM_COUPANG_URL = "https://hotdealmoeum.com/seller/coupang"
HOTDEALMOEUM_RSS_URL = "https://hotdealmoeum.com/rss.xml"
HOTDEALMOEUM_MAX_AGE_MINUTES = 360
_HOTDEALMOEUM_DISALLOWED_PREFIXES = ("/api/", "/settings", "/bookmarks", "/alerts", "/go/")
GENIEALERT = "https://geniealert.co.kr"
GENIEALERT_MAX_STALE_DAYS = 2
GENIEALERT_API_RESCUE_MAX_STALE_DAYS = 15
GENIEALERT_DISALLOWED_PREFIXES = ("/cron/", "/api/", "/appapi/", "/push/", "/go/", "/goods/go/")
GENIEALERT_CATEGORY_ROUNDS = (
    ("/price/household", "/price/drinks", "/price/instant"),
    ("/price/kitchen", "/price/frozen", "/price/coffee"),
    ("/price/water", "/price/meat", "/price/pet"),
    ("/price/baby", "/price/diaper", "/price/skincare"),
    ("/price/hair", "/price/bath", "/price/rice"),
    ("/price/appliance", "/price/laptop", "/price/monitor"),
    ("/price/pcgear", "/price/pc-parts", "/price/audio"),
    ("/price/vacuum", "/price/washer", "/price/fridge"),
)
GENIEALERT_CATEGORY_PATHS = tuple(dict.fromkeys(p for grp in GENIEALERT_CATEGORY_ROUNDS for p in grp))
LOWCHART_MIN_REVIEWS = 300
LOWCHART_MIN_RATING = 4.5
DEALBAGO_MIN_REVIEWS = 150
DEALBAGO_MIN_RATING = 4.4
JIRUM_MAX_AGE_MINUTES = 60
LOWCHART_MAX_STALE_MINUTES = 60
KST = timezone(timedelta(hours=9))
ORIGINS = {
    "맘이베베": "cafe.naver.com",
    "어미새": "eomisae.co.kr",
    "퀘이사존": "quasarzone.com",
    "아카": "arca.live",
    "뽐뿌": "www.ppomppu.co.kr",
    "에펨코리아": "www.fmkorea.com",
    "펨코": "www.fmkorea.com",
    "루리웹": "bbs.ruliweb.com",
    "딜바다": "www.dealbada.com",
    "빠삭": "bbasak.com",
    "클리앙": "www.clien.net",
    "쿨엔조이": "coolenjoy.net",
    "이토랜드": "etoland.co.kr",
    "개드립": "www.dogdrip.net",
    "더쿠": "theqoo.net",
    "인벤": "www.inven.co.kr",
    "보배드림": "www.bobaedream.co.kr",
    "도탁스": "cafe.daum.net",
    "다나와": "dpg.danawa.com",
}
_ORIGIN_ALLOWED_HOSTS = set(ORIGINS.values()) | {
    "www.eomisae.co.kr",
    "ppomppu.co.kr",
    "m.ppomppu.co.kr",
    "fmkorea.com",
    "m.fmkorea.com",
    "m.ruliweb.com",
    "dealbada.com",
    "www.bbasak.com",
    "clien.net",
    "m.clien.net",
    "www.coolenjoy.net",
    "www.etoland.co.kr",
    "m.etoland.co.kr",
    "dogdrip.net",
    "www.theqoo.net",
    "inven.co.kr",
    "m.inven.co.kr",
    "bobaedream.co.kr",
    "m.bobaedream.co.kr",
    "m.cafe.daum.net",
    "danawa.com",
}
_PERMANENT_CHART_REJECTIONS = frozenset({
    "unverified_option",
    "unconfirmed_shipping",
    "price_manipulation_spike",
    "above_observed_low",
    "extreme_discount_bait",
    "low_review_trust",
    "unavailable_offer",
})
DEALBAGO_EXTRA_PATHS = (
    "/coupang?cat=1016&dc=10",
    "/coupang?cat=1012&dc=20",
    "/coupang?cat=1014&dc=20",
    "/coupang?cat=1013&dc=20",
    "/coupang?cat=1010&dc=20",
    "/coupang?cat=1024&dc=20",
    "/coupang?cat=1029&dc=20",
)
DEALBAGO_CATEGORY_ROUNDS = (
    ("/coupang?cat=1016&dc=10", "/coupang?cat=1012&dc=20", "/coupang?cat=1014&dc=20"),  # 1회차: 가전·식품·생활
    ("/coupang?cat=1013&dc=20", "/coupang?cat=1010&dc=20", "/coupang?cat=1024&dc=20"),  # 2회차: 주방·뷰티·헬스
    ("/coupang?cat=1029&dc=20", "/coupang?cat=1017&dc=20", "/coupang?cat=1018&dc=20"),  # 3회차: 반려·스포츠·자동차
    ("/coupang?cat=1020&dc=20", "/coupang?cat=1021&dc=20", "/coupang?cat=1019&dc=20"),  # 4회차: 완구·문구·도서
)
DEALBAGO_COMM_MAX_AGE_MINUTES = 180
WHATDEAL = "https://whatdeal.kr"
WHATDEAL_RSS_PATH = "/rss.xml"
WHATDEAL_MAX_AGE_MINUTES = 270
_WHATDEAL_ORIGIN_MAP = {
    "fmkorea": "에펨코리아",
    "arca": "아카",
    "ppomppu": "뽐뿌",
    "ruliweb": "루리웹",
    "quasarzone": "퀘이사존",
    "quasarzone_sale": "퀘이사존",
    "eomisae": "어미새",
    "dogdrip": "개드립",
    "dealbada": "딜바다",
    "clien": "클리앙",
    "coolenjoy": "쿨엔조이",
    "etoland": "이토랜드",
}
DEALBAGO_COMM_CATEGORY_PATHS = ("/food", "/digital", "/living", "/beauty", "/baby", "/car")
_DEALBAGO_COMM_ORIGINS = frozenset(set(ORIGINS.keys()) | {"아카라이브"})
LOWCHART_CATEGORY_ROUNDS = (
    ("/c/194176", "/c/115573"),  # 1회차: 식품 · 생활용품
    ("/c/115574", "/c/176422"),  # 2회차: 반려동물 · 뷰티
    ("/c/177195", "/c/184455"),  # 3회차: 문구·오피스 · 홈인테리어
    ("/c/185569", "/c/305698"),  # 4회차: 주방용품 · 건강식품
    ("/c/178155", "/c/317679"),  # 5회차: 가전디지털 · 완구·취미
    ("/c/317677", "/c/183960"),  # 6회차: 도서·음반 · 자동차용품
    ("/c/317678", "/recent-movers"),  # 7회차: 스포츠·레저 · 요즘 인기
    ("/c/221834", "/recent-movers"),  # 8회차: 출산·유아동 · 요즘 인기
)
LOWCHART_CATEGORY_PATHS = tuple(dict.fromkeys(p for grp in LOWCHART_CATEGORY_ROUNDS for p in grp))
LOWCHART_EXTRA_PATHS = ("/below-usual", "/") + LOWCHART_CATEGORY_PATHS


def select_dealbago_rotation_paths(now=None) -> tuple:
    """매 30분 슬롯마다 딜바고 12개 분야 중 3개씩 4회차 순환 선택한다."""
    now_dt = (now or datetime.now(KST)).astimezone(KST) if (now and now.tzinfo) else (now or datetime.now(KST))
    slot_idx = ((now_dt.timetuple().tm_yday * 24 + now_dt.hour) * 2 + (now_dt.minute // 30)) % len(DEALBAGO_CATEGORY_ROUNDS)
    return DEALBAGO_CATEGORY_ROUNDS[slot_idx]


def select_dealbago_comm_rotation_paths(now=None) -> tuple:
    """매 30분 슬롯마다 딜바고 커뮤니티 보조 카테고리 1개를 순환 선택한다."""
    now_dt = (now or datetime.now(KST)).astimezone(KST) if (now and now.tzinfo) else (now or datetime.now(KST))
    slot_idx = ((now_dt.timetuple().tm_yday * 24 + now_dt.hour) * 2 + (now_dt.minute // 30)) % len(DEALBAGO_COMM_CATEGORY_PATHS)
    return (DEALBAGO_COMM_CATEGORY_PATHS[slot_idx],)


def select_lowchart_rotation_paths(now=None) -> tuple:
    """매 실행마다 8개 분야 중 2개씩 4회차 순환 선택해 /below-usual·/ 와 함께 반환한다."""
    now_dt = (now or datetime.now(KST)).astimezone(KST) if (now and now.tzinfo) else (now or datetime.now(KST))
    slot_idx = ((now_dt.timetuple().tm_yday * 24 + now_dt.hour) * 2 + (now_dt.minute // 30)) % len(LOWCHART_CATEGORY_ROUNDS)
    return ("/below-usual", "/") + LOWCHART_CATEGORY_ROUNDS[slot_idx]


def select_geniealert_rotation_paths(now=None) -> tuple:
    """매 30분 슬롯마다 지니알림 주요 /price/<cat> 3개씩 순환 선택한다(robots.txt 허용 경로만)."""
    now_dt = (now or datetime.now(KST)).astimezone(KST) if (now and now.tzinfo) else (now or datetime.now(KST))
    slot_idx = ((now_dt.timetuple().tm_yday * 24 + now_dt.hour) * 2 + (now_dt.minute // 30)) % len(GENIEALERT_CATEGORY_ROUNDS)
    return GENIEALERT_CATEGORY_ROUNDS[slot_idx]


def _is_allowed_geniealert_path(path: str) -> bool:
    """지니알림 robots.txt 금지 경로(/cron/, /api/, /appapi/, /push/, /go/, /goods/go/)를 엄격 차단한다."""
    p = str(path or "").strip()
    if not p.startswith("/") or any(p.startswith(pfx) for pfx in GENIEALERT_DISALLOWED_PREFIXES):
        return False
    return bool(
        p == "/"
        or p == "/price"
        or re.fullmatch(r"/price/[a-z0-9-]+", p)
        or re.fullmatch(r"/goods/detail/\d+", p)
    )
_JIRUM_STATIC_PROMPT_RE = re.compile(r"(?:혹시\s*)?판매가\s*종료된\s*상품인가요\s*\??\s*(?:제보하기)?")
_JIRUM_NEGATIVE_WARNING_RE = re.compile(
    r"품절|판매\s*종료|종료(?:되었|됐)|종료\s*언급|가격\s*변동\s*언급|"
    r"(?:가격|판매가|금액)\s*[이가은는]?\s*(?:다시\s*)?(?:올랐|올라갔|오름|인상|원복|복귀|비싸요)|"
    r"싼\s*건\s*아니|역대가\s*아님|핫딜\s*아님"
)
_JIRUM_STOCK_NEGATED_RE = re.compile(
    r"품절\s*(?:이\s*)?(?:아님|아니\S*|안\s*(?:됨|됐|되)\S*|전\b|임박|예정|"
    r"될\s*듯|풀렸\S*|풀림|해제)|"
    r"(?:다른|타)\s*(?:옵션|상품)(?:은|는|만|이|가)?\s*(?:(?:이미|현재|지금|방금|모두|다)\s*)?품절"
)
_JIRUM_PRICE_NEGATED_RE = re.compile(
    r"(?:가격|판매가|금액)\s*[이가은는]?\s*(?:다시\s*)?(?:올랐|올라갔|인상|원복|복귀)\S*\s*"
    r"(?:게\s*)?(?:아님|아니\S*|없음)"
)


def _merge_interleaved_rows(primary_rows: list, extra_buckets: list, head_count: int = 2) -> list:
    """기본 목록 상위 건을 우선 배치하고 추가 카테고리/목록을 중복 없이 순환 병합한다."""
    merged = {}
    for row in primary_rows[:head_count]:
        merged.setdefault(row["id"], row)
    queues = [list(bucket) for bucket in extra_buckets if bucket]
    if len(primary_rows) > head_count:
        queues.append(list(primary_rows[head_count:]))
    while queues:
        next_queues = []
        for q in queues:
            while q:
                row = q.pop(0)
                if row["id"] not in merged:
                    merged[row["id"]] = row
                    break
            if q:
                next_queues.append(q)
        queues = next_queues
    return list(merged.values())


_JIRUM_NONCONTENT = {"header", "nav", "footer", "aside", "script", "style", "template"}
_JIRUM_BLOCKS = {"p", "li", "div", "section", "article", "main", "blockquote", "td", "dd", "h1", "h2", "h3", "h4"}
_JIRUM_RECOMMENDATION_CTA = r"[\s!›»>]*(?:(?:더|전체)\s*보기[\s!›»>]*)?"
_JIRUM_RECOMMENDATION_TITLE = re.compile(r"(?:(?:비슷한|관련|인기(?:\s*있는|가\s*있는)?|추천)\s*(?:상품|핫딜|딜)|함께\s*본\s*상품)" + _JIRUM_RECOMMENDATION_CTA + "$")
_JIRUM_RECOMMENDATION_HEADER_TAIL = re.compile(_JIRUM_RECOMMENDATION_CTA)
_JIRUM_CARD_CLASS = {"grid", "cards", "card-grid", "card-list", "deal-card"}
_JIRUM_RECOMMENDATION_ATTRIBUTE = re.compile(r"(?:^|[-_\s])(?:similar|related|recommended|recommendations?|popular)(?:$|[-_\s])", re.I)


def _jirum_heading_level(tag):
    if tag.name in {"h1", "h2", "h3", "h4", "h5", "h6"}:
        return int(tag.name[1])
    aria_level = str(tag.get("aria-level") or "")
    return int(aria_level) if aria_level in {"1", "2", "3", "4", "5", "6"} else 2


def _jirum_is_card_heading(heading, container):
    for parent in heading.parents:
        if parent is container:
            break
        if (parent.name in {"article", "li"} or parent.has_attr("data-deal-card")
                or _JIRUM_CARD_CLASS.intersection(parent.get("class", []))):
            return True
    return False


def _jirum_product_card_link(heading, container):
    """Find a wrapping local Jirum detail link, never a generic flex box."""
    for parent in heading.parents:
        if parent is container:
            break
        if parent.name == "a":
            href = str(parent.get("href") or "").strip()
            return parent if re.fullmatch(r"/(?:products|hotdeal)/[0-9]+/?", href) else None
    return None


def _has_jirum_negative_warning(soup) -> bool:
    """Check detail/feedback, including section-based pages; never join adjacent comments."""
    root = soup.select_one("main") or soup.select_one("body") or soup
    ignored = {id(tag) for tag in root.find_all(_JIRUM_NONCONTENT)}
    core_selector = "h1, .main-detail, .product-detail, .feedback, .comments, [data-product-detail], [data-comment-list]"
    for tag in root.find_all(["section", "div", "article"]):
        attrs = " ".join([str(tag.get("id") or ""), *tag.get("class", []), str(tag.get("data-section") or "")])
        if _JIRUM_RECOMMENDATION_ATTRIBUTE.search(attrs) and not tag.select_one(core_selector):
            ignored.add(id(tag))

    # Skip only sections led by their recommendation title. A heading row can
    # contain its own CTA; lower-ranked headings inside cards do not end the list.
    # Other headings or explicit feedback mark a boundary, even if it is shared.
    headings = root.select("h2, h3, h4, [role=heading], .title, .section-title, [data-section-title]")
    for heading in headings:
        title = re.sub(r"\s+", " ", heading.get_text().strip())
        if not title or len(title) > 80 or not _JIRUM_RECOMMENDATION_TITLE.search(title):
            continue
        for container in heading.parents:
            if container is root or container.name in {"body", "html", "main"}:
                break
            if container.name not in {"section", "div", "article", "aside"}:
                continue
            content = re.sub(r"\s+", " ", container.get_text().strip())
            if container.select_one(core_selector) or not content.startswith(title):
                break
            if _JIRUM_RECOMMENDATION_HEADER_TAIL.fullmatch(content[len(title):]):
                continue
            linked_cards = set()
            for node in container.select("h2, h3, h4, h5, h6, [role=heading]"):
                if (node is heading or any(parent is heading for parent in node.parents)
                        or any(parent is node for parent in heading.parents)):
                    continue
                if _jirum_heading_level(node) <= _jirum_heading_level(heading):
                    break
                if _jirum_is_card_heading(node, container):
                    continue
                card = _jirum_product_card_link(node, container)
                if card is None:
                    break
                linked_cards.add(id(card))
            else:
                # A product link identifies the card, not the entire surrounding block.
                # An unmarked real warning next to that card still needs to be read.
                ignored.update(linked_cards or {id(container)})
            break

    # Collect text within the same nearest block. Inline bold/span markup
    # doesn't fragment a warning, but a separate paragraph/comment does.
    prev = None
    block = []
    def is_warning(parts):
        line = _JIRUM_STATIC_PROMPT_RE.sub(" ", re.sub(r"\s+", " ", "".join(parts)))
        line = _JIRUM_STOCK_NEGATED_RE.sub(" ", line)
        line = _JIRUM_PRICE_NEGATED_RE.sub(" ", line)
        return bool(_JIRUM_NEGATIVE_WARNING_RE.search(line))

    for node in root.find_all(string=True):
        if not isinstance(node, str) or not node:
            continue
        if not getattr(node, "parent", None) or isinstance(node, Comment):
            continue
        parents = list(node.parents)
        if any(id(tag) in ignored or tag.name in _JIRUM_NONCONTENT for tag in parents):
            continue
        owner = next((tag for tag in parents if tag.name in _JIRUM_BLOCKS), node.parent)
        if owner is not prev:
            if block and is_warning(block):
                return True
            block = []
            prev = owner
        block.append(str(node))
    return bool(block) and is_warning(block)


def _collect_candidate_rows(source: str, card_list, path_pat: str, require_coupang: bool = False) -> list:
    rows = {}
    for card in card_list:
        href = card.get("href", "")
        match = re.fullmatch(path_pat, href)
        label = card.get_text(" ", strip=True)
        if not match or "판매종료" in label:
            continue
        if require_coupang and "쿠팡" not in label:
            continue
        if source == "jirum":
            parts = [part.strip() for part in label.split("·")]
            if len(parts) < 3:
                continue
            origin = re.sub(r"\s*외\s*\d+\s*곳$", "", parts[-2]).strip()
            if origin not in ORIGINS:
                continue
            deal_id = f"jirum_{match[1]}"
        else:
            price = re.search(r"(\d[\d,]*)원\s*▼", label)
            if not price:
                continue
            origin = "딜바고"
            price_num = price[1].replace(",", "")
            if match.lastindex and match.lastindex >= 2 and match[2]:
                deal_id = f"dealbago_{match[1]}_{match[2]}_{price_num}"
            else:
                deal_id = f"dealbago_{match[1]}_{price_num}"
        if deal_id not in rows:
            rows[deal_id] = {
                "id": deal_id,
                "title": label,
                "origin": origin,
                "link": (JIRUM if source == "jirum" else DEALBAGO) + href,
            }
    return list(rows.values())


def list_candidates(source, fetch, *, extra_paths=None):
    if source == "jirum":
        url, selector, path = (
            JIRUM + "/curation/coupang",
            'a[data-product-id], a[href^="/hotdeal/"]',
            r"/(?:products|hotdeal)/(\d+)",
        )
    else:
        url, selector, path = (
            DEALBAGO + "/coupang?dc=20",
            'a[href^="/coupang/"]',
            r"/coupang/(\d+)(?:\?opt=(\d+))?",
        )
    soup = BeautifulSoup(fetch(url), "html.parser")
    cards = soup.select(selector)
    if not cards:
        raise ValueError("상품 목록 형식을 확인할 수 없음")

    primary_rows = _collect_candidate_rows(source, cards, path, require_coupang=False)
    if source == "jirum":
        rows = {row["id"]: row for row in primary_rows}
        for extra_path in ("/trending/hot", "/search?q=%EC%BF%A0%ED%8C%A1"):
            try:
                extra_soup = BeautifulSoup(fetch(JIRUM + extra_path), "html.parser")
                for row in _collect_candidate_rows(source, extra_soup.select(selector), path, require_coupang=True):
                    rows.setdefault(row["id"], row)
            except Exception:
                pass
        return list(rows.values())

    extra_buckets = []
    paths_to_fetch = DEALBAGO_EXTRA_PATHS if extra_paths is None else tuple(extra_paths)
    for extra_path in paths_to_fetch:
        try:
            cat_soup = BeautifulSoup(fetch(DEALBAGO + extra_path), "html.parser")
            cat_rows = _collect_candidate_rows(source, cat_soup.select(selector), path, require_coupang=False)
            if cat_rows:
                extra_buckets.append(cat_rows)
        except Exception:
            pass
    return _merge_interleaved_rows(primary_rows, extra_buckets, head_count=2)


def _records(soup):
    records = {}
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            obj = json.loads(script.get_text())
        except ValueError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("@type"), str):
            records[obj["@type"]] = obj
    return records


def _price(product):
    offer = product.get("offers") or {}
    if not isinstance(offer, dict) or offer.get("priceCurrency") != "KRW" or offer.get("availability") != "https://schema.org/InStock":
        return 0
    value = str(offer.get("price", ""))
    return int(value) if value.isdigit() else 0


def _http_status(exc):
    return getattr(getattr(exc, "response", None), "status_code", None)


def _build_api_search_keyword(title: str) -> str:
    """모델 번호가 있는 가전·의류는 긴 상품 설명보다 모델명으로 검색해야 정확하다."""
    t = str(title or "").strip()
    if not t:
        return ""
    model = re.search(r"\b([A-Za-z]{2,}[A-Za-z-]*\d{3,}[A-Za-z0-9]*)", t)
    return f"{t.split()[0]} {model[1]}" if model else " ".join(t.split(",")[0].split()[:6])


def verify_live_offer_via_search(pid, iid, vid, expected_price, title, search) -> dict:
    """쿠팡 파트너스 검색 API로 동일 옵션(pid, iid, vid) 실시간 가격과 배송을 검증한다."""
    pid_s, iid_s, vid_s = str(pid or "").strip(), str(iid or "").strip(), str(vid or "").strip()
    if not (pid_s.isdigit() and iid_s.isdigit() and vid_s.isdigit()):
        return {"ok": False, "skip_reason": "unverified_option"}
    if not isinstance(expected_price, int) or isinstance(expected_price, bool) or expected_price < 1000:
        return {"ok": False, "skip_reason": "unavailable_offer"}
    keyword = _build_api_search_keyword(title)
    if not keyword:
        return {"ok": False, "skip_reason": "unverified_option"}
    try:
        result = search(keyword, limit=10)
    except (RuntimeError, OSError):
        return {"ok": False, "transient_error": True, "error_reason": "partner_search_error"}
    if not isinstance(result, dict) or str(result.get("rCode")) != "0":
        return {"ok": False, "transient_error": True, "error_reason": "partner_search_error"}
    for item in (result.get("data") or {}).get("productData", []):
        if not isinstance(item, dict):
            continue
        url = urlsplit(item.get("productUrl") or "")
        query = parse_qs(url.query)
        if (url.scheme, url.hostname, url.path) != ("https", "link.coupang.com", "/re/AFFSDP"):
            continue
        if (
            str(item.get("productId")),
            query.get("pageKey"),
            query.get("itemId"),
            query.get("vendorItemId"),
        ) != (pid_s, [pid_s], [iid_s], [vid_s]):
            continue
        if item.get("productPrice") != expected_price:
            return {
                "ok": False,
                "skip_reason": "confirmed_price_mismatch",
                "observed_price": item.get("productPrice"),
            }
        if item.get("isFreeShipping") is not True and item.get("isRocket") is not True:
            return {"ok": False, "skip_reason": "unconfirmed_shipping"}
        if is_rocket_fresh_api_row(item, str(item.get("productName") or title or "")):
            ship = "로켓프레시"
        elif item.get("isFreeShipping") is not True:
            ship = "와우회원 무료배송"
        else:
            ship = "무료배송"
        return {
            "ok": True,
            "shipping": ship,
            "live_price": expected_price,
            "is_rocket": item.get("isRocket") is True,
        }
    return {"ok": False, "skip_reason": "unverified_option"}


_API_RESCUE_SKIP_REASONS = frozenset({
    "stale_quote",
    "lowchart_missing",
    "unverified_current_offer",
    "unknown_quote_time",
    "lowchart_blocked",
})
_DEFINITIVE_ORACLE_REJECTIONS = frozenset({
    "price_manipulation_spike",
    "above_observed_low",
    "extreme_discount_bait",
    "low_review_trust",
    "unavailable_offer",
})


def _should_attempt_api_rescue(primary: Any) -> bool:
    if not isinstance(primary, dict) or primary.get("coupang_url"):
        return False
    return bool(
        primary.get("needs_shipping_verification") is True
        or primary.get("skip_reason") in _API_RESCUE_SKIP_REASONS
    )


def _select_unambiguous_dealbago_offer_without_opt(soup, raw_text: str, page_pid: str, offers: list) -> Optional[dict]:
    """?opt= 없는 딜바고 상품 페이지에서 단일·비모호 옵션일 때만 Offer를 반환한다."""
    dict_offers = [o for o in offers if isinstance(o, dict)]
    if not dict_offers:
        return None
    flight = _decode_next_flight_text(raw_text)
    db_pid, _db_iid, db_vid, opt_conflict = _extract_dealbago_option_ids(soup, flight, page_pid)
    if opt_conflict:
        return None
    offer_vids = set()
    for off in dict_offers:
        o_url = urlsplit(str(off.get("url") or ""))
        o_qs = parse_qs(o_url.query, keep_blank_values=True)
        o_vid = (o_qs.get("vendorItemId") or o_qs.get("opt") or [""])[0].strip()
        if o_vid.isdigit():
            offer_vids.add(o_vid)
    if len(offer_vids) >= 2:
        return None
    if len(dict_offers) == 1:
        only = dict_offers[0]
        if offer_vids:
            only_vid = next(iter(offer_vids))
            if db_pid == page_pid and db_vid.isdigit() and db_vid != only_vid:
                return None
        return only
    if len(offer_vids) == 1:
        only_vid = next(iter(offer_vids))
        if db_pid == page_pid and db_vid.isdigit() and db_vid != only_vid:
            return None
        matched = [
            o for o in dict_offers
            if (parse_qs(urlsplit(str(o.get("url") or "")).query).get("vendorItemId")
                or parse_qs(urlsplit(str(o.get("url") or "")).query).get("opt")
                or [""])[0].strip() == only_vid
        ]
        if len(matched) == 1:
            return matched[0]
    if db_pid == page_pid and db_vid.isdigit():
        selected = dealbago_option_offer(soup, raw_text, f"{DEALBAGO}/coupang/{page_pid}?opt={db_vid}", f"pid:{page_pid}:vid:{db_vid}")
        if selected:
            return selected
    return None


def parse_candidate(
    url,
    fetch,
    clean_url,
    now=None,
    *,
    allow_coupon_rescue=False,
    live_price_search=None,
    pre_search_filter=None,
    skip_lowchart=False,
    skip_geniealert=False,
    skip_dealbago=False,
    local_baseline_lookup=None,
):
    now = now or datetime.now(KST)
    try:
        raw_page = fetch(url)
    except Exception as exc:
        if _http_status(exc) in (404, 410):
            return {"skip_reason": "unavailable_offer"}
        raise
    soup = BeautifulSoup(raw_page, "html.parser")
    records = _records(soup)
    product = records.get("Product")
    if not product:
        return {"transient_error": True, "error_reason": "unknown_product_page"}
    is_dealbago = url.startswith(DEALBAGO + "/")
    page_vendor = parse_qs(urlsplit(url).query).get("opt", [])
    if is_dealbago and isinstance(product.get("offers"), list):
        page_pid = urlsplit(url).path.split("/")[-1]
        raw_text = _raw_to_text(raw_page)
        if len(page_vendor) == 1:
            selected = dealbago_option_offer(soup, raw_text, url, f"pid:{page_pid}:vid:{page_vendor[0]}")
        elif len(page_vendor) == 0:
            selected = _select_unambiguous_dealbago_offer_without_opt(soup, raw_text, page_pid, product["offers"])
        else:
            selected = None
        if not selected:
            return {"skip_reason": "unverified_option"}
        price = _price({"offers": selected})
    else:
        price = _price(product)
    if price < 1000:
        return {"skip_reason": "unavailable_offer"}
    coupon_rescue_ok = False
    if url.startswith(JIRUM + "/"):
        page = records.get("ItemPage", {})
        original = urlsplit(page.get("isBasedOn", ""))
        if original.hostname not in _ORIGIN_ALLOWED_HOSTS:
            return {"skip_reason": "unverified_source"}
        if original.hostname == "cafe.naver.com" and "/cafes/29434212/articles/" not in original.path:
            return {"skip_reason": "unverified_source"}
        try:
            age = now - datetime.fromisoformat(page.get("datePublished", ""))
        except (TypeError, ValueError):
            return {"skip_reason": "unknown_date"}
        if not timedelta(minutes=-5) <= age <= timedelta(minutes=JIRUM_MAX_AGE_MINUTES):
            return {"skip_reason": "expired"}
        if (product["offers"].get("seller") or {}).get("name") != "쿠팡":
            return {"skip_reason": "unverified_source"}
        if _has_jirum_negative_warning(soup):
            return {"skip_reason": "unavailable_offer"}
        coupon_rescue_ok = bool(
            allow_coupon_rescue
            and (timedelta(minutes=-5) <= age <= timedelta(minutes=JIRUM_MAX_AGE_MINUTES))
        )
        buy_label = "구매하러 가기"
    else:
        buy_label = "쿠팡에서 구매하기"
    coupang_hosts = {"link.coupang.com", "coupa.ng", "www.coupang.com", "m.coupang.com", "coupang.com"}
    buy = next((a["href"] for a in soup.select("a[href]") if a.get_text(" ", strip=True) == buy_label), "")
    if not buy:
        for a in soup.select("a[href]"):
            cand_href = str(a.get("href") or "").strip()
            p_cand = urlsplit(cand_href)
            if p_cand.scheme != "https":
                continue
            if p_cand.hostname == "click.linkprice.com":
                tu_cand = parse_qs(p_cand.query).get("tu", [""])[0]
                if (urlsplit(tu_cand).hostname or "") in coupang_hosts:
                    buy = cand_href
                    break
            elif p_cand.hostname in coupang_hosts:
                buy = cand_href
                break
    parsed = urlsplit(buy)
    if parsed.scheme == "https" and parsed.hostname == "click.linkprice.com":
        tu = parse_qs(parsed.query).get("tu", [""])[0]
        if tu:
            buy = tu
            parsed = urlsplit(buy)
    if parsed.scheme != "https" or parsed.hostname not in coupang_hosts:
        return {"skip_reason": "no_link"}
    if parsed.hostname == "link.coupang.com" and parsed.path == "/re/AFFSDP":
        query = parse_qs(parsed.query)
        pid = query.get("pageKey", [""])[0]
    else:
        canonical, pid = clean_url(buy)
        if parsed.hostname in {"link.coupang.com", "coupa.ng"} and canonical == buy and not pid:
            return {"transient_error": True, "error_reason": "shortlink_resolve_failed"}
        query = parse_qs(urlsplit(canonical).query)
    iid = query.get("itemId", [""])[0]
    vid = query.get("vendorItemId", [""])[0]
    if not pid.isdigit() or not iid.isdigit():
        return {"skip_reason": "unverified_option"}
    if not vid.isdigit():
        return {"skip_reason": "source_vendor_missing"}
    if url.startswith(DEALBAGO + "/") and urlsplit(url).path != f"/coupang/{pid}":
        return {"skip_reason": "unverified_option"}
    if is_dealbago and page_vendor and page_vendor != [vid]:
        return {"skip_reason": "unverified_option"}
    primary = _chart_detail_with_fallback(
        pid,
        iid,
        vid,
        price,
        fetch,
        now,
        strict_automated=is_dealbago,
        min_reviews=DEALBAGO_MIN_REVIEWS if is_dealbago else 50,
        min_rating=DEALBAGO_MIN_RATING if is_dealbago else 4.3,
        prefetched_dealbago_raw=raw_page if is_dealbago else None,
        allow_coupon_below_observed=coupon_rescue_ok,
        discovery_quote=True,
        skip_lowchart=skip_lowchart,
        skip_geniealert=skip_geniealert,
        skip_dealbago=skip_dealbago,
        local_baseline_lookup=local_baseline_lookup,
    )
    if (
        isinstance(primary, dict)
        and not primary.get("coupang_url")
        and url.startswith((JIRUM + "/", DEALBAGO + "/"))
        and live_price_search is not None
        and _should_attempt_api_rescue(primary)
    ):
        baseline_detail = _chart_detail_with_fallback(
            pid,
            iid,
            vid,
            price,
            fetch,
            now,
            strict_automated=is_dealbago,
            api_verified_price=True,
            min_reviews=DEALBAGO_MIN_REVIEWS if is_dealbago else 50,
            min_rating=DEALBAGO_MIN_RATING if is_dealbago else 4.3,
            prefetched_dealbago_raw=raw_page if is_dealbago else None,
            skip_lowchart=skip_lowchart,
            skip_geniealert=skip_geniealert,
            skip_dealbago=skip_dealbago,
            local_baseline_lookup=local_baseline_lookup,
        )
        if isinstance(baseline_detail, dict) and baseline_detail.get("coupang_url"):
            comp_p = int(baseline_detail.get("comparison_price") or 0)
            drop_pct = ((comp_p - price) * 100 // comp_p) if comp_p > price >= 1000 else 0
            save_won = comp_p - price if comp_p > price else 0
            if drop_pct >= 10 and save_won >= 1000:
                if pre_search_filter is None or pre_search_filter(baseline_detail):
                    api_chk = verify_live_offer_via_search(
                        pid, iid, vid, price, baseline_detail.get("extracted_title") or "", live_price_search
                    )
                    if api_chk.get("ok"):
                        baseline_detail["extracted_shipping"] = api_chk["shipping"]
                        baseline_detail["live_price_source"] = "coupang_api"
                        return baseline_detail
                    if api_chk.get("skip_reason") == "confirmed_price_mismatch":
                        return {
                            "skip_reason": "confirmed_price_mismatch",
                            "price_check": {
                                "option": f"{pid}-{iid}",
                                "reported": price,
                                "observed": api_chk.get("observed_price"),
                                "other_reasons": ["api_verified_mismatch"],
                            },
                        }
    return primary


def _extract_lowchart_cards(soup) -> list:
    cards = soup.select(".rc-card a.rc-card-meta-link")
    rows = {}
    for card in cards:
        path = card.get("href", "")
        vid = card.get("data-lc-vendor-item-id", "")
        price_el = card.select_one(".d-cp-price")
        title_el = card.parent.select_one("a[data-lc-cta-name=card_title]")
        if not re.fullmatch(r"/\d+-\d+", path) or not vid.isdigit() or not price_el or not title_el:
            continue
        amount = re.fullmatch(r"(\d[\d,]*)\s*원", price_el.get_text(" ", strip=True))
        if not amount:
            continue
        price = int(amount[1].replace(",", ""))
        key = f"lowchart_{path[1:]}_{vid}_{price}"
        rows[key] = {
            "id": key,
            "link": LOWCHART + path,
            "title": title_el.get_text(" ", strip=True),
            "vendor_item_id": vid,
            "listed_price": price,
        }
    return list(rows.values())


def list_price_drops(fetch, *, extra_paths=None):
    soup = BeautifulSoup(fetch(LOWCHART + "/price-drops"), "html.parser")
    if not soup.select(".rc-card a.rc-card-meta-link"):
        raise ValueError("로우차트 급락 목록 형식을 확인할 수 없음")
    primary_rows = _extract_lowchart_cards(soup)
    seen_offer_keys = {
        f"{urlsplit(r['link']).path[1:]}_{r['vendor_item_id']}" for r in primary_rows
    }
    extra_buckets = []
    paths_to_fetch = LOWCHART_EXTRA_PATHS if extra_paths is None else tuple(extra_paths)
    for extra_path in paths_to_fetch:
        try:
            extra_soup = BeautifulSoup(fetch(LOWCHART + extra_path), "html.parser")
            extra_rows = _extract_lowchart_cards(extra_soup)
            if extra_rows:
                deduped = []
                for r in extra_rows:
                    okey = f"{urlsplit(r['link']).path[1:]}_{r['vendor_item_id']}"
                    if okey in seen_offer_keys:
                        continue
                    seen_offer_keys.add(okey)
                    deduped.append(r)
                if deduped:
                    extra_buckets.append(deduped)
        except Exception:
            pass
    return _merge_interleaved_rows(primary_rows, extra_buckets, head_count=2)


def _parse_won_prop(raw) -> int:
    m = re.fullmatch(r"(\d+|\d{1,3}(?:,\d{3})+)\s*원", str(raw or "").strip())
    return int(m[1].replace(",", "")) if m else 0


def lookup_chart_baseline(
    pid,
    iid,
    vid,
    price,
    fetch,
    now=None,
    *,
    skip_lowchart=False,
    skip_geniealert=False,
    skip_dealbago=False,
    local_baseline_lookup=None,
):
    """커뮤니티 0% 상품의 로우차트 3주(폴백: 딜바고 30일·지니알림 장기·로컬 DB) 평균·최저가 기준을 조회한다(쿠팡 검색 API 미사용)."""
    pid_s = str(pid or "").strip()
    iid_s = str(iid or "").strip()
    vid_s = str(vid or "").strip()
    if not pid_s.isdigit() or not iid_s.isdigit() or not isinstance(price, int) or price < 1000:
        return {"skip_reason": "unverified_option"}
    return _chart_detail_with_fallback(
        pid_s,
        iid_s,
        vid_s,
        price,
        fetch,
        now or datetime.now(KST),
        strict_automated=False,
        skip_lowchart=skip_lowchart,
        skip_geniealert=skip_geniealert,
        skip_dealbago=skip_dealbago,
        local_baseline_lookup=local_baseline_lookup,
    )


def lookup_api_verified_chart_baseline(
    pid,
    iid,
    vid,
    api_price,
    fetch,
    now=None,
    *,
    min_reviews=50,
    min_rating=4.3,
    near_low_pct=103,
    skip_lowchart=False,
    skip_geniealert=False,
    skip_dealbago=False,
    local_baseline_lookup=None,
):
    """쿠팡 파트너스 공식 API로 실시간 확인된 가격에 대해 로우차트 3주(폴백: 딜바고 30일·지니알림 장기·로컬 DB) 기준선을 조회한다."""
    pid_s = str(pid or "").strip()
    iid_s = str(iid or "").strip()
    vid_s = str(vid or "").strip()
    if not pid_s.isdigit() or not iid_s.isdigit() or not isinstance(api_price, int) or api_price < 1000:
        return {"skip_reason": "unverified_option"}
    return _chart_detail_with_fallback(
        pid_s,
        iid_s,
        vid_s,
        api_price,
        fetch,
        now or datetime.now(KST),
        strict_automated=True,
        api_verified_price=True,
        min_reviews=min_reviews,
        min_rating=min_rating,
        near_low_pct=near_low_pct,
        skip_lowchart=skip_lowchart,
        skip_geniealert=skip_geniealert,
        skip_dealbago=skip_dealbago,
        local_baseline_lookup=local_baseline_lookup,
    )


def parse_price_drop(row, fetch, search, now=None, *, pre_search_filter=None):
    pid, iid = urlsplit(row["link"]).path[1:].split("-")
    vid, price = row["vendor_item_id"], row["listed_price"]
    now_dt = now or datetime.now(KST)
    detail = _chart_detail(
        pid,
        iid,
        vid,
        price,
        fetch,
        now_dt,
        strict_automated=True,
        min_reviews=LOWCHART_MIN_REVIEWS,
        min_rating=LOWCHART_MIN_RATING,
    )
    if not detail.get("coupang_url"):
        if detail.get("skip_reason") != "stale_quote":
            return detail
        # 오래된 로우차트 관측가도 스파이크·리뷰·최저가 근접·15일 이내 기준선을 충족하면
        # 아래 쿠팡 검색 API 실시간 가격·배송 검증을 거쳐 안전하게 복구한다.
        detail = _chart_detail(
            pid,
            iid,
            vid,
            price,
            fetch,
            now_dt,
            strict_automated=True,
            api_verified_price=True,
            min_reviews=LOWCHART_MIN_REVIEWS,
            min_rating=LOWCHART_MIN_RATING,
            require_listed_price_match=True,
        )
        if not detail.get("coupang_url"):
            return detail
    if pre_search_filter is not None and not pre_search_filter(detail):
        return {"skip_reason": "low_discount"}
    api_chk = verify_live_offer_via_search(pid, iid, vid, price, detail["extracted_title"], search)
    if not api_chk.get("ok"):
        if api_chk.get("transient_error"):
            return {"transient_error": True, "error_reason": api_chk.get("error_reason", "partner_search_error")}
        if api_chk.get("skip_reason") == "confirmed_price_mismatch":
            return {"skip_reason": "unconfirmed_price"}
        return {"skip_reason": api_chk.get("skip_reason") or "unverified_option"}
    detail["extracted_shipping"] = api_chk["shipping"]
    detail["live_price_source"] = "coupang_api"
    return detail


def _lowchart_selected_record(soup, pid, iid, chart_vid):
    """Use only Lowchart's selected product state, never positional matches in its recommendations."""
    records = []
    found = False
    for script in soup.find_all("script", src=False):
        body = script.get_text()
        # Astro's inline assignment is followed by JavaScript; decode only its JSON value.
        for assignment in re.finditer(r"(?:^|[\r\n;])\s*window\.__LC_PRODUCT__\s*=\s*", body):
            found = True
            try:
                record, _ = json.JSONDecoder().raw_decode(body, assignment.end())
            except ValueError:
                return None
            ids = (str(record.get(k) or "") for k in ("product_id", "item_id", "vendor_item_id")) if isinstance(record, dict) else ()
            if tuple(ids) != (pid, iid, chart_vid):
                return None
            if "_id" in record and str(record["_id"]) != f"{pid}-{iid}":
                return None
            records.append(record)
    return records[0] if found and len(records) == 1 else None


def _lowchart_observed_at(record):
    raw = (record or {}).get("modified_at")
    if not isinstance(raw, str) or not re.fullmatch(
        r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)?", raw
    ):
        return None
    try:
        observed_at = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    # Lowchart's primary state publishes offset-less UTC (its existing convention).
    return observed_at if observed_at.tzinfo else observed_at.replace(tzinfo=timezone.utc)


_LOWCHART_SOLD_OUT = {"OutOfStock", "SoldOut", "Discontinued"}


def _lowchart_stale_offer_is_coherent(record, offer, availability):
    """Only a complete (but old) observation may yield to Dealbago."""
    if not isinstance(offer, dict) or type(record.get("out_of_stock")) is not bool:
        return False
    out_of_stock = record["out_of_stock"]
    raw_availability = offer.get("availability")
    if out_of_stock:
        if availability not in _LOWCHART_SOLD_OUT or raw_availability != f"https://schema.org/{availability}":
            return False
    elif raw_availability != "https://schema.org/InStock":
        return False

    record_price, offer_price = record.get("price"), offer.get("price")
    if record_price is None and offer_price is None:
        # A consistently sold-out offer may have no quote in either source.
        return out_of_stock and offer.get("priceCurrency") in (None, "KRW")
    if offer.get("priceCurrency") != "KRW" or type(record_price) is not int or record_price < 1000:
        return False
    if type(offer_price) is int:
        return offer_price == record_price
    return (isinstance(offer_price, str) and re.fullmatch(r"[0-9]+", offer_price) is not None
            and offer_price.lstrip("0") == str(record_price))


def _chart_detail(
    pid,
    iid,
    vid,
    price,
    fetch,
    now,
    strict_automated=False,
    api_verified_price=False,
    min_reviews=50,
    min_rating=4.3,
    allow_coupon_below_observed=False,
    discovery_quote=False,
    require_listed_price_match=False,
    near_low_pct=103,
):
    if not isinstance(price, int) or price < 1000:
        return {"skip_reason": "unavailable_offer"}
    chart_url = f"{LOWCHART}/{pid}-{iid}"
    try:
        raw_chart = fetch(chart_url)
    except Exception as exc:
        if _http_status(exc) in (404, 410):
            return {"skip_reason": "lowchart_missing" if discovery_quote else "no_baseline_yet"}
        raise
    chart = BeautifulSoup(raw_chart, "html.parser")
    observed = _records(chart).get("Product", {})
    if not observed:
        # A 200 response with no recognizable structured offer could be an
        # error/interstitial; only explicit 404/410 proves nonexistence.
        return {"skip_reason": "unverified_current_offer" if discovery_quote else "no_baseline_yet"}
    if observed.get("sku") != f"{pid}-{iid}":
        return {"skip_reason": "unverified_option"}
    # The live detail CTA carries the option identity. Ignore recommendation CTAs.
    expected_sku = f"{pid}-{iid}"
    ctas = {
        str(a.get("data-lc-vendor-item-id") or "").strip()
        for a in chart.select("a[data-lc-vendor-item-id]")
        if a.get_text(" ", strip=True) == "쿠팡에서 보기"
        and a.get("data-lc-product-id") in (None, expected_sku)
        and a.get("data-lc-item-id") in (None, iid)
    }
    chart_vid = next(iter(ctas)) if len(ctas) == 1 else ""
    seller_matches = chart_vid.isdigit() and (not vid or chart_vid == vid)
    record = _lowchart_selected_record(chart, pid, iid, chart_vid) if seller_matches else None
    observed_at = _lowchart_observed_at(record)
    quote_age = now.astimezone(timezone.utc) - observed_at.astimezone(timezone.utc) if observed_at else None
    # Existing non-Jirum callers still accept day-level provenance when acting on
    # their separately validated offer; the stricter publication gate is Jirum only.
    offer = observed.get("offers")
    availability = str(offer.get("availability") or "").rsplit("/", 1)[-1] if isinstance(offer, dict) else ""
    record_price = record.get("price") if record is not None else None
    current_exact = (
        discovery_quote and not api_verified_price and bool(vid) and seller_matches
        and quote_age is not None and timedelta(0) <= quote_age <= timedelta(minutes=LOWCHART_MAX_STALE_MINUTES)
    )
    if discovery_quote and not current_exact:
        if not seller_matches:
            return {"skip_reason": "unverified_option"}
        # Without Jirum's vendor id this page cannot establish a match to the reported offer.
        if not vid:
            return {"skip_reason": "source_vendor_missing"}
        if quote_age is None or quote_age < timedelta(0):
            return {"skip_reason": "unknown_quote_time"}
        if quote_age > timedelta(minutes=LOWCHART_MAX_STALE_MINUTES):
            reason = "stale_quote" if _lowchart_stale_offer_is_coherent(record, offer, availability) else "unverified_current_offer"
            return {"skip_reason": reason}
        return {"skip_reason": "unverified_current_offer"}
    chart_price = _price(observed)
    if current_exact:
        if record.get("out_of_stock") is True or availability in _LOWCHART_SOLD_OUT:
            return {"skip_reason": "unavailable_offer"}
        if availability != "InStock" or record.get("out_of_stock") is not False:
            return {"skip_reason": "unverified_current_offer"}
        if type(record_price) is not int or record_price != chart_price or chart_price < 1000:
            return {"skip_reason": "unverified_current_offer"}
        if chart_price != price and not allow_coupon_below_observed:
            return {"skip_reason": "confirmed_price_mismatch", "price_check": {
                "option": expected_sku, "reported": price, "observed": chart_price, "other_reasons": [],
            }}
    if not api_verified_price and record is not None and record.get("out_of_stock") is True:
        chart_price = 0
    desc = str(observed.get("description", ""))
    stamp = re.search(r"\((\d{1,2})/(\d{1,2}) 기준\)", desc)
    prev_day = now - timedelta(days=1)
    if api_verified_price:
        valid_days = {((now - timedelta(days=d)).month, (now - timedelta(days=d)).day) for d in range(15)} | {
            ((now + timedelta(days=1)).month, (now + timedelta(days=1)).day)
        }
    else:
        valid_days = {(now.month, now.day), (prev_day.month, prev_day.day)}
    fresh = stamp is not None and (int(stamp[1]), int(stamp[2])) in valid_days
    if fresh and not api_verified_price and quote_age is not None:
        fresh = timedelta(minutes=-10) <= quote_age <= timedelta(minutes=LOWCHART_MAX_STALE_MINUTES)
    if discovery_quote:
        # Exact offer observation has already been timestamped above.
        fresh = True
    props = {p.get("name"): p.get("value") for p in (observed.get("additionalProperty") or []) if isinstance(p, dict)}
    avg_price = _parse_won_prop(props.get("관측 평균가"))
    min_price = _parse_won_prop(props.get("관측 최저가"))
    max_price = _parse_won_prop(props.get("관측 최고가"))
    agg = observed.get("aggregateRating") if isinstance(observed.get("aggregateRating"), dict) else {}
    try:
        count_text = str(agg.get("reviewCount") or 0).strip()
        review_count = int(count_text.split(".")[0].replace(",", "")) if re.fullmatch(r"(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.0+)?", count_text) else 0
    except ValueError:
        review_count = 0
    try:
        rating_value = float(agg.get("ratingValue") or 0.0)
    except (TypeError, ValueError):
        rating_value = 0.0
    shipping = props.get("배송")

    # 판매자가 정상가를 3~10배 뻥튀기해 3주 평균·할인율을 왜곡하는 패턴 차단
    stats_consistent = (
        (min_price == 0 or min_price <= avg_price)
        and (max_price == 0 or (max_price >= min_price and max_price >= avg_price))
    )
    has_avg = avg_price >= 1000 and "3주 평균" in chart.get_text(" ", strip=True)
    has_min = not strict_automated or min_price >= 1000
    has_max = not strict_automated or max_price >= 1000
    if strict_automated:
        spike_bait = min_price >= 1000 and (
            max_price >= min_price * 3
            or (avg_price >= 1000 and avg_price * 10 >= min_price * 27)
        )
        eff_near = max(100, int(near_low_pct or 103))
        near_low_ok = min_price < 1000 or price * 100 <= min_price * eff_near
        drop_pct = ((avg_price - price) * 100 // avg_price) if avg_price > price >= 1000 else 0
        extreme_bait = drop_pct >= 70
        trust_ok = review_count >= min_reviews and min_rating <= rating_value <= 5.0
    else:
        spike_bait = min_price >= 1000 and (
            (max_price >= min_price * 4 and avg_price * 10 >= min_price * 25)
            or (avg_price >= 1000 and avg_price * 10 >= min_price * 30)
        )
        volatile_chart = min_price >= 1000 and (
            max_price >= min_price * 3
            or (avg_price >= 1000 and avg_price * 10 >= min_price * 25)
        )
        near_low_ok = not (volatile_chart and price * 100 > min_price * 110)
        drop_pct = ((avg_price - price) * 100 // avg_price) if avg_price > price >= 1000 else 0
        extreme_bait = drop_pct >= 80 and (min_price == 0 or max_price == 0 or max_price >= min_price * 3)
        trust_ok = True

    checks = (
        ("unverified_option", seller_matches),
        ("stale_quote", fresh),
        ("no_baseline_yet", has_avg and has_min and stats_consistent),
        ("price_manipulation_spike", not spike_bait),
        ("above_observed_low", near_low_ok),
        ("extreme_discount_bait", not extreme_bait),
        ("no_baseline_yet", has_max),
        ("low_review_trust", trust_ok),
        ("unconfirmed_shipping", shipping in ("로켓배송", "로켓프레시", "무료배송")),
    )
    failed = list(dict.fromkeys(reason for reason, ok in checks if not ok))
    coupon_rescued = (
        allow_coupon_below_observed
        and not strict_automated
        and not failed
        and chart_price >= 1000
        and (chart_price * 65 <= price * 100 <= chart_price * 98)
        and avg_price >= chart_price
        and (bool(vid) or (chart_vid.isdigit() and review_count >= 100 and rating_value >= 4.4))
    )
    if (not api_verified_price or require_listed_price_match) and chart_price != price and not coupon_rescued:
        # 재시도는 기존 가격 판정을 따르고, 동일 후보의 나머지 확인 결과는 별도로 남긴다.
        if require_listed_price_match and record is not None and record.get("out_of_stock") is True:
            return {"skip_reason": "unavailable_offer"}
        if not vid:
            failed.append("source_vendor_missing")
        return {"skip_reason": "unconfirmed_price", "price_check": {
            "option": f"{pid}-{iid}", "reported": price, "observed": chart_price or None,
            "other_reasons": failed,
        }}
    if require_listed_price_match and record is not None and record.get("out_of_stock") is True:
        return {"skip_reason": "unavailable_offer"}
    if failed:
        return {"skip_reason": failed[0]}
    title = str(observed.get("name") or "").strip()
    if not title:
        return {"skip_reason": "unavailable_offer"}
    raw_images = observed.get("image")
    image_list = [raw_images] if isinstance(raw_images, str) else (raw_images if isinstance(raw_images, list) else [])
    image = next((v.strip() for v in image_list if _is_trusted_product_image_url(v)), None)
    eff_shipping = (
        "로켓프레시"
        if (shipping == "로켓프레시" or (shipping == "로켓배송" and is_cold_chain_food_title(title)))
        else shipping
    )
    out = {
        "coupang_url": f"https://www.coupang.com/vp/products/{pid}?itemId={iid}&vendorItemId={chart_vid}",
        "extracted_title": title, "extracted_price": price,
        "extracted_shipping": (
            "로켓프레시"
            if eff_shipping == "로켓프레시"
            else ("와우회원 무료배송" if eff_shipping == "로켓배송" else "무료배송")
        ),
        "body_text": "", "img_url": image, "comparison_price": avg_price,
        "comparison_label": "3주 평균",
        "baseline_source": "lowchart",
        "observed_days": 21,
        "observed_min": min_price, "observed_max": max_price,
        "review_count": review_count, "rating_value": rating_value,
    }
    if coupon_rescued:
        out["price_condition"] = "wow_coupon" if eff_shipping in ("로켓배송", "로켓프레시") else "coupon"
    if max_price >= avg_price > price >= 1000 and (avg_price - price) * 100 >= avg_price * 5 and max_price <= avg_price * 3.5:
        out["price_range_summary"] = {
            "highest": int(max_price),
            "mean": int(avg_price),
            "lowest": int(min_price),
            "is_lowest": bool(min_price >= 1000 and price <= min_price),
        }
    return out


def _raw_to_text(raw_html) -> str:
    if isinstance(raw_html, (bytes, bytearray)):
        return raw_html.decode("utf-8", errors="replace")
    return str(raw_html or "")


def _decode_next_flight_text(raw_html) -> str:
    """Next.js __next_f flight 문자열 청크를 안전하게 언이스케이프해 이어 붙인다."""
    text = _raw_to_text(raw_html)
    decoder = json.JSONDecoder()
    parts = []
    marker = "self.__next_f.push([1,"
    pos = 0
    while True:
        idx = text.find(marker, pos)
        if idx < 0:
            break
        q_start = idx + len(marker)
        while q_start < len(text) and text[q_start] in " \t\r\n":
            q_start += 1
        if q_start < len(text) and text[q_start] == '"':
            try:
                chunk, end_pos = decoder.raw_decode(text, q_start)
                if isinstance(chunk, str):
                    parts.append(chunk)
                pos = end_pos
                continue
            except ValueError:
                pass
        pos = idx + len(marker)
    return "".join(parts)


def _parse_dealbago_history(raw_html, flight_text: str = "") -> list:
    """딜바고 페이지 내장 일자별 가격 이력(history)을 KST 날짜별 (date, price) 오름차순으로 추출한다."""
    text = _raw_to_text(raw_html)
    fl = flight_text if flight_text else _decode_next_flight_text(text)
    decoder = json.JSONDecoder()
    candidates = [fl, text] if fl else [text]
    for cand in candidates:
        for m in re.finditer(r'"history"\s*:\s*\[', cand):
            try:
                arr, _ = decoder.raw_decode(cand, m.end() - 1)
            except ValueError:
                continue
            if not isinstance(arr, list):
                continue
            by_date = {}
            for entry in arr:
                if not isinstance(entry, dict):
                    continue
                price_v = entry.get("price")
                obs_s = entry.get("observedAt")
                if (
                    not isinstance(price_v, int)
                    or isinstance(price_v, bool)
                    or price_v < 1000
                    or not isinstance(obs_s, str)
                ):
                    continue
                try:
                    dt = datetime.fromisoformat(obs_s.strip().replace("Z", "+00:00"))
                except ValueError:
                    continue
                dt = dt.astimezone(KST) if dt.tzinfo else dt.replace(tzinfo=KST)
                d_key = dt.date()
                prev = by_date.get(d_key)
                if prev is None or dt >= prev[0]:
                    by_date[d_key] = (dt, price_v)
            if by_date:
                return [(d, by_date[d][1]) for d in sorted(by_date)]
    return []


def _is_trusted_product_image_url(url: object) -> bool:
    """쿠팡 공식 이미지 CDN 또는 딜바고 /coupang/ 상품 썸네일만 신뢰한다(브랜드 로고 제외)."""
    if not isinstance(url, str):
        return False
    parsed = urlsplit(url.strip())
    if parsed.scheme != "https":
        return False
    host = (parsed.hostname or "").lower()
    if host.endswith(".coupangcdn.com") or host == "coupangcdn.com":
        return True
    return host == "cdn.dealbago.com" and (parsed.path or "").startswith("/coupang/")


def _extract_dealbago_option_ids(soup, flight_text: str, expected_pid: str):
    """딜바고 페이지의 제휴 링크와 flight 데이터에서 (pid, iid, vid, conflict)를 추출한다."""
    coupang_candidates = []
    for a in soup.select("a[href]"):
        href = str(a.get("href") or "").strip()
        if not href:
            continue
        sp = urlsplit(href)
        if sp.scheme == "https" and sp.hostname == "click.linkprice.com":
            tu = parse_qs(sp.query).get("tu", [""])[0]
            if tu:
                href = tu
                sp = urlsplit(href)
        if sp.scheme != "https":
            continue
        host = (sp.hostname or "").lower()
        qs = parse_qs(sp.query)
        c_pid, c_iid, c_vid = "", "", ""
        if host == "link.coupang.com" and sp.path == "/re/AFFSDP":
            c_pid = str(qs.get("pageKey", [""])[0] or "").strip()
            c_iid = str(qs.get("itemId", [""])[0] or "").strip()
            c_vid = str(qs.get("vendorItemId", [""])[0] or "").strip()
        elif host in {"www.coupang.com", "m.coupang.com", "coupang.com"}:
            m_prod = re.search(r"/products/(\d+)", sp.path)
            if m_prod:
                c_pid = m_prod.group(1)
                c_iid = str(qs.get("itemId", [""])[0] or "").strip()
                c_vid = str(qs.get("vendorItemId", [""])[0] or "").strip()
        if c_pid.isdigit() and c_iid.isdigit():
            coupang_candidates.append((c_pid, c_iid, c_vid))

    picked = next((c for c in coupang_candidates if c[0] == expected_pid), None)
    if picked is None and coupang_candidates:
        picked = coupang_candidates[0]
    db_pid, db_iid, db_vid = picked if picked else ("", "", "")

    conflict = False
    if flight_text and str(expected_pid).isdigit():
        pid_pat = re.escape(str(expected_pid))
        m_fl = re.search(
            rf'"productId"\s*:\s*{pid_pat}\s*,\s*"vendorItemId"\s*:\s*"(\d+)"',
            flight_text,
        ) or re.search(
            rf'"vendorItemId"\s*:\s*"(\d+)"\s*,\s*"productId"\s*:\s*{pid_pat}',
            flight_text,
        )
        if m_fl:
            fl_vid = m_fl.group(1)
            if db_vid and db_vid != fl_vid:
                conflict = True
            elif not db_vid:
                db_vid = fl_vid
    return db_pid, db_iid, db_vid, conflict


def _detect_dealbago_shipping(soup, flight_text: str) -> str:
    """딜바고 상품 헤더(h1 인접 영역)에서 배송 조건 배지를 판별한다."""
    h1 = soup.select_one("h1")
    if h1 is not None and h1.parent is not None:
        scope = h1.parent.get_text(" ", strip=True)
    else:
        scope = (soup.get_text(" ", strip=True) + " " + str(flight_text or "")).strip()
    if re.search(r"로켓\s*프레시", scope):
        return "로켓프레시"
    if re.search(r"로켓\s*(?:배송|와우)", scope):
        return "로켓배송"
    if re.search(r"(?<!조건부\s)(?<!조건부)무료\s*배송", scope) and not re.search(r"조건부|유료\s*배송|착불", scope):
        return "무료배송"
    return ""


def dealbago_option_offer(soup, raw_html, source_url, option_key):
    """가격과 재고를 같은 판매 옵션에 귀속할 수 있을 때만 해당 Offer를 반환한다."""
    key = re.fullmatch(r"pid:(\d+):(vid|iid):(\d+)", option_key or "")
    page = urlsplit(source_url)
    if not key or page.netloc != "dealbago.com" or page.scheme != "https":
        return None
    pid, kind, option = key.groups()
    if page.path != f"/coupang/{pid}":
        return None
    page_opts = parse_qs(page.query, keep_blank_values=True).get("opt", [])
    if len(page_opts) > 1 or (page_opts and not page_opts[0].isdigit()):
        return None
    vid = option if kind == "vid" else next(iter(page_opts), "")
    if not vid or (page_opts and page_opts != [vid]):
        return None

    offers = []
    for tag in soup.select('script[type="application/ld+json"]'):
        try:
            records = json.loads(tag.get_text())
        except ValueError:
            continue
        for rec in records if isinstance(records, list) else [records]:
            if isinstance(rec, dict) and rec.get("@type") == "Product":
                rows = rec.get("offers")
                offers.extend(row for row in (rows if isinstance(rows, list) else [rows]) if isinstance(row, dict))

    matched = []
    for offer in offers:
        url = urlsplit(str(offer.get("url") or ""))
        qs = parse_qs(url.query, keep_blank_values=True)
        if url.scheme != "https":
            continue
        if url.netloc == "dealbago.com" and url.path == page.path:
            if qs.get("opt") == [vid] and kind == "vid":
                matched.append(offer)
            elif len(offers) == 1 and ("opt" not in qs or qs["opt"] == [vid]):
                flight = _decode_next_flight_text(raw_html)
                p, i, v, conflict = _extract_dealbago_option_ids(soup, flight, pid)
                if not conflict and (p, v) == (pid, vid) and (kind == "vid" or i == option):
                    matched.append(offer)
        elif ((url.netloc in {"www.coupang.com", "m.coupang.com", "coupang.com"}
               and re.fullmatch(rf"/(?:vp/|vm/)?products/{pid}/?", url.path))
              or (url.netloc == "link.coupang.com" and url.path == "/re/AFFSDP" and qs.get("pageKey") == [pid])):
            if qs.get("vendorItemId") == [vid] and (kind == "vid" or qs.get("itemId") == [option]):
                matched.append(offer)
    return matched[0] if len(matched) == 1 else None


def _dealbago_detail(
    pid,
    iid,
    vid,
    price,
    fetch,
    now,
    *,
    strict_automated=False,
    api_verified_price=False,
    prefetched_raw=None,
    near_low_pct=103,
):
    """딜바고 상품 페이지에 내장된 일자별 가격 이력(최근 30일)으로 2차 검증을 수행한다."""
    if not isinstance(price, int) or price < 1000:
        return {"skip_reason": "unavailable_offer"}
    if prefetched_raw is not None:
        raw_page = prefetched_raw
    else:
        db_url = f"{DEALBAGO}/coupang/{pid}?opt={vid}" if vid else f"{DEALBAGO}/coupang/{pid}"
        try:
            raw_page = fetch(db_url)
        except Exception as exc:
            if _http_status(exc) in (404, 410):
                return {"skip_reason": "no_baseline_yet"}
            return {"skip_reason": "dealbago_unavailable"}

    text = _raw_to_text(raw_page)
    soup = BeautifulSoup(text, "html.parser")
    observed = _records(soup).get("Product", {})
    flight_text = _decode_next_flight_text(text)
    history_pts = _parse_dealbago_history(text, flight_text=flight_text)
    if not observed or not history_pts:
        return {"skip_reason": "no_baseline_yet"}

    db_pid, db_iid, db_vid, opt_conflict = _extract_dealbago_option_ids(soup, flight_text, pid)
    option_matches = (
        (not opt_conflict)
        and db_pid == pid
        and db_iid.isdigit()
        and (not iid or db_iid == iid)
        and db_vid.isdigit()
        and (not vid or db_vid == vid)
    )

    if isinstance(observed.get("offers"), list) and db_vid:
        selected = dealbago_option_offer(soup, text, f"{DEALBAGO}/coupang/{pid}?opt={db_vid}", f"pid:{pid}:vid:{db_vid}")
        db_price = _price({"offers": selected})
    else:
        db_price = _price(observed)
    latest_date = history_pts[-1][0]
    age_days = (now.date() - latest_date).days
    fresh = (-1 <= age_days <= 15) if api_verified_price else (-1 <= age_days <= 2)

    cutoff_30d = now.date() - timedelta(days=30)
    recent_pts = [(d, p) for d, p in history_pts if d >= cutoff_30d]
    min_days_ok = (len(history_pts) >= 14 and len(recent_pts) >= 10) if strict_automated else (len(recent_pts) >= 7)

    recent_prices = [p for _, p in recent_pts]
    avg_30d = (sum(recent_prices) // len(recent_prices)) if recent_prices else 0
    min_30d = min(recent_prices) if recent_prices else 0
    max_30d = max(recent_prices) if recent_prices else 0
    all_min = min(p for _, p in history_pts)
    all_max = max(p for _, p in history_pts)
    has_baseline = bool(min_days_ok and min_30d >= 1000 and min_30d <= avg_30d <= max_30d)

    if strict_automated:
        spike_bait = has_baseline and (
            max_30d >= min_30d * 3
            or avg_30d * 10 >= min_30d * 27
            or (all_min >= 1000 and all_max >= all_min * 4)
        )
        eff_near = max(100, int(near_low_pct or 103))
        near_low_ok = (not has_baseline) or (price * 100 <= min_30d * eff_near)
        drop_pct = ((avg_30d - price) * 100 // avg_30d) if (has_baseline and avg_30d > price >= 1000) else 0
        extreme_bait = drop_pct >= 70
    else:
        spike_bait = has_baseline and (
            (max_30d >= min_30d * 4 and avg_30d * 10 >= min_30d * 25)
            or avg_30d * 10 >= min_30d * 30
        )
        volatile_chart = has_baseline and (
            max_30d >= min_30d * 3
            or avg_30d * 10 >= min_30d * 25
        )
        near_low_ok = not (volatile_chart and price * 100 > min_30d * 110)
        drop_pct = ((avg_30d - price) * 100 // avg_30d) if (has_baseline and avg_30d > price >= 1000) else 0
        extreme_bait = drop_pct >= 80 and max_30d >= min_30d * 3

    shipping = _detect_dealbago_shipping(soup, flight_text)
    shipping_ok = True if api_verified_price else shipping in ("로켓배송", "로켓프레시", "무료배송")

    checks = (
        ("unverified_option", option_matches),
        ("stale_quote", fresh),
        ("no_baseline_yet", has_baseline),
        ("price_manipulation_spike", not spike_bait),
        ("above_observed_low", near_low_ok),
        ("extreme_discount_bait", not extreme_bait),
        ("unconfirmed_shipping", shipping_ok),
    )
    failed = list(dict.fromkeys(reason for reason, ok in checks if not ok))
    if not api_verified_price and db_price != price:
        if not vid:
            failed.append("source_vendor_missing")
        return {"skip_reason": "unconfirmed_price", "price_check": {
            "option": f"{pid}-{iid}", "reported": price, "observed": db_price or None,
            "other_reasons": failed,
        }}
    if failed:
        return {"skip_reason": failed[0]}

    title = str(observed.get("name") or "").strip()
    if not title:
        return {"skip_reason": "unavailable_offer"}
    raw_images = observed.get("image")
    image_list = [raw_images] if isinstance(raw_images, str) else (raw_images if isinstance(raw_images, list) else [])
    image = next((v.strip() for v in image_list if _is_trusted_product_image_url(v)), None)
    if image is None and pid:
        pid_prefix = f"/coupang/{pid}"
        for img_tag in soup.find_all("img"):
            src = str(img_tag.get("src") or img_tag.get("data-src") or "").strip()
            p_src = urlsplit(src)
            if _is_trusted_product_image_url(src) and (
                p_src.path.startswith(pid_prefix + "-")
                or p_src.path.startswith(pid_prefix + ".")
            ):
                image = src
                break
    eff_shipping = (
        "로켓프레시"
        if (shipping == "로켓프레시" or (shipping == "로켓배송" and is_cold_chain_food_title(title)))
        else shipping
    )
    return {
        "coupang_url": f"https://www.coupang.com/vp/products/{pid}?itemId={iid}&vendorItemId={db_vid}",
        "extracted_title": title,
        "extracted_price": price,
        "extracted_shipping": (
            "로켓프레시"
            if eff_shipping == "로켓프레시"
            else ("와우회원 무료배송" if eff_shipping == "로켓배송" else "무료배송")
        ),
        "body_text": "",
        "img_url": image,
        "comparison_price": avg_30d,
        "comparison_label": "30일 평균" if len(recent_pts) >= 30 else f"{len(recent_pts)}일 평균",
        "baseline_source": "dealbago",
        "observed_days": len(recent_pts),
        "observed_min": min_30d,
        "observed_max": max_30d,
        "price_history_points": [(d.strftime("%Y-%m-%d"), int(p)) for d, p in recent_pts],
        "review_count": 0,
        "rating_value": 0.0,
    }


def _extract_validated_dealbago_series(raw_html, pid: str, iid: str, vid: str, sale_price: int, now: datetime) -> list:
    """딜바고 HTML에서 옵션·신선도·가격 스케일이 일치하는 최근 30일 가격 시계열을 추출한다."""
    if not isinstance(sale_price, int) or sale_price < 1000:
        return []
    text = _raw_to_text(raw_html)
    if not text:
        return []
    soup = BeautifulSoup(text, "html.parser")
    flight_text = _decode_next_flight_text(text)
    history_pts = _parse_dealbago_history(text, flight_text=flight_text)
    if not history_pts:
        return []

    db_pid, db_iid, db_vid, opt_conflict = _extract_dealbago_option_ids(soup, flight_text, pid)
    option_matches = (
        (not opt_conflict)
        and db_pid == pid
        and (not vid or (db_vid.isdigit() and db_vid == vid))
        and (not iid or (db_iid.isdigit() and db_iid == iid))
    )
    if not option_matches:
        return []

    cutoff_30d = now.date() - timedelta(days=30)
    recent_pts = [(d, p) for d, p in history_pts if d >= cutoff_30d]
    if len(recent_pts) < 7:
        return []

    age_days = (now.date() - recent_pts[-1][0]).days
    if not (-1 <= age_days <= 21):
        return []

    prices = [p for _, p in recent_pts]
    if max(prices) <= min(prices):
        return []
    med = statistics.median(prices)
    if not (sale_price * 0.35 <= med <= sale_price * 3.0) or sale_price > max(prices) * 1.15:
        return []
    return [(d.strftime("%Y-%m-%d"), int(p)) for d, p in recent_pts]


def fetch_dealbago_chart_series(pid, iid, vid, sale_price, fetch, now=None) -> list:
    """커뮤니티/자체발굴 카드용 최근 30일 가격 차트 시계열만 안전하게 조회한다(쿠팡 API 미사용)."""
    pid_s = str(pid or "").strip()
    iid_s = str(iid or "").strip()
    vid_s = str(vid or "").strip()
    if not pid_s.isdigit() or not (vid_s.isdigit() or iid_s.isdigit()):
        return []
    if not isinstance(sale_price, int) or sale_price < 1000:
        return []
    db_url = f"{DEALBAGO}/coupang/{pid_s}?opt={vid_s}" if vid_s else f"{DEALBAGO}/coupang/{pid_s}"
    try:
        raw_page = fetch(db_url)
    except Exception:
        return []
    return _extract_validated_dealbago_series(raw_page, pid_s, iid_s, vid_s, sale_price, now or datetime.now(KST))


def _trusted_chart_img_url(raw_url: Any) -> str:
    s = str(raw_url or "").strip()
    if not s:
        return ""
    parsed = urlsplit(s)
    if parsed.scheme != "https":
        return ""
    host = (parsed.hostname or "").lower()
    if "coupangcdn.com" in host:
        return s
    if host == "cdn.dealbago.com" and (parsed.path or "").startswith("/coupang/"):
        return s
    return ""


def _parse_korean_relative_age_minutes(text: str) -> Optional[int]:
    s = re.sub(r"\s+", "", str(text or ""))
    if not s:
        return None
    if "방금" in s:
        return 0
    m_min = re.search(r"(\d+)분전", s)
    if m_min:
        return int(m_min.group(1))
    m_hr = re.search(r"(\d+)시간전", s)
    if m_hr:
        return int(m_hr.group(1)) * 60
    m_day = re.search(r"(\d+)일전", s)
    if m_day:
        return int(m_day.group(1)) * 1440
    return None


def _parse_lowchart_market_stats(raw_html, pid_s: str, iid_s: str, vid_s: str, sale_price: int, now: datetime) -> dict:
    """로우차트 HTML에서 동일 옵션의 실측 평균·최저·최고가 기준을 추출·검증한다(현재가>=평균 포함)."""
    text = _raw_to_text(raw_html)
    if not text:
        return {}
    now_dt = now or datetime.now(KST)
    highest = mean_p = lowest = cur_price = review_count = 0
    rating_value = 0.0

    m = re.search(r"window\.__LC_PRODUCT__\s*=\s*(\{.*?\});", text, re.S)
    if m:
        try:
            obj = json.loads(m.group(1))
        except ValueError:
            return {}
        if not isinstance(obj, dict):
            return {}
        if str(obj.get("product_id") or "").strip() != pid_s or str(obj.get("item_id") or "").strip() != iid_s:
            return {}
        top_vid = str(obj.get("vendor_item_id") or "").strip()
        if not top_vid.isdigit() or (vid_s and top_vid != vid_s):
            return {}
        mod_raw = str(obj.get("modified_at") or "").strip()
        try:
            mod_dt = datetime.fromisoformat(mod_raw.replace("Z", "+00:00"))
        except ValueError:
            return {}
        if mod_dt.tzinfo:
            mod_dt = mod_dt.astimezone(KST)
        if not (-1 <= (now_dt.date() - mod_dt.date()).days <= 90):
            return {}
        factors = obj.get("factors")
        if not isinstance(factors, dict):
            return {}
        try:
            highest = int(factors.get("highest") or 0)
            mean_p = int(factors.get("mean") or 0)
            lowest = int(factors.get("lowest") or 0)
            cur_price = int(obj.get("price") or 0)
            review_count = int(obj.get("rating_total_count") or 0)
            rating_value = float(obj.get("rating") or 0.0)
        except (TypeError, ValueError):
            return {}
    else:
        chart = BeautifulSoup(text, "html.parser")
        observed = _records(chart).get("Product", {})
        if not observed or observed.get("sku") != f"{pid_s}-{iid_s}":
            return {}
        seller = next((a for a in chart.select("a[data-lc-vendor-item-id]") if a.get_text(" ", strip=True) == "쿠팡에서 보기"), None)
        chart_vid = seller.get("data-lc-vendor-item-id", "") if seller else ""
        if not chart_vid.isdigit() or (vid_s and chart_vid != vid_s):
            return {}
        # 연도 없는 기준일은 최근 2주 범위 안에서만 시세 근거로 사용한다.
        stamp = re.search(r"\((\d{1,2})/(\d{1,2}) 기준\)", str(observed.get("description") or ""))
        valid_dates = {((now_dt - timedelta(days=d)).month, (now_dt - timedelta(days=d)).day) for d in range(-1, 15)}
        if stamp is None or (int(stamp[1]), int(stamp[2])) not in valid_dates:
            return {}
        props = {p.get("name"): p.get("value") for p in (observed.get("additionalProperty") or []) if isinstance(p, dict)}
        mean_p = _parse_won_prop(props.get("관측 평균가"))
        lowest = _parse_won_prop(props.get("관측 최저가"))
        highest = _parse_won_prop(props.get("관측 최고가"))
        cur_price = _price(observed)
        agg = observed.get("aggregateRating") if isinstance(observed.get("aggregateRating"), dict) else {}
        try:
            count_text = str(agg.get("reviewCount") or 0).strip()
            review_count = int(count_text.split(".")[0].replace(",", "")) if re.fullmatch(r"(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.0+)?", count_text) else 0
        except ValueError:
            review_count = 0
        try:
            rating_value = float(agg.get("ratingValue") or 0.0)
        except (TypeError, ValueError):
            rating_value = 0.0

    if mean_p < 1000:
        return {}
    if (lowest > 0 and lowest > mean_p) or (highest > 0 and (highest < mean_p or highest < lowest)):
        return {}
    if not (sale_price * 0.35 <= mean_p <= sale_price * 3.5):
        return {}
    if lowest >= 1000 and (
        (highest >= lowest * 4 and mean_p * 10 >= lowest * 25)
        or mean_p * 10 >= lowest * 30
    ):
        return {}

    out = {
        "comparison_price": mean_p,
        "comparison_label": "3주 평균",
        "baseline_source": "lowchart",
        "observed_days": 21,
        "observed_min": lowest,
        "observed_max": highest,
        "observed_price": cur_price,
        "review_count": review_count,
        "rating_value": rating_value,
    }
    lc_img = ""
    if m:
        lc_soup_img = BeautifulSoup(text, "html.parser")
        prod_ld = _records(lc_soup_img).get("Product") or {}
        raw_imgs = prod_ld.get("image")
        cand_img = raw_imgs[0] if isinstance(raw_imgs, list) and raw_imgs else (raw_imgs if isinstance(raw_imgs, str) else "")
        lc_img = _trusted_chart_img_url(cand_img)
    else:
        raw_imgs = observed.get("image")
        cand_img = raw_imgs[0] if isinstance(raw_imgs, list) and raw_imgs else (raw_imgs if isinstance(raw_imgs, str) else "")
        lc_img = _trusted_chart_img_url(cand_img)
    if lc_img:
        out["img_url"] = lc_img
    if (
        mean_p > sale_price >= 1000
        and highest >= mean_p
        and highest > sale_price
        and (mean_p - sale_price) * 100 >= mean_p * 5
        and highest <= mean_p * 3.5
    ):
        out["price_range_summary"] = {
            "highest": highest,
            "mean": mean_p,
            "lowest": lowest,
            "is_lowest": lowest >= 1000 and sale_price <= lowest,
        }
    return out


def fetch_lowchart_price_summary(pid, iid, vid, sale_price, fetch) -> dict:
    """일별 꺾은선 시계열이 없을 때 로우차트 실측 최고·평균·최저가 요약을 검증해 반환한다."""
    pid_s = str(pid or "").strip()
    iid_s = str(iid or "").strip()
    vid_s = str(vid or "").strip()
    if not pid_s.isdigit() or not iid_s.isdigit():
        return {}
    if not isinstance(sale_price, int) or isinstance(sale_price, bool) or sale_price < 1000:
        return {}
    try:
        raw_page = fetch(f"{LOWCHART}/{pid_s}-{iid_s}")
    except Exception:
        return {}
    stats = _parse_lowchart_market_stats(raw_page, pid_s, iid_s, vid_s, sale_price, datetime.now(KST))
    return dict(stats.get("price_range_summary") or {})


def _parse_dealbago_market_stats(raw_html, pid_s: str, iid_s: str, vid_s: str, sale_price: int, now: datetime) -> dict:
    """딜바고 HTML에서 동일 옵션의 최근 30일 실측 평균가 기준(보합 포함)을 추출·검증한다."""
    text = _raw_to_text(raw_html)
    if not text:
        return {}
    soup = BeautifulSoup(text, "html.parser")
    flight_text = _decode_next_flight_text(text)
    history_pts = _parse_dealbago_history(text, flight_text=flight_text)
    if not history_pts:
        return {}

    db_pid, db_iid, db_vid, opt_conflict = _extract_dealbago_option_ids(soup, flight_text, pid_s)
    option_matches = (
        (not opt_conflict)
        and db_pid == pid_s
        and (not vid_s or (db_vid.isdigit() and db_vid == vid_s))
        and (not iid_s or (db_iid.isdigit() and db_iid == iid_s))
    )
    if not option_matches:
        return {}

    now_dt = now or datetime.now(KST)
    cutoff_30d = now_dt.date() - timedelta(days=30)
    recent_pts = [(d, p) for d, p in history_pts if d >= cutoff_30d]
    if len(recent_pts) < 7:
        return {}

    age_days = (now_dt.date() - recent_pts[-1][0]).days
    if not (-1 <= age_days <= 21):
        return {}

    prices = [p for _, p in recent_pts]
    avg_30d = sum(prices) // len(prices)
    min_30d = min(prices)
    max_30d = max(prices)
    if avg_30d < 1000 or not (sale_price * 0.35 <= avg_30d <= sale_price * 3.5):
        return {}
    if min_30d >= 1000 and (
        (max_30d >= min_30d * 4 and avg_30d * 10 >= min_30d * 25)
        or avg_30d * 10 >= min_30d * 30
    ):
        return {}

    out = {
        "comparison_price": avg_30d,
        "comparison_label": "30일 평균" if len(recent_pts) >= 30 else f"{len(recent_pts)}일 평균",
        "baseline_source": "dealbago",
        "observed_days": len(recent_pts),
        "observed_min": min_30d,
        "observed_max": max_30d,
    }
    db_prod = _records(soup).get("Product") or {}
    db_raw_imgs = db_prod.get("image")
    db_cand_img = db_raw_imgs[0] if isinstance(db_raw_imgs, list) and db_raw_imgs else (db_raw_imgs if isinstance(db_raw_imgs, str) else "")
    if not db_cand_img:
        og_im = soup.select_one("meta[property='og:image']")
        db_cand_img = str(og_im.get("content") or "") if og_im else ""
    db_img = _trusted_chart_img_url(db_cand_img)
    if db_img:
        out["img_url"] = db_img
    if max_30d > min_30d and sale_price <= max_30d * 1.15:
        out["price_history_points"] = [(d.strftime("%Y-%m-%d"), int(p)) for d, p in recent_pts]
    return out


def _parse_geniealert_history(raw_html: str) -> list:
    """지니알림 상세 페이지 인라인 var all = [[epoch_ms, price], ...] 일자별 시계열을 오름차순으로 파싱한다."""
    text = _raw_to_text(raw_html)
    m = re.search(r"\bvar\s+all\s*=\s*", text)
    if not m:
        return []
    try:
        arr, _ = json.JSONDecoder().raw_decode(text, m.end())
    except ValueError:
        return []
    if not isinstance(arr, list):
        return []
    by_date: Dict[date, int] = {}
    for pt in arr:
        if not isinstance(pt, (list, tuple)) or len(pt) < 2:
            continue
        ts_v, p_v = pt[0], pt[1]
        if isinstance(ts_v, bool) or isinstance(p_v, bool):
            continue
        try:
            dt = datetime.fromtimestamp(float(ts_v) / 1000.0, tz=KST).date()
            price = int(p_v)
        except (TypeError, ValueError, OSError, OverflowError):
            continue
        if price >= 1000:
            by_date[dt] = min(by_date.get(dt, price), price)
    return [(d, by_date[d]) for d in sorted(by_date)]


def _parse_geniealert_observed_date(soup, records: dict, raw_text: str, history_pts: list, now_kst: datetime) -> Optional[date]:
    """지니알림 상세 페이지의 확인 날짜(YYYY년 M월 D일 기준 / M월 D일 확인 / 최신 차트일)를 파싱한다."""
    faq = records.get("FAQPage") if isinstance(records.get("FAQPage"), dict) else {}
    faq_texts = []
    for ent in (faq.get("mainEntity") or []):
        if isinstance(ent, dict):
            ans = ent.get("acceptedAnswer")
            if isinstance(ans, dict) and ans.get("text"):
                faq_texts.append(str(ans["text"]))
    page_text = soup.get_text(" ", strip=True)
    for blob in (" ".join(faq_texts), page_text, raw_text[:4000]):
        m_full = re.search(r"(\d{4})\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일\s*기준", blob)
        if m_full:
            try:
                return date(int(m_full.group(1)), int(m_full.group(2)), int(m_full.group(3)))
            except ValueError:
                pass
    m_chk = re.search(r"쿠팡\s*판매가\s*,?\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일\s*확인", page_text)
    if m_chk:
        mm, dd = int(m_chk.group(1)), int(m_chk.group(2))
        try:
            cand = date(now_kst.year, mm, dd)
            if (cand - now_kst.date()).days > 1:
                cand = date(now_kst.year - 1, mm, dd)
            return cand
        except ValueError:
            pass
    if history_pts:
        return history_pts[-1][0]
    return None


def _extract_geniealert_stats(raw_html, pid: str, iid: str, vid: str, now: datetime) -> Optional[dict]:
    """지니알림 /goods/detail/{pid}?itemId={iid}&vendorItemId={vid}에서 옵션 검증된 시세 통계를 추출한다."""
    text = _raw_to_text(raw_html)
    if not text:
        return None
    soup = BeautifulSoup(text, "html.parser")
    records = _records(soup)
    observed = records.get("Product")
    if not isinstance(observed, dict):
        return None
    if str(observed.get("sku") or "").strip() != pid:
        return None
    offer = observed.get("offers")
    if not isinstance(offer, dict):
        return None
    if (offer.get("seller") or {}).get("name") != "쿠팡":
        return None
    if offer.get("priceCurrency") != "KRW":
        return None
    avail = str(offer.get("availability") or "").rsplit("/", 1)[-1]
    offer_url = urlsplit(str(offer.get("url") or "").strip())
    o_qs = parse_qs(offer_url.query)
    if (
        (offer_url.hostname or "").lower() not in {"geniealert.co.kr", "www.geniealert.co.kr"}
        or offer_url.path != f"/goods/detail/{pid}"
        or o_qs.get("itemId") != [iid]
        or o_qs.get("vendorItemId") != [vid]
    ):
        return None

    now_kst = now.astimezone(KST) if now.tzinfo else now.replace(tzinfo=KST)
    history_pts = _parse_geniealert_history(text)
    obs_date = _parse_geniealert_observed_date(soup, records, text, history_pts, now_kst)
    ga_price = _price(observed)

    min_p = max_p = avg_p = obs_days = 0
    for prop in (observed.get("additionalProperty") or []):
        if not isinstance(prop, dict):
            continue
        p_name = str(prop.get("name") or "").strip()
        p_val = prop.get("value")
        m_days = re.search(r"최근\s*(\d+)\s*일\s*(최저가|최고가|평균가)", p_name)
        if not m_days:
            continue
        days_n = int(m_days.group(1))
        kind = m_days.group(2)
        try:
            num = int(str(p_val).replace(",", "").replace("원", "").strip())
        except (TypeError, ValueError):
            continue
        if num < 1000:
            continue
        if obs_days == 0 or days_n > obs_days:
            obs_days = days_n
        if kind == "최저가":
            min_p = num
        elif kind == "최고가":
            max_p = num
        elif kind == "평균가":
            avg_p = num

    page_text = soup.get_text(" ", strip=True)
    obs_count = 0
    m_cnt = re.search(r"(\d[\d,]*)\s*번\s*기록", page_text)
    if m_cnt:
        obs_count = int(m_cnt.group(1).replace(",", ""))
    if obs_count <= 0:
        obs_count = len(history_pts)
    if obs_days <= 0 and len(history_pts) >= 2:
        obs_days = (history_pts[-1][0] - history_pts[0][0]).days + 1

    cutoff_30d = now_kst.date() - timedelta(days=30)
    recent_pts = [(d, p) for d, p in history_pts if d >= cutoff_30d]
    raw_images = observed.get("image")
    image_list = [raw_images] if isinstance(raw_images, str) else (raw_images if isinstance(raw_images, list) else [])
    image = next((v.strip() for v in image_list if _is_trusted_product_image_url(v)), None)
    return {
        "title": str(observed.get("name") or "").strip(),
        "image": image,
        "availability": avail,
        "current_price": ga_price,
        "observed_date": obs_date,
        "avg_price": avg_p,
        "min_price": min_p,
        "max_price": max_p,
        "obs_days": obs_days,
        "obs_count": obs_count,
        "history_pts": history_pts,
        "recent_30d_pts": recent_pts,
    }


def _geniealert_detail(
    pid,
    iid,
    vid,
    price,
    fetch,
    now,
    *,
    strict_automated=False,
    api_verified_price=False,
    prefetched_raw=None,
    near_low_pct=103,
) -> dict:
    """지니알림 동일 옵션 가격 기록(robots.txt 허용 /goods/detail/ 전용)으로 3차 검증한다.
    지니알림은 배송 정보를 제공하지 않으므로 절대 무료배송으로 가장하지 않고 빈 문자열을 유지한다.
    """
    pid_s, iid_s, vid_s = str(pid or "").strip(), str(iid or "").strip(), str(vid or "").strip()
    if not (pid_s.isdigit() and iid_s.isdigit()):
        return {"skip_reason": "unverified_option"}
    if not vid_s.isdigit():
        return {"skip_reason": "source_vendor_missing"}
    if not isinstance(price, int) or isinstance(price, bool) or price < 1000:
        return {"skip_reason": "unavailable_offer"}
    if prefetched_raw is not None:
        raw_page = prefetched_raw
    else:
        path = f"/goods/detail/{pid_s}"
        if not _is_allowed_geniealert_path(path):
            return {"skip_reason": "geniealert_unavailable"}
        try:
            raw_page = fetch(f"{GENIEALERT}{path}?itemId={iid_s}&vendorItemId={vid_s}")
        except Exception as exc:
            if _http_status(exc) in (404, 410):
                return {"skip_reason": "no_baseline_yet"}
            return {"skip_reason": "geniealert_unavailable"}

    now_kst = now.astimezone(KST) if now.tzinfo else now.replace(tzinfo=KST)
    info = _extract_geniealert_stats(raw_page, pid_s, iid_s, vid_s, now_kst)
    if not info:
        return {"skip_reason": "no_baseline_yet"}
    if not api_verified_price and info["availability"] in _LOWCHART_SOLD_OUT:
        return {"skip_reason": "unavailable_offer"}

    obs_date = info["observed_date"]
    if obs_date is None:
        return {"skip_reason": "stale_quote"}
    age_days = (now_kst.date() - obs_date).days
    fresh = (
        (-1 <= age_days <= GENIEALERT_API_RESCUE_MAX_STALE_DAYS)
        if api_verified_price
        else (-1 <= age_days <= GENIEALERT_MAX_STALE_DAYS)
    )

    avg_p = int(info["avg_price"] or 0)
    min_p = int(info["min_price"] or 0)
    max_p = int(info["max_price"] or 0)
    obs_days = int(info["obs_days"] or 0)
    obs_count = int(info["obs_count"] or 0)
    min_count_ok = obs_count >= (10 if strict_automated else 7)
    stats_consistent = avg_p >= 1000 and (min_p == 0 or min_p <= avg_p) and (max_p == 0 or (max_p >= min_p and max_p >= avg_p))
    has_baseline = bool(min_count_ok and stats_consistent and (not strict_automated or (min_p >= 1000 and max_p >= 1000)))

    if strict_automated:
        spike_bait = has_baseline and (
            max_p >= min_p * 3
            or avg_p * 10 >= min_p * 27
        )
        eff_near = max(100, int(near_low_pct or 103))
        near_low_ok = (not has_baseline) or (price * 100 <= min_p * eff_near)
        drop_pct = ((avg_p - price) * 100 // avg_p) if (has_baseline and avg_p > price >= 1000) else 0
        extreme_bait = drop_pct >= 70
    else:
        spike_bait = has_baseline and min_p >= 1000 and (
            (max_p >= min_p * 4 and avg_p * 10 >= min_p * 25)
            or avg_p * 10 >= min_p * 30
        )
        volatile_chart = has_baseline and min_p >= 1000 and (
            max_p >= min_p * 3
            or avg_p * 10 >= min_p * 25
        )
        near_low_ok = not (volatile_chart and price * 100 > min_p * 110)
        drop_pct = ((avg_p - price) * 100 // avg_p) if (has_baseline and avg_p > price >= 1000) else 0
        extreme_bait = drop_pct >= 80 and (min_p == 0 or max_p == 0 or max_p >= min_p * 3)

    checks = (
        ("stale_quote", fresh),
        ("no_baseline_yet", has_baseline),
        ("price_manipulation_spike", not spike_bait),
        ("above_observed_low", near_low_ok),
        ("extreme_discount_bait", not extreme_bait),
    )
    failed = list(dict.fromkeys(reason for reason, ok in checks if not ok))
    if not api_verified_price and info["current_price"] != price:
        return {
            "skip_reason": "unconfirmed_price",
            "price_check": {
                "option": f"{pid_s}-{iid_s}",
                "reported": price,
                "observed": info["current_price"] or None,
                "other_reasons": failed,
            },
        }
    if failed:
        return {"skip_reason": failed[0]}

    title = info["title"]
    if not title:
        return {"skip_reason": "unavailable_offer"}
    pts_for_chart = info["recent_30d_pts"] if len(info["recent_30d_pts"]) >= 7 else info["history_pts"][-30:]
    eff_obs_g = obs_days or obs_count
    comp_label = f"{eff_obs_g}일 평균" if eff_obs_g >= 7 else ("관측 평균" if eff_obs_g == 0 else "")
    result = {
        "coupang_url": f"https://www.coupang.com/vp/products/{pid_s}?itemId={iid_s}&vendorItemId={vid_s}",
        "extracted_title": title,
        "extracted_price": price,
        "extracted_shipping": "",
        "shipping_unconfirmed": True,
        "body_text": "",
        "img_url": info["image"],
        "comparison_price": avg_p,
        "comparison_label": comp_label,
        "baseline_source": "geniealert",
        "observed_days": eff_obs_g,
        "observed_count": obs_count,
        "observed_date": obs_date.isoformat(),
        "observed_min": min_p,
        "observed_max": max_p,
        "review_count": 0,
        "rating_value": 0.0,
    }
    if pts_for_chart and max(p for _, p in pts_for_chart) > min(p for _, p in pts_for_chart):
        result["price_history_points"] = [(d.strftime("%Y-%m-%d"), int(p)) for d, p in pts_for_chart]
    if max_p >= avg_p > price >= 1000 and (avg_p - price) * 100 >= avg_p * 5 and max_p <= avg_p * 3.5:
        result["price_range_summary"] = {
            "highest": int(max_p),
            "mean": int(avg_p),
            "lowest": int(min_p),
            "is_lowest": bool(min_p >= 1000 and price <= min_p),
        }
    if not api_verified_price:
        # 지니알림 단독으로는 배송비를 확인할 수 없으므로 반드시 상위/API 검증을 유도한다.
        return {
            "skip_reason": "unconfirmed_shipping",
            "needs_shipping_verification": True,
            "baseline_source": "geniealert",
            "comparison_price": avg_p,
            "comparison_label": comp_label,
            "observed_min": min_p,
            "observed_max": max_p,
            "observed_days": result["observed_days"],
            "observed_count": obs_count,
            "extracted_title": title,
            "img_url": info["image"],
        }
    return result


def lookup_geniealert_baseline(
    pid,
    iid,
    vid,
    price,
    fetch,
    now=None,
    *,
    strict_automated=False,
    api_verified_price=True,
    near_low_pct=103,
) -> dict:
    """지니알림 /goods/detail/ 동일 옵션 시세 기준선을 단독 조회한다(배송 미확인 반환)."""
    return _geniealert_detail(
        pid,
        iid,
        vid,
        price,
        fetch,
        now or datetime.now(KST),
        strict_automated=strict_automated,
        api_verified_price=api_verified_price,
        near_low_pct=near_low_pct,
    )


def _parse_geniealert_market_stats(raw_html, pid_s: str, iid_s: str, vid_s: str, sale_price: int, now: datetime) -> dict:
    """지니알림 HTML에서 동일 옵션 장기 실측 평균가 기준(보합 포함)을 추출·검증한다."""
    if not (pid_s.isdigit() and iid_s.isdigit() and vid_s.isdigit()):
        return {}
    now_kst = now.astimezone(KST) if now.tzinfo else now.replace(tzinfo=KST)
    info = _extract_geniealert_stats(raw_html, pid_s, iid_s, vid_s, now_kst)
    if not info or info["observed_date"] is None:
        return {}
    age_days = (now_kst.date() - info["observed_date"]).days
    if not (-1 <= age_days <= 21):
        return {}
    avg_p = int(info["avg_price"] or 0)
    min_p = int(info["min_price"] or 0)
    max_p = int(info["max_price"] or 0)
    obs_days = int(info["obs_days"] or 0)
    obs_count = int(info["obs_count"] or 0)
    if obs_count < 7 or avg_p < 1000:
        return {}
    if not (sale_price * 0.35 <= avg_p <= sale_price * 3.5):
        return {}
    if min_p >= 1000 and (
        (max_p >= min_p * 4 and avg_p * 10 >= min_p * 25)
        or avg_p * 10 >= min_p * 30
    ):
        return {}
    eff_obs_gm = obs_days or obs_count
    out = {
        "comparison_price": avg_p,
        "comparison_label": f"{eff_obs_gm}일 평균" if eff_obs_gm >= 7 else ("관측 평균" if eff_obs_gm == 0 else ""),
        "baseline_source": "geniealert",
        "observed_days": eff_obs_gm,
        "observed_count": obs_count,
        "observed_min": min_p,
        "observed_max": max_p,
    }
    if info["image"]:
        out["img_url"] = info["image"]
    pts_for_chart = info["recent_30d_pts"] if len(info["recent_30d_pts"]) >= 7 else info["history_pts"][-30:]
    if pts_for_chart and max(p for _, p in pts_for_chart) > min(p for _, p in pts_for_chart) and sale_price <= (max_p or sale_price) * 1.15:
        out["price_history_points"] = [(d.strftime("%Y-%m-%d"), int(p)) for d, p in pts_for_chart]
    return out


def _parse_korean_month_day(text: str, now_kst: datetime) -> Optional[date]:
    m = re.search(r"(\d{1,2})\s*월\s*(\d{1,2})\s*일", str(text or ""))
    if not m:
        return None
    try:
        cand = date(now_kst.year, int(m.group(1)), int(m.group(2)))
        if (cand - now_kst.date()).days > 1:
            cand = date(now_kst.year - 1, int(m.group(1)), int(m.group(2)))
        return cand
    except ValueError:
        return None


def list_geniealert_candidates(fetch, *, extra_paths=None, max_per_category: int = 15, now=None) -> List[Dict[str, Any]]:
    """지니알림 /price/<cat> 순환 목록(robots.txt 허용 경로만)에서 쿠팡 상품 후보를 수집한다."""
    now_dt = now or datetime.now(KST)
    now_kst = now_dt.astimezone(KST) if now_dt.tzinfo else now_dt.replace(tzinfo=KST)
    paths = select_geniealert_rotation_paths(now_kst) if extra_paths is None else tuple(extra_paths)
    seen_opts = set()
    rows: List[Dict[str, Any]] = []
    any_loaded = False
    for path in paths:
        if not _is_allowed_geniealert_path(path):
            continue
        try:
            raw = fetch(GENIEALERT + path)
        except Exception:
            continue
        any_loaded = True
        soup = BeautifulSoup(_raw_to_text(raw), "html.parser")
        added_this_cat = 0
        for a in soup.select('a[href^="/goods/detail/"]'):
            href = str(a.get("href") or "").strip()
            sp = urlsplit(href)
            m_pid = re.fullmatch(r"/goods/detail/(\d+)", sp.path)
            if not m_pid:
                continue
            qs = parse_qs(sp.query)
            pid = m_pid.group(1)
            iid = str((qs.get("itemId") or [""])[0] or "").strip()
            vid = str((qs.get("vendorItemId") or [""])[0] or "").strip()
            if not (pid.isdigit() and iid.isdigit() and vid.isdigit()):
                continue
            opt = (pid, iid, vid)
            if opt in seen_opts:
                continue
            title = " ".join(a.get_text(" ", strip=True).split())
            if not title:
                continue
            tr = a.find_parent("tr")
            price = 0
            disc_hint = 0
            row_date = None
            if tr is not None:
                tds = tr.select("td")
                if tds:
                    m_p = re.search(r"(\d[\d,]*)\s*원", tds[0].get_text(" ", strip=True))
                    if m_p:
                        price = int(m_p.group(1).replace(",", ""))
                if len(tds) >= 2:
                    row_date = _parse_korean_month_day(tds[1].get_text(" ", strip=True), now_kst)
                if len(tds) >= 3:
                    m_d = re.search(r"(\d{1,2})\s*%\s*쌈", tds[2].get_text(" ", strip=True))
                    if m_d:
                        disc_hint = int(m_d.group(1))
            else:
                card_txt = " ".join((a.parent.get_text(" ", strip=True) if a.parent else "").split())
                m_p = re.search(r"(\d[\d,]*)\s*원", card_txt)
                if m_p:
                    price = int(m_p.group(1).replace(",", ""))
            if price < 1000:
                continue
            if row_date is not None and (now_kst.date() - row_date).days > GENIEALERT_MAX_STALE_DAYS:
                continue
            seen_opts.add(opt)
            rows.append({
                "id": f"geniealert_{pid}_{iid}_{vid}_{price}",
                "source": "geniealert",
                "title": title,
                "link": f"{GENIEALERT}/goods/detail/{pid}?itemId={iid}&vendorItemId={vid}",
                "product_id": pid,
                "item_id": iid,
                "vendor_item_id": vid,
                "listed_price": price,
                "discount_hint": disc_hint,
            })
            added_this_cat += 1
            if max_per_category > 0 and added_this_cat >= max_per_category:
                break
    if not any_loaded:
        raise ValueError("지니알림 목록을 불러올 수 없음")
    return rows


def parse_geniealert_candidate(
    row,
    fetch,
    *,
    live_price_search=None,
    pre_search_filter=None,
    now=None,
) -> dict:
    """지니알림 후보를 검증한다. 배송비는 딜바고 또는 쿠팡 공식 검색 API로만 확인하며 절대 추정하지 않는다."""
    now_dt = now or datetime.now(KST)
    now_kst = now_dt.astimezone(KST) if now_dt.tzinfo else now_dt.replace(tzinfo=KST)
    is_row = isinstance(row, dict)
    detail_url = str(row.get("link") if is_row else row or "").strip()
    sp = urlsplit(detail_url)
    if (
        sp.scheme != "https"
        or (sp.hostname or "").lower() not in {"geniealert.co.kr", "www.geniealert.co.kr"}
        or not _is_allowed_geniealert_path(sp.path)
        or not re.fullmatch(r"/goods/detail/\d+", sp.path)
    ):
        return {"skip_reason": "unverified_option"}
    qs = parse_qs(sp.query)
    pid = sp.path.rsplit("/", 1)[-1]
    iid = str((qs.get("itemId") or [""])[0] or "").strip()
    vid = str((qs.get("vendorItemId") or [""])[0] or "").strip()
    if not (pid.isdigit() and iid.isdigit()):
        return {"skip_reason": "unverified_option"}
    if not vid.isdigit():
        return {"skip_reason": "source_vendor_missing"}
    if is_row:
        r_opt = (
            str(row.get("product_id") or "").strip(),
            str(row.get("item_id") or "").strip(),
            str(row.get("vendor_item_id") or "").strip(),
        )
        if any(r_opt) and r_opt != (pid, iid, vid):
            return {"skip_reason": "unverified_option"}

    try:
        raw_page = fetch(f"{GENIEALERT}/goods/detail/{pid}?itemId={iid}&vendorItemId={vid}")
    except Exception as exc:
        if _http_status(exc) in (404, 410):
            return {"skip_reason": "unavailable_offer"}
        raise
    info = _extract_geniealert_stats(raw_page, pid, iid, vid, now_kst)
    if not info:
        return {"skip_reason": "unverified_option"}
    if info["availability"] in _LOWCHART_SOLD_OUT:
        return {"skip_reason": "unavailable_offer"}
    cur_price = int(info["current_price"] or 0)
    listed = int(row.get("listed_price") or 0) if is_row else 0
    if cur_price < 1000 or (listed >= 1000 and cur_price != listed):
        return {"skip_reason": "unconfirmed_price"}
    canonical_url = f"https://www.coupang.com/vp/products/{pid}?itemId={iid}&vendorItemId={vid}"

    ga_base = _geniealert_detail(
        pid, iid, vid, cur_price, fetch, now_kst,
        strict_automated=True, api_verified_price=True, prefetched_raw=raw_page,
    )
    if not (isinstance(ga_base, dict) and ga_base.get("coupang_url")):
        return ga_base if isinstance(ga_base, dict) else {"skip_reason": "no_baseline_yet"}

    # 1) 딜바고에서 동일 옵션 가격·배송 무료 확인(검색 API 절약)
    db_res = _dealbago_detail(pid, iid, vid, cur_price, fetch, now_kst, strict_automated=True)
    if isinstance(db_res, dict) and db_res.get("coupang_url"):
        out = dict(db_res)
        out["coupang_url"] = canonical_url
        out["source"] = "geniealert"
        out["extracted_price"] = cur_price
        if not out.get("price_history_points") and ga_base.get("price_history_points"):
            out["price_history_points"] = ga_base["price_history_points"]
        return out
    if isinstance(db_res, dict) and db_res.get("skip_reason") in _DEFINITIVE_ORACLE_REJECTIONS:
        return db_res

    # 2) 딜바고로 배송 확인 불가 시 pre_search_filter 통과 건만 쿠팡 공식 검색 API로 실시간 가격+배송 검증
    if int(ga_base.get("comparison_price") or 0) <= cur_price:
        return {"skip_reason": "low_discount"}
    if pre_search_filter is not None and not pre_search_filter(ga_base):
        return {"skip_reason": "low_discount"}
    if live_price_search is None:
        return {
            "skip_reason": "unconfirmed_shipping",
            "needs_shipping_verification": True,
            "baseline_source": "geniealert",
            "comparison_price": ga_base["comparison_price"],
            "comparison_label": ga_base["comparison_label"],
            "observed_min": ga_base["observed_min"],
            "observed_max": ga_base["observed_max"],
            "extracted_title": ga_base["extracted_title"],
        }
    api_chk = verify_live_offer_via_search(pid, iid, vid, cur_price, ga_base["extracted_title"], live_price_search)
    if not api_chk.get("ok"):
        if api_chk.get("transient_error"):
            return {"transient_error": True, "error_reason": api_chk.get("error_reason", "partner_search_error")}
        if api_chk.get("skip_reason") == "confirmed_price_mismatch":
            return {
                "skip_reason": "confirmed_price_mismatch",
                "price_check": {
                    "option": f"{pid}-{iid}",
                    "reported": cur_price,
                    "observed": api_chk.get("observed_price"),
                    "other_reasons": ["api_verified_mismatch"],
                },
            }
        return {"skip_reason": api_chk.get("skip_reason") or "unverified_option"}
    out = dict(ga_base)
    out["coupang_url"] = canonical_url
    out["source"] = "geniealert"
    out["extracted_price"] = cur_price
    out["extracted_shipping"] = api_chk["shipping"]
    out["shipping_unconfirmed"] = False
    out["live_price_source"] = "coupang_api"
    return out


def lookup_market_price_reference(
    pid,
    iid,
    vid,
    sale_price,
    fetch,
    now=None,
    *,
    skip_lowchart=False,
    skip_geniealert=False,
    skip_dealbago=False,
    local_baseline_lookup=None,
) -> dict:
    """로우차트 3주 평균·딜바고 30일 평균·지니알림 장기 평균(폴백: 로컬 DB)으로 동일 옵션의 실제 평소 판매가를 조회한다(할인 미달 판별 포함)."""
    pid_s = str(pid or "").strip()
    iid_s = str(iid or "").strip()
    vid_s = str(vid or "").strip()
    if not pid_s.isdigit() or not (iid_s.isdigit() or vid_s.isdigit()):
        return {}
    if not isinstance(sale_price, int) or isinstance(sale_price, bool) or sale_price < 1000:
        return {}
    now_dt = now or datetime.now(KST)
    if not skip_lowchart and iid_s.isdigit():
        try:
            lc_raw = fetch(f"{LOWCHART}/{pid_s}-{iid_s}")
            lc_res = _parse_lowchart_market_stats(lc_raw, pid_s, iid_s, vid_s, sale_price, now_dt)
            if lc_res:
                return lc_res
        except Exception:
            pass
    if not skip_dealbago:
        db_url = f"{DEALBAGO}/coupang/{pid_s}?opt={vid_s}" if vid_s.isdigit() else f"{DEALBAGO}/coupang/{pid_s}"
        try:
            db_raw = fetch(db_url)
            db_res = _parse_dealbago_market_stats(db_raw, pid_s, iid_s, vid_s, sale_price, now_dt)
            if db_res:
                return db_res
        except Exception:
            pass
    if not skip_geniealert and iid_s.isdigit() and vid_s.isdigit():
        ga_path = f"/goods/detail/{pid_s}"
        if _is_allowed_geniealert_path(ga_path):
            try:
                ga_raw = fetch(f"{GENIEALERT}{ga_path}?itemId={iid_s}&vendorItemId={vid_s}")
                ga_res = _parse_geniealert_market_stats(ga_raw, pid_s, iid_s, vid_s, sale_price, now_dt)
                if ga_res:
                    return ga_res
            except Exception:
                pass
    if local_baseline_lookup is not None:
        try:
            local_res = local_baseline_lookup(pid_s, iid_s, vid_s, sale_price, now_dt)
            if isinstance(local_res, dict) and int(local_res.get("comparison_price") or 0) >= 1000:
                out = dict(local_res)
                out.setdefault("baseline_source", "local_db")
                if not (
                    out.get("live_price_source") == "coupang_api"
                    and out.get("extracted_shipping")
                    and out.get("shipping_unconfirmed") is False
                ):
                    out["shipping_unconfirmed"] = True
                    out["extracted_shipping"] = ""
                return out
        except Exception:
            pass
    return {}


def _invoke_local_baseline_fallback(local_baseline_lookup, pid, iid, vid, price, now, *, api_verified_price: bool) -> Optional[dict]:
    if local_baseline_lookup is None:
        return None
    try:
        raw = local_baseline_lookup(pid, iid, vid, price, now)
    except Exception:
        return None
    if not isinstance(raw, dict):
        return None
    comp_p = int(raw.get("comparison_price") or 0)
    if comp_p < 1000:
        return None
    out = dict(raw)
    out.setdefault("baseline_source", "local_db")
    out.setdefault("extracted_price", price)
    api_ship_ok = bool(
        out.get("live_price_source") == "coupang_api"
        and str(out.get("extracted_shipping") or "").strip()
        and out.get("shipping_unconfirmed") is False
    )
    if not api_ship_ok:
        out["shipping_unconfirmed"] = True
        out["extracted_shipping"] = ""
        if not api_verified_price:
            out["skip_reason"] = "unconfirmed_shipping"
            out["needs_shipping_verification"] = True
            out.pop("coupang_url", None)
            return out
    if str(pid).isdigit() and str(iid).isdigit() and str(vid).isdigit():
        out.setdefault("coupang_url", f"https://www.coupang.com/vp/products/{pid}?itemId={iid}&vendorItemId={vid}")
    if out.get("coupang_url"):
        return out
    return None


def _chart_detail_with_fallback(
    pid,
    iid,
    vid,
    price,
    fetch,
    now,
    strict_automated=False,
    api_verified_price=False,
    min_reviews=50,
    min_rating=4.3,
    prefetched_dealbago_raw=None,
    allow_coupon_below_observed=False,
    discovery_quote=False,
    near_low_pct=103,
    skip_lowchart=False,
    skip_geniealert=False,
    skip_dealbago=False,
    local_baseline_lookup=None,
):
    """로우차트 1차 검증 후 403/쿨다운/미등록/지연/오류 시 딜바고(2차) → 지니알림(3차) → 로컬 DB(4차)로 검증한다."""
    lowchart_res = None
    lowchart_err = None
    if skip_lowchart:
        lowchart_res = {"skip_reason": "lowchart_blocked"}
    else:
        try:
            lowchart_res = _chart_detail(
                pid,
                iid,
                vid,
                price,
                fetch,
                now,
                strict_automated=strict_automated,
                api_verified_price=api_verified_price,
                min_reviews=min_reviews,
                min_rating=min_rating,
                allow_coupon_below_observed=allow_coupon_below_observed,
                discovery_quote=discovery_quote,
                near_low_pct=near_low_pct,
            )
        except Exception as exc:
            lowchart_err = exc

    if isinstance(lowchart_res, dict) and lowchart_res.get("coupang_url"):
        if prefetched_dealbago_raw is not None and not lowchart_res.get("price_history_points"):
            prefetched_pts = _extract_validated_dealbago_series(prefetched_dealbago_raw, pid, iid, vid, price, now)
            if prefetched_pts:
                lowchart_res["price_history_points"] = prefetched_pts
        return lowchart_res

    allow_fallback = False
    soft_discovery_fallback = False
    allow_local_tier4 = False
    if skip_lowchart:
        allow_fallback = True
        allow_local_tier4 = True
    elif lowchart_err is not None:
        status = _http_status(lowchart_err)
        allow_fallback = not discovery_quote or (
            (status is not None and (status in (403, 408, 425, 429, 430) or status >= 500))
            or (status is None and isinstance(lowchart_err, OSError))
        )
        allow_local_tier4 = allow_fallback
    elif isinstance(lowchart_res, dict):
        skip_r = lowchart_res.get("skip_reason")
        if skip_r in ("lowchart_missing", "stale_quote", "lowchart_blocked"):
            allow_fallback = True
            allow_local_tier4 = True
        elif skip_r == "no_baseline_yet":
            allow_fallback = True
            soft_discovery_fallback = bool(discovery_quote)
            allow_local_tier4 = True
        elif skip_r == "unconfirmed_price":
            other = set((lowchart_res.get("price_check") or {}).get("other_reasons") or [])
            if not (other & _PERMANENT_CHART_REJECTIONS):
                allow_fallback = True
                soft_discovery_fallback = bool(discovery_quote)
                allow_local_tier4 = False

    if not allow_fallback:
        if lowchart_err is not None:
            raise lowchart_err
        return lowchart_res

    if skip_dealbago:
        db_res = {"skip_reason": "dealbago_blocked"}
    else:
        db_res = _dealbago_detail(
            pid,
            iid,
            vid,
            price,
            fetch,
            now,
            strict_automated=strict_automated,
            api_verified_price=api_verified_price,
            prefetched_raw=prefetched_dealbago_raw,
            near_low_pct=near_low_pct,
        )
    if isinstance(db_res, dict) and db_res.get("coupang_url"):
        return db_res
    if (
        prefetched_dealbago_raw is not None
        and isinstance(db_res, dict)
        and db_res.get("skip_reason") in _PERMANENT_CHART_REJECTIONS
    ):
        return db_res

    # 3차 옵션 단위 가격 이력 오라클: 지니알림 (배송 정보 미제공 → API 검증 전에는 shipping 비움)
    if skip_geniealert:
        ga_res = {"skip_reason": "geniealert_blocked"}
    else:
        ga_res = _geniealert_detail(
            pid,
            iid,
            vid,
            price,
            fetch,
            now,
            strict_automated=strict_automated,
            api_verified_price=api_verified_price,
            near_low_pct=near_low_pct,
        )
    if isinstance(ga_res, dict) and ga_res.get("coupang_url"):
        return ga_res
    if isinstance(ga_res, dict) and ga_res.get("needs_shipping_verification"):
        return ga_res
    if not soft_discovery_fallback and isinstance(ga_res, dict) and ga_res.get("skip_reason") in _DEFINITIVE_ORACLE_REJECTIONS:
        return ga_res

    if soft_discovery_fallback and lowchart_res is not None:
        if allow_local_tier4:
            local_res = _invoke_local_baseline_fallback(
                local_baseline_lookup, pid, iid, vid, price, now, api_verified_price=api_verified_price
            )
            if local_res is not None:
                return local_res
        return lowchart_res

    # 4차 외부 의존성 없는 로컬 DB 기준선 폴백 (배송비 미확인 엄격 유지)
    if allow_local_tier4:
        local_res = _invoke_local_baseline_fallback(
            local_baseline_lookup, pid, iid, vid, price, now, api_verified_price=api_verified_price
        )
        if local_res is not None:
            return local_res

    db_skip = db_res.get("skip_reason") if isinstance(db_res, dict) else ""
    ga_skip = ga_res.get("skip_reason") if isinstance(ga_res, dict) else ""
    _weak_db = ("dealbago_unavailable", "dealbago_blocked", "no_baseline_yet", "")
    _weak_ga = ("geniealert_unavailable", "geniealert_blocked", "no_baseline_yet", "")

    if lowchart_res is not None:
        if lowchart_res.get("skip_reason") == "lowchart_blocked":
            if isinstance(db_res, dict) and db_skip not in _weak_db:
                return db_res
            if isinstance(ga_res, dict) and ga_skip not in _weak_ga:
                return ga_res
            if isinstance(db_res, dict) and db_skip != "dealbago_blocked":
                return db_res
            if isinstance(ga_res, dict) and ga_skip != "geniealert_blocked":
                return ga_res
        return lowchart_res
    if isinstance(db_res, dict) and db_skip not in _weak_db:
        return db_res
    if isinstance(ga_res, dict) and ga_skip not in _weak_ga:
        return ga_res
    raise lowchart_err


def select_dealspot_rotation_paths(now=None) -> tuple:
    """30분 슬롯마다 딜스팟 보조 분야 1개를 순환 선택한다."""
    now_dt = now or datetime.now(KST)
    now_kst = now_dt.astimezone(KST) if now_dt.tzinfo else now_dt.replace(tzinfo=KST)
    slot = int(now_kst.timestamp()) // 1800 % len(DEALSPOT_CATEGORY_PATHS)
    return (DEALSPOT_CATEGORY_PATHS[slot],)


def _extract_dealspot_option_ids(href: str) -> tuple:
    """딜스팟 외부 제휴 링크에서 순수 숫자 상품/옵션 ID만 뽑고 제휴 태그(lptag 등)는 모두 버린다."""
    parts = urlsplit(str(href or "").strip())
    host = (parts.hostname or "").lower()
    if not (host == "coupang.com" or host.endswith(".coupang.com")):
        return ("", "", "")
    q = parse_qs(parts.query)
    pid = (q.get("pageKey") or q.get("productId") or [""])[0].strip()
    if not pid.isdigit():
        m = re.search(r"/(?:vp|vm)/products/(\d+)", parts.path)
        pid = m.group(1) if m else ""
    iid = (q.get("itemId") or [""])[0].strip()
    vid = (q.get("vendorItemId") or [""])[0].strip()
    if not (pid.isdigit() and iid.isdigit() and vid.isdigit()):
        return ("", "", "")
    return (pid, iid, vid)


def _extract_dealspot_card_price(card) -> int:
    text = card.get_text(" ", strip=True)
    # '30일 최저가 252,200원'보다 앞에 나오는 현재 판매가를 우선 추출한다.
    cleaned = re.sub(r"30일\s*최저가\s*[\d,]+\s*원", "", text)
    m = re.search(r"(\d[\d,]*)\s*원", cleaned)
    if not m:
        m = re.search(r"(\d[\d,]*)\s*원", text)
    if not m:
        return 0
    price = int(m.group(1).replace(",", ""))
    return price if price >= 1000 else 0


def _extract_dealspot_cards(soup) -> list:
    rows = []
    for card in soup.select("article.deal-results-card"):
        main_a = card.select_one("a.deal-results-main[href]")
        buy_a = card.select_one("a[href*='AFFSDP']") or card.select_one("a[href*='coupang.com']")
        if not main_a or not buy_a:
            continue
        raw_detail = str(main_a.get("href") or "").strip()
        if raw_detail.startswith("/"):
            detail_url = DEALSPOT + raw_detail
        else:
            detail_url = raw_detail
        d_parts = urlsplit(detail_url)
        if d_parts.scheme != "https" or (d_parts.hostname or "").lower() != "deal.korea-inc.com" or not d_parts.path.startswith("/deal/"):
            continue
        pid, iid, vid = _extract_dealspot_option_ids(str(buy_a.get("href") or ""))
        if not pid:
            continue
        price = _extract_dealspot_card_price(card)
        if price < 1000:
            continue
        img = card.select_one("img[alt]")
        title = str(img.get("alt") or "").strip() if img else ""
        if not title:
            title_el = card.select_one("h2, h3, .deal-results-title")
            title = title_el.get_text(" ", strip=True) if title_el else main_a.get_text(" ", strip=True)
        if not title:
            continue
        rows.append({
            "id": f"dealspot_{pid}_{iid}_{vid}_{price}",
            "source": "dealspot",
            "link": detail_url,
            "title": title,
            "product_id": pid,
            "item_id": iid,
            "vendor_item_id": vid,
            "listed_price": price,
        })
    return rows


def list_dealspot_candidates(fetch, extra_paths=None) -> list:
    """딜스팟 공개 목록(/deals/?view=drop + 순환 분야 1곳)에서 쿠팡 상품 후보를 수집한다."""
    soup = BeautifulSoup(_raw_to_text(fetch(DEALSPOT + DEALSPOT_LIST_PATH)), "html.parser")
    if not soup.select("article.deal-results-card"):
        raise ValueError("딜스팟 목록 형식을 확인할 수 없음")
    seen_keys = set()
    out = []
    for row in _extract_dealspot_cards(soup):
        opt = (row["product_id"], row["item_id"], row["vendor_item_id"])
        if opt in seen_keys:
            continue
        seen_keys.add(opt)
        out.append(row)
    paths_to_fetch = select_dealspot_rotation_paths() if extra_paths is None else tuple(extra_paths)
    for extra_path in paths_to_fetch:
        try:
            extra_soup = BeautifulSoup(_raw_to_text(fetch(DEALSPOT + extra_path)), "html.parser")
            for row in _extract_dealspot_cards(extra_soup):
                opt = (row["product_id"], row["item_id"], row["vendor_item_id"])
                if opt in seen_keys:
                    continue
                seen_keys.add(opt)
                out.append(row)
        except Exception:
            pass
    return out


def _parse_dealspot_history(soup, now: datetime) -> tuple:
    """딜스팟 상세 차트(#kid-price-chart-v5-1)에서 일별 최저가, 현재가, 수집 시각을 추출한다."""
    chart = soup.select_one("#kid-price-chart-v5-1, [data-history]")
    if not chart:
        return [], 0, None
    raw_cur = str(chart.get("data-current-price") or "").strip().replace(",", "")
    current_price = int(raw_cur) if raw_cur.isdigit() and int(raw_cur) >= 1000 else 0
    raw_collected = str(chart.get("data-last-collected") or "").strip()
    last_collected = None
    if re.fullmatch(r"\d+(?:\.\d+)?", raw_collected):
        try:
            last_collected = datetime.fromtimestamp(float(raw_collected), tz=KST)
        except (ValueError, OSError, OverflowError):
            last_collected = None
    now_kst = now.astimezone(KST) if now.tzinfo else now.replace(tzinfo=KST)
    cutoff = now_kst.date() - timedelta(days=35)
    by_day = {}
    try:
        items = json.loads(str(chart.get("data-history") or "[]"))
    except ValueError:
        items = []
    if isinstance(items, list):
        for pt in items:
            if not isinstance(pt, dict):
                continue
            t_val = pt.get("t")
            p_val = pt.get("p")
            if isinstance(t_val, bool) or isinstance(p_val, bool):
                continue
            try:
                dt = datetime.fromtimestamp(float(t_val), tz=KST).date()
                price = int(p_val)
            except (TypeError, ValueError, OSError, OverflowError):
                continue
            if cutoff <= dt <= now_kst.date() and price >= 1000:
                by_day[dt] = min(by_day.get(dt, price), price)
    daily_pts = [(d.isoformat(), by_day[d]) for d in sorted(by_day)]
    return daily_pts, current_price, last_collected


def parse_dealspot_candidate(
    row,
    fetch,
    *,
    live_price_search=None,
    pre_search_filter=None,
    now=None,
    skip_lowchart=False,
    skip_geniealert=False,
    skip_dealbago=False,
    local_baseline_lookup=None,
) -> dict:
    """딜스팟 후보를 순수 쿠팡 URL로 재조립하고 로우차트·딜바고로 엄격히 교차검증한다."""
    now_dt = now or datetime.now(KST)
    now_kst = now_dt.astimezone(KST) if now_dt.tzinfo else now_dt.replace(tzinfo=KST)
    detail_url = str((row or {}).get("link") or "").strip()
    d_parts = urlsplit(detail_url)
    if d_parts.scheme != "https" or (d_parts.hostname or "").lower() != "deal.korea-inc.com" or not d_parts.path.startswith("/deal/"):
        return {"skip_reason": "unverified_option"}
    soup = BeautifulSoup(_raw_to_text(fetch(detail_url)), "html.parser")
    aff_anchors = soup.select("a[href*='AFFSDP']") or soup.select("a[href*='coupang.com']")
    opt_set = set()
    for a in aff_anchors:
        parsed_opt = _extract_dealspot_option_ids(str(a.get("href") or ""))
        if parsed_opt[0]:
            opt_set.add(parsed_opt)
    if len(opt_set) != 1:
        return {"skip_reason": "unverified_option"}
    pid, iid, vid = next(iter(opt_set))
    row_opt = (
        str(row.get("product_id") or "").strip(),
        str(row.get("item_id") or "").strip(),
        str(row.get("vendor_item_id") or "").strip(),
    )
    if any(row_opt) and row_opt != (pid, iid, vid):
        return {"skip_reason": "unverified_option"}
    canonical_url = f"https://www.coupang.com/vp/products/{pid}?itemId={iid}&vendorItemId={vid}"

    ds_points, current_price, last_collected = _parse_dealspot_history(soup, now_kst)
    listed = int(row.get("listed_price") or 0)
    if current_price < 1000 or (listed >= 1000 and current_price != listed):
        return {"skip_reason": "unconfirmed_price"}
    if last_collected is None:
        return {"skip_reason": "stale_quote"}
    age_sec = (now_kst - last_collected).total_seconds()
    stale_rescue = False
    if age_sec < -300:
        return {"skip_reason": "stale_quote"}
    if age_sec > DEALSPOT_MAX_STALE_HOURS * 3600:
        if live_price_search is not None and age_sec <= DEALSPOT_API_RESCUE_MAX_STALE_HOURS * 3600:
            stale_rescue = True
        else:
            return {"skip_reason": "stale_quote"}

    h1 = soup.select_one("h1")
    h1_title = h1.get_text(" ", strip=True) if h1 else str(row.get("title") or "").strip()

    detail = _chart_detail_with_fallback(
        pid,
        iid,
        vid,
        current_price,
        fetch,
        now_kst,
        strict_automated=True,
        min_reviews=DEALBAGO_MIN_REVIEWS,
        min_rating=DEALBAGO_MIN_RATING,
        discovery_quote=False,
        skip_lowchart=skip_lowchart,
        skip_geniealert=skip_geniealert,
        skip_dealbago=skip_dealbago,
        local_baseline_lookup=local_baseline_lookup,
    )
    if not (isinstance(detail, dict) and detail.get("coupang_url")):
        if (stale_rescue or _should_attempt_api_rescue(detail)) and live_price_search is not None:
            baseline_detail = lookup_api_verified_chart_baseline(
                pid,
                iid,
                vid,
                current_price,
                fetch,
                now_kst,
                min_reviews=DEALBAGO_MIN_REVIEWS,
                min_rating=DEALBAGO_MIN_RATING,
                skip_lowchart=skip_lowchart,
                skip_geniealert=skip_geniealert,
                skip_dealbago=skip_dealbago,
                local_baseline_lookup=local_baseline_lookup,
            )
            if not (isinstance(baseline_detail, dict) and baseline_detail.get("coupang_url")):
                return baseline_detail if isinstance(baseline_detail, dict) else {"skip_reason": "no_baseline_yet"}
            if int(baseline_detail.get("comparison_price") or 0) <= current_price:
                return {"skip_reason": "low_discount"}
            if pre_search_filter is not None and not pre_search_filter(baseline_detail):
                return {"skip_reason": "low_discount"}
            api_chk = verify_live_offer_via_search(
                pid, iid, vid, current_price, baseline_detail.get("extracted_title") or h1_title, live_price_search
            )
            if not api_chk.get("ok"):
                if api_chk.get("transient_error"):
                    return {"transient_error": True, "error_reason": api_chk.get("error_reason", "partner_search_error")}
                if api_chk.get("skip_reason") == "confirmed_price_mismatch":
                    return {"skip_reason": "unconfirmed_price"}
                return {"skip_reason": api_chk.get("skip_reason") or "unverified_option"}
            baseline_detail["extracted_shipping"] = api_chk["shipping"]
            baseline_detail["live_price_source"] = "coupang_api"
            detail = baseline_detail
        else:
            return detail if isinstance(detail, dict) else {"skip_reason": "no_baseline_yet"}
    elif stale_rescue and live_price_search is not None:
        if pre_search_filter is not None and not pre_search_filter(detail):
            return {"skip_reason": "low_discount"}
        api_chk = verify_live_offer_via_search(
            pid, iid, vid, current_price, detail.get("extracted_title") or h1_title, live_price_search
        )
        if not api_chk.get("ok"):
            if api_chk.get("transient_error"):
                return {"transient_error": True, "error_reason": api_chk.get("error_reason", "partner_search_error")}
            if api_chk.get("skip_reason") == "confirmed_price_mismatch":
                return {"skip_reason": "unconfirmed_price"}
            return {"skip_reason": api_chk.get("skip_reason") or "unverified_option"}
        detail = dict(detail)
        detail["extracted_shipping"] = api_chk["shipping"]
        detail["live_price_source"] = "coupang_api"

    comp_price = int(detail.get("comparison_price") or 0)
    if comp_price <= current_price:
        return {"skip_reason": "low_discount"}

    out = dict(detail)
    out["coupang_url"] = canonical_url
    out["extracted_price"] = current_price
    out["source"] = "dealspot"
    if not str(out.get("extracted_title") or "").strip():
        out["extracted_title"] = h1_title
    if not out.get("price_history_points") and len(ds_points) >= 7:
        out["price_history_points"] = ds_points
    return out


def _extract_dealbago_community_cards(soup) -> list:
    """딜바고 커뮤니티 핫딜 탭 목록에서 쇼핑몰이 정확히 '쿠팡'인 글만 추출한다."""
    rows = []
    for card in soup.select('a[href^="/deal/"]'):
        href = str(card.get("href") or "").strip()
        m = re.fullmatch(r"/deal/(\d+)", href)
        if not m:
            continue
        full_text = card.get_text(" ", strip=True)
        if not full_text or "판매종료" in full_text:
            continue
        badges = [sp.get_text(" ", strip=True) for sp in card.select("span") if sp.get_text(" ", strip=True)]
        if len(badges) < 3 or badges[1] != "쿠팡" or badges[2] not in _DEALBAGO_COMM_ORIGINS:
            continue
        title_el = card.select_one("h2, h3, p")
        title = title_el.get_text(" ", strip=True) if title_el else ""
        if not title:
            title = full_text
            for b in badges[:4]:
                if title.startswith(b):
                    title = title[len(b):].strip()
            title = re.sub(r"\s*\d[\d,]*\s*원.*$", "", title).strip()
        if not title:
            continue
        rows.append({
            "id": f"dealbago_comm_{m.group(1)}",
            "source": "dealbago_comm",
            "origin": badges[2],
            "title": title,
            "link": DEALBAGO + href,
        })
    return rows


def list_dealbago_community_candidates(fetch, *, extra_paths=None) -> list:
    """딜바고 커뮤니티 핫딜 탭(/, /?q=쿠팡, 순환 카테고리 1개)에서 쿠팡 핫딜 후보를 모은다."""
    soup = BeautifulSoup(_raw_to_text(fetch(DEALBAGO + "/")), "html.parser")
    if not soup.select('a[href^="/deal/"]'):
        raise ValueError("딜바고 커뮤니티 목록 형식을 확인할 수 없음")
    rows = {}
    for row in _extract_dealbago_community_cards(soup):
        rows.setdefault(row["id"], row)
    rot_paths = select_dealbago_comm_rotation_paths() if extra_paths is None else tuple(extra_paths)
    for extra_path in ("/?q=%EC%BF%A0%ED%8C%A1",) + rot_paths:
        try:
            extra_soup = BeautifulSoup(_raw_to_text(fetch(DEALBAGO + extra_path)), "html.parser")
            for row in _extract_dealbago_community_cards(extra_soup):
                rows.setdefault(row["id"], row)
        except Exception:
            pass
    return sorted(
        rows.values(),
        key=lambda r: int(str(r.get("id") or "0").rsplit("_", 1)[-1]),
        reverse=True,
    )


def _dealbago_comm_origin_url(soup) -> str:
    """딜바고 커뮤니티 상세 페이지에서 원글 URL을 추출한다."""
    for a in soup.select("a[href]"):
        href = str(a.get("href") or "").strip()
        if not href.startswith("https://"):
            continue
        if "원본글" in a.get_text(" ", strip=True):
            return href
    for a in soup.select("a[href]"):
        href = str(a.get("href") or "").strip()
        sp = urlsplit(href)
        if sp.scheme == "https" and (sp.hostname or "").lower() in _ORIGIN_ALLOWED_HOSTS:
            return href
    return ""


def _dealbago_comm_buy_url(soup) -> str:
    """딜바고 커뮤니티 상세 페이지에서 쿠팡 구매 링크를 추출한다."""
    coupang_hosts = {"link.coupang.com", "coupa.ng", "www.coupang.com", "m.coupang.com", "coupang.com"}
    exact = next(
        (str(a.get("href") or "").strip() for a in soup.select("a[href]") if a.get_text(" ", strip=True) == "구매하기"),
        "",
    )
    if exact:
        return exact
    container = soup.select_one("main") or soup
    aff = container.select_one("a[href*='AFFSDP']")
    if aff and aff.get("href"):
        return str(aff.get("href")).strip()
    for a in container.select("a[href]"):
        href = str(a.get("href") or "").strip()
        sp = urlsplit(href)
        if sp.scheme == "https" and (sp.hostname or "").lower() in coupang_hosts:
            return href
    return ""


def parse_dealbago_community_candidate(
    url,
    fetch,
    clean_url,
    now=None,
    *,
    live_price_search=None,
    pre_search_filter=None,
    skip_lowchart=False,
    skip_geniealert=False,
    skip_dealbago=False,
    local_baseline_lookup=None,
) -> dict:
    """딜바고 커뮤니티 핫딜(/deal/<id>)에서 제휴 태그를 제거하고 로우차트·딜바고 시세로 교차검증한다."""
    now_dt = now or datetime.now(KST)
    now_kst = now_dt.astimezone(KST) if now_dt.tzinfo else now_dt.replace(tzinfo=KST)
    parsed_page = urlsplit(str(url or "").strip())
    if (
        parsed_page.scheme != "https"
        or (parsed_page.hostname or "").lower() != "dealbago.com"
        or not re.fullmatch(r"/deal/\d+", parsed_page.path)
    ):
        return {"skip_reason": "unverified_source"}
    try:
        raw_page = fetch(url)
    except Exception as exc:
        if _http_status(exc) in (404, 410):
            return {"skip_reason": "unavailable_offer"}
        raise
    soup = BeautifulSoup(_raw_to_text(raw_page), "html.parser")
    records = _records(soup)
    product = records.get("Product")
    if not isinstance(product, dict):
        if "BreadcrumbList" in records or soup.select_one("h1") is not None:
            return {"skip_reason": "unavailable_offer"}
        return {"transient_error": True, "error_reason": "unknown_product_page"}
    offers = product.get("offers")
    if not isinstance(offers, dict):
        return {"skip_reason": "unavailable_offer"}
    if (offers.get("seller") or {}).get("name") != "쿠팡":
        return {"skip_reason": "unverified_source"}
    if offers.get("priceCurrency") != "KRW":
        return {"skip_reason": "unavailable_offer"}
    if str(offers.get("availability") or "").rsplit("/", 1)[-1] != "InStock":
        return {"skip_reason": "unavailable_offer"}
    price = _price(product)
    if price < 1000:
        return {"skip_reason": "unavailable_offer"}

    time_el = soup.select_one("time[datetime]")
    raw_dt = str(time_el.get("datetime") or "").strip() if time_el else ""
    try:
        posted_dt = datetime.fromisoformat(raw_dt.replace("Z", "+00:00"))
    except ValueError:
        return {"skip_reason": "unknown_date"}
    posted_kst = posted_dt.astimezone(KST) if posted_dt.tzinfo else posted_dt.replace(tzinfo=KST)
    age = now_kst - posted_kst
    if not timedelta(minutes=-5) <= age <= timedelta(minutes=DEALBAGO_COMM_MAX_AGE_MINUTES):
        return {"skip_reason": "expired"}

    origin_url = _dealbago_comm_origin_url(soup)
    orig_sp = urlsplit(origin_url)
    orig_host = (orig_sp.hostname or "").lower()
    if orig_sp.scheme != "https" or orig_host not in _ORIGIN_ALLOWED_HOSTS:
        return {"skip_reason": "unverified_source"}
    if orig_host in ("quasarzone.com", "www.quasarzone.com") and "/qb_partnersaleinfo/" in orig_sp.path:
        return {"skip_reason": "unverified_source"}
    if orig_host == "cafe.naver.com" and "/cafes/29434212/articles/" not in orig_sp.path:
        return {"skip_reason": "unverified_source"}

    buy = _dealbago_comm_buy_url(soup)
    parsed = urlsplit(buy)
    if parsed.scheme == "https" and parsed.hostname == "click.linkprice.com":
        tu = parse_qs(parsed.query).get("tu", [""])[0]
        if tu:
            buy = tu
            parsed = urlsplit(buy)
    coupang_hosts = {"link.coupang.com", "coupa.ng", "www.coupang.com", "m.coupang.com", "coupang.com"}
    if parsed.scheme != "https" or (parsed.hostname or "").lower() not in coupang_hosts:
        return {"skip_reason": "no_link"}
    if (parsed.hostname or "").lower() == "link.coupang.com" and parsed.path == "/re/AFFSDP":
        query = parse_qs(parsed.query)
        pid = str((query.get("pageKey") or [""])[0] or "").strip()
    else:
        canonical, pid = clean_url(buy)
        if (parsed.hostname or "").lower() in {"link.coupang.com", "coupa.ng"} and canonical == buy and not pid:
            return {"transient_error": True, "error_reason": "shortlink_resolve_failed"}
        query = parse_qs(urlsplit(canonical).query)
    iid = str((query.get("itemId") or [""])[0] or "").strip()
    vid = str((query.get("vendorItemId") or [""])[0] or "").strip()

    if pid.isdigit() and vid.isdigit() and not iid.isdigit():
        desc = str(product.get("description") or "")
        m_iid = re.search(rf"쿠팡상품번호\s*:\s*{re.escape(pid)}\s*-\s*(\d+)", desc)
        if m_iid:
            iid = m_iid.group(1)
        else:
            try:
                cp_raw = _raw_to_text(fetch(f"{DEALBAGO}/coupang/{pid}?opt={vid}"))
                cp_soup = BeautifulSoup(cp_raw, "html.parser")
                db_pid, db_iid, db_vid, conflict = _extract_dealbago_option_ids(
                    cp_soup, _decode_next_flight_text(cp_raw), pid
                )
                if not conflict and db_pid == pid and db_vid == vid and db_iid.isdigit():
                    iid = db_iid
            except Exception:
                pass
    elif pid.isdigit() and iid.isdigit() and not vid.isdigit():
        try:
            cp_raw = _raw_to_text(fetch(f"{DEALBAGO}/coupang/{pid}"))
            cp_soup = BeautifulSoup(cp_raw, "html.parser")
            db_pid, db_iid, db_vid, conflict = _extract_dealbago_option_ids(
                cp_soup, _decode_next_flight_text(cp_raw), pid
            )
            if not conflict and db_pid == pid and db_iid == iid and db_vid.isdigit():
                vid = db_vid
        except Exception:
            pass

    if not pid.isdigit() or not iid.isdigit():
        return {"skip_reason": "unverified_option"}
    if not vid.isdigit():
        return {"skip_reason": "source_vendor_missing"}
    canonical_url = f"https://www.coupang.com/vp/products/{pid}?itemId={iid}&vendorItemId={vid}"

    primary = _chart_detail_with_fallback(
        pid,
        iid,
        vid,
        price,
        fetch,
        now_kst,
        strict_automated=False,
        min_reviews=50,
        min_rating=4.3,
        allow_coupon_below_observed=False,
        discovery_quote=True,
        skip_lowchart=skip_lowchart,
        skip_geniealert=skip_geniealert,
        skip_dealbago=skip_dealbago,
        local_baseline_lookup=local_baseline_lookup,
    )
    if (
        isinstance(primary, dict)
        and not primary.get("coupang_url")
        and live_price_search is not None
        and _should_attempt_api_rescue(primary)
    ):
        baseline_detail = _chart_detail_with_fallback(
            pid,
            iid,
            vid,
            price,
            fetch,
            now_kst,
            strict_automated=False,
            api_verified_price=True,
            min_reviews=50,
            min_rating=4.3,
            skip_lowchart=skip_lowchart,
            skip_geniealert=skip_geniealert,
            skip_dealbago=skip_dealbago,
            local_baseline_lookup=local_baseline_lookup,
        )
        if isinstance(baseline_detail, dict) and baseline_detail.get("coupang_url"):
            comp_p = int(baseline_detail.get("comparison_price") or 0)
            drop_pct = ((comp_p - price) * 100 // comp_p) if comp_p > price >= 1000 else 0
            save_won = comp_p - price if comp_p > price else 0
            if drop_pct >= 10 and save_won >= 1000:
                if pre_search_filter is None or pre_search_filter(baseline_detail):
                    api_chk = verify_live_offer_via_search(
                        pid, iid, vid, price, baseline_detail.get("extracted_title") or "", live_price_search
                    )
                    if api_chk.get("ok"):
                        baseline_detail["coupang_url"] = canonical_url
                        baseline_detail["source"] = "dealbago_comm"
                        baseline_detail["extracted_price"] = price
                        baseline_detail["extracted_shipping"] = api_chk["shipping"]
                        baseline_detail["live_price_source"] = "coupang_api"
                        return baseline_detail
                    if api_chk.get("skip_reason") == "confirmed_price_mismatch":
                        return {
                            "skip_reason": "confirmed_price_mismatch",
                            "price_check": {
                                "option": f"{pid}-{iid}",
                                "reported": price,
                                "observed": api_chk.get("observed_price"),
                                "other_reasons": ["api_verified_mismatch"],
                            },
                        }
    if isinstance(primary, dict) and primary.get("coupang_url"):
        out = dict(primary)
        out["coupang_url"] = canonical_url
        out["source"] = "dealbago_comm"
        out["extracted_price"] = price
        return out
    return primary


def list_whatdeal_candidates(fetch, *, now=None) -> list:
    """왓딜 공개 RSS(/rss.xml)에서 최근 쿠팡 핫딜 후보만 추출한다(/api/, /go/ 미사용)."""
    now_dt = now or datetime.now(KST)
    now_kst = now_dt.astimezone(KST) if now_dt.tzinfo else now_dt.replace(tzinfo=KST)
    raw = fetch(WHATDEAL + WHATDEAL_RSS_PATH)
    raw_bytes = raw.encode("utf-8", errors="replace") if isinstance(raw, str) else raw
    try:
        root = ET.fromstring(raw_bytes)
    except ET.ParseError as exc:
        raise ValueError("왓딜 RSS 형식을 확인할 수 없음") from exc
    items = root.findall(".//item")
    if not items:
        raise ValueError("왓딜 RSS 형식을 확인할 수 없음")

    rows = {}
    for item in items:
        title = str(item.findtext("title") or "").strip()
        link = str(item.findtext("link") or "").strip()
        desc = str(item.findtext("description") or "").strip()
        pub_raw = str(item.findtext("pubDate") or "").strip()
        if not title or not link or not desc:
            continue
        sp = urlsplit(link)
        if sp.scheme != "https" or (sp.hostname or "").lower() != "whatdeal.kr":
            continue
        m_slug = re.match(r"^/share/([a-z0-9_]+)_(\d+)(?:/|$)", sp.path)
        if not m_slug:
            continue
        comm, post_id = m_slug.group(1), m_slug.group(2)
        if comm not in _WHATDEAL_ORIGIN_MAP:
            continue
        parts = [p.strip() for p in desc.split("·")]
        if len(parts) < 2 or parts[1] not in ("쿠팡", "쿠팡 해외직구", "쿠팡 로켓직구"):
            continue
        m_price = re.search(r"(\d[\d,]*)\s*원", parts[0])
        if not m_price:
            continue
        price = int(m_price.group(1).replace(",", ""))
        if price < 1000:
            continue
        try:
            posted_dt = email.utils.parsedate_to_datetime(pub_raw)
            posted_kst = posted_dt.astimezone(KST) if posted_dt.tzinfo else posted_dt.replace(tzinfo=KST)
        except (TypeError, ValueError, IndexError):
            continue
        age = now_kst - posted_kst
        if not timedelta(minutes=-10) <= age <= timedelta(minutes=WHATDEAL_MAX_AGE_MINUTES):
            continue
        deal_id = f"whatdeal_{comm}_{post_id}"
        rows.setdefault(deal_id, {
            "id": deal_id,
            "source": "whatdeal",
            "origin": _WHATDEAL_ORIGIN_MAP[comm],
            "title": title,
            "link": link,
            "listed_price": price,
            "pub_date": posted_kst.isoformat(),
        })
    return list(rows.values())


def _is_whatdeal_share_ended(soup, raw_text: str = "") -> bool:
    if soup.select_one(".ended-overlay, .main-img.is-ended, .btn-buy.ended") is not None:
        return True
    for el in soup.select(".badge, .status, .bb-hot.ended, h1, h2"):
        txt = el.get_text(" ", strip=True)
        if re.search(r"종료된\s*딜|판매\s*종료|품절", txt):
            return True
    return False


def _whatdeal_buy_url(soup, raw_text: str) -> str:
    coupang_hosts = {"link.coupang.com", "coupa.ng", "www.coupang.com", "m.coupang.com", "coupang.com"}
    m = re.search(
        r'const\s+_shareData\s*=\s*\{.*?["\']?url["\']?\s*:\s*["\'](https?://[^"\']+)["\']',
        raw_text,
        re.S,
    )
    if m:
        cand = m.group(1).strip()
        sp = urlsplit(cand)
        if sp.scheme == "https" and (sp.hostname or "").lower() in coupang_hosts:
            return cand
    for a in soup.select("a[href]"):
        href = str(a.get("href") or "").strip()
        if href.startswith("/go/"):
            continue
        sp = urlsplit(href)
        if sp.scheme == "https" and (sp.hostname or "").lower() in coupang_hosts:
            return href
    return ""


def parse_whatdeal_candidate(
    row,
    fetch,
    clean_url,
    now=None,
    *,
    live_price_search=None,
    pre_search_filter=None,
    skip_lowchart=False,
    skip_geniealert=False,
    skip_dealbago=False,
    local_baseline_lookup=None,
) -> dict:
    """왓딜 /share/ 페이지에서 원글·쿠팡 링크를 검증하고 로우차트·딜바고 시세로 교차검증한다."""
    now_dt = now or datetime.now(KST)
    now_kst = now_dt.astimezone(KST) if now_dt.tzinfo else now_dt.replace(tzinfo=KST)
    is_row = isinstance(row, dict)
    url = str(row.get("link") if is_row else row or "").strip()
    sp = urlsplit(url)
    if sp.scheme != "https" or (sp.hostname or "").lower() != "whatdeal.kr" or not sp.path.startswith("/share/"):
        return {"skip_reason": "unverified_source"}
    try:
        raw_page = fetch(url)
    except Exception as exc:
        if _http_status(exc) in (404, 410):
            return {"skip_reason": "unavailable_offer"}
        raise
    text = _raw_to_text(raw_page)
    soup = BeautifulSoup(text, "html.parser")
    if _is_whatdeal_share_ended(soup, text):
        return {"skip_reason": "unavailable_offer"}

    records = _records(soup)
    article = records.get("Article") if isinstance(records.get("Article"), dict) else {}
    pub_iso = str((row.get("pub_date") if is_row else "") or article.get("datePublished") or "").strip()
    if not pub_iso:
        return {"skip_reason": "expired"}
    try:
        posted_dt = datetime.fromisoformat(pub_iso.replace("Z", "+00:00"))
    except ValueError:
        return {"skip_reason": "expired"}
    posted_kst = posted_dt.astimezone(KST) if posted_dt.tzinfo else posted_dt.replace(tzinfo=KST)
    if not timedelta(minutes=-10) <= (now_kst - posted_kst) <= timedelta(minutes=WHATDEAL_MAX_AGE_MINUTES):
        return {"skip_reason": "expired"}

    origin_url = ""
    for a in soup.select("a[href]"):
        href = str(a.get("href") or "").strip()
        if not href.startswith("https://"):
            continue
        if "원문" in a.get_text(" ", strip=True):
            origin_url = href
            break
    if not origin_url:
        for a in soup.select("a[href]"):
            href = str(a.get("href") or "").strip()
            osp = urlsplit(href)
            if osp.scheme == "https" and (osp.hostname or "").lower() in _ORIGIN_ALLOWED_HOSTS:
                origin_url = href
                break
    orig_sp = urlsplit(origin_url)
    orig_host = (orig_sp.hostname or "").lower()
    if orig_sp.scheme != "https" or orig_host not in _ORIGIN_ALLOWED_HOSTS:
        return {"skip_reason": "unverified_source"}
    if orig_host in ("quasarzone.com", "www.quasarzone.com") and "/qb_partnersaleinfo/" in orig_sp.path:
        return {"skip_reason": "unverified_source"}
    if orig_host == "cafe.naver.com" and "/cafes/29434212/articles/" not in orig_sp.path:
        return {"skip_reason": "unverified_source"}

    price = int(row.get("listed_price") or 0) if is_row else 0
    if price < 1000:
        desc_txt = str(article.get("description") or "") or soup.get_text(" ", strip=True)
        m_p = re.search(r"(\d[\d,]*)\s*원", desc_txt)
        price = int(m_p.group(1).replace(",", "")) if m_p else 0
    if price < 1000:
        return {"skip_reason": "unavailable_offer"}

    buy = _whatdeal_buy_url(soup, text)
    if not buy:
        return {"skip_reason": "no_link"}
    parsed = urlsplit(buy)
    coupang_hosts = {"link.coupang.com", "coupa.ng", "www.coupang.com", "m.coupang.com", "coupang.com"}
    if parsed.scheme != "https" or (parsed.hostname or "").lower() not in coupang_hosts:
        return {"skip_reason": "no_link"}
    if (parsed.hostname or "").lower() == "link.coupang.com" and parsed.path == "/re/AFFSDP":
        query = parse_qs(parsed.query)
        pid = str((query.get("pageKey") or [""])[0] or "").strip()
    else:
        canonical, pid = clean_url(buy)
        if (parsed.hostname or "").lower() in {"link.coupang.com", "coupa.ng"} and canonical == buy and not pid:
            return {"transient_error": True, "error_reason": "shortlink_resolve_failed"}
        query = parse_qs(urlsplit(canonical).query)
    iid = str((query.get("itemId") or [""])[0] or "").strip()
    vid = str((query.get("vendorItemId") or [""])[0] or "").strip()

    if pid.isdigit() and vid.isdigit() and not iid.isdigit():
        try:
            cp_raw = _raw_to_text(fetch(f"{DEALBAGO}/coupang/{pid}?opt={vid}"))
            cp_soup = BeautifulSoup(cp_raw, "html.parser")
            db_pid, db_iid, db_vid, conflict = _extract_dealbago_option_ids(
                cp_soup, _decode_next_flight_text(cp_raw), pid
            )
            if not conflict and db_pid == pid and db_vid == vid and db_iid.isdigit():
                iid = db_iid
        except Exception:
            pass
    elif pid.isdigit() and iid.isdigit() and not vid.isdigit():
        try:
            cp_raw = _raw_to_text(fetch(f"{DEALBAGO}/coupang/{pid}"))
            cp_soup = BeautifulSoup(cp_raw, "html.parser")
            db_pid, db_iid, db_vid, conflict = _extract_dealbago_option_ids(
                cp_soup, _decode_next_flight_text(cp_raw), pid
            )
            if not conflict and db_pid == pid and db_iid == iid and db_vid.isdigit():
                vid = db_vid
        except Exception:
            pass

    if not pid.isdigit() or not iid.isdigit():
        return {"skip_reason": "unverified_option"}
    if not vid.isdigit():
        return {"skip_reason": "source_vendor_missing"}
    canonical_url = f"https://www.coupang.com/vp/products/{pid}?itemId={iid}&vendorItemId={vid}"

    primary = _chart_detail_with_fallback(
        pid,
        iid,
        vid,
        price,
        fetch,
        now_kst,
        strict_automated=False,
        min_reviews=50,
        min_rating=4.3,
        allow_coupon_below_observed=False,
        discovery_quote=True,
        skip_lowchart=skip_lowchart,
        skip_geniealert=skip_geniealert,
        skip_dealbago=skip_dealbago,
        local_baseline_lookup=local_baseline_lookup,
    )
    if (
        isinstance(primary, dict)
        and not primary.get("coupang_url")
        and live_price_search is not None
        and _should_attempt_api_rescue(primary)
    ):
        baseline_detail = _chart_detail_with_fallback(
            pid,
            iid,
            vid,
            price,
            fetch,
            now_kst,
            strict_automated=False,
            api_verified_price=True,
            min_reviews=50,
            min_rating=4.3,
            skip_lowchart=skip_lowchart,
            skip_geniealert=skip_geniealert,
            skip_dealbago=skip_dealbago,
            local_baseline_lookup=local_baseline_lookup,
        )
        if isinstance(baseline_detail, dict) and baseline_detail.get("coupang_url"):
            comp_p = int(baseline_detail.get("comparison_price") or 0)
            drop_pct = ((comp_p - price) * 100 // comp_p) if comp_p > price >= 1000 else 0
            save_won = comp_p - price if comp_p > price else 0
            if drop_pct >= 10 and save_won >= 1000:
                if pre_search_filter is None or pre_search_filter(baseline_detail):
                    api_chk = verify_live_offer_via_search(
                        pid, iid, vid, price, baseline_detail.get("extracted_title") or "", live_price_search
                    )
                    if api_chk.get("ok"):
                        baseline_detail["coupang_url"] = canonical_url
                        baseline_detail["source"] = "whatdeal"
                        baseline_detail["extracted_price"] = price
                        baseline_detail["extracted_shipping"] = api_chk["shipping"]
                        baseline_detail["live_price_source"] = "coupang_api"
                        return baseline_detail
                    if api_chk.get("skip_reason") == "confirmed_price_mismatch":
                        return {
                            "skip_reason": "confirmed_price_mismatch",
                            "price_check": {
                                "option": f"{pid}-{iid}",
                                "reported": price,
                                "observed": api_chk.get("observed_price"),
                                "other_reasons": ["api_verified_mismatch"],
                            },
                        }
    if isinstance(primary, dict) and primary.get("coupang_url"):
        out = dict(primary)
        out["coupang_url"] = canonical_url
        out["source"] = "whatdeal"
        out["extracted_price"] = price
        return out
    return primary


_OHMYGET_REJECT_TOKENS = ("종료", "품절", "마감", "쿠팡이츠", "가격 확인", "멀티상품 기획전")


def _parse_iso_age_minutes(iso_str: str, now_dt: datetime) -> Optional[int]:
    raw = str(iso_str or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        now_utc = now_dt.astimezone(timezone.utc) if now_dt.tzinfo else now_dt.replace(tzinfo=KST).astimezone(timezone.utc)
        return int((now_utc - dt.astimezone(timezone.utc)).total_seconds() // 60)
    except ValueError:
        return None


def _is_coupang_target_url(raw_url: str) -> bool:
    sp = urlsplit(str(raw_url or "").strip())
    if sp.scheme != "https":
        return False
    host = (sp.hostname or "").lower()
    path = sp.path or ""
    return bool(
        (host in {"www.coupang.com", "m.coupang.com", "coupang.com"} and "/vp/products/" in path)
        or (host == "link.coupang.com" and path.startswith(("/a/", "/re/")))
        or host == "coupa.ng"
    )


def _canonicalize_coupang_url_or_raw(raw_url: str) -> str:
    """제3자 제휴 태그를 제거하고 pid/iid/vid가 모두 있으면 순수 쿠팡 URL로 재조립한다."""
    s = str(raw_url or "").strip()
    if not s or not _is_coupang_target_url(s):
        return ""
    pid, iid, vid = _extract_dealspot_option_ids(s)
    if pid.isdigit() and iid.isdigit() and vid.isdigit():
        return f"https://www.coupang.com/vp/products/{pid}?itemId={iid}&vendorItemId={vid}"
    return s


def _extract_ohmyget_embedded_deals(raw_html: str) -> Dict[str, Dict[str, Any]]:
    """HTML에 내장된 오마이겟 쿠팡 카드 JSON 메타를 data-deal-id별로 추출한다."""
    unesc = _html.unescape(str(raw_html or ""))
    decoder = json.JSONDecoder()
    found: Dict[str, Dict[str, Any]] = {}
    for m in re.finditer(r'\{"id"\s*:\s*"([^"]+)"', unesc):
        try:
            obj, _ = decoder.raw_decode(unesc, m.start())
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        oid = str(obj.get("id") or "").strip()
        if not oid or oid in found:
            continue
        if "go_url" in obj or "mall_name" in obj or "price_label" in obj:
            found[oid] = obj
    return found


def list_ohmyget_candidates(
    fetch,
    *,
    seen=None,
    now=None,
    community_resolver=None,
    mass_resolver=None,
    include_unresolved: bool = False,
) -> List[Dict[str, Any]]:
    """오마이겟 /mall/coupang 목록 HTML에서 구형 a[href^='/go/out'] 및 신형 <article data-deal-id> + 내장 JSON 카드를 파싱한다.
    ohmyget robots.txt 규정에 따라 /go/ 및 /api/는 절대 직접 호출하지 않는다.
    """
    now_dt = now or datetime.now(KST)
    now_kst = now_dt.astimezone(KST) if now_dt.tzinfo else now_dt.replace(tzinfo=KST)
    external_seen = set(seen or ())
    raw_html = _raw_to_text(fetch(OHMYGET_LIST_URL))
    soup = BeautifulSoup(raw_html, "html.parser")
    rows: List[Dict[str, Any]] = []
    emitted_ids = set()

    # 1) 구형 /go/out?u=...&id=... 형식 (robots.txt 준수: URL 문자열에서 u=만 추출)
    groups: Dict[str, Dict[str, Any]] = {}
    for a in soup.select("a[href^='/go/out']"):
        href = str(a.get("href") or "")
        qs = parse_qs(urlsplit(href).query)
        target = str((qs.get("u") or [""])[0] or "").strip()
        deal_id = str((qs.get("id") or [""])[0] or "").strip()
        if not deal_id or not target or not _is_coupang_target_url(target):
            continue
        rec = groups.setdefault(
            deal_id,
            {"deal_id": deal_id, "target": target, "anchor": a, "texts": []},
        )
        txt = " ".join(a.get_text(" ", strip=True).split())
        if txt and txt not in rec["texts"]:
            rec["texts"].append(txt)

    embedded = _extract_ohmyget_embedded_deals(raw_html)
    for deal_id, rec in groups.items():
        row_id = f"ohmyget_{deal_id}"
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
        card_text = " ".join(card.get_text(" | ", strip=True).split())
        if any(tok in card_text for tok in _OHMYGET_REJECT_TOKENS):
            continue
        meta = embedded.get(deal_id) or {}
        posted_at = str(meta.get("posted_at") or "").strip()
        age_min = _parse_iso_age_minutes(posted_at, now_kst) if posted_at else None
        if age_min is None:
            age_min = _parse_korean_relative_age_minutes(card_text)
        if age_min is not None and (age_min < -10 or age_min > OHMYGET_MAX_AGE_MINUTES):
            continue
        price = 0
        price_src = str(meta.get("price_label") or card_text)
        m_price = re.search(r"(\d[\d,]{2,})\s*원", price_src)
        if not m_price:
            m_price = re.search(r"(\d[\d,]{2,})\s*원", card_text)
        if m_price:
            try:
                price = int(m_price.group(1).replace(",", ""))
            except ValueError:
                price = 0
        if price < 1000:
            continue
        title_cands = [t for t in rec["texts"] if len(t) >= 4 and "바로" not in t]
        title = str(meta.get("title") or "").strip() or (max(title_cands, key=len) if title_cands else "")
        if not title or any(tok in title for tok in _OHMYGET_REJECT_TOKENS):
            continue
        origin = deal_id.split("-", 1)[0].strip().lower() if "-" in deal_id else "unknown"
        rows.append({
            "id": row_id,
            "title": title,
            "link": OHMYGET_LIST_URL,
            "raw_coupang_url": _canonicalize_coupang_url_or_raw(rec["target"]),
            "listed_price": price,
            "origin": origin,
            "age_minutes": age_min,
            "votes": 0,
            "downvotes": 0,
            "comments": 0,
        })
        emitted_ids.add(deal_id)

    # 2) 신형 <article data-deal-id="..."> + 내장 JSON 메타 (coupang-mass-* 및 커뮤니티 링크 카드)
    card_order: List[str] = []
    article_map: Dict[str, Any] = {}
    for art in soup.select("article[data-deal-id]"):
        did = str(art.get("data-deal-id") or "").strip()
        if did and did not in article_map:
            article_map[did] = art
            card_order.append(did)
    for did in embedded:
        if did not in article_map:
            card_order.append(did)

    for deal_id in card_order:
        if deal_id in emitted_ids:
            continue
        row_id = f"ohmyget_{deal_id}"
        if row_id in external_seen:
            continue
        art = article_map.get(deal_id)
        meta = embedded.get(deal_id) or {}
        mall_name = str(meta.get("mall_name") or "").strip()
        if mall_name and "쿠팡" not in mall_name:
            continue
        card_text = " ".join(art.get_text(" | ", strip=True).split()) if art is not None else ""
        if mall_name == "" and art is not None and "쿠팡" not in card_text:
            continue
        title = str(meta.get("title") or "").strip()
        if not title and art is not None:
            for a in art.select("a[href]"):
                t_cand = " ".join(a.get_text(" ", strip=True).split())
                if len(t_cand) >= 4 and "원문" not in t_cand and "바로" not in t_cand:
                    title = t_cand
                    break
        if not title or any(tok in card_text for tok in _OHMYGET_REJECT_TOKENS) or any(tok in title for tok in _OHMYGET_REJECT_TOKENS):
            continue
        posted_at = str(meta.get("posted_at") or "").strip()
        age_min = _parse_iso_age_minutes(posted_at, now_kst) if posted_at else None
        if age_min is None and card_text:
            age_min = _parse_korean_relative_age_minutes(card_text)
        if age_min is not None and (age_min < -10 or age_min > OHMYGET_MAX_AGE_MINUTES):
            continue
        price = 0
        for p_blob in (str(meta.get("price_label") or ""), card_text):
            m_price = re.search(r"(\d[\d,]{2,})\s*원", p_blob)
            if m_price:
                try:
                    price = int(m_price.group(1).replace(",", ""))
                except ValueError:
                    price = 0
                if price >= 1000:
                    break
        if price < 1000:
            continue

        go_url = str(meta.get("go_url") or "").strip()
        if not go_url and art is not None:
            go_a = art.select_one("a[href^='/go/']")
            go_url = str(go_a.get("href") or "").strip() if go_a else ""
        origin_url = ""
        raw_cp = ""
        mass_pid = ""
        if go_url.startswith("/go/out"):
            u_val = str((parse_qs(urlsplit(go_url).query).get("u") or [""])[0] or "").strip()
            if _is_coupang_target_url(u_val):
                raw_cp = _canonicalize_coupang_url_or_raw(u_val)
            else:
                u_sp = urlsplit(u_val)
                if u_sp.scheme == "https" and (u_sp.hostname or "").lower() in _ORIGIN_ALLOWED_HOSTS:
                    origin_url = u_val
        if not origin_url and art is not None:
            for a in art.select("a[href^='https://']"):
                cand_u = str(a.get("href") or "").strip()
                c_sp = urlsplit(cand_u)
                if (c_sp.hostname or "").lower() in _ORIGIN_ALLOWED_HOSTS:
                    origin_url = cand_u
                    break
        m_mass = re.fullmatch(r"coupang-mass-(\d+)", deal_id) or re.fullmatch(r"/go/coupang-mass-(\d+)", go_url)
        if m_mass:
            mass_pid = m_mass.group(1)

        # 외부 /go/ 호출 없이, 허용된 리졸버가 반환한 순수 쿠팡 URL만 반영
        if not raw_cp and mass_pid and mass_resolver is not None:
            try:
                cand_cp = str(mass_resolver(mass_pid, title, price) or "").strip()
            except Exception:
                cand_cp = ""
            if cand_cp and _is_coupang_target_url(cand_cp):
                c_pid, c_iid, c_vid = _extract_dealspot_option_ids(cand_cp)
                if c_pid == mass_pid and c_iid.isdigit() and c_vid.isdigit():
                    raw_cp = f"https://www.coupang.com/vp/products/{c_pid}?itemId={c_iid}&vendorItemId={c_vid}"
        elif not raw_cp and origin_url and community_resolver is not None:
            try:
                cand_cp = str(community_resolver(origin_url) or "").strip()
            except Exception:
                cand_cp = ""
            raw_cp = _canonicalize_coupang_url_or_raw(cand_cp)

        if not raw_cp and not include_unresolved:
            continue
        if not raw_cp and not (mass_pid or origin_url):
            continue

        origin = "coupang_mass" if mass_pid else (deal_id.split("-", 1)[0].strip().lower() if "-" in deal_id else "unknown")
        item_row: Dict[str, Any] = {
            "id": row_id,
            "title": title,
            "link": OHMYGET_LIST_URL,
            "raw_coupang_url": raw_cp,
            "listed_price": price,
            "origin": origin,
            "age_minutes": age_min,
            "votes": 0,
            "downvotes": 0,
            "comments": 0,
        }
        if mass_pid:
            item_row["product_id"] = mass_pid
        if origin_url:
            item_row["origin_url"] = origin_url
        rows.append(item_row)
        emitted_ids.add(deal_id)
    return rows


def parse_ohmyget_candidate(
    row: Dict[str, Any],
    fetch,
    resolve_url,
    *,
    live_price_search=None,
    pre_search_filter=None,
    market_baseline_lookup=None,
    community_resolver=None,
    mass_resolver=None,
    now=None,
    skip_lowchart=False,
    skip_geniealert=False,
    skip_dealbago=False,
    local_baseline_lookup=None,
) -> dict:
    """오마이겟 쿠팡 후보를 순수 쿠팡 URL로 재조립하고 로우차트·딜바고·지니알림(또는 시세 DB·에누리+예산 내 검색)으로 검증한다."""
    now_dt = now or datetime.now(KST)
    now_kst = now_dt.astimezone(KST) if now_dt.tzinfo else now_dt.replace(tzinfo=KST)
    price = int((row or {}).get("listed_price") or 0)
    if price < 1000:
        return {"skip_reason": "unconfirmed_price"}
    raw_cp = str((row or {}).get("raw_coupang_url") or "").strip()
    if raw_cp and not _is_coupang_target_url(raw_cp):
        raw_cp = ""
    if not raw_cp:
        mass_pid = str((row or {}).get("product_id") or "").strip()
        origin_url = str((row or {}).get("origin_url") or "").strip()
        if mass_pid.isdigit() and mass_resolver is not None:
            try:
                cand_cp = str(mass_resolver(mass_pid, str(row.get("title") or ""), price) or "").strip()
            except Exception:
                cand_cp = ""
            if cand_cp and _is_coupang_target_url(cand_cp):
                c_pid, c_iid, c_vid = _extract_dealspot_option_ids(cand_cp)
                if c_pid == mass_pid and c_iid.isdigit() and c_vid.isdigit():
                    raw_cp = f"https://www.coupang.com/vp/products/{c_pid}?itemId={c_iid}&vendorItemId={c_vid}"
        elif origin_url and community_resolver is not None:
            o_sp = urlsplit(origin_url)
            if o_sp.scheme == "https" and (o_sp.hostname or "").lower() in _ORIGIN_ALLOWED_HOSTS:
                try:
                    cand_cp = str(community_resolver(origin_url) or "").strip()
                except Exception:
                    cand_cp = ""
                raw_cp = _canonicalize_coupang_url_or_raw(cand_cp)
    if not raw_cp:
        return {"skip_reason": "no_link"}
    pid, iid, vid = _extract_dealspot_option_ids(raw_cp)
    if not (pid.isdigit() and iid.isdigit()):
        try:
            resolved_u, resolved_pid = resolve_url(raw_cp)
        except Exception:
            resolved_u, resolved_pid = raw_cp, ""
        if not _is_coupang_target_url(str(resolved_u or "")):
            return {"skip_reason": "no_link"}
        pid2, iid2, vid2 = _extract_dealspot_option_ids(str(resolved_u or raw_cp))
        pid = pid2 or str(resolved_pid or "")
        iid = iid2 or iid
        vid = vid2 or vid
    if not pid.isdigit() or not iid.isdigit():
        return {"skip_reason": "unverified_option"}
    if not vid.isdigit():
        return {"skip_reason": "source_vendor_missing"}
    canonical_url = f"https://www.coupang.com/vp/products/{pid}?itemId={iid}&vendorItemId={vid}"

    primary = _chart_detail_with_fallback(
        pid,
        iid,
        vid,
        price,
        fetch,
        now_kst,
        strict_automated=False,
        min_reviews=DEALBAGO_MIN_REVIEWS,
        min_rating=DEALBAGO_MIN_RATING,
        allow_coupon_below_observed=False,
        discovery_quote=True,
        skip_lowchart=skip_lowchart,
        skip_geniealert=skip_geniealert,
        skip_dealbago=skip_dealbago,
        local_baseline_lookup=local_baseline_lookup,
    )
    if (
        isinstance(primary, dict)
        and not primary.get("coupang_url")
        and live_price_search is not None
        and _should_attempt_api_rescue(primary)
    ):
        baseline_detail = _chart_detail_with_fallback(
            pid,
            iid,
            vid,
            price,
            fetch,
            now_kst,
            strict_automated=False,
            api_verified_price=True,
            min_reviews=DEALBAGO_MIN_REVIEWS,
            min_rating=DEALBAGO_MIN_RATING,
            skip_lowchart=skip_lowchart,
            skip_geniealert=skip_geniealert,
            skip_dealbago=skip_dealbago,
            local_baseline_lookup=local_baseline_lookup,
        )
        if isinstance(baseline_detail, dict) and baseline_detail.get("coupang_url"):
            comp_p = int(baseline_detail.get("comparison_price") or 0)
            drop_pct = ((comp_p - price) * 100 // comp_p) if comp_p > price >= 1000 else 0
            save_won = comp_p - price if comp_p > price else 0
            if drop_pct >= 10 and save_won >= 1000:
                if pre_search_filter is None or pre_search_filter(baseline_detail):
                    api_chk = verify_live_offer_via_search(
                        pid, iid, vid, price, baseline_detail.get("extracted_title") or str(row.get("title") or ""), live_price_search
                    )
                    if api_chk.get("ok"):
                        baseline_detail["coupang_url"] = canonical_url
                        baseline_detail["source"] = "ohmyget"
                        baseline_detail["extracted_price"] = price
                        baseline_detail["extracted_shipping"] = api_chk["shipping"]
                        baseline_detail["live_price_source"] = "coupang_api"
                        return baseline_detail
                    if api_chk.get("skip_reason") == "confirmed_price_mismatch":
                        return {
                            "skip_reason": "confirmed_price_mismatch",
                            "price_check": {
                                "option": f"{pid}-{iid}",
                                "reported": price,
                                "observed": api_chk.get("observed_price"),
                                "other_reasons": ["api_verified_mismatch"],
                            },
                        }
        elif primary.get("skip_reason") in ("lowchart_missing", "lowchart_blocked") and market_baseline_lookup is not None:
            mb = market_baseline_lookup(pid, iid, vid, price, str(row.get("title") or ""))
            if isinstance(mb, dict):
                if mb.get("is_fake_discount"):
                    return {"skip_reason": "low_discount"}
                comp_p = int(mb.get("comparison_price") or 0)
                if comp_p > price >= 1000:
                    drop_pct = (comp_p - price) * 100 // comp_p
                    save_won = comp_p - price
                    min_drop = 10 if comp_p >= 50_000 else 12
                    if min_drop <= drop_pct <= 60 and save_won >= 1500:
                        cand_stub = {
                            "coupang_url": canonical_url,
                            "source": "ohmyget",
                            "extracted_title": str(row.get("title") or ""),
                            "extracted_price": price,
                            "comparison_price": comp_p,
                            "comparison_label": str(mb.get("comparison_label") or ""),
                        }
                        if pre_search_filter is None or pre_search_filter(cand_stub):
                            api_chk = verify_live_offer_via_search(
                                pid, iid, vid, price, cand_stub["extracted_title"], live_price_search
                            )
                            if api_chk.get("ok"):
                                cand_stub["extracted_shipping"] = api_chk["shipping"]
                                cand_stub["live_price_source"] = "coupang_api"
                                return cand_stub
                            if api_chk.get("skip_reason") == "confirmed_price_mismatch":
                                return {
                                    "skip_reason": "confirmed_price_mismatch",
                                    "price_check": {
                                        "option": f"{pid}-{iid}",
                                        "reported": price,
                                        "observed": api_chk.get("observed_price"),
                                        "other_reasons": ["api_verified_mismatch"],
                                    },
                                }
    if isinstance(primary, dict) and primary.get("coupang_url"):
        out = dict(primary)
        out["coupang_url"] = canonical_url
        out["source"] = "ohmyget"
        out["extracted_price"] = price
        return out
    return primary


def list_ohmyget_rss_candidates(
    fetch,
    *,
    max_items: int = 20,
    seen=None,
    now=None,
) -> List[Dict[str, Any]]:
    """오마이겟 /rss.xml에서 쿠팡 productId 시드(#coupang-mass-<pid>)와 가격을 추출한다.
    ohmyget robots.txt 규정을 엄격히 준수해 /go/ 및 /api/는 절대 호출하지 않으며,
    taca_id가 없는 toss-deal-* 항목은 건너뛴다.
    """
    now_dt = now or datetime.now(KST)
    now_kst = now_dt.astimezone(KST) if now_dt.tzinfo else now_dt.replace(tzinfo=KST)
    external_seen = set(seen or ())
    cap = max(0, int(max_items or 0))
    if cap <= 0:
        return []
    raw_xml = _raw_to_text(fetch(OHMYGET_RSS_URL))
    if not raw_xml.strip():
        return []
    try:
        root = ET.fromstring(raw_xml)
    except ET.ParseError:
        return []
    rows: List[Dict[str, Any]] = []
    seen_pids: set = set()
    for item in root.findall(".//item"):
        title = " ".join(str(item.findtext("title") or "").split())
        link = str(item.findtext("link") or "").strip()
        guid = str(item.findtext("guid") or "").strip()
        desc = " ".join(str(item.findtext("description") or "").split())
        pub_raw = str(item.findtext("pubDate") or "").strip()
        if not title or any(tok in title for tok in _OHMYGET_REJECT_TOKENS) or any(tok in desc for tok in _OHMYGET_REJECT_TOKENS):
            continue
        blob = f"{link} {guid}"
        m_pid = re.search(r"#coupang-mass-(\d+)", blob)
        if not m_pid:
            continue
        pid = m_pid.group(1)
        if not pid.isdigit() or pid in seen_pids:
            continue
        age_min = None
        if pub_raw:
            try:
                pub_dt = email.utils.parsedate_to_datetime(pub_raw)
                if pub_dt.tzinfo is None:
                    pub_dt = pub_dt.replace(tzinfo=timezone.utc)
                age_min = int((now_kst.astimezone(timezone.utc) - pub_dt.astimezone(timezone.utc)).total_seconds() // 60)
            except (TypeError, ValueError):
                age_min = None
            if age_min is not None and (age_min < -10 or age_min > OHMYGET_MAX_AGE_MINUTES):
                continue
        price = 0
        for p_src in (desc, title):
            m_price = re.search(r"특가가?\s*(\d[\d,]{2,})\s*원", p_src) or re.search(r"(\d[\d,]{2,})\s*원", p_src)
            if m_price:
                try:
                    price = int(m_price.group(1).replace(",", ""))
                except ValueError:
                    price = 0
                if price >= 1000:
                    break
        if price < 1000:
            continue
        row_id = f"ohmyget_rss_{pid}_{price}"
        if row_id in external_seen:
            continue
        safe_link = f"{OHMYGET}/deal/coupang-mass-{pid}"
        sp = urlsplit(link)
        if sp.scheme == "https" and (sp.hostname or "").lower() in ("ohmyget.com", "www.ohmyget.com") and not sp.path.startswith(("/go/", "/api/")):
            safe_link = link
        rows.append({
            "id": row_id,
            "source": "ohmyget_rss",
            "product_id": pid,
            "title": title,
            "link": safe_link,
            "listed_price": price,
            "origin": "coupang_mass",
            "age_minutes": age_min,
            "votes": 0,
            "downvotes": 0,
            "comments": 0,
        })
        seen_pids.add(pid)
        if len(rows) >= cap:
            break
    return rows


_HOTDEALMOEUM_ORIGIN_HOSTS = _ORIGIN_ALLOWED_HOSTS | {"city.kr", "www.city.kr"}
HOTDEALMOEUM_KR_ONLY_ORIGIN_HOSTS = frozenset({
    "city.kr",
    "www.city.kr",
    "ppomppu.co.kr",
    "www.ppomppu.co.kr",
    "m.ppomppu.co.kr",
    "arca.live",
    "eomisae.co.kr",
    "www.eomisae.co.kr",
    "fmkorea.com",
    "www.fmkorea.com",
    "m.fmkorea.com",
    "coolenjoy.net",
    "www.coolenjoy.net",
    "dogdrip.net",
    "www.dogdrip.net",
    "bbasak.com",
    "www.bbasak.com",
    "quasarzone.com",
    "www.quasarzone.com",
    "cafe.naver.com",
})
_HOTDEALMOEUM_SKIP_HOSTS = (
    "hotdealmoeum.com",
    "t.me",
    "telegram.me",
    "dongnemart.com",
)
_HOTDEALMOEUM_REJECT_TOKENS = ("종료", "품절", "마감", "쿠팡이츠", "가격 확인", "광고")


def _is_allowed_hotdealmoeum_path(path: str) -> bool:
    p = str(path or "").strip()
    if not p.startswith("/"):
        return False
    if any(p.startswith(prefix) for prefix in _HOTDEALMOEUM_DISALLOWED_PREFIXES):
        return False
    return p == "/" or p == "/rss.xml" or p.startswith("/seller/") or p.startswith("/deal/")


def _parse_hotdealmoeum_dt_age_minutes(text: str, now_kst: datetime) -> Optional[int]:
    m = re.search(r"(20\d{2}-\d{2}-\d{2})\s+(\d{2}:\d{2})", str(text or ""))
    if not m:
        return None
    try:
        dt = datetime.strptime(f"{m.group(1)} {m.group(2)}", "%Y-%m-%d %H:%M").replace(tzinfo=KST)
        return int((now_kst - dt).total_seconds() // 60)
    except ValueError:
        return None


def _is_hotdealmoeum_external_origin(url: str) -> bool:
    sp = urlsplit(str(url or "").strip())
    if sp.scheme not in ("http", "https"):
        return False
    host = (sp.hostname or "").lower()
    if not host:
        return False
    if any(host == h or host.endswith("." + h) for h in _HOTDEALMOEUM_SKIP_HOSTS):
        return False
    if sp.path.startswith(("/go/", "/api/")):
        return False
    if host not in _HOTDEALMOEUM_ORIGIN_HOSTS:
        return False
    if host in ("quasarzone.com", "www.quasarzone.com") and "/qb_partnersaleinfo/" in sp.path:
        return False
    if host == "cafe.naver.com" and "/cafes/29434212/articles/" not in sp.path:
        return False
    return True


def list_hotdealmoeum_candidates(
    fetch,
    *,
    max_items: int = 20,
    seen=None,
    now=None,
) -> List[Dict[str, Any]]:
    """핫딜모음 /seller/coupang (robots.txt 준수; /api/, /settings, /bookmarks, /alerts 차단)에서
    신규 쿠팡 후보를 수집하고 실패/공백 시 /rss.xml로 폴백한다.
    """
    now_dt = now or datetime.now(KST)
    now_kst = now_dt.astimezone(KST) if now_dt.tzinfo else now_dt.replace(tzinfo=KST)
    external_seen = set(seen or ())
    cap = max(0, int(max_items or 0))
    if cap <= 0:
        return []

    rows: List[Dict[str, Any]] = []
    emitted_ids: set = set()
    try:
        html_raw = _raw_to_text(fetch(HOTDEALMOEUM_COUPANG_URL))
    except Exception:
        html_raw = ""
    if html_raw:
        soup = BeautifulSoup(html_raw, "html.parser")
        for a in soup.select("a[href^='/deal/']"):
            href = str(a.get("href") or "").strip()
            sp = urlsplit(href)
            if not _is_allowed_hotdealmoeum_path(sp.path):
                continue
            m_id = re.fullmatch(r"/deal/(\d+)", sp.path)
            if not m_id:
                continue
            deal_num = m_id.group(1)
            row_id = f"hotdealmoeum_{deal_num}"
            if row_id in external_seen or row_id in emitted_ids:
                continue
            card_text = " ".join(a.get_text(" · ", strip=True).split())
            if not card_text and a.parent is not None:
                card_text = " ".join(a.parent.get_text(" · ", strip=True).split())
            if any(tok in card_text for tok in _HOTDEALMOEUM_REJECT_TOKENS):
                continue
            age_min = _parse_hotdealmoeum_dt_age_minutes(card_text, now_kst)
            if age_min is None:
                age_min = _parse_korean_relative_age_minutes(card_text)
            if age_min is not None and (age_min < -10 or age_min > HOTDEALMOEUM_MAX_AGE_MINUTES):
                continue
            m_price = re.search(r"(\d[\d,]{2,})\s*원", card_text)
            if not m_price:
                continue
            try:
                price = int(m_price.group(1).replace(",", ""))
            except ValueError:
                price = 0
            if price < 1000:
                continue
            parts = [p.strip() for p in re.split(r"[·|]", card_text) if p.strip()]
            title = parts[0] if parts else card_text
            if not title or len(title) < 2:
                continue
            rows.append({
                "id": row_id,
                "source": "hotdealmoeum",
                "title": title,
                "link": f"{HOTDEALMOEUM}{sp.path}",
                "listed_price": price,
                "origin": "hotdealmoeum",
                "age_minutes": age_min,
                "votes": 0,
                "downvotes": 0,
                "comments": 0,
            })
            emitted_ids.add(row_id)
            if len(rows) >= cap:
                return rows

    if not rows:
        try:
            rss_raw = _raw_to_text(fetch(HOTDEALMOEUM_RSS_URL))
            root = ET.fromstring(rss_raw) if rss_raw.strip() else None
        except (Exception, ET.ParseError):
            root = None
        if root is not None:
            for item in root.findall(".//item"):
                title = " ".join(str(item.findtext("title") or "").split())
                link = str(item.findtext("link") or "").strip()
                desc = " ".join(str(item.findtext("description") or "").split())
                cat = " ".join(str(item.findtext("category") or "").split())
                pub_raw = str(item.findtext("pubDate") or "").strip()
                blob = f"{title} {desc} {cat}".lower()
                if "쿠팡" not in blob and "coupang" not in blob:
                    continue
                if any(tok in blob for tok in _HOTDEALMOEUM_REJECT_TOKENS):
                    continue
                sp = urlsplit(link)
                if sp.scheme != "https" or (sp.hostname or "").lower() not in ("hotdealmoeum.com", "www.hotdealmoeum.com"):
                    continue
                if not _is_allowed_hotdealmoeum_path(sp.path):
                    continue
                m_id = re.fullmatch(r"/deal/(\d+)", sp.path)
                if not m_id:
                    continue
                row_id = f"hotdealmoeum_{m_id.group(1)}"
                if row_id in external_seen or row_id in emitted_ids:
                    continue
                age_min = None
                if pub_raw:
                    try:
                        pub_dt = email.utils.parsedate_to_datetime(pub_raw)
                        if pub_dt.tzinfo is None:
                            pub_dt = pub_dt.replace(tzinfo=timezone.utc)
                        age_min = int((now_kst.astimezone(timezone.utc) - pub_dt.astimezone(timezone.utc)).total_seconds() // 60)
                    except (TypeError, ValueError):
                        age_min = None
                    if age_min is not None and (age_min < -10 or age_min > HOTDEALMOEUM_MAX_AGE_MINUTES):
                        continue
                m_price = re.search(r"(\d[\d,]{2,})\s*원", desc) or re.search(r"(\d[\d,]{2,})\s*원", title)
                if not m_price:
                    continue
                try:
                    price = int(m_price.group(1).replace(",", ""))
                except ValueError:
                    price = 0
                if price < 1000:
                    continue
                rows.append({
                    "id": row_id,
                    "source": "hotdealmoeum",
                    "title": title,
                    "link": f"{HOTDEALMOEUM}{sp.path}",
                    "listed_price": price,
                    "origin": "hotdealmoeum",
                    "age_minutes": age_min,
                    "votes": 0,
                    "downvotes": 0,
                    "comments": 0,
                })
                emitted_ids.add(row_id)
                if len(rows) >= cap:
                    break
    return rows


def parse_hotdealmoeum_candidate(
    row,
    fetch,
    url_cleaner,
    *,
    live_price_search=None,
    pre_search_filter=None,
    now=None,
    skip_lowchart=False,
    skip_geniealert=False,
    skip_dealbago=False,
    local_baseline_lookup=None,
    skip_origin_hosts=None,
) -> dict:
    """핫딜모음 /deal/<id>에서 원문 커뮤니티 링크(hotdealmoeum·t.me·dongnemart 제외)를 추적해
    순수 쿠팡 URL을 추출하고 오라클(또는 로컬 DB)·API로 엄격히 교차검증한다. 배송비는 절대 추정하지 않는다.
    """
    now_dt = now or datetime.now(KST)
    now_kst = now_dt.astimezone(KST) if now_dt.tzinfo else now_dt.replace(tzinfo=KST)
    is_row = isinstance(row, dict)
    detail_url = str(row.get("link") if is_row else row or "").strip()
    sp = urlsplit(detail_url)
    if (
        sp.scheme != "https"
        or (sp.hostname or "").lower() not in ("hotdealmoeum.com", "www.hotdealmoeum.com")
        or not _is_allowed_hotdealmoeum_path(sp.path)
        or not re.fullmatch(r"/deal/\d+", sp.path)
    ):
        return {"skip_reason": "unverified_source"}
    try:
        raw_page = fetch(detail_url)
    except Exception as exc:
        if _http_status(exc) in (404, 410):
            return {"skip_reason": "unavailable_offer"}
        raise
    detail_text = _raw_to_text(raw_page)
    soup = BeautifulSoup(detail_text, "html.parser")
    if any(tok in (soup.title.get_text(" ", strip=True) if soup.title else "") for tok in ("종료", "품절", "마감")):
        return {"skip_reason": "unavailable_offer"}

    origin_url = ""
    for a in soup.select("a[href^='http']"):
        href = str(a.get("href") or "").strip()
        if _is_hotdealmoeum_external_origin(href):
            origin_url = href
            break
    if not origin_url:
        return {"skip_reason": "unverified_source"}
    origin_host = (urlsplit(origin_url).hostname or "").lower()
    if skip_origin_hosts and origin_host in skip_origin_hosts:
        return {"skip_reason": "kr_only_origin"}

    price = int(row.get("listed_price") or 0) if is_row else 0
    if price < 1000:
        m_price = re.search(r"(\d[\d,]{2,})\s*원", soup.get_text(" ", strip=True))
        price = int(m_price.group(1).replace(",", "")) if m_price else 0
    if price < 1000:
        return {"skip_reason": "unconfirmed_price"}

    try:
        orig_raw = fetch(origin_url)
    except Exception as exc:
        if _http_status(exc) in (404, 410):
            return {"skip_reason": "unavailable_offer"}
        raise
    orig_soup = BeautifulSoup(_raw_to_text(orig_raw), "html.parser")
    coupang_hosts = {"link.coupang.com", "coupa.ng", "www.coupang.com", "m.coupang.com", "coupang.com"}
    buy = ""
    for a in orig_soup.select("a[href]"):
        cand = str(a.get("href") or "").strip()
        csp = urlsplit(cand)
        if csp.scheme not in ("http", "https"):
            continue
        chost = (csp.hostname or "").lower()
        if chost == "click.linkprice.com":
            tu = parse_qs(csp.query).get("tu", [""])[0]
            if (urlsplit(tu).hostname or "").lower() in coupang_hosts:
                buy = tu
                break
        elif chost in coupang_hosts:
            buy = cand
            break
    if not buy:
        return {"skip_reason": "no_link"}

    parsed = urlsplit(buy)
    if (parsed.hostname or "").lower() == "link.coupang.com" and parsed.path == "/re/AFFSDP":
        query = parse_qs(parsed.query)
        pid = str((query.get("pageKey") or [""])[0] or "").strip()
    else:
        canonical, pid = url_cleaner(buy)
        if (parsed.hostname or "").lower() in {"link.coupang.com", "coupa.ng"} and canonical == buy and not pid:
            return {"transient_error": True, "error_reason": "shortlink_resolve_failed"}
        query = parse_qs(urlsplit(canonical).query)
    iid = str((query.get("itemId") or [""])[0] or "").strip()
    vid = str((query.get("vendorItemId") or [""])[0] or "").strip()

    if not skip_dealbago and pid.isdigit() and vid.isdigit() and not iid.isdigit():
        try:
            cp_raw = _raw_to_text(fetch(f"{DEALBAGO}/coupang/{pid}?opt={vid}"))
            cp_soup = BeautifulSoup(cp_raw, "html.parser")
            db_pid, db_iid, db_vid, conflict = _extract_dealbago_option_ids(
                cp_soup, _decode_next_flight_text(cp_raw), pid
            )
            if not conflict and db_pid == pid and db_vid == vid and db_iid.isdigit():
                iid = db_iid
        except Exception:
            pass
    elif not skip_dealbago and pid.isdigit() and iid.isdigit() and not vid.isdigit():
        try:
            cp_raw = _raw_to_text(fetch(f"{DEALBAGO}/coupang/{pid}"))
            cp_soup = BeautifulSoup(cp_raw, "html.parser")
            db_pid, db_iid, db_vid, conflict = _extract_dealbago_option_ids(
                cp_soup, _decode_next_flight_text(cp_raw), pid
            )
            if not conflict and db_pid == pid and db_iid == iid and db_vid.isdigit():
                vid = db_vid
        except Exception:
            pass

    if not pid.isdigit() or not iid.isdigit():
        return {"skip_reason": "unverified_option"}
    if not vid.isdigit():
        return {"skip_reason": "source_vendor_missing"}
    canonical_url = f"https://www.coupang.com/vp/products/{pid}?itemId={iid}&vendorItemId={vid}"

    primary = _chart_detail_with_fallback(
        pid,
        iid,
        vid,
        price,
        fetch,
        now_kst,
        strict_automated=False,
        min_reviews=50,
        min_rating=4.3,
        allow_coupon_below_observed=False,
        discovery_quote=True,
        skip_lowchart=skip_lowchart,
        skip_geniealert=skip_geniealert,
        skip_dealbago=skip_dealbago,
        local_baseline_lookup=local_baseline_lookup,
    )
    if (
        isinstance(primary, dict)
        and not primary.get("coupang_url")
        and live_price_search is not None
        and _should_attempt_api_rescue(primary)
    ):
        baseline_detail = _chart_detail_with_fallback(
            pid,
            iid,
            vid,
            price,
            fetch,
            now_kst,
            strict_automated=False,
            api_verified_price=True,
            min_reviews=50,
            min_rating=4.3,
            skip_lowchart=skip_lowchart,
            skip_geniealert=skip_geniealert,
            skip_dealbago=skip_dealbago,
            local_baseline_lookup=local_baseline_lookup,
        )
        if isinstance(baseline_detail, dict) and baseline_detail.get("coupang_url"):
            comp_p = int(baseline_detail.get("comparison_price") or 0)
            drop_pct = ((comp_p - price) * 100 // comp_p) if comp_p > price >= 1000 else 0
            save_won = comp_p - price if comp_p > price else 0
            if drop_pct >= 10 and save_won >= 1000:
                if pre_search_filter is None or pre_search_filter(baseline_detail):
                    api_chk = verify_live_offer_via_search(
                        pid,
                        iid,
                        vid,
                        price,
                        baseline_detail.get("extracted_title") or (str(row.get("title") or "") if is_row else ""),
                        live_price_search,
                    )
                    if api_chk.get("ok"):
                        baseline_detail["coupang_url"] = canonical_url
                        baseline_detail["source"] = "hotdealmoeum"
                        baseline_detail["origin_url"] = origin_url
                        baseline_detail["extracted_price"] = price
                        baseline_detail["extracted_shipping"] = api_chk["shipping"]
                        baseline_detail["shipping_unconfirmed"] = False
                        baseline_detail["live_price_source"] = "coupang_api"
                        return baseline_detail
                    if api_chk.get("skip_reason") == "confirmed_price_mismatch":
                        return {
                            "skip_reason": "confirmed_price_mismatch",
                            "price_check": {
                                "option": f"{pid}-{iid}",
                                "reported": price,
                                "observed": api_chk.get("observed_price"),
                                "other_reasons": ["api_verified_mismatch"],
                            },
                        }
    if isinstance(primary, dict) and primary.get("coupang_url"):
        out = dict(primary)
        out["coupang_url"] = canonical_url
        out["source"] = "hotdealmoeum"
        out["origin_url"] = origin_url
        out["extracted_price"] = price
        return out
    return primary
