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


def lowchart_snapshot(key, item_id, shipping, now, fetch, *, allow_stale_days=1):
    """딜바고 장애·지연·옵션누락 시 동일 옵션 로우차트 3주 실측 시세와 최신 가격을 검증한다."""
    if not re.fullmatch(r"pid:\d+:(?:iid|vid):\d+", str(key or "")):
        return None, 0
    _, pid, kind, option = key.split(":")
    iid_s = str(item_id or "").strip() if kind == "vid" else option
    if not iid_s.isdigit() or (kind == "iid" and item_id and str(item_id).strip() != option):
        return None, 0
    url = f"{deal_discovery.LOWCHART}/{pid}-{iid_s}"
    text = deal_discovery._raw_to_text(fetch(url))
    soup = BeautifulSoup(text, "html.parser")
    seller = next(
        (a for a in soup.select("a[data-lc-vendor-item-id]") if a.get_text(" ", strip=True) == "쿠팡에서 보기"),
        None,
    )
    chart_vid = str(seller.get("data-lc-vendor-item-id") or "").strip() if seller else ""
    if kind == "vid":
        if chart_vid and chart_vid != option:
            return None, 0
        chart_vid = option
    if not chart_vid.isdigit():
        return None, 0
    record = deal_discovery._lowchart_selected_record(soup, pid, iid_s, chart_vid)
    if not isinstance(record, dict) or record.get("out_of_stock") is not False or record.get("returned_only"):
        return None, 0
    observed = deal_discovery._records(soup).get("Product") or {}
    if observed.get("sku") != f"{pid}-{iid_s}":
        return None, 0
    offer = observed.get("offers")
    if not isinstance(offer, dict) or offer.get("priceCurrency") != "KRW":
        return None, 0
    if str(offer.get("availability") or "").rsplit("/", 1)[-1] != "InStock":
        return None, 0
    rec_price = record.get("price")
    offer_price = deal_discovery._price(observed)
    if type(rec_price) is not int or rec_price < 1000 or offer_price != rec_price:
        return None, 0

    props = {
        p.get("name"): p.get("value")
        for p in (observed.get("additionalProperty") or [])
        if isinstance(p, dict)
    }
    allowed_ship = {"wow_free": ("로켓배송", "로켓프레시"), "free": ("무료배송",)}.get(shipping)
    if not allowed_ship:
        return None, 0
    ship_vals = [
        v for v in (str(record.get("deliv_type") or "").strip(), str(props.get("배송") or "").strip())
        if v
    ]
    if not ship_vals or not all(v in allowed_ship for v in ship_vals):
        return None, 0

    obs_dt = deal_discovery._lowchart_observed_at(record)
    if obs_dt is None:
        return None, 0
    now_kst = now.astimezone(deal_discovery.KST) if now.tzinfo else now.replace(tzinfo=deal_discovery.KST)
    obs_kst = obs_dt.astimezone(deal_discovery.KST)
    age_days = (now_kst.date() - obs_kst.date()).days
    if not (0 <= age_days <= max(1, int(allow_stale_days or 1))):
        return None, 0

    factors = record.get("factors")
    if not isinstance(factors, dict):
        return None, 0
    try:
        mean_p = int(factors.get("mean") or 0)
        lowest = int(factors.get("lowest") or 0)
        highest = int(factors.get("highest") or 0)
    except (TypeError, ValueError):
        return None, 0
    if mean_p < 1000 or lowest < 1000 or lowest > mean_p:
        return None, 0
    if highest != 0 and highest < mean_p:
        return None, 0
    if mean_p >= lowest * 3 or (highest != 0 and highest >= lowest * 3):
        return None, 0

    return {
        "source": "lowchart",
        "mean": mean_p,
        "lowest": lowest,
        "highest": highest,
        "days": 21,
        "fresh_quote": age_days <= 1,
        "observed_date": obs_kst.date().isoformat(),
    }, rec_price


