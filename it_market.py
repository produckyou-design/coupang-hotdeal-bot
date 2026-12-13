"""IT·가전의 동일 옵션 시세와 발송 기준. 판매자가 표시한 정가는 사용하지 않는다."""
from datetime import date
import re
from statistics import median

from bs4 import BeautifulSoup
import deal_discovery


def minimums(base):
    if base < 50_000:
        return 25, 3_000
    if base < 300_000:
        return 20, 10_000
    return (15, 70_000) if base < 1_000_000 else (15, 150_000)


def reject_reason(base, low, price):
    if not (base >= low >= 1000 and price >= 1000):
        return "it_no_market"
    rate, won = minimums(base)
    if (base - price) * 100 < base * rate:
        return "it_rate"
    if base - price < won:
        return "it_savings"
    if price * 100 > low * 103:
        return "it_above_low"
    return ""


def external_snapshot(key, item_id, shipping, fetch):
    """다른 옵션의 이력이나 페이지 내 추천 상품의 가격을 가져오지 않는다."""
    _, pid, kind, option = key.split(":")
    url = f"{deal_discovery.DEALBAGO}/coupang/{pid}"
    if kind == "vid":
        url += f"?opt={option}"
    text = deal_discovery._raw_to_text(fetch(url))
    soup = BeautifulSoup(text, "html.parser")
    flight = deal_discovery._decode_next_flight_text(text)
    p, i, v, conflict = deal_discovery._extract_dealbago_option_ids(soup, flight, pid)
    if (conflict or p != pid or not v.isdigit() or not i.isdigit()
            or (v if kind == "vid" else i) != option or (item_id and i != str(item_id))):
        return [], 0
    head = soup.select_one("h1")
    if not head or re.search(r"조건부|유료\s*배송|착불", head.parent.get_text(" ", strip=True)):
        return [], 0
    label = deal_discovery._detect_dealbago_shipping(soup, flight)
    if label != {"free": "무료배송", "wow_free": "로켓배송"}.get(shipping):
        return [], 0
    offer = deal_discovery.dealbago_option_offer(soup, text, url, f"pid:{pid}:vid:{v}") or {}
    live = str(offer.get("price") or "")
    if (offer.get("priceCurrency") != "KRW" or not live.isdigit()
            or str(offer.get("availability")).rsplit("/", 1)[-1] != "InStock"):
        return [], 0
    return deal_discovery._parse_dealbago_history(text, flight), int(live)


def verify(db, key, item_id, shipping, price, now, fetch, *, require_quote):
    """최소 7개 실측일과 최근 일주일 표본을 요구한다. 당일·미래 가격은 비교에서 제외한다."""
    if not re.fullmatch(r"pid:\d+:(?:iid|vid):\d+", key) or shipping not in ("free", "wow_free"):
        return {}, "it_option"
    today = now.date()
    days = {}

    def add(day, value):
        if 1 <= (today - day).days <= 90 and value >= 1000:
            days[day] = min(days.get(day, value), value)

    def recent():
        return sorted((d, p) for d, p in days.items() if (today - d).days <= 30)

    def enough(points):
        return len(points) >= 7 and (today - points[-1][0]).days <= 7

    if db is not None:
        for stamp, value in db.get_option_price_series(
                key, shipping_type=shipping, days=90, now=now, measured_only=True):
            add(date.fromisoformat(stamp), value)
    points = recent()
    local_base = int(median(p for _, p in points)) if enough(points) else 0
    if require_quote or not local_base:
        try:
            history, live = external_snapshot(key, item_id, shipping, fetch)
        except Exception:
            return {}, "it_lookup"
        # 쿠폰·카드·와우가를 일반가로 추정하지 않는다. 원문 가격 자체가 확인돼야 한다.
        if require_quote and (live != price or not history or not 0 <= (today - history[-1][0]).days <= 1):
            return {}, "it_quote"
        for day, value in history:
            add(day, value)
        points = recent()
    if not enough(points):
        return {}, "it_no_market"
    base = int(median(p for _, p in points))
    if local_base:
        base = min(base, local_base)
    low = min(p for _, p in points)
    reason = reject_reason(base, low, price)
    if reason:
        return {}, reason
    if base >= low * 3:
        return {}, "it_unstable"
    return {
        "key": key, "date": today.isoformat(), "base": base, "low": low,
        "shipping": shipping, "days": len(points),
        "low90": min(days.values()) if len(days) == 90 else 0,
        "points": [[d.isoformat(), p] for d, p in points],
    }, ""


def eligible(item, now):
    proof = item.get("it_market") or {}
    base = int(item.get("orig_price") or 0)
    price = int(item.get("sale_price") or 0)
    return (proof.get("date") == now.date().isoformat()
            and proof.get("key") == item.get("option_key")
            and proof.get("base") == base and proof.get("days", 0) >= 7
            and len(proof.get("points") or []) == proof["days"]
            and not item.get("shipping_fee")
            and not reject_reason(base, proof.get("low", 0), price)
            and item.get("discount_rate") == (base - price) * 100 // base)


def breaking(item, reaction):
    proof = item.get("it_market") or {}
    base, price = proof.get("base", 0), item.get("sale_price", 0)
    if (not base or reject_reason(base, proof.get("low", 0), price)
            or item.get("trap_hits") or int(item.get("downvotes") or 0) >= 3
            or int(item.get("votes") or 0) < 4 * int(item.get("downvotes") or 0)):
        return ""
    rate = (base - price) * 100 // base
    if rate >= 30 or (rate >= 20 and base - price >= 150_000):
        return f"30일 중앙값 대비 {rate}%↓"
    if reaction and price < proof.get("low90", 0):
        return reaction
    return ""
