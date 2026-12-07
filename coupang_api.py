import hmac
import hashlib
import html
import json
import logging
import os
import time
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple
import requests
from dotenv import load_dotenv

logger = logging.getLogger(__name__)

load_dotenv()


class CoupangPartnersAPI:
    """쿠팡 파트너스 OpenAPI 클라이언트"""

    DOMAIN = "https://api-gateway.coupang.com"

    def __init__(self, access_key: Optional[str] = None, secret_key: Optional[str] = None):
        self.access_key = access_key or os.getenv("COUPANG_ACCESS_KEY", "")
        self.secret_key = secret_key or os.getenv("COUPANG_SECRET_KEY", "")

        if not self.access_key or not self.secret_key:
            raise ValueError(
                "쿠팡 ACCESS_KEY와 SECRET_KEY가 필요합니다. "
                ".env 파일에 등록하거나 생성자 매개변수로 전달하세요."
            )

    def _generate_auth_header(self, method: str, path: str, query: str = "") -> str:
        """
        HMAC-SHA256 서명 Authorization 헤더 생성
        주의: 쿠팡 서명 메시지 포맷은 datetime + method + path + query (query 앞에 '?' 없음!)
        """
        datetime_str = (
            time.strftime("%y%m%d", time.gmtime())
            + "T"
            + time.strftime("%H%M%S", time.gmtime())
            + "Z"
        )

        # 서명 메시지: datetime + method + path + query (물음표 미포함)
        message = f"{datetime_str}{method.upper()}{path}{query}"

        # HMAC SHA256 서명 생성
        signature = hmac.new(
            self.secret_key.encode("utf-8"),
            message.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

        return f"CEA algorithm=HmacSHA256, access-key={self.access_key}, signed-date={datetime_str}, signature={signature}"

    def _request(
        self,
        method: str,
        path: str,
        params: Optional[Dict[str, Any]] = None,
        data: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """API 요청 전송 헬퍼 (429/5xx 지수 백오프 최대 3회, 401은 즉시 예외)"""
        query_string = urllib.parse.urlencode(params) if params else ""
        url = f"{self.DOMAIN}{path}"
        if query_string:
            url = f"{url}?{query_string}"
        json_body = json.dumps(data) if data else None

        last_err: Optional[Exception] = None
        for attempt in range(3):
            auth_header = self._generate_auth_header(method, path, query_string)
            headers = {
                "Authorization": auth_header,
                "Content-Type": "application/json;charset=UTF-8",
            }
            try:
                response = requests.request(
                    method=method.upper(),
                    url=url,
                    headers=headers,
                    data=json_body,
                    timeout=15,
                )
            except requests.RequestException as e:
                last_err = e
                logger.warning(f"쿠팡 API 네트워크 오류 ({path}) {attempt+1}/3: {e}")
                time.sleep([1, 2, 4][attempt])
                continue

            # 401은 키 문제 → 재시도 없이 즉시 예외
            if response.status_code == 401:
                raise RuntimeError(f"쿠팡 API 401 (키 확인 필요) {path}: {response.text[:200]}")
            # 429/5xx는 백오프 후 재시도
            if response.status_code == 429 or 500 <= response.status_code < 600:
                last_err = RuntimeError(f"HTTP {response.status_code}: {response.text[:200]}")
                logger.warning(f"쿠팡 API {response.status_code} ({path}) {attempt+1}/3 — 백오프")
                time.sleep([1, 2, 4][attempt])
                continue

            try:
                return response.json()
            except Exception:
                response.raise_for_status()
                return {"rCode": str(response.status_code), "rMessage": response.text}

        raise RuntimeError(f"쿠팡 API 실패 ({path}) 3회 재시도 초과: {last_err}")

    def get_goldbox_products(self, sub_id: Optional[str] = None) -> Dict[str, Any]:
        """오늘의 골드박스 상품 조회"""
        path = "/v2/providers/affiliate_open_api/apis/openapi/v1/products/goldbox"
        params = {}
        if sub_id:
            params["subId"] = sub_id
        return self._request("GET", path, params=params if params else None)

    def create_deeplink(
        self, coupang_urls: List[str], sub_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """일반 쿠팡 상품 URL을 파트너스 트래킹 딥링크로 변환"""
        path = "/v2/providers/affiliate_open_api/apis/openapi/v1/deeplink"
        payload: Dict[str, Any] = {"coupangUrls": coupang_urls}
        if sub_id:
            payload["subId"] = sub_id
        return self._request("POST", path, data=payload)

    def create_verified_product_link(self, product_url: str, sub_id: Optional[str] = None) -> str:
        """운영 계정으로 발급한 링크의 상품·옵션·(선택적)출처를 확인한 뒤 공식 제휴 링크를 반환한다."""
        norm_sub_id = str(sub_id or "").strip()
        original = urllib.parse.urlsplit(product_url)
        expected_pid = original.path.rstrip("/").split("/")[-1]
        expected_options = urllib.parse.parse_qs(original.query)
        result = self.create_deeplink([product_url], sub_id=norm_sub_id or None)
        items = result.get("data") or []
        if str(result.get("rCode")) != "0" or len(items) != 1:
            raise ValueError("파트너스 상품 링크 발급 실패")
        landing = str(items[0].get("landingUrl") or "").strip()
        url = urllib.parse.urlsplit(landing)
        query = urllib.parse.parse_qs(url.query)
        if (url.scheme, url.netloc, url.path) != ("https", "link.coupang.com", "/re/AFFSDP"):
            raise ValueError("파트너스 상품 목적지 불일치")
        if not expected_pid.isdigit() or query.get("pageKey") != [expected_pid]:
            raise ValueError("파트너스 상품 번호 불일치")
        if len(query.get("lptag", [])) != 1:
            raise ValueError("파트너스 계정 태그 누락·불일치")
        if norm_sub_id and query.get("subid") != [norm_sub_id]:
            raise ValueError("파트너스 출처 태그 누락·불일치")
        for key in ("itemId", "vendorItemId"):
            if key in expected_options and expected_options[key] != query.get(key):
                raise ValueError("파트너스 상품 옵션 불일치")
        shorten = str(items[0].get("shortenUrl") or "").strip()
        short_parts = urllib.parse.urlsplit(shorten)
        if (
            short_parts.scheme == "https"
            and short_parts.netloc == "link.coupang.com"
            and short_parts.path.startswith("/a/")
        ):
            return shorten
        return landing

    def search_products(
        self, keyword: str, limit: int = 10, sub_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """키워드로 상품 검색"""
        path = "/v2/providers/affiliate_open_api/apis/openapi/products/search"
        params: Dict[str, Any] = {"keyword": keyword, "limit": limit}
        if sub_id:
            params["subId"] = sub_id
        return self._request("GET", path, params=params)

    def get_best_category_products(
        self, category_id: int, limit: int = 10, sub_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """카테고리별 베스트 상품 조회"""
        path = f"/v2/providers/affiliate_open_api/apis/openapi/products/bestcategories/{category_id}"
        params: Dict[str, Any] = {"limit": limit}
        if sub_id:
            params["subId"] = sub_id
        return self._request("GET", path, params=params)

    def get_order_report(
        self, start_date: str, end_date: str, page: int = 0, sub_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        주문/실적 리포트 조회
        :param start_date: 'YYYYMMDD' 형식
        :param end_date: 'YYYYMMDD' 형식
        """
        path = "/v2/providers/affiliate_open_api/apis/openapi/v1/reports/orders"
        params: Dict[str, Any] = {"startDate": start_date, "endDate": end_date, "page": page}
        if sub_id:
            params["subId"] = sub_id
        return self._request("GET", path, params=params)

    def get_click_report(
        self, start_date: str, end_date: str, sub_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        일별/채널별 클릭 리포트 조회
        :param start_date: 'YYYYMMDD' 형식
        :param end_date: 'YYYYMMDD' 형식
        """
        path = "/v2/providers/affiliate_open_api/apis/openapi/v1/reports/clicks"
        params: Dict[str, Any] = {"startDate": start_date, "endDate": end_date}
        if sub_id:
            params["subId"] = sub_id
        return self._request("GET", path, params=params)

    def get_commission_report(
        self, start_date: str, end_date: str, sub_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        일별 클릭/주문/취소/확정 수익 리포트 조회
        :param start_date: 'YYYYMMDD' 형식
        :param end_date: 'YYYYMMDD' 형식
        """
        path = "/v2/providers/affiliate_open_api/apis/openapi/v1/reports/commission"
        params: Dict[str, Any] = {"startDate": start_date, "endDate": end_date}
        if sub_id:
            params["subId"] = sub_id
        return self._request("GET", path, params=params)

    def get_cancel_report(
        self, start_date: str, end_date: str, sub_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        취소 내역 리포트 조회
        :param start_date: 'YYYYMMDD' 형식
        :param end_date: 'YYYYMMDD' 형식
        """
        path = "/v2/providers/affiliate_open_api/apis/openapi/v1/reports/cancels"
        params: Dict[str, Any] = {"startDate": start_date, "endDate": end_date}
        if sub_id:
            params["subId"] = sub_id
        return self._request("GET", path, params=params)


def classify_sub_id(sub_id: Optional[str]) -> Tuple[str, str]:
    """쿠팡 파트너스 subId를 유입 채널 그룹('telegram' | 'poliwiki' | 'other')과 세부 라벨로 분류"""
    s = (sub_id or "").strip().lower()
    if not s:
        # 기존 집계 키를 유지한다. 빈 subId만으로는 유입 채널을 식별할 수 없다.
        return "poliwiki", "출처 미확인"
    if s.startswith(("tg", "auto_", "hotpang")):
        if s == "tgdirect":
            return "telegram", "쿠팡 직접 추적"
        if "arca" in s:
            return "telegram", "아카라이브"
        if "ruli" in s:
            return "telegram", "루리웹"
        if "ppom" in s:
            return "telegram", "뽐뿌"
        if "dealbada" in s:
            return "telegram", "딜바다"
        if "fmkorea" in s:
            return "telegram", "에펨코리아"
        if "coolenjoy" in s:
            return "telegram", "쿨엔조이"
        if "jirum" in s:
            return "telegram", "지름알림"
        if "lowchart" in s:
            return "telegram", "로우차트 가격급락"
        if "dealbago" in s:
            return "telegram", "딜바고"
        if "clien" in s:
            return "telegram", "클리앙"
        if "gold" in s:
            return "telegram", "골드박스"
        if "manual" in s:
            return "telegram", "수동링크"
        if "search" in s:
            return "telegram", "봇검색"
        return "telegram", "기타"
    return "other", s


def _empty_stat_bucket() -> Dict[str, int]:
    return {"clicks": 0, "orders": 0, "cancels": 0, "gmv": 0, "commission": 0}


def _add_comm_row(bucket: Dict[str, int], row: Dict[str, Any]) -> None:
    bucket["clicks"] += int(row.get("click", 0) or 0)
    bucket["orders"] += int(row.get("order", 0) or 0)
    bucket["cancels"] += int(row.get("cancel", 0) or 0)
    bucket["gmv"] += int(round(float(row.get("gmv", 0) or 0)))
    bucket["commission"] += int(round(float(row.get("commission", 0) or 0)))


def summarize_partner_stats(
    comm_rows: List[Dict[str, Any]],
    order_rows: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """commission 리포트 행과 주문 행을 채널 그룹(telegram/poliwiki/other) 및 텔레그램 소스별로 집계"""
    total = _empty_stat_bucket()
    telegram = _empty_stat_bucket()
    poliwiki = _empty_stat_bucket()
    other = _empty_stat_bucket()
    tg_sources: Dict[str, Dict[str, int]] = {}
    by_date: Dict[str, Dict[str, int]] = {}

    groups = {"telegram": telegram, "poliwiki": poliwiki, "other": other}
    for row in comm_rows or []:
        _add_comm_row(total, row)
        d = str(row.get("date") or "").strip()
        if d:
            _add_comm_row(by_date.setdefault(d, _empty_stat_bucket()), row)
        grp, src_label = classify_sub_id(row.get("subId"))
        _add_comm_row(groups[grp], row)
        if grp == "telegram":
            src_bucket = tg_sources.setdefault(src_label, _empty_stat_bucket())
            _add_comm_row(src_bucket, row)

    daily = [{"date": d, **by_date[d]} for d in sorted(by_date.keys(), reverse=True)]

    active_tg_sources = {
        k: {key: val[key] for key in ("clicks", "orders", "gmv", "commission")}
        for k, val in tg_sources.items()
        if any(val[key] > 0 for key in ("clicks", "orders", "cancels", "gmv", "commission"))
    }

    latest_date = max((str(r.get("date") or "") for r in (comm_rows or [])), default="")
    latest_total = _empty_stat_bucket()
    latest_telegram = _empty_stat_bucket()
    latest_poliwiki = _empty_stat_bucket()
    if latest_date:
        for row in comm_rows or []:
            if str(row.get("date") or "") != latest_date:
                continue
            _add_comm_row(latest_total, row)
            grp, _ = classify_sub_id(row.get("subId"))
            if grp == "telegram":
                _add_comm_row(latest_telegram, row)
            elif grp == "poliwiki":
                _add_comm_row(latest_poliwiki, row)

    tagged_orders: List[Dict[str, Any]] = []
    for it in order_rows or []:
        grp, src_label = classify_sub_id(it.get("subId"))
        tagged = dict(it)
        tagged["channel_group"] = grp
        tagged["source_label"] = src_label
        tagged_orders.append(tagged)

    return {
        "total": total,
        "telegram": telegram,
        "poliwiki": poliwiki,
        "other": other,
        "tg_sources": active_tg_sources,
        "latest_date": latest_date,
        "latest_total": latest_total,
        "latest_telegram": latest_telegram,
        "latest_poliwiki": latest_poliwiki,
        "tagged_orders": tagged_orders,
        "daily": daily,
    }


def format_order_source_badge(sub_id: Optional[str]) -> str:
    """주문 항목 한 줄 표기용 유입 출처 배지"""
    grp, src_label = classify_sub_id(sub_id)
    if grp == "telegram":
        return f"✈️텔레그램·{src_label}"
    if grp == "poliwiki":
        return "🔖출처 미확인"
    return f"🔖{src_label}"


def format_channel_split_block(stats: Dict[str, Any], heading: str) -> str:
    """쿠팡 보고서에 기록된 유입 출처별 집계 블록 생성"""
    tg = stats["telegram"]
    pw = stats["poliwiki"]
    ot = stats["other"]
    lines = [
        f"📡 <b>{heading}</b>",
        f"• ✈️ 텔레그램(@HOTpang911): 판매액 <b>{tg['gmv']:,}원</b> / 수익 <b>{tg['commission']:,}원</b> (주문 {tg['orders']:,}건 · 클릭 {tg['clicks']:,}회)",
    ]
    tg_sources = stats.get("tg_sources") or {}
    if tg_sources:
        sorted_srcs = sorted(
            tg_sources.items(),
            key=lambda kv: (-kv[1]["gmv"], -kv[1]["orders"], -kv[1]["clicks"]),
        )
        src_parts = [
            f"{src}: {v['gmv']:,}원({v['orders']:,}건·{v['clicks']:,}클릭)"
            if (v["orders"] > 0 or v["gmv"] != 0)
            else f"{src}: 0원({v['clicks']:,}클릭)"
            for src, v in sorted_srcs
        ]
        lines.append(f"  └ {', '.join(src_parts)}")
    lines.append(
        f"• 🔖 출처 미확인: 판매액 <b>{pw['gmv']:,}원</b> / 수익 <b>{pw['commission']:,}원</b> (주문 {pw['orders']:,}건 · 클릭 {pw['clicks']:,}회)"
    )
    if any(ot[k] != 0 for k in ("clicks", "orders", "gmv", "commission")):
        lines.append(
            f"• 🔖 기타 채널: 판매액 <b>{ot['gmv']:,}원</b> / 수익 <b>{ot['commission']:,}원</b> (주문 {ot['orders']:,}건 · 클릭 {ot['clicks']:,}회)"
        )
    return "\n".join(lines)


def format_daily_sales_block(
    daily_rows: List[Dict[str, Any]],
    heading: str = "최근 7일 일별 판매액",
    max_days: int = 5,
) -> str:
    """일별 판매액·수익 추이 HTML 블록 생성"""
    active = [
        row for row in (daily_rows or [])
        if row.get("orders", 0) > 0
        or row.get("cancels", 0) > 0
        or row.get("gmv", 0) != 0
        or row.get("commission", 0) != 0
    ]
    if not active:
        return f"📈 <b>{heading}</b>\n• 확정 판매 내역 없음"
    lines: List[str] = []
    for row in active[:max_days]:
        d_raw = str(row.get("date") or "")
        d_fmt = f"{d_raw[4:6]}/{d_raw[6:8]}" if len(d_raw) == 8 else d_raw
        cancels = int(row.get("cancels", 0) or 0)
        cancel_part = f"·취소 {cancels:,}" if cancels > 0 else ""
        lines.append(
            f"• {d_fmt}: 판매액 <b>{int(row.get('gmv', 0) or 0):,}원</b> / "
            f"수익 <b>{int(row.get('commission', 0) or 0):,}원</b> "
            f"(주문 {int(row.get('orders', 0) or 0):,}건{cancel_part} · 클릭 {int(row.get('clicks', 0) or 0):,}회)"
        )
    return f"📈 <b>{heading}</b>\n" + "\n".join(lines)


def summarize_top_selling_items(
    order_rows: Optional[List[Dict[str, Any]]],
    ctag_sources: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """주문 내역과 ctag 매핑으로 잘 나가는 분야 및 수익 효자 핫딜 요약을 계산한다."""
    rows = order_rows or []
    total_gmv = 0
    total_comm = 0
    total_rows = 0
    cat_map: Dict[str, Dict[str, Any]] = {}
    deal_map: Dict[str, Dict[str, Any]] = {}

    for idx, it in enumerate(rows):
        ctag = str(it.get("ctag") or "").strip()
        pid = str(it.get("productId") or "").strip()
        oid = str(it.get("orderId") or f"row_{idx}")
        qty = max(1, int(it.get("quantity", 1) or 1))
        gmv = int(round(float(it.get("gmv", 0) or 0)))
        comm = int(round(float(it.get("commission", 0) or 0)))
        cat = str(it.get("categoryName") or "기타").strip() or "기타"
        pname = str(it.get("productName") or "상품").strip() or "상품"
        is_direct = bool(ctag and pid and ctag == pid)

        total_rows += 1
        total_gmv += gmv
        total_comm += comm

        cb = cat_map.setdefault(cat, {"category": cat, "rows": 0, "quantity": 0, "gmv": 0, "commission": 0, "share_pct": 0})
        cb["rows"] += 1
        cb["quantity"] += qty
        cb["gmv"] += gmv
        cb["commission"] += comm

        db = deal_map.setdefault(
            ctag,
            {
                "ctag": ctag,
                "order_ids": set(),
                "rows": 0,
                "direct_rows": 0,
                "basket_rows": 0,
                "gmv": 0,
                "commission": 0,
                "direct_title": "",
                "first_title": "",
            },
        )
        db["order_ids"].add(oid)
        db["rows"] += 1
        db["gmv"] += gmv
        db["commission"] += comm
        if is_direct:
            db["direct_rows"] += 1
            if not db["direct_title"]:
                db["direct_title"] = pname
        else:
            db["basket_rows"] += 1
        if not db["first_title"]:
            db["first_title"] = pname

    by_category = []
    for cb in cat_map.values():
        share = max(0, int(round((cb["gmv"] / total_gmv) * 100))) if total_gmv > 0 else 0
        by_category.append({**cb, "share_pct": share})
    by_category.sort(key=lambda c: (-c["gmv"], -c["rows"]))

    by_trigger_deal = []
    for ctag, db in deal_map.items():
        hit = ctag_sources.get(ctag) if (ctag and isinstance(ctag_sources, dict)) else None
        is_mapped = isinstance(hit, dict)
        source = str((hit or {}).get("source") or "").strip().lower()
        title = str(
            (hit or {}).get("title")
            or db["direct_title"]
            or db["first_title"]
            or (f"상품 #{ctag}" if ctag else "출처 미확인")
        ).strip()
        by_trigger_deal.append({
            "ctag": ctag,
            "title": title,
            "source": source,
            "is_mapped": is_mapped,
            "orders": len(db["order_ids"]),
            "rows": db["rows"],
            "direct_rows": db["direct_rows"],
            "basket_rows": db["basket_rows"],
            "gmv": db["gmv"],
            "commission": db["commission"],
        })
    by_trigger_deal.sort(key=lambda d: (-d["commission"], -d["gmv"], -d["rows"]))

    return {
        "total": {"order_rows": total_rows, "gmv": total_gmv, "commission": total_comm},
        "by_category": by_category,
        "by_trigger_deal": by_trigger_deal,
    }


def format_top_selling_summary_block(
    summary: Optional[Dict[str, Any]],
    heading: str = "🏆 잘 나가는 품목 요약 (최근 7일)",
    source_label_map: Optional[Dict[str, str]] = None,
) -> str:
    """결산 리포트에 삽입할 '잘 나가는 품목 요약' HTML 블록을 생성한다."""
    if not summary or int((summary.get("total") or {}).get("order_rows", 0) or 0) == 0:
        return ""
    clean_heading = str(heading or "🏆 잘 나가는 품목 요약 (최근 7일)").lstrip("🏆").strip()
    lines: List[str] = [f"🏆 <b>{html.escape(clean_heading, quote=False)}</b>"]

    top_cats = (summary.get("by_category") or [])[:4]
    if top_cats:
        cat_parts = [
            f"{html.escape(str(c['category']), quote=False)} {int(c['gmv']):,}원({int(c['rows'])}건)"
            for c in top_cats
        ]
        lines.append(f"• 분야별: {' · '.join(cat_parts)}")

    top_deals = (summary.get("by_trigger_deal") or [])[:3]
    for idx, d in enumerate(top_deals, 1):
        raw_t = str(d.get("title") or "상품").strip()
        trunc = (raw_t[:23].rstrip() + "…") if len(raw_t) > 24 else raw_t
        src_code = str(d.get("source") or "").strip().lower()
        if src_code:
            src_label = (source_label_map or {}).get(src_code, src_code)
        elif d.get("is_mapped"):
            src_label = "채널"
        else:
            src_label = "외부"
        dr = int(d.get("direct_rows", 0) or 0)
        br = int(d.get("basket_rows", 0) or 0)
        if dr > 0 and br > 0:
            split_tag = f"직접 {dr}·연관 {br}"
        elif dr > 0:
            split_tag = f"직접 {dr}"
        else:
            split_tag = f"연관 {br}"
        lines.append(
            f"  {idx}. {html.escape(trunc, quote=False)} ({html.escape(src_label, quote=False)}) — "
            f"<b>{int(d.get('gmv', 0) or 0):,}원</b> (수익 {int(d.get('commission', 0) or 0):,}원 · {split_tag})"
        )

    return "\n".join(lines)