def verify(
    db,
    key,
    item_id,
    shipping,
    price,
    now,
    fetch,
    *,
    require_quote,
    live_price_search=None,
    title="",
    skip_lowchart=False,
):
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
    lc_fallback = None
    lc_live = 0
    if require_quote or not local_base:
        db_failed = False
        history, live = [], 0
        try:
            history, live = external_snapshot(key, item_id, shipping, fetch)
        except Exception:
            db_failed = True
        db_fresh = bool(history) and 0 <= (today - history[-1][0]).days <= 1
        # 신선한 딜바고 가격이 제보가와 다르면 폴백으로 덮어쓰지 않고 즉시 차단한다.
        if require_quote and not db_failed and db_fresh and live > 0 and live != price:
            return {}, "it_quote"
        need_lowchart = (not skip_lowchart) and (db_failed or (not history and live == 0) or not db_fresh)
        if need_lowchart:
            allow_stale = 7 if (require_quote and live_price_search is not None and title) else 1
            try:
                lc_fallback, lc_live = lowchart_snapshot(
                    key, item_id, shipping, now, fetch, allow_stale_days=allow_stale
                )
            except Exception:
                lc_fallback, lc_live = None, 0
        if lc_fallback and lc_fallback.get("fresh_quote"):
            if require_quote and lc_live != price:
                return {}, "it_quote"
        elif need_lowchart or (skip_lowchart and (db_failed or (not history and live == 0) or not db_fresh)):
            merged_days = dict(days)
            if history:
                for day, value in history:
                    if 1 <= (today - day).days <= 90 and value >= 1000:
                        merged_days[day] = min(merged_days.get(day, value), value)
            merged_recent = sorted((d, p) for d, p in merged_days.items() if (today - d).days <= 30)
            use_history_cand = enough(merged_recent)
            cand_base = 0
            cand_low = 0
            if use_history_cand:
                cand_base = int(median(p for _, p in merged_recent))
                if local_base:
                    cand_base = min(cand_base, local_base)
                cand_low = min(p for _, p in merged_recent)
            elif lc_fallback is not None:
                cand_base = min(lc_fallback["mean"], local_base) if local_base else lc_fallback["mean"]
                cand_low = min([lc_fallback["lowest"]] + [p for _, p in points]) if points else lc_fallback["lowest"]
            rescued_via_api = False
            if require_quote and live_price_search is not None and title and cand_base > 0 and cand_low > 0:
                pre_reason = reject_reason(cand_base, cand_low, price)
                if pre_reason:
                    return {}, pre_reason
                if cand_base >= cand_low * 3:
                    return {}, "it_unstable"
                _, pid_s, kind_s, opt_s = key.split(":")
                iid_s = str(item_id or "").strip() if kind_s == "vid" else opt_s
                vid_s = opt_s if kind_s == "vid" else ""
                if pid_s.isdigit() and iid_s.isdigit() and vid_s.isdigit():
                    api_chk = deal_discovery.verify_live_offer_via_search(
                        pid_s, iid_s, vid_s, price, str(title), live_price_search
                    )
                    api_ship = str(api_chk.get("shipping") or "")
                    ship_ok = (
                        (api_chk.get("is_rocket") is True or "와우" in api_ship or "로켓" in api_ship)
                        if shipping == "wow_free"
                        else ("무료" in api_ship and "와우" not in api_ship)
                    )
                    if api_chk.get("ok") and ship_ok:
                        rescued_via_api = True
            if rescued_via_api:
                if use_history_cand:
                    days.update(merged_days)
                    points = recent()
                    lc_fallback = None
            else:
                lc_fallback = None
                if db_failed:
                    return {}, "it_lookup"
                if require_quote:
                    return {}, "it_quote"
        else:
            # 쿠폰·카드·와우가를 일반가로 추정하지 않는다. 원문 가격 자체가 확인돼야 한다.
            if require_quote and (live != price or not db_fresh):
                return {}, "it_quote"
            for day, value in history:
                add(day, value)
            points = recent()
    if lc_fallback is not None:
        base = min(lc_fallback["mean"], local_base) if local_base else lc_fallback["mean"]
        low = min([lc_fallback["lowest"]] + [p for _, p in points]) if points else lc_fallback["lowest"]
        reason = reject_reason(base, low, price)
        if reason:
            return {}, reason
        if base >= low * 3:
            return {}, "it_unstable"
        return {
            "key": key, "date": today.isoformat(), "base": base, "low": low,
            "shipping": shipping, "days": int(lc_fallback["days"]),
            "source": "lowchart",
            "observed_max": int(lc_fallback.get("highest") or 0),
            "low90": min(days.values()) if len(days) == 90 else 0,
            "points": [[d.isoformat(), p] for d, p in points],
        }, ""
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
    days_ok = (
        (proof.get("days", 0) >= 7 and len(proof.get("points") or []) == proof["days"])
        or (proof.get("source") == "lowchart" and int(proof.get("days") or 0) >= 21)
    )
    return (proof.get("date") == now.date().isoformat()
            and proof.get("key") == item.get("option_key")
            and proof.get("base") == base and days_ok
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
        if proof.get("source") == "lowchart":
            basis = "3주 평균"
        else:
            p_days = int(proof.get("days") or 0)
            basis = "30일 관측 중앙값" if p_days >= 30 else (f"최근 {p_days}일 관측 중앙값" if p_days >= 7 else "관측 중앙값")
        return f"{basis} {base:,}원 대비 {rate}%↓"
    if reaction and price < proof.get("low90", 0):
        return reaction
    return ""
