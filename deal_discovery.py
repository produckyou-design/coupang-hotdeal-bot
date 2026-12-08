"""공개 상품 목록에서 후보를 찾고 동일 옵션의 가격 기록을 대조한다."""
import json
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup


JIRUM = "https://jirum-alarm.com"
DEALBAGO = "https://dealbago.com"
LOWCHART = "https://www.lowchart.com"
LOWCHART_MIN_REVIEWS = 300
LOWCHART_MIN_RATING = 4.5
DEALBAGO_MIN_REVIEWS = 150
DEALBAGO_MIN_RATING = 4.4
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


def list_candidates(source, fetch):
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
    rows = {}

    def _collect_cards(card_list, require_coupang: bool = False) -> None:
        for card in card_list:
            href = card.get("href", "")
            match = re.fullmatch(path, href)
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

    _collect_cards(cards, require_coupang=False)
    if source == "jirum":
        for extra_path in ("/trending/hot", "/search?q=%EC%BF%A0%ED%8C%A1"):
            try:
                extra_soup = BeautifulSoup(fetch(JIRUM + extra_path), "html.parser")
                _collect_cards(extra_soup.select(selector), require_coupang=True)
            except Exception:
                pass
    elif source == "dealbago":
        # 가전디지털(cat=1016) 10%+ 구간을 보조 스캔해 IT 기기 할인 후보를 보강한다.
        try:
            it_soup = BeautifulSoup(fetch(DEALBAGO + "/coupang?cat=1016&dc=10"), "html.parser")
            _collect_cards(it_soup.select(selector), require_coupang=False)
        except Exception:
            pass
    return list(rows.values())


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


def parse_candidate(url, fetch, clean_url, now=None):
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
    price = _price(product)
    if price < 1000:
        return {"skip_reason": "unavailable_offer"}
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
        if not timedelta(minutes=-5) <= age <= timedelta(hours=12):
            return {"skip_reason": "expired"}
        if (product["offers"].get("seller") or {}).get("name") != "쿠팡":
            return {"skip_reason": "unverified_source"}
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
    if url.startswith(DEALBAGO + "/") and urlsplit(url).path != f"/coupang/{pid}":
        return {"skip_reason": "unverified_option"}
    is_dealbago = url.startswith(DEALBAGO + "/")
    return _chart_detail(
        pid,
        iid,
        vid,
        price,
        fetch,
        now,
        strict_automated=is_dealbago,
        min_reviews=DEALBAGO_MIN_REVIEWS if is_dealbago else 50,
        min_rating=DEALBAGO_MIN_RATING if is_dealbago else 4.3,
    )


def list_price_drops(fetch):
    soup = BeautifulSoup(fetch(LOWCHART + "/price-drops"), "html.parser")
    cards = soup.select(".rc-card a.rc-card-meta-link")
    if not cards:
        raise ValueError("로우차트 급락 목록 형식을 확인할 수 없음")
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
        rows[key] = {"id": key, "link": LOWCHART + path, "title": title_el.get_text(" ", strip=True),
                     "vendor_item_id": vid, "listed_price": price}
    return list(rows.values())


def _parse_won_prop(raw) -> int:
    m = re.fullmatch(r"(\d+|\d{1,3}(?:,\d{3})+)\s*원", str(raw or "").strip())
    return int(m[1].replace(",", "")) if m else 0


def lookup_chart_baseline(pid, iid, vid, price, fetch, now=None):
    """커뮤니티 0% 상품의 로우차트 3주 평균·최저가 기준을 조회한다(쿠팡 검색 API 미사용)."""
    pid_s = str(pid or "").strip()
    iid_s = str(iid or "").strip()
    vid_s = str(vid or "").strip()
    if not pid_s.isdigit() or not iid_s.isdigit() or not isinstance(price, int) or price < 1000:
        return {"skip_reason": "unverified_option"}
    return _chart_detail(pid_s, iid_s, vid_s, price, fetch, now or datetime.now(KST), strict_automated=False)


def lookup_api_verified_chart_baseline(pid, iid, vid, api_price, fetch, now=None, *, min_reviews=50, min_rating=4.3):
    """쿠팡 파트너스 공식 API로 실시간 확인된 가격에 대해 로우차트 3주 평균·최저가 기준선을 조회한다."""
    pid_s = str(pid or "").strip()
    iid_s = str(iid or "").strip()
    vid_s = str(vid or "").strip()
    if not pid_s.isdigit() or not iid_s.isdigit() or not isinstance(api_price, int) or api_price < 1000:
        return {"skip_reason": "unverified_option"}
    return _chart_detail(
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
    )


def parse_price_drop(row, fetch, search, now=None):
    pid, iid = urlsplit(row["link"]).path[1:].split("-")
    vid, price = row["vendor_item_id"], row["listed_price"]
    detail = _chart_detail(
        pid,
        iid,
        vid,
        price,
        fetch,
        now or datetime.now(KST),
        strict_automated=True,
        min_reviews=LOWCHART_MIN_REVIEWS,
        min_rating=LOWCHART_MIN_RATING,
    )
    if not detail.get("coupang_url"):
        return detail
    title = detail["extracted_title"]
    # 모델 번호가 있는 가전·의류는 긴 상품 설명보다 모델명으로 검색해야 정확하다.
    model = re.search(r"\b([A-Za-z]{2,}[A-Za-z-]*\d{3,}[A-Za-z0-9]*)", title)
    keyword = f"{title.split()[0]} {model[1]}" if model else " ".join(title.split(",")[0].split()[:6])
    try:
        result = search(keyword, limit=10)
    except (RuntimeError, OSError):
        return {"transient_error": True, "error_reason": "partner_search_error"}
    if str(result.get("rCode")) != "0":
        return {"transient_error": True, "error_reason": "partner_search_error"}
    for item in (result.get("data") or {}).get("productData", []):
        url = urlsplit(item.get("productUrl") or "")
        query = parse_qs(url.query)
        if (url.scheme, url.hostname, url.path) != ("https", "link.coupang.com", "/re/AFFSDP"):
            continue
        if (str(item.get("productId")), query.get("pageKey"), query.get("itemId"), query.get("vendorItemId")) != (pid, [pid], [iid], [vid]):
            continue
        if item.get("productPrice") != price:
            return {"skip_reason": "unconfirmed_price"}
        if item.get("isFreeShipping") is not True and item.get("isRocket") is not True:
            return {"skip_reason": "unconfirmed_shipping"}
        if item.get("isFreeShipping") is not True:
            detail["extracted_shipping"] = "와우회원 무료배송"
        return detail
    return {"skip_reason": "unverified_option"}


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
):
    if not isinstance(price, int) or price < 1000:
        return {"skip_reason": "unavailable_offer"}
    chart_url = f"{LOWCHART}/{pid}-{iid}"
    try:
        raw_chart = fetch(chart_url)
    except Exception as exc:
        if _http_status(exc) in (404, 410):
            return {"skip_reason": "no_baseline_yet"}
        raise
    chart = BeautifulSoup(raw_chart, "html.parser")
    observed = _records(chart).get("Product", {})
    if not observed:
        return {"skip_reason": "no_baseline_yet"}
    if observed.get("sku") != f"{pid}-{iid}":
        return {"skip_reason": "unverified_option"}
    chart_price = _price(observed)
    seller = next((a for a in chart.select("a[data-lc-vendor-item-id]") if a.get_text(" ", strip=True) == "쿠팡에서 보기"), None)
    chart_vid = seller.get("data-lc-vendor-item-id", "") if seller else ""
    seller_matches = chart_vid.isdigit() and (not vid or chart_vid == vid)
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
        near_low_ok = min_price < 1000 or price * 100 <= min_price * 103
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
        ("unconfirmed_shipping", shipping in ("로켓배송", "무료배송")),
    )
    failed = list(dict.fromkeys(reason for reason, ok in checks if not ok))
    if not api_verified_price and chart_price != price:
        # 재시도는 기존 가격 판정을 따르고, 동일 후보의 나머지 확인 결과는 별도로 남긴다.
        if not vid:
            failed.append("source_vendor_missing")
        return {"skip_reason": "unconfirmed_price", "price_check": {
            "option": f"{pid}-{iid}", "reported": price, "observed": chart_price or None,
            "other_reasons": failed,
        }}
    if failed:
        return {"skip_reason": failed[0]}
    title = str(observed.get("name") or "").strip()
    if not title:
        return {"skip_reason": "unavailable_offer"}
    raw_images = observed.get("image")
    image_list = [raw_images] if isinstance(raw_images, str) else (raw_images if isinstance(raw_images, list) else [])
    image = next((v for v in image_list if isinstance(v, str)
                  and urlsplit(v).scheme == "https" and (urlsplit(v).hostname or "").endswith(".coupangcdn.com")), None)
    return {
        "coupang_url": f"https://www.coupang.com/vp/products/{pid}?itemId={iid}&vendorItemId={chart_vid}",
        "extracted_title": title, "extracted_price": price,
        "extracted_shipping": "와우회원 무료배송" if shipping == "로켓배송" else "무료배송",
        "body_text": "", "img_url": image, "comparison_price": avg_price,
        "observed_min": min_price, "observed_max": max_price,
        "review_count": review_count, "rating_value": rating_value,
    }
