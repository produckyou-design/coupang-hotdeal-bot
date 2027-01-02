import base64
import email.utils
import hashlib
import html
import io
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import random
import re
import statistics
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from uuid import uuid4
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Set, Tuple, Union
import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv
from coupon_sources import PROMOTION_FEEDS, read_promotions
from deal_algorithms import (
    analyze_comment_sentiment,
    compute_demand_and_conversion_bonus,
    compute_hotdeal_score,
    compute_reaction_velocity,
)
import deal_discovery
import enuri_market
import it_market
import naver_market
import toss_sharelink

# 콘솔 인코딩 대응 (pythonw 실행 시 sys.stdout/stderr가 None일 수 있음)
for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            pass

load_dotenv()

from urllib.parse import parse_qs, quote_plus, unquote, urljoin, urlparse, urlsplit

import deal_quality
from click_tracker import (
    acquire_search_budget,
    complete_search_budget,
    normalize_alert_keyword,
    published_products,
    ack_food_digest_delivery,
    claim_ready_food_digests,
    claim_post_check,
    enqueue_category_alerts,
    fetch_active_posted_messages,
    fetch_admin_user_stats,
    fetch_channel_member_stats,
    fetch_click_stats,
    fetch_failover_state,
    fetch_price_sync_state,
    fetch_published_deal_history,
    fetch_sales_tracker_state,
    fetch_today_published_count,
    fetch_toss_sales_state,
    format_member_stats_line,
    hash_order_key,
    is_click_tracker_enabled,
    list_keyword_alerts,
    lookup_link_sources_by_product_ids,
    match_alerts_for_deal,
    match_alerts_for_title,
    push_price_sync_state,
    record_alert_hits,
    record_post_check_attempt,
    register_posted_message,
    register_tracked_link,
    remove_keyword_alert,
    report_channel_member_count,
    report_flyer_status,
    report_source_funnel,
    save_sales_tracker_state,
    save_settlement_report_snapshot,
    save_toss_perf_summary,
    save_toss_sales_state,
    send_runner_heartbeat,
    update_posted_message,
)
from coupang_api import (
    CoupangPartnersAPI,
    classify_sub_id,
    format_channel_split_block,
    format_daily_sales_block,
    format_order_source_badge,
    format_top_selling_summary_block,
    summarize_partner_stats,
    summarize_top_selling_items,
)
from flyer_renderer import (
    OFFICIAL_PARTNERS_DISCLOSURE,
    TOP_DISCLOSURE_HTML,
    build_breaking_reason_text,
    build_card_chip,
    build_high_discount_solo_reason,
    format_flyer_caption_and_buttons,
    format_observed_average_label,
    format_observed_median_label,
    format_price_condition_tag,
    is_half_off_mega,
    has_verified_market_baseline,
    is_high_ticket_mega,
    is_low_price_solo_bait,
    render_hotdeal_flyer,
    resolve_verified_comparison_label,
    shorten_card_title,
    validate_and_sanitize_caption_before_publish,
)
from price_history import (
    PriceHistoryDB,
    ROCKET_FRESH_CONDITIONS,
    ROCKET_FRESH_FREE_LABEL,
    ROCKET_FRESH_MIN_ORDER_LABEL,
    ROCKET_FRESH_MIN_ORDER_WON,
    build_option_key,
    classify_broad_field,
    classify_deal_category,
    classify_unit_bucket,
    compute_effective_unit_metrics,
    format_rocket_fresh_shipping_label,
    has_ambiguous_option_or_price,
    is_cold_chain_food_title,
    is_comparable_option_key,
    is_rocket_fresh_api_row,
    is_valid_unit_bucket_value,
    normalize_observed_shipping_type,
)

def _build_purchase_profile(orders: List[Dict[str, Any]], cancels: List[Dict[str, Any]]) -> Dict[str, Any]:
    """한 주문의 여러 줄을 한 표로 센다. 취소된 품목은 부분 취소도 보수적으로 제외한다."""
    cancelled = set()
    for row in cancels:
        oid = str(row.get("orderId") or "").strip()
        if not oid:
            raise ValueError("취소 주문 식별 불가")
        cancelled.add((oid, str(row.get("productId") or "").strip()))

    fields: Dict[str, Set[str]] = {}
    triggers: Dict[str, Set[str]] = {}
    products: Dict[str, Dict[str, Any]] = {}
    direct_products: Set[str] = set()
    for row in orders:
        oid = str(row.get("orderId") or "").strip()
        pid = str(row.get("productId") or "").strip()
        name = str(row.get("productName") or "").strip()
        if not oid or not pid.isdigit() or not name:
            continue
        if (oid, pid) in cancelled or (oid, "") in cancelled:
            continue
        try:
            if not float(row.get("gmv") or 0) > 0:
                continue
            rate = float(row.get("commissionRate") or 0)
        except (TypeError, ValueError):
            continue
        field = classify_broad_field(name, str(row.get("categoryName") or ""))
        if field and field != "general":
            fields.setdefault(field, set()).add(oid)
        tag = str(row.get("ctag") or "").strip()
        if tag.isdigit() and tag != "0":
            triggers.setdefault(tag, set()).add(oid)
        if tag == pid:
            direct_products.add(pid)
        product = products.setdefault(pid, {
            "product_id": pid, "product_name": name, "latest_date": "", "max_rate": 0.0,
            "orders": set(), "direct_hit": False,
        })
        product["orders"].add(oid)
        product["direct_hit"] |= tag == pid
        product["max_rate"] = max(product["max_rate"], rate)
        date = str(row.get("date") or "")
        if date > product["latest_date"]:
            product.update(latest_date=date, product_name=name)

    for product in products.values():
        product["count"] = len(product.pop("orders"))
    return {
        "top_fields": {f for f, ids in fields.items() if len(ids) >= 2},
        "direct_products": direct_products,
        "repeat_triggers": {pid: len(ids) for pid, ids in triggers.items() if len(ids) >= 2},
        "products": products,
    }


def _read_purchase_reports(now: datetime) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    dates = {
        "start_date": (now - timedelta(days=ORDER_WINNER_LOOKBACK_DAYS - 1)).strftime("%Y%m%d"),
        "end_date": now.strftime("%Y%m%d"),
    }

    def checked(response):
        if not isinstance(response, dict) or str(response.get("rCode")) != "0":
            raise ValueError("실적 리포트 응답 오류")
        rows = response.get("data")
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError("실적 리포트 형식 오류")
        return rows

    orders = checked(coupang_api.get_order_report(**dates))
    # 데이터가 적은 회차는 한 번만 조회하고, 가득 찬 페이지부터 다음 장을 확인한다.
    page_rows = orders
    for page in range(1, 20):
        if len(page_rows) < 100:
            break
        more = checked(coupang_api.get_order_report(**dates, page=page))
        if more == page_rows:
            raise ValueError("실적 리포트 페이지 중복")
        orders = orders + more
        page_rows = more
    cancels = checked(coupang_api.get_cancel_report(**dates)) if orders else []
    return orders, cancels


class _RunDemand:
    """회차 내에서만 수요와 주문을 공유한다. 원본과 구매 목록을 파일·공개 로그에 쓰지 않는다."""

    def __init__(self, now: datetime):
        self.now = now
        self.stats = None
        self.profile = None
        self.orders = None

    def user_stats(self) -> Dict[str, Any]:
        if self.stats is None:
            self.stats = {}
            try:
                raw = fetch_admin_user_stats() or {}
                self.stats = {k: raw[k] for k in ("demand_by_field", "supply_48h_by_field", "categories") if k in raw}
            except Exception:
                logger.warning("구독 수요 조회 생략")
        return self.stats

    def purchases(self) -> Dict[str, Any]:
        if self.profile is None:
            self.profile = {}
            try:
                orders, cancels = _read_purchase_reports(self.now)
                self.profile = _build_purchase_profile(orders, cancels)
                self.orders = orders
                logger.info("📈 [구매 수요] 최근 %d일 주문·취소 대조 완료", ORDER_WINNER_LOOKBACK_DAYS)
            except Exception as exc:
                logger.warning("구매 가중치 생략 (%s)", type(exc).__name__)
        return self.profile


_RUN_DEMAND: Optional[_RunDemand] = None


def _score_flyer_item(
    item: Dict[str, Any],
    alerts_cache: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """아이템에 수요·전환 가중치와 종합 품질 점수(hotdeal_score)를 산출·부여한다."""
    scored = dict(item)
    title = str(scored.get("clean_title") or "")
    if "is_recognized_brand" not in scored:
        scored["is_recognized_brand"] = _is_recognized_retail_brand(title)
    if not str(scored.get("broad_field") or "").strip():
        scored["broad_field"] = alert_category(scored)
    demand_bonus = compute_demand_and_conversion_bonus(
        scored,
        demand_by_field=_RUN_DEMAND.user_stats().get("demand_by_field") if _RUN_DEMAND else None,
        alerts_cache=alerts_cache,
        conversion_profile=_RUN_DEMAND.purchases() if _RUN_DEMAND else None,
    )
    # 1만원 미만 유명 브랜드·실측 시세 검증 생필품은 실주문 전환율이 높아 소폭 우선순위 가산
    sale_p = int(scored.get("sale_price", 0) or 0)
    comp_lbl = str(scored.get("comparison_label") or "").strip()
    if 1000 <= sale_p < 10_000 and scored.get("is_recognized_brand") and comp_lbl and "동종" not in comp_lbl:
        demand_bonus += 4.0
    res = compute_hotdeal_score(scored, demand_bonus=demand_bonus)
    item["hotdeal_score"] = res["score"]
    return res

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# 파일 로깅 및 콘솔 로깅 동시 지원 (배경 실행 시에도 deal_pusher.log에 실시간 기록)
log_file = os.getenv("DEAL_PUSHER_LOG_FILE", os.path.join(BASE_DIR, "deal_pusher.log"))
handlers: List[logging.Handler] = []
if log_file:
    handlers.append(RotatingFileHandler(log_file, maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8", delay=True))
if sys.stderr is not None:
    handlers.append(logging.StreamHandler(sys.stderr))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
    handlers=handlers,
)
logger = logging.getLogger(__name__)

# 설정값
BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
CHANNEL_ID = os.getenv("TELEGRAM_PUBLIC_CHANNEL_ID", "@HOTpang911")
ADMIN_CHAT_ID = os.getenv("TELEGRAM_ADMIN_CHAT_ID", "").strip()
REPORT_CHANNEL_ID = os.getenv("TELEGRAM_REPORT_CHANNEL_ID", "").strip()
TOSS_REPORT_CHANNEL_ID = os.getenv("TELEGRAM_TOSS_REPORT_CHANNEL_ID", "").strip()

coupang_api = CoupangPartnersAPI()
SEEN_FILE = os.path.join(BASE_DIR, "seen_deals.json")
TRACKER_FILE = os.path.join(BASE_DIR, "sales_tracker.json")
TOSS_TRACKER_FILE = os.path.join(BASE_DIR, "data", "toss_sales_tracker.json")
QUOTA_FILE = os.path.join(BASE_DIR, "post_quota.json")
QUEUE_FILE = os.path.join(BASE_DIR, "flyer_queue.json")
OCR_CACHE_FILE = os.path.join(BASE_DIR, "ocr_cache.json")
PRICE_DB_FILE = os.path.join(BASE_DIR, "price_history.db")
OCR_CACHE_TTL_HOURS = 24
OCR_CACHE_MAX_ENTRIES = 300
_LAST_OCR_HAD_ERROR = False
_PRICE_DB_CACHE: Dict[str, PriceHistoryDB] = {}
LOCK_FILE_PATH = os.path.join(BASE_DIR, "deal_pusher.lock")
_LOCK_HANDLE = None

# 일일/회차별 송출 수량 제한, 전단지 배치 및 1·2·3차 정기 송출 설정 (KST)
ENABLE_TOP_CLICKS_RECAP = False
ENABLE_RELAXED_VIP_SOLO = True
ENABLE_LOW_PRICE_SOLO_BAIT = False
ENABLE_CATEGORY_BEST_SHADOW = True
# 중복 없는 23개 쿠팡 고유 카테고리 ID (식품 1002, 패션잡화 1007, 도서/음반 1025/1026 추가)
CATEGORY_BEST_SHADOW_IDS = (
    1012, 1013, 1010, 1014, 1016,
    1015, 1020, 1029, 1018, 1011,
    1017, 1021, 1019, 1008, 1001,
    1024, 1003, 1030, 1031,
    1002, 1007, 1025, 1026,
)
ENABLE_COUPANG_PL_OBSERVE = os.getenv("ENABLE_COUPANG_PL_OBSERVE", "1").strip().lower() not in ("0", "false", "no")
ENABLE_COUPANG_RECO_OBSERVE = os.getenv("ENABLE_COUPANG_RECO_OBSERVE", "1").strip().lower() not in ("0", "false", "no")
COUPANG_PL_CLEAN_BRAND_IDS: Tuple[Optional[int], ...] = (None, 1001, 1002, 1003, 1004, 1006, 1008, 1010, 1011)
ENABLE_ENURI_MARKET = os.getenv("ENABLE_ENURI_MARKET", "1").strip().lower() not in ("0", "false", "no")
ENABLE_RARITY_CAPTION_LINE = os.getenv("ENABLE_RARITY_CAPTION_LINE", "1").strip().lower() in ("1", "true", "yes")
ENABLE_TOSS_DEALS = os.getenv("ENABLE_TOSS_DEALS", "0").strip().lower() in ("1", "true", "yes")
# /deals/?view=drop 목록이 13~14일 지연되어 요청 낭비가 크므로 기본 일시중지한다(ENABLE_DEALSPOT_FEED=1로 재개).
ENABLE_DEALSPOT_FEED = os.getenv("ENABLE_DEALSPOT_FEED", "0").strip().lower() in ("1", "true", "yes")
DAILY_MAX_TOSS_DEALS = max(1, int(os.getenv("DAILY_MAX_TOSS_DEALS", "100") or "100"))
NIGHT_MAX_TOSS_DEALS = max(1, int(os.getenv("NIGHT_MAX_TOSS_DEALS", "100") or "100"))
TOSS_MAX_PER_RUN = max(1, int(os.getenv("TOSS_MAX_PER_RUN", "3") or "3"))
TOSS_MIN_INTERVAL_MINUTES = max(0, int(os.getenv("TOSS_MIN_INTERVAL_MINUTES", "0") or "0"))
TOSS_SLOT_CAPS: Dict[str, int] = {
    "night": NIGHT_MAX_TOSS_DEALS,
    "morning": 100,
    "afternoon": 100,
    "evening": 100,
}
CATEGORY_BEST_SHADOW_LIMIT = 100
ENABLE_DIRECT_PRICE_TRACKER = True
DIRECT_TRACKER_VERIFY_MIN_DAYS = 3
DIRECT_TRACKER_PUBLISH_MODE = "verified_public"  # 3일+ 검증 급락만 공개 전단지 적재 (1~2일 초기 급락은 운영자 검수 DM 생략)
DIRECT_TRACKER_WATCHLIST_MAX = 500
DIRECT_TRACKER_RECHECK_PER_SLOT = 2
ENABLE_GOLDBOX_AUTONOMOUS = True
GOLDBOX_NEAR_LOW_PCT = 108
ENABLE_RANK_SURGE_VERIFY = True
ENABLE_UNIT_ANOMALY_DETECTOR = True
ENABLE_HIGH_TICKET_SEED_OBSERVE = True
ENABLE_ORDER_WINNER_SEED = True
ENABLE_PRICE_BASELINE_SYNC = True
ENABLE_DEMAND_WEIGHTED_SEEDS = True
ENABLE_COUPANG_PB_SCANNER = True
ENABLE_USER_WATCH_PRIORITY_SYNC = True
ORDER_WINNER_LOOKBACK_DAYS = 14
ORDER_WINNER_SEEDS_PER_SLOT = 2
HIGH_TICKET_SEED_QUERIES_PER_SLOT = 2
HIGH_TICKET_SEED_MAX_PER_QUERY = 2
FIELD_OBSERVATION_TARGETS = ("books", "tools", "pet")
# 식품·생활은 본품이 맞으면 소포장·특가도 관측한다. 발행에는 기존 가격 검증을 적용한다.
EVERYDAY_QUERIES = {
    "living": ("크리넥스 화장지", "깨끗한나라 물티슈", "잘풀리는집 키친타월", "프릴 주방세제", "비트 세탁세제"),
    "food": ("오리온 오징어땅콩", "농심 신라면", "펩시 제로", "프링글스 감자칩", "동원 라이트스탠다드 참치"),
}
# 별도 베스트 목록이 없는 공구는 일반 검색 슬롯 하나를 90분마다 사용한다.
TOOL_SEARCH_SEEDS = (
    ("보쉬 전동드릴", 60_000),
    ("디월트 전동드릴", 40_000),
    ("웍스 전동드라이버", 15_000),
    ("코메론 줄자", 4_000),
    ("토크 렌치", 8_000),
    ("공구 세트", 12_000),
)
TOOL_SEARCH_RESULT_LIMIT = 10
TOOL_SEARCH_MAX_OBSERVATIONS = 6
HIGH_TICKET_SEED_DELAY_SEC = 0.35
COUPANG_SEARCH_BUDGET_PER_RUN = 7
HIGH_TICKET_IT_SEEDS: Tuple[Tuple[str, int], ...] = (
    # 식품·건강식품·음료
    ("종근당 락토핏 골드", 15_000),
    ("정관장 에브리타임", 40_000),
    ("일동후디스 하이뮨 프로틴", 25_000),
    ("동원참치 선물세트", 20_000),
    ("비비고 왕교자", 12_000),
    ("햇반 백미", 15_000),
    ("삼다수 2L", 10_000),
    ("카누 아메리카노", 18_000),
    ("스타벅스 캡슐커피", 18_000),
    ("올리브유 엑스트라버진", 15_000),
    ("하림 닭가슴살", 15_000),
    ("옵티멈 웨이 프로틴", 50_000),
    ("오쏘몰 이뮨", 40_000),
    # 생활·제지·세제·욕실·유아
    ("퍼실 액체세제 대용량", 18_000),
    ("다우니 섬유유연제 대용량", 15_000),
    ("크리넥스 3겹 데코앤소프트", 18_000),
    ("하기스 매직컴포트 기저귀", 35_000),
    ("코멧 아기 물티슈", 10_000),
    ("케라시스 샴푸 대용량", 12_000),
    ("질레트 프로글라이드 면도날", 25_000),
    ("오랄비 전동칫솔모", 20_000),
    ("브리타 막스트라 필터", 25_000),
    # 뷰티·더마·향수
    ("설화수 윤조에센스 세트", 70_000),
    ("에스티로더 갈색병", 80_000),
    ("닥터지 레드 블레미쉬 크림", 15_000),
    ("라로슈포제 시카플라스트 밤", 18_000),
    ("달바 화이트 트러플 미스트", 18_000),
    ("토리든 다이브인 세럼", 15_000),
    ("에스트라 아토베리어 크림", 20_000),
    ("아누아 어성초 토너", 15_000),
    ("마녀공장 클렌징오일", 15_000),
    ("라운드랩 자작나무 선크림", 15_000),
    ("메디힐 마스크팩 30매", 15_000),
    # 가전·IT·PC·게임
    ("닌텐도 스위치 OLED", 250_000),
    ("로보락 로봇청소기", 450_000),
    ("다이슨 에어랩", 350_000),
    ("에어팟 프로", 200_000),
    ("갤럭시 버즈3", 100_000),
    ("필립스 소닉케어 전동칫솔", 40_000),
    ("필립스 전기면도기", 60_000),
    ("테팔 에어프라이어", 70_000),
    ("드롱기 커피머신", 250_000),
    ("로지텍 무선 마우스", 35_000),
    ("LG 울트라기어 모니터", 200_000),
    ("삼성 외장 SSD", 80_000),
    ("앤커 보조배터리", 25_000),
    ("미닉스 음식물처리기", 250_000),
    # 가구·주방·인테리어
    ("지누스 매트리스", 120_000),
    ("시디즈 의자", 150_000),
    ("스타우브 냄비", 150_000),
    ("휘슬러 압력솥", 200_000),
    ("테팔 프라이팬 세트", 35_000),
    ("글라스락 밀폐용기 세트", 25_000),
    ("알레르망 차렵이불", 50_000),
    ("가누다 베개", 80_000),
    ("암막 커튼", 25_000),
    # 완구·취미·도서
    ("레고 테크닉", 40_000),
    ("레고 클래식", 25_000),
    ("루미큐브 보드게임", 20_000),
    ("캐치티니핑 완구", 25_000),
    ("탐사 복사용지 80g", 18_000),
    ("모나미 유성 볼펜 세트", 5_000),
    ("파버카스텔 색연필 세트", 8_000),
    ("초등 수학 문제집", 8_000),
    # 패션의류·잡화
    ("나이키 운동화", 55_000),
    ("뉴발란스 운동화", 65_000),
    ("아디다스 슬리퍼", 20_000),
    ("노스페이스 바람막이", 80_000),
    ("캘빈클라인 드로즈", 25_000),
    ("크록스 클로그", 30_000),
    # 반려동물
    ("로얄캐닌 사료", 40_000),
    ("하림펫푸드 더리얼", 25_000),
    ("이나바 챠오 츄르", 15_000),
    ("고양이 벤토나이트 모래", 18_000),
    ("반려견 배변패드 대용량", 15_000),
    ("고양이 스크래처 리필", 8_000),
    ("강아지 덴탈껌", 8_000),
    # 스포츠·캠핑·자동차·공구·원예
    ("이고진 요가매트", 15_000),
    ("실내자전거", 90_000),
    ("헬리녹스 캠핑의자", 70_000),
    ("스탠리 아이스박스", 50_000),
    ("불스원샷 연료첨가제", 18_000),
    ("보쉬 전동드릴", 60_000),
    ("육각 렌치 세트", 8_000),
    ("스탠리 줄자", 5_000),
    ("샤오미 전동드라이버", 20_000),
    ("분갈이 배양토", 10_000),
)
HIGH_TICKET_SEED_EXCLUDE_KEYWORDS: Tuple[str, ...] = (
    "중고", "리퍼", "전시", "반품", "케이스", "필름", "파우치", "스트랩",
    "거치대", "호환", "필터", "물걸레", "더스트백", "한쪽", "단품",
    "케이블", "충전기", "커버", "가방", "스킨", "브라켓", "리모컨",
    "배터리", "어댑터", "거치", "보호", "렌탈", "악세사리", "액세서리",
    "부품", "교체용", "리필",
)
_AUTONOMOUS_VOUCHER_NOISE_RE = re.compile(
    r"종일권|입장권|이용권|자유이용권|숙박권|숙박|콘도|리조트|펜션|호텔\s*패키지|렌터카|항공권|액정보호필름|강화유리\s*필름",
    re.IGNORECASE,
)
_TOOL_BODY_BUNDLE_RE = re.compile(
    r"(?:본체\s*(?:포함|\+)|(?:전동\s*드릴|해머\s*드릴|임팩(?:트)?\s*드라이버|전동\s*드라이버)"
    r"\s*\+\s*(?:\d+(?:\.\d+)?\s*(?:ah|v)\s*)?(?:배터리|충전기|부속품|액세서리|악세사리))"
)
_TOOL_BODY_EXCLUSION_RE = re.compile(r"(?:본체|공구|전동\s*드릴|드라이버)\s*(?:미포함|제외|별매)|미포함\s*세트")


def _is_excluded_autonomous_title(title: str, seed_query: str = "", *, allow_tool_bundle: bool = False) -> bool:
    """시드 자체 품목명(슬리퍼·필터·보조배터리·충전기)을 오차단하지 않는 자율탐색 제외 판별."""
    low_t = str(title or "").strip().lower()
    if not low_t:
        return False
    if _AUTONOMOUS_VOUCHER_NOISE_RE.search(low_t):
        return True
    q_low = str(seed_query or "").strip().lower()
    exempt: Set[str] = set()
    if q_low:
        for ex in HIGH_TICKET_SEED_EXCLUDE_KEYWORDS:
            if ex in q_low:
                exempt.add(ex)
        if "보조배터리" in q_low or "충전기" in q_low:
            exempt.update(("배터리", "충전기", "케이블"))
    if allow_tool_bundle:
        if _TOOL_BODY_EXCLUSION_RE.search(low_t):
            return True
        if _TOOL_BODY_BUNDLE_RE.search(low_t):
            exempt.update(("배터리", "충전기", "액세서리", "악세사리", "가방", "케이스"))
    for ex in HIGH_TICKET_SEED_EXCLUDE_KEYWORDS:
        if ex in exempt:
            continue
        if ex == "리퍼":
            if re.search(r"(?<!슬)리퍼", low_t):
                return True
        elif ex in low_t:
            return True
    return False
_COUPANG_PB_BRAND_RE = re.compile(
    r"(?<![가-힣a-zA-Z])(?:탐사수|탐사(?:\s|$|,)|곰곰(?:\s|$|,)|코멧(?:\s|$|,)|홈플래닛|비비엔|bebeen|베이스알파)",
    re.IGNORECASE,
)
COUPANG_PB_SEEDS: Tuple[Tuple[str, int], ...] = (
    ("탐사수 무라벨 2L", 6_000),
    ("탐사 아기 물티슈", 8_000),
    ("탐사 3겹 롤화장지", 12_000),
    ("탐사 배변패드", 10_000),
    ("탐사 고양이 벤토나이트 모래", 12_000),
    ("탐사 복사용지 80g", 15_000),
    ("곰곰 신동진쌀", 20_000),
    ("곰곰 소중한 우리쌀밥", 12_000),
    ("곰곰 닭가슴살", 10_000),
    ("곰곰 멸균우유", 12_000),
    ("곰곰 탄산수", 8_000),
    ("곰곰 훈제오리", 12_000),
    ("코멧 순백 3겹 롤화장지", 12_000),
    ("코멧 저자극 아기 물티슈", 8_000),
    ("코멧 액체 세탁세제", 10_000),
    ("코멧 니트릴장갑", 8_000),
    ("코멧 3겹 키친타올", 8_000),
    ("홈플래닛 멀티탭", 8_000),
    ("홈플래닛 고속충전기", 8_000),
    ("비비엔 유아물티슈", 8_000),
)


def is_coupang_pb_product(title: str) -> bool:
    """쿠팡 자체·전용 브랜드(PB: 탐사·곰곰·코멧·홈플래닛·비비엔·베이스알파) 상품 여부 반환."""
    t = str(title or "").strip()
    return bool(t and _COUPANG_PB_BRAND_RE.search(t))


_RECOGNIZED_RETAIL_BRAND_RE = re.compile(
    r"(?<![가-힣a-zA-Z])(?:"
    r"농심|오뚜기|CJ|제일제당|비비고|햇반|고메|오리온|롯데|해태|크라운|동원|사조|대상|청정원|종가|풀무원|"
    r"매일|서울우유|남양|빙그레|동서|맥심|카누|스타벅스|네스프레소|일리|코카콜라|코카-콜라|펩시|칠성|"
    r"삼다수|백산수|아이시스|에비앙|트레비|포카리|게토레이|파워에이드|레쓰비|칸타타|정관장|하림|목우촌|"
    r"한돈|스팸|신라면|진라면|불닭|짜파게티|삼양|팔도|켈로그|포스트|오설록|하겐다즈|나뚜루|미닛메이드|"
    r"덴마크|연세우유|파스퇴르|카프리선|환타|스프라이트|밀키스|토레타|몬스터|레드불|"
    r"LG생활건강|아모레퍼시픽|유한킴벌리|크리넥스|깨끗한나라|모나리자|잘풀리는집|코디|하기스|팸퍼스|"
    r"다우니|피죤|퍼실|테크|피지|비트|샤프란|페브리즈|질레트|도루코|쉬크|오랄비|센소다인|2080|메디안|"
    r"페리오|리스테린|가그린|케라시스|엘라스틴|도브|니베아|바세린|뉴트로지나|닥터지|라로슈포제|아벤느|"
    r"에스트라|피지오겔|세타필|브리타|글라스락|락앤락|테팔|해피콜|3M|스카치|듀라셀|에너자이저|시저|"
    r"로얄캐닌|ANF|이나바|츄르|좋은느낌|화이트|쏘피|바디피트|"
    r"삼성|삼성전자|갤럭시|LG전자|엘지|애플|Apple|아이폰|아이패드|맥북|에어팟|다이슨|필립스|브라운|"
    r"로보락|드리미|에코백스|쿠쿠|쿠첸|위닉스|캐리어|코웨이|SK매직|신일|파세코|한경희|샤오미|로지텍|"
    r"레이저|소니|보스|젠하이저|마샬|JBL|앤커|벨킨|아트뮤|샌디스크|웨스턴디지털|씨게이트|시놀로지|"
    r"아수스|ASUS|MSI|기가바이트|레노버|HP|DELL|델|에이서|벤큐|알파스캔|한성컴퓨터|키크론|앱코|체리|"
    r"니콘|캐논|고프로|인스타360|닌텐도|플레이스테이션|엑스박스|스팀덱|"
    r"뉴케어|닥터유|아몬드브리즈|오트사이드|기꼬만|연두|샘표|첵스|킷캣|KitKat|하리보|프링글스|로아커|누텔라|"
    r"나이키|아디다스|뉴발란스|크록스|노스페이스|유니클로|레고|LEGO|"
    r"보쉬|디월트|마끼다|모나미|"
    r"몽쉘|빈츠|마가렛트|킨더|포카칩|초코파이|유한락스|유한양행|일리윤|코코도르|비빔면|"
    r"꼬북칩|홈런볼|에이스|칙촉|카스타드|오예스|빼빼로|새우깡|감자깡|허니버터|크런키|가나|"
    r"페레로|트윅스|스니커즈|엠앤엠|필라델피아|올가홀푸드|마코펫|네츄럴코어|하림펫|쉬바|팬시피스트|"
    r"링티|메디힐|이니스프리|라운드랩|센카|달바|몰티져스|나랑드|카레여왕"
    r")",
    re.IGNORECASE,
)


def _lowchart_candidate_allowed(title: str, category: str, evidence: dict) -> bool:
    """전문 분야 미등록 브랜드는 충분한 구매 후기와 높은 평점이 함께 있어야 한다."""
    if category == "food" or _is_recognized_retail_brand(title):
        return True
    if classify_broad_field(title) not in {"pet", "beauty", "books", "living", "interior", "tools", "hobby", "auto", "sports"}:
        return False
    try:
        return int(evidence.get("review_count") or 0) >= 500 and 4.6 <= float(evidence.get("rating_value") or 0) <= 5
    except (ValueError, TypeError, OverflowError):
        return False


def _is_recognized_retail_brand(title: str) -> bool:
    """오프라인 마트·대형 가전/IT 브랜드 또는 쿠팡 검증 PB 여부 반환."""
    t = str(title or "").strip()
    if not t:
        return False
    return is_coupang_pb_product(t) or bool(_RECOGNIZED_RETAIL_BRAND_RE.search(t))


ENABLE_NEWSROOM_PROMO_ALERT = False
ENABLE_QUIET_HOURS = False
ENABLE_FMKOREA_SOURCE = os.getenv("ENABLE_FMKOREA_SOURCE", "0").strip().lower() in ("1", "true", "yes")
DAILY_MAX_COMMUNITY_DEALS = 200
DAILY_MAX_TOTAL_DEALS = 200
DAILY_MAX_LOWCHART_DEALS = 4
LOWCHART_MIN_DISCOUNT_RATE = 28
LOWCHART_MIN_SAVINGS_WON = 2000
DAILY_MAX_DEALBAGO_DEALS = 10
DAILY_MAX_DEALSPOT_DEALS = 6
DEALBAGO_MIN_DISCOUNT_RATE = 20
DEALBAGO_IT_MIN_DISCOUNT_RATE = 10
DEALBAGO_MIN_SAVINGS_WON = 2000
DEALBAGO_SEARCH_CAP_PER_RUN = 2
JIRUM_SEARCH_CAP_PER_RUN = 2
LOWCHART_SEARCH_CAP_PER_RUN = 2
DEALSPOT_SEARCH_CAP_PER_RUN = 2
DEALBAGO_COMM_SEARCH_CAP_PER_RUN = 2
WHATDEAL_SEARCH_CAP_PER_RUN = 2
OHMYGET_SEARCH_CAP_PER_RUN = 2
GENIEALERT_SEARCH_CAP_PER_RUN = 2
DAILY_MAX_DIRECT_TRACKER_DEALS = 15
DAILY_MAX_DIRECT_TRACKER_TRUE_LOW_BONUS = 0
DIRECT_TRACKER_EXTERNAL_VERIFY_CAP_PER_RUN = 6
DIRECT_TRACKER_FOOD_MIN_DROP_PCT = 22
DIRECT_TRACKER_FOOD_MIN_SAVINGS_WON = 2000
DIRECT_TRACKER_BRAND_MIN_DROP_PCT = 25
DIRECT_TRACKER_BRAND_MIN_SAVINGS_WON = 2500
DIRECT_TRACKER_SUB10K_FOOD_MIN_SAVINGS_WON = 1200
DIRECT_TRACKER_SUB10K_BRAND_MIN_SAVINGS_WON = 1500
COMMUNITY_REACTION_SOURCES = (
    "arca",
    "ruliweb",
    "ppomppu",
    "dealbada",
    "clien",
    "city",
    "eomisae",
    "fmkorea",
    "etoland",
    "dogdrip",
    "coolenjoy",
)
MAX_COMMUNITY_PER_RUN = 20
MAX_PER_SOURCE_PER_RUN = 6
MIN_COMMUNITY_INTERVAL_MINUTES = 0
FLYER_BATCH_SIZE = 4
FLYER_ITEM_TTL_HOURS = 2
FLYER_QUEUE_MAX_RECHECK_FAILS = 3
_QUEUE_RECHECK_BACKOFF_MINUTES: Tuple[int, ...] = (5, 15, 30)
ENABLE_SCHEDULED_FLYER_SLOTS = False
_COLLECTION_RUN_ID = uuid4().hex
SCHEDULED_FLYER_SLOTS: Tuple[Tuple[int, int, str], ...] = (
    (1, 8, "아침"),
    (2, 12, "점심"),
    (3, 19, "저녁"),
)
SCHEDULED_SLOT_WINDOW_MINUTES = 45
SCHEDULED_SLOT_MAX_BATCH_FLYERS = 2
SCHEDULED_SLOT_MAX_IT_SOLO = 2
BREAKING_SOLO_MIN_VOTES = 20
BREAKING_SOLO_MIN_COMMENTS = 30
BREAKING_SOLO_HIGH_TICKET_ORIG = 300_000
BREAKING_SOLO_HIGH_TICKET_SAVE = 100_000
BREAKING_SOLO_HIGH_TICKET_MIN_DISC = 20
BREAKING_SOLO_HIGH_TICKET_LOW_MIN_DISC = 15
ENABLE_HIGH_DISCOUNT_SOLO = True
DAILY_MAX_HIGH_DISCOUNT_SOLO = 5
HIGH_DISCOUNT_SOLO_MIN_RATE = 40
HIGH_DISCOUNT_SOLO_MIN_SAVINGS = 3_000
HIGH_DISCOUNT_SOLO_IT_ORIG = 200_000
HIGH_DISCOUNT_SOLO_IT_MIN_RATE = 20
HIGH_DISCOUNT_SOLO_IT_MIN_SAVINGS = 30_000
QUIET_HOURS_START = 0
QUIET_HOURS_END = 7

WAIT_EXPIRE_MINUTES = 240
WAIT_EXPIRE_NIGHT_MINUTES = 360
WAIT_NIGHT_MIN_UNTIL_HOUR = 10
WAIT_NIGHT_MIN_UNTIL_MINUTE = 30
WAIT_RECHECK_MIN_MINUTES = 8
WAIT_RECHECK_LATE_MINUTES = 30
WAIT_RECHECK_LATE_AFTER_MINUTES = 120
DISCOVERY_PRICE_MISMATCH_MAX_RECHECKS = 4
_DISCOVERY_RECHECK_BACKOFF_MINUTES = (15, 25, 35, 45)
SOURCE_429_DEFAULT_COOLDOWN_MINUTES = 30
SOURCE_403_COOLDOWN_MINUTES = 120
SOURCE_403_COOLDOWN_OVERRIDES: Dict[str, int] = {
    "lowchart": 360,
    "jirum": 360,
    "fmkorea": 360,
    "etoland": 360,
    "dogdrip": 360,
    "geniealert": 360,
    "dealspot": 360,
    "dealbago_comm": 360,
    "whatdeal": 360,
    "ohmyget": 360,
    "ohmyget_rss": 360,
    "hotdealmoeum": 360,
    "city": 360,
    "eomisae": 360,
    "enuri": 360,
}
SOURCE_403_ESCALATION_STEP1_MINUTES = 720   # 5시간(300분)+ 지속 403 -> 12시간 휴식
SOURCE_403_ESCALATION_STEP2_MINUTES = 1440  # 18시간(1080분)+ 지속 403 -> 24시간 휴식
_LOCAL_LOWCHART_MAX_CALLS_PER_RUN = 4       # 로컬 고정 IP 1회 실행당 lowchart 미캐시 조회 상한
_HOST_PACING_SECONDS: Dict[str, Tuple[float, float]] = {
    "lowchart": (2.2, 3.6),
    "jirum": (1.2, 2.0),
    "dealbago": (1.0, 1.8),
    "geniealert": (1.0, 1.8),
    "whatdeal": (1.0, 1.8),
    "hotdealmoeum": (1.0, 1.8),
    "etoland": (1.0, 1.8),
    "dogdrip": (1.0, 1.8),
    "ohmyget": (1.0, 1.8),
    "city": (1.0, 1.8),
    "eomisae": (1.0, 1.8),
}
_LAST_HOST_REQUEST_TS: Dict[str, float] = {}
_RUN_HOST_REQUEST_COUNTS: Dict[str, int] = {}
SOURCE_429_COOLDOWN_OVERRIDES: Dict[str, int] = {
    "dealbago": 60,
    "dealbago_comm": 60,
    "whatdeal": 60,
    "ohmyget": 60,
    "ohmyget_rss": 60,
    "hotdealmoeum": 60,
    "geniealert": 60,
    "etoland": 60,
    "dogdrip": 60,
    "city": 60,
    "eomisae": 60,
    "enuri": 60,
    "dealspot": 60,
    "lowchart": 60,
    "jirum": 120,
}
SOURCE_MIN_POLL_INTERVAL_MINUTES: Dict[str, int] = {
    "dealbago": 15,
    "dealbago_comm": 20,
    "whatdeal": 15,
    "ohmyget": 15,
    "ohmyget_rss": 30,
    "hotdealmoeum": 15,
    "geniealert": 30,
    "fmkorea": 15,
    "etoland": 15,
    "dogdrip": 15,
    "city": 20,
    "eomisae": 20,
    "lowchart": 20,
    "dealspot": 25,
    "jirum": 45,
    "ruliweb": 15,
    "dealbada": 15,
    "clien": 15,
}
SOURCE_POLL_JITTER_MAX_SECONDS = 180
PRICE_DROP_REENTRY_PCT = 5.0
PRODUCT_DEDUP_DAYS = 14
PRODUCT_DEDUP_HOURS = PRODUCT_DEDUP_DAYS * 24
PUBLIC_GUIDE = True
_PACK_HISTORY = []
_POSTED_PRODUCTS = []


def _prepare_quality(item, price_db, current):
    if PUBLIC_GUIDE:
        try:
            deal_quality.enrich(item, price_db, current)
        except Exception as exc:
            logger.warning("실측 근거 확인 보류 (%s)", type(exc).__name__)
        item["selection_score"] = deal_quality.priority(item)
    return deal_quality.duplicate(item, _PACK_HISTORY, current.timestamp())


def _remember_packs(items):
    for item in items:
        if offer := deal_quality.unit_offer(item):
            _PACK_HISTORY.append((*offer, time.time()))
_RUN_BLOCKED_SOURCES: Set[str] = set()
_SEARCH_API_CALLS_THIS_RUN = 0
_SEARCH_API_RESERVED_FOR_PUBLICATION = 0


_SEARCH_API_CALLS_THIS_RUN = 0
_SEARCH_API_RESERVED_FOR_PUBLICATION = 0
_SEARCH_API_RESERVED_FOR_RECHECK = 0
_SEARCH_429_TRIPPED = False
_RUN_SEARCH_CACHE: Dict[str, Dict[str, Any]] = {}


def _search_cache_key(keyword: str, limit: int = 10) -> str:
    norm = re.sub(r"\s+", " ", str(keyword or "").strip().lower())
    return f"{norm}|{int(limit or 10)}"


def _map_search_purpose(caller: str) -> str:
    c = str(caller or "").strip().lower()
    if c.startswith(("jirum", "lowchart")):
        return "discovery"
    if c.startswith(("seed", "order_seed", "recheck")):
        return "direct_tracker"
    if c.startswith("image"):
        return "image"
    if c.startswith("studio"):
        return "studio"
    return "verify"


class _UnifiedSearchGuard:
    """PC·클라우드·이미지 보완 검색이 모두 동일한 D1 직전 60분 9회 예산·캐시·429 차단기를 타게 한다."""

    def __init__(self, runner: str = "pc"):
        self.runner = runner

    def acquire(self, *, keyword: str, limit: int = 10, caller: str = "direct", purpose: str = "") -> Dict[str, Any]:
        global _SEARCH_API_CALLS_THIS_RUN
        eff_purpose = purpose or _map_search_purpose(caller)
        ck = _search_cache_key(keyword, limit)
        if ck in _RUN_SEARCH_CACHE:
            return {"ok": True, "allowed": True, "cached": True, "response": _RUN_SEARCH_CACHE[ck]}
        if _SEARCH_429_TRIPPED:
            return {"ok": True, "allowed": False, "reason": "cooldown_429"}
        dec = acquire_search_budget(caller, eff_purpose, self.runner, keyword, limit)
        if dec.get("cached") and isinstance(dec.get("response"), dict):
            _RUN_SEARCH_CACHE[ck] = dec["response"]
            return dec
        if dec.get("ok"):
            if dec.get("allowed"):
                _SEARCH_API_CALLS_THIS_RUN += 1
            else:
                logger.info(
                    "⏸️ [D1 통합 검색 예산] %s 차단 (사유=%s, 직전60분=%s/%s)",
                    caller.partition(":")[0],
                    dec.get("reason"),
                    dec.get("used_60m", "?"),
                    dec.get("cap", 9),
                )
            return dec
        logger.warning("⏸️ [검색 예산 D1 장애] 과호출 방지 차단 (%s)", dec.get("reason"))
        return {"ok": False, "allowed": False, "reason": "d1_fail_closed"}

    def complete(
        self,
        *,
        ledger_id: int = 0,
        keyword: str = "",
        limit: int = 10,
        http_status: int = 0,
        response_data: Optional[Dict[str, Any]] = None,
    ) -> None:
        global _SEARCH_429_TRIPPED
        if http_status == 429:
            _SEARCH_429_TRIPPED = True
            logger.warning("🛑 [쿠팡 검색 429 감지] 동일 회차 및 D1 60분 검색 중단 발동")
        elif http_status == 200 and isinstance(response_data, dict) and str(response_data.get("rCode")) == "0":
            _RUN_SEARCH_CACHE[_search_cache_key(keyword, limit)] = response_data
        if is_click_tracker_enabled():
            complete_search_budget(ledger_id, keyword, limit, http_status, response_data=response_data)


def _reset_search_api_budget() -> None:
    global _SEARCH_API_CALLS_THIS_RUN, _SEARCH_API_RESERVED_FOR_PUBLICATION, _SEARCH_API_RESERVED_FOR_RECHECK, _SEARCH_429_TRIPPED
    _SEARCH_API_CALLS_THIS_RUN = 0
    _SEARCH_API_RESERVED_FOR_PUBLICATION = 0
    _SEARCH_API_RESERVED_FOR_RECHECK = 0
    _SEARCH_429_TRIPPED = False
    _RUN_SEARCH_CACHE.clear()


def _reserve_publication_lookups(queue: List[Dict[str, Any]]) -> None:
    """대기 중인 쿠팡 직접 추적 딜의 발송 직전 재조회 횟수를 확보한다."""
    global _SEARCH_API_RESERVED_FOR_PUBLICATION
    _SEARCH_API_RESERVED_FOR_PUBLICATION = sum(
        item.get("source") in _COUPANG_API_PRICE_REFRESH_SOURCES for item in queue
    )


def _reserve_recheck_lookups(count: int = DIRECT_TRACKER_RECHECK_PER_SLOT) -> None:
    """탐색·시드가 검색 한도를 전부 소진해 직접추적 관심목록 재조회가 굶지 않도록 슬롯을 예약한다."""
    global _SEARCH_API_RESERVED_FOR_RECHECK
    _SEARCH_API_RESERVED_FOR_RECHECK = max(0, int(count or 0))


def _consume_search_api_budget(caller: str) -> bool:
    """쿠팡 products/search 회차 상한 및 429 중단 플래그 확인."""
    global _SEARCH_API_CALLS_THIS_RUN
    if _SEARCH_429_TRIPPED:
        logger.info("🛑 [쿠팡 검색 429 중단 중] %s 생략", caller.partition(":")[0])
        return False
    limit = COUPANG_SEARCH_BUDGET_PER_RUN
    if not caller.startswith("quote:"):
        limit -= _SEARCH_API_RESERVED_FOR_PUBLICATION
        if caller != "recheck":
            limit -= _SEARCH_API_RESERVED_FOR_RECHECK
    if _SEARCH_API_CALLS_THIS_RUN >= limit:
        logger.info("⏸️ [쿠팡 검색 한도 보호] 회차 상한(%d회) 도달로 %s 생략", COUPANG_SEARCH_BUDGET_PER_RUN, caller.partition(":")[0])
        return False
    # 통합 가드가 활성화되어 있으면 실제 차감은 search_products() 내부 acquire()에서 원자적으로 수행한다.
    import coupang_api as _ca_mod
    if _ca_mod.get_search_guard() is None:
        _SEARCH_API_CALLS_THIS_RUN += 1
    return True


_UNSET_SUB_ID: Any = object()


def _call_search_products(
    keyword: str,
    limit: int = 10,
    sub_id: Any = _UNSET_SUB_ID,
    *,
    caller: str = "direct",
    purpose: str = "verify",
) -> Dict[str, Any]:
    """모든 push_deals.py 검색 호출에 caller/purpose를 전달(테스트 Mock/람다 호환 — 단일 호출 보장)."""
    fn = coupang_api.search_products
    kwargs: Dict[str, Any] = {"limit": limit}
    if sub_id is not _UNSET_SUB_ID:
        kwargs["sub_id"] = sub_id
    cls_fn = getattr(type(coupang_api), "search_products", None)
    fn_func = getattr(fn, "__func__", None)
    if cls_fn is not None and fn_func is not None and fn_func is cls_fn:
        kwargs["caller"] = caller
        kwargs["purpose"] = purpose
    return fn(keyword, **kwargs)


def _compute_wait_expire_minutes(now_dt: Optional[datetime] = None) -> int:
    """시간대별 반응 대기 상한(분): 주간(08~23시) 4시간, 새벽(00~07시) 6시간(최소 10:30 KST까지 보장)."""
    dt = now_dt if isinstance(now_dt, datetime) else datetime.now(KST)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=KST)
    else:
        dt = dt.astimezone(KST)
    if 0 <= dt.hour < 8:
        morning_floor = dt.replace(
            hour=WAIT_NIGHT_MIN_UNTIL_HOUR,
            minute=WAIT_NIGHT_MIN_UNTIL_MINUTE,
            second=0,
            microsecond=0,
        )
        mins_until_floor = int((morning_floor - dt).total_seconds() // 60)
        return max(WAIT_EXPIRE_NIGHT_MINUTES, mins_until_floor)
    return WAIT_EXPIRE_MINUTES


def _wait_recheck_min_minutes(
    pending: Optional[Dict[str, Any]],
    now_dt: Optional[datetime] = None,
) -> int:
    """대기 사유·경과 시간에 따른 재확인 간격(분) 반환."""
    if not isinstance(pending, dict):
        return WAIT_RECHECK_MIN_MINUTES
    reason = str(pending.get("reason") or "").strip().lower()
    if reason in ("unconfirmed_price", "stale_quote"):
        cnt = max(0, int(pending.get("recheck_count", 0) or 0))
        idx = min(cnt, len(_DISCOVERY_RECHECK_BACKOFF_MINUTES) - 1)
        return _DISCOVERY_RECHECK_BACKOFF_MINUTES[idx]
    first_raw = str(pending.get("first_seen_at") or "").strip()
    if first_raw:
        try:
            first_dt = datetime.fromisoformat(first_raw)
            if first_dt.tzinfo is None:
                first_dt = first_dt.replace(tzinfo=KST)
            else:
                first_dt = first_dt.astimezone(KST)
            dt = now_dt if isinstance(now_dt, datetime) else datetime.now(KST)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=KST)
            else:
                dt = dt.astimezone(KST)
            if (dt - first_dt).total_seconds() >= WAIT_RECHECK_LATE_AFTER_MINUTES * 60:
                return WAIT_RECHECK_LATE_MINUTES
        except Exception:
            pass
    return WAIT_RECHECK_MIN_MINUTES

ENABLE_TRACK_B2_NO_ORIG_FOOD = False  # 정가 미확인(할인율 0%) 식품 단가·반응 단독 송출 비활성화
ENABLE_COMMUNITY_HOT_NO_ORIG = False  # 정가·할인율 미확인(0%) 상품 송출 비활성화
# 유료배송(배송비 별도·착불·배송비 꼼수·미충족 조건부 무료) 전면 차단 (기본 False = 무료/로켓/와우무료만 허용)
ALLOW_PAID_SHIPPING = os.getenv("ALLOW_PAID_SHIPPING", "0").strip().lower() in ("1", "true", "yes")

CATEGORY_MIN_DISCOUNT_MAP = {
    "food": 20,
    "living": 20,
    "it": 15,
    "general": 20,
}
HIGH_TICKET_MIN_ORIG_PRICE = 300_000
IT_HIGH_SAVINGS_MIN_RATE = 8
IT_HIGH_SAVINGS_MIN_WON = 30_000
HIGH_TICKET_LARGE_ORIG_PRICE = 1_000_000
HIGH_TICKET_LARGE_SAVE_MIN_WON = 70_000
HIGH_TICKET_LARGE_SAVE_MIN_RATE = 7
LOW_PRICE_BAIT_MAX_PRICE = 15_000
LOW_PRICE_BAIT_MIN_RATE = 25
LOW_PRICE_BAIT_CATEGORIES = ("food", "living")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/134.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
}
_ORIG_REQUESTS_GET = requests.get
try:
    import requests_cache as _requests_cache
except ImportError:
    _requests_cache = None

ENABLE_HTTP_CACHE = os.getenv("ENABLE_HTTP_CACHE", "1").strip().lower() not in ("0", "false", "no")
HTTP_CACHE_TTL_SECONDS = max(30, int(os.getenv("HTTP_CACHE_TTL_SECONDS", "180") or 180))
HTTP_CACHE_DB_PATH = os.path.join(BASE_DIR, "data", "http_cache.sqlite")
_HTTP_CACHE_EXCLUDED_HOSTS = (
    "api.telegram.org",
    "api-gateway.coupang.com",
    "*.workers.dev",
    "link.coupang.com",
    "coupa.ng",
    "openapi.naver.com",
    "btcdn.etoland.co.kr",
    "cdn.dealbago.com",
    "cdn.jirum-alarm.com",
    "static.danuri.io",
    "*.coupangcdn.com",
    "*.cloudfront.net",
)
_HTTP_CACHE_STATS = {"hits": 0, "misses": 0}
_HTTP_CACHE_MAX_BODY_BYTES = 512_000
_LAST_COLLECTOR_RAW_POSTS: Dict[str, int] = {}
DAILY_MAX_GOLDBOX_CURATED_DEALS = max(0, int(os.getenv("DAILY_MAX_GOLDBOX_CURATED_DEALS", "8") or 8))


def _http_cache_filter_fn(response) -> bool:
    """이미지/바이너리/대용량 응답(512KB 초과)은 HTTP 캐시에 저장하지 않는다."""
    try:
        ctype = str((getattr(response, "headers", None) or {}).get("Content-Type") or "").lower()
        if any(ctype.startswith(pfx) for pfx in ("image/", "video/", "audio/", "application/octet-stream")):
            return False
        clen_raw = str((getattr(response, "headers", None) or {}).get("Content-Length") or "").strip()
        if clen_raw.isdigit() and int(clen_raw) > _HTTP_CACHE_MAX_BODY_BYTES:
            return False
        raw_content = getattr(response, "_content", None)
        if isinstance(raw_content, (bytes, bytearray)) and len(raw_content) > _HTTP_CACHE_MAX_BODY_BYTES:
            return False
    except Exception:
        return False
    return True


def _build_http_cache_exclusions() -> Dict[str, Any]:
    if _requests_cache is None:
        return {}
    return {host: _requests_cache.DO_NOT_CACHE for host in _HTTP_CACHE_EXCLUDED_HOSTS}


def _create_http_session(
    *,
    cache_path: Optional[str] = None,
    enabled: Optional[bool] = None,
    expire_after: int = HTTP_CACHE_TTL_SECONDS,
) -> requests.Session:
    """실운영 GET 중복 호출과 재수집을 줄이는 requests-cache SQLite 세션을 생성한다."""
    use_cache = (
        bool(enabled)
        if enabled is not None
        else (ENABLE_HTTP_CACHE and os.getenv("COUPANG_ACCESS_KEY", "") != "unit-test")
    )
    if use_cache and _requests_cache is not None:
        target = cache_path or HTTP_CACHE_DB_PATH
        try:
            parent = os.path.dirname(os.path.abspath(target))
            if parent:
                os.makedirs(parent, exist_ok=True)
            sess = _requests_cache.CachedSession(
                cache_name=target,
                backend="sqlite",
                expire_after=expire_after,
                allowable_codes=(200,),
                allowable_methods=("GET",),
                cache_control=False,
                stale_if_error=False,
                urls_expire_after=_build_http_cache_exclusions(),
                filter_fn=_http_cache_filter_fn,
            )
            sess.headers.update(HEADERS)
            return sess
        except Exception as exc:
            logger.warning("HTTP 캐시 세션 초기화 생략 (%s)", type(exc).__name__)
    sess = requests.Session()
    sess.headers.update(HEADERS)
    return sess


def _prune_http_cache(max_age_hours: int = 1) -> None:
    if _requests_cache is None or not isinstance(_HTTP_SESSION, _requests_cache.CachedSession):
        return
    try:
        _HTTP_SESSION.cache.delete(expired=True, older_than=timedelta(hours=max(1, int(max_age_hours))), vacuum=True)
    except Exception as exc:
        logger.warning("HTTP 캐시 정리 생략 (%s)", type(exc).__name__)


_HTTP_SESSION = _create_http_session()
_FRESH_HTTP_GET = False


def _http_get(url: str, *, bypass_cache: bool = False, **kwargs):
    """실운영에서는 requests-cache 세션으로 연결·쿠키·조건부 재검증을 유지하고, 테스트 모킹도 존중한다."""
    if requests.get is not _ORIG_REQUESTS_GET:
        return requests.get(url, **kwargs)
    force_fresh = bool(bypass_cache or _FRESH_HTTP_GET)
    if _requests_cache is not None and isinstance(_HTTP_SESSION, _requests_cache.CachedSession):
        if force_fresh:
            kwargs["force_refresh"] = True
        resp = _HTTP_SESSION.get(url, **kwargs)
        if getattr(resp, "from_cache", False):
            _HTTP_CACHE_STATS["hits"] += 1
        else:
            _HTTP_CACHE_STATS["misses"] += 1
        return resp
    return _HTTP_SESSION.get(url, **kwargs)


_ORIG_HTTP_GET = _http_get

SOURCE_LABEL_MAP = {
    "jirum": "지름알림",
    "dealbago": "딜바고",
    "dealbago_comm": "딜바고(커뮤니티)",
    "whatdeal": "왓딜",
    "ohmyget": "오마이겟",
    "ohmyget_rss": "오마이겟(RSS)",
    "hotdealmoeum": "핫딜모음",
    "geniealert": "지니알림",
    "city": "씨티",
    "eomisae": "어미새",
    "coupang_pl": "쿠팡PB(관측)",
    "coupang_reco": "추천상품(관측)",
    "dealspot": "딜스팟",
    "lowchart": "로우차트 가격급락",
    "coolenjoy": "쿨엔조이",
    "fmkorea": "에펨코리아",
    "etoland": "이토랜드",
    "dogdrip": "개드립",
    "toss_etoland": "토스(이토랜드)",
    "toss_dogdrip": "토스(개드립)",
    "toss_hotdealmoeum": "토스(핫딜모음)",
    "arca": "아카라이브",
    "ppomppu": "뽐뿌",
    "ruliweb": "루리웹",
    "dealbada": "딜바다",
    "clien": "클리앙",
    "goldbox_auto": "골드박스(자체)",
    "rank_surge": "랭킹급등(자체)",
    "unit_anomaly": "단가초저가(자체)",
    "direct_tracker": "쿠팡직접추적",
}


def get_source_label(source_name: str) -> str:
    """출처 코드를 한국어 커뮤니티 이름으로 변환"""
    return SOURCE_LABEL_MAP.get(str(source_name or "").strip().lower(), "커뮤니티")


_COMMENT_EXPAND_TRAIL_RE = re.compile(r"\s*펼쳐보기\s*[▼▾]?\s*$")
_URL_STRIP_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
_DOMAIN_STRIP_RE = re.compile(
    r"\b[a-zA-Z0-9.-]+\.(?:com|co\.kr|kr|live|me|gl|ly)(?:/\S*)?",
    re.IGNORECASE,
)
_LAUGH_CRY_SPAM_RE = re.compile(r"[ㅋㅎㅠㅜㄷㅇ~!?.,\s]+")
_TRAILING_CHATTER_RE = re.compile(r"(?:[ㅋㅎㅠㅜ]{2,}|\.{3,}|!{2,})\s*$")
_BODY_PREFIX_LABEL_RE = re.compile(
    r"^(?:상품명|가격|할인가|정상가|배송비|배송|링크|구매\s*링크|상품\s*링크|쇼핑몰|옵션|비고|설명|후기|리뷰)\s*[:：\-]\s*",
    re.IGNORECASE,
)
_QUESTION_MARKER_RE = re.compile(
    r"\?|(?:어떰|어때요|어때|괜찮나요|괜찮을까요|인가요|할까요|맞나요|알려주|궁금|뭐야|뭐임|있나요|있을까요|되나요|될까요|추천점|추천좀)(?:\s|$|[.!])"
)
_PRICE_SPEC_ONLY_RE = re.compile(
    r"^(?:[\d,]+\s*원(?:\s*[/·~]\s*(?:무배|무료배송|유료배송|배송비[\s\d,]*원?|개당[\s\d,]*원?))?|(?:무료배송|무배|와우\s*무료배송|로켓배송|카드할인|쿠폰적용))$",
    re.IGNORECASE,
)

_REACTION_BOILERPLATE_TOKENS = (
    "등록된 댓글이 없습니다",
    "핫딜을 공유하기 위해서는",
    "글쓴이를 배려하여",
    "로그인 후",
    "업자신고",
    "이 글을 보지 않았다면",
    "할인은 놓쳐도",
)
_REACTION_PROFANITY_TOKENS = (
    "시발", "씨발", "ㅅㅂ", "ㅆㅂ", "병신", "ㅂㅅ", "미친", "ㅁㅊ",
    "개새", "존나", "ㅈㄴ", "지랄", "꺼져", "새끼", "좆", "닥쳐", "ㅗ",
    "거유", "섹스", "야동", "딸치", "변태",
)
_REACTION_NEGATIVE_OR_NOISE_TOKENS = (
    "비싸", "비싼", "안싸", "안 싼", "안삼", "거름", "거르",
    "품절", "끝났", "종료", "마감", "업자", "바이럴", "광고",
    "쿠파스", "파트너스", "수수료", "링크", "로켓아니", "로켓 아니",
    "별로", "노맛", "최악", "취소", "환불", "사기", "낚시", "정가", "불매",
    "쿠팡 아웃", "쿠팡아웃", "의견 다름", "의견다름", "다른의견", "다른 의견",
    "비추", "역바이럴", "알리", "테무", "중국산", "짝퉁",
    "버리는 용도", "버리는용도", "쓰다 버리", "쓰다가 버리",
    "싼데 비싸", "맛없", "호불호", "글쎄", "고민 중", "고민중",
    "애매", "굳이", "창렬", "호구", "에바", "사악",
    "안 먹", "안먹", "안 사", "안사", "못 먹겠", "못먹겠",
    "불호", "실망", "망가졌", "당근하면", "되팔", "미안해지", "인간이 미안",
)

# 가치/가격 메리트 신호 (+4점, 최대 +8점)
_REACTION_VALUE_TOKENS = (
    "역대", "최저가", "꿀딜", "대란", "혜자", "가성비", "메리트",
    "저렴", "많이 내렸", "내려갔", "싸졌", "싼편", "싼듯", "싸네", "싸다",
    "개당", "한봉", "봉당", "병당", "포당", "팩당", "단가", "만원",
    "쟁여", "쟁임", "재구매", "또 샀", "또샀", "또삼",
    "결국 구매", "바로 구매", "구매했", "주문했", "샀네", "샀습", "사뒀",
    "무조건", "강추", "득템",
)

# 맛/품질/사용감/활용팁 신호 (+3점, 최대 +6점)
_REACTION_EXPERIENCE_TOKENS = (
    "맛있", "맛나", "달달", "고소", "부드럽", "푹신", "향기", "향좋", "향 좋",
    "잘 먹", "잘먹", "잘 챙겨", "먹기 좋", "먹기 괜찮", "쓰기 좋", "잘 쓰", "잘쓰",
    "만족", "괜찮", "원픽", "최애", "goat", "고트", "애용", "추천",
    "섞으면", "레모네이드", "실온", "튼튼", "편하", "부담 없", "부담없",
    "필수", "좋더라", "좋네요", "좋아요", "좋음", "좋았", "도움", "유용", "깔끔",
)

# 하위 호환을 위한 긍정 토큰 합집합
_REACTION_POSITIVE_TOKENS = _REACTION_VALUE_TOKENS + _REACTION_EXPERIENCE_TOKENS


def _collect_comment_texts(
    soup: Any,
    selector: str,
    limit: int = 15,
    include_tail: int = 0,
) -> List[str]:
    """이미 파싱된 게시글 HTML에서 중복 제거한 댓글 텍스트 목록 추출(옵션: 최신 꼬리 댓글 포함)."""
    all_cmts: List[str] = []
    seen_txt: Set[str] = set()
    for el in soup.select(selector):
        txt = " ".join(el.get_text(" ", strip=True).split())
        txt = _COMMENT_EXPAND_TRAIL_RE.sub("", txt).strip()
        if not txt or txt in seen_txt:
            continue
        seen_txt.add(txt)
        all_cmts.append(txt)
    if len(all_cmts) <= limit:
        return all_cmts
    if include_tail > 0:
        tail_n = min(include_tail, limit)
        head_n = max(0, limit - tail_n)
        return all_cmts[:head_n] + all_cmts[-tail_n:]
    return all_cmts[:limit]


COMMUNITY_POST_MAX_AGE_HOURS = 24
_CLOSURE_PHRASES = (
    "품절", "종료", "마감", "가격 정상화", "이미 정상화", "가격 올랐", "가격이 올랐",
    "정상화됐", "정상화 됐", "끝났", "솔드아웃", "sold out", "매진", "할인 끝",
)


_PENDING_CLOSURE_RE = re.compile(r"(?:품절|종료|마감|매진)\s*(?:임박|예정|직전|아님|아닙니다)")


def _has_closure_comments(comment_texts: Optional[List[str]], min_hits: int = 2) -> bool:
    """댓글 목록에 품절/종료/가격정상화 반응이 min_hits건 이상 있으면 True 반환."""
    hits = 0
    for c in comment_texts or []:
        low_c = _PENDING_CLOSURE_RE.sub("", str(c or "").lower())
        if low_c and any(p in low_c for p in _CLOSURE_PHRASES):
            hits += 1
            if hits >= min_hits:
                return True
    return False


def _is_post_fresh_within_hours(
    raw_text: str,
    max_hours: int = COMMUNITY_POST_MAX_AGE_HOURS,
    now: Optional[datetime] = None,
) -> Optional[bool]:
    """게시글 등록 시각 문자열이 최근 max_hours 이내인지 판정(판별 불가 시 None 반환)."""
    s = " ".join(str(raw_text or "").split()).strip()
    if not s:
        return None
    cur = now or datetime.now(KST)
    if cur.tzinfo is None:
        cur = cur.replace(tzinfo=KST)
    else:
        cur = cur.astimezone(KST)

    if "방금" in s or re.search(r"\d+\s*(?:초|분)\s*전", s):
        return True
    m_rel_h = re.search(r"(\d+)\s*시간\s*전", s)
    if m_rel_h:
        return int(m_rel_h.group(1)) <= max_hours
    m_rel_d = re.search(r"(\d+)\s*일\s*전", s)
    if m_rel_d:
        return int(m_rel_d.group(1)) * 24 <= max_hours

    m_iso = re.search(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?",
        s,
    )
    if m_iso:
        try:
            dt = datetime.fromisoformat(m_iso.group(0).replace("Z", "+00:00"))
            dt = dt.replace(tzinfo=KST) if dt.tzinfo is None else dt.astimezone(KST)
            return timedelta(minutes=-15) <= (cur - dt) <= timedelta(hours=max_hours)
        except ValueError:
            pass

    m_full = re.search(
        r"(?<!\d)(\d{4}|\d{2})[./-](\d{1,2})[./-](\d{1,2})[\sT(]*(\d{1,2}):(\d{2})(?::(\d{2}))?",
        s,
    )
    if m_full:
        try:
            y_s, mo_s, d_s, hh_s, mm_s, ss_s = m_full.groups()
            y = int(y_s) + (2000 if len(y_s) == 2 else 0)
            dt = datetime(y, int(mo_s), int(d_s), int(hh_s), int(mm_s), int(ss_s or 0), tzinfo=KST)
            return timedelta(minutes=-15) <= (cur - dt) <= timedelta(hours=max_hours)
        except ValueError:
            return None

    m_ymd = re.search(r"(?<!\d)(\d{4}|\d{2})[./-](\d{1,2})[./-](\d{1,2})(?!\d)", s)
    if m_ymd:
        try:
            y_s, mo_s, d_s = m_ymd.groups()
            y = int(y_s) + (2000 if len(y_s) == 2 else 0)
            parsed_d = datetime(y, int(mo_s), int(d_s), tzinfo=KST).date()
            delta_days = (cur.date() - parsed_d).days
            return 0 <= delta_days <= max(1, max_hours // 24)
        except ValueError:
            return None

    m_md = re.search(r"(?<!\d)(\d{1,2})[./-](\d{1,2})(?!\d)", s)
    if m_md:
        try:
            mo_i, d_i = int(m_md.group(1)), int(m_md.group(2))
            parsed_d = datetime(cur.year, mo_i, d_i, tzinfo=KST).date()
            if (parsed_d - cur.date()).days > 30:
                parsed_d = datetime(cur.year - 1, mo_i, d_i, tzinfo=KST).date()
            delta_days = (cur.date() - parsed_d).days
            return 0 <= delta_days <= max(1, max_hours // 24)
        except ValueError:
            return None

    m_time = re.search(r"(?<!\d)(\d{1,2}):(\d{2})(?::\d{2})?(?!\d)", s)
    if m_time:
        hh_i, mm_i = int(m_time.group(1)), int(m_time.group(2))
        if 0 <= hh_i <= 23 and 0 <= mm_i <= 59:
            return True
    return None


def _clean_reaction_candidate(text: str) -> str:
    s = _URL_STRIP_RE.sub("", str(text or ""))
    s = _DOMAIN_STRIP_RE.sub("", s)
    s = _COMMENT_EXPAND_TRAIL_RE.sub("", s)
    s = _BODY_PREFIX_LABEL_RE.sub("", s)
    s = _TRAILING_CHATTER_RE.sub("", s)
    return " ".join(s.split()).strip(" /·|-")


def _is_safe_reaction_candidate(text: str) -> bool:
    if len(text) < 6 or len(text) > 120:
        return False
    if _QUESTION_MARKER_RE.search(text):
        return False
    if _PRICE_SPEC_ONLY_RE.match(text):
        return False
    stripped_chatter = _LAUGH_CRY_SPAM_RE.sub("", text)
    if len(stripped_chatter) < 5:
        return False
    low = text.lower()
    if any(tok in low for tok in _REACTION_BOILERPLATE_TOKENS):
        return False
    if any(tok in low for tok in _REACTION_PROFANITY_TOKENS):
        return False
    if any(tok in low for tok in _REACTION_NEGATIVE_OR_NOISE_TOKENS):
        return False
    return True


def _truncate_reaction_quote(text: str, max_len: int) -> str:
    if max_len > 1 and len(text) > max_len:
        return text[: max_len - 1].rstrip() + "…"
    return text


def _extract_body_reaction_candidates(body_text: str, limit: int = 12) -> List[str]:
    """작성자 본문에서 URL·가격표·단순 메타 줄을 걸러낸 추천 한줄 후보 분리"""
    if not body_text:
        return []
    out: List[str] = []
    seen_ln: Set[str] = set()
    for raw_line in str(body_text).splitlines():
        chunks = re.split(r"(?<=[.!])\s+", raw_line.strip())
        for chunk in chunks:
            cleaned = _clean_reaction_candidate(chunk)
            if not cleaned or cleaned in seen_ln:
                continue
            if not _is_safe_reaction_candidate(cleaned):
                continue
            seen_ln.add(cleaned)
            out.append(cleaned)
            if len(out) >= limit:
                return out
    return out


def _score_reaction_candidate(text: str, *, is_comment: bool = True) -> int:
    """안전·가치·사용경험 기반 한줄평 점수화 (신호 미달 0점 반환)"""
    if not _is_safe_reaction_candidate(text):
        return 0
    low = text.lower()
    val_hits = sum(1 for kw in _REACTION_VALUE_TOKENS if kw in low)
    exp_hits = sum(1 for kw in _REACTION_EXPERIENCE_TOKENS if kw in low)
    signal_score = min(8, val_hits * 4) + min(6, exp_hits * 3)
    if signal_score < 3:
        return 0

    src_bonus = 2 if is_comment else 1
    if 10 <= len(text) <= 44:
        len_bonus = 2
    elif 6 <= len(text) < 10 or 44 < len(text) <= 70:
        len_bonus = 1
    else:
        len_bonus = -1
    return signal_score + src_bonus + len_bonus


def extract_best_reaction_quote(
    comment_texts: List[str],
    fallback_reaction: str = "",
    max_len: int = 34,
    body_text: str = "",
) -> str:
    """댓글 + 글쓴이 추천 본문에서 노이즈를 거른 최고 점수의 커뮤니티 반응 1줄 추출"""
    best_text = ""
    best_score = 0

    for idx, raw in enumerate(comment_texts or []):
        cleaned = _clean_reaction_candidate(raw)
        sc = _score_reaction_candidate(cleaned, is_comment=True)
        if sc > best_score:
            best_score = sc
            best_text = cleaned
            if sc >= 12 and idx < 3 and len(cleaned) <= max_len:
                break

    for raw in _extract_body_reaction_candidates(body_text, limit=12):
        sc = _score_reaction_candidate(raw, is_comment=False)
        if sc > best_score:
            best_score = sc
            best_text = raw

    if best_text:
        return _truncate_reaction_quote(best_text, max_len)

    fb = _clean_reaction_candidate(fallback_reaction)
    if _is_safe_reaction_candidate(fb):
        return _truncate_reaction_quote(fb, max_len)
    return ""

CLOSED_KEYWORDS = ["이미 정상화", "가격 정상화", "종료", "품절", "마감", "솔드아웃", "sold out"]
MIN_HOTDEAL_DISCOUNT_RATE = 20
AUTO_PASS_DISCOUNT_RATE = 30
STRONG_HOTDEAL_DISCOUNT_RATE = 40

PROMO_SKIP_KEYWORDS = [
    "쿠팡이츠", "배민", "배달의민족", "요기요", "선착쿠폰", "쿠폰 예고",
    "출석체크", "래플", "응모", "와우 멤버스 데이", "와멤데",
]

KST = timezone(timedelta(hours=9))

ELECTRONICS_KEYWORDS = [
    "노트북", "모니터", "tv", "티비", "아이폰", "iphone", "갤럭시", "태블릿", "아이패드", "ipad",
    "맥북", "macbook", "컴퓨터", "데스크탑", "그래픽카드", "rtx", "라데온", "ssd", "nvme",
    "ram", "메모리", "마이크로sd", "microsd", "sd카드", "cpu", "메인보드", "파워서플라이",
    "본체", "이어폰", "헤드폰", "버즈", "에어팟", "워치", "닌텐도", "스위치", "플스", "ps5",
    "마우스", "키보드", "충전기", "보조배터리", "손난로", "온풍기", "히터", "선풍기", "에어컨",
    "냉장고", "세탁기", "건조기", "청소기", "로봇청소기", "고데기", "드라이기", "면도기",
    "공기청정기", "제습기", "가습기", "블랙박스", "내비게이션", "프로젝터", "사운드바", "스피커",
    "공유기", "자급제", "요가매트", "파우치", "백팩", "캐리어", "인치", "qled", "oled", "uhd", "qhd",
]


def acquire_process_lock() -> bool:
    """중복 실행(스케줄러 겹침 등) 원천 차단용 OS 파일 락"""
    global _LOCK_HANDLE
    try:
        f = open(LOCK_FILE_PATH, "w", encoding="utf-8")
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        f.write(str(os.getpid()))
        f.flush()
        _LOCK_HANDLE = f
        return True
    except Exception:
        return False


def esc(s: Any) -> str:
    return html.escape(str(s if s is not None else ""), quote=False)


def is_closed_deal(text: str) -> bool:
    low = _PENDING_CLOSURE_RE.sub("", text.lower())
    return any(kw in low for kw in CLOSED_KEYWORDS)


def load_seen() -> Set[str]:
    if os.path.exists(SEEN_FILE):
        try:
            with open(SEEN_FILE, "r", encoding="utf-8") as f:
                return set(json.load(f))
        except Exception:
            pass
    return set()


def save_seen(seen: Set[str]):
    """디스크 기존 기록과 병합한 뒤 임시 파일 교체(os.replace)로 기록 유실/축소 원천 차단"""
    try:
        disk_seen: List[str] = []
        if os.path.exists(SEEN_FILE):
            try:
                with open(SEEN_FILE, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, list):
                    disk_seen = loaded
            except Exception:
                pass
        disk_set = {k for k in disk_seen if isinstance(k, str)}
        new_keys = sorted(k for k in seen if isinstance(k, str) and k not in disk_set)
        all_merged = list(dict.fromkeys(disk_seen + new_keys))
        today_kst = datetime.now(KST).date()
        keep_cp: List[str] = []
        d1_keys: List[str] = []
        milestone_keys: List[str] = []
        other_keys: List[str] = []
        for k in all_merged:
            if isinstance(k, str) and k.startswith(("cp_prod_", "toss_prod_")):
                parts = k.split("_")
                day_str = parts[-1] if len(parts) >= 4 else ""
                if len(day_str) == 8 and day_str.isdigit():
                    try:
                        d_val = datetime.strptime(day_str, "%Y%m%d").date()
                        if 0 <= (today_kst - d_val).days < PRODUCT_DEDUP_DAYS:
                            keep_cp.append(k)
                            continue
                    except ValueError:
                        pass
                continue
            if isinstance(k, str) and re.fullmatch(r"toss_\d+", k):
                continue
            if isinstance(k, str) and k.startswith("d1_"):
                d1_keys.append(k)
                continue
            if isinstance(k, str) and k.startswith(("report_", "evening_best_", "morning_", "recap_", "newsroom_", "toss_report_")):
                milestone_keys.append(k)
                continue
            other_keys.append(k)
        # D1 동기화 마커·일일 리포트 마커가 일반 원글 ID에 밀리지 않도록 버킷을 분리한다.
        merged = d1_keys[-600:] + milestone_keys[-200:] + other_keys[-4000:] + keep_cp
        tmp_path = SEEN_FILE + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(merged, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, SEEN_FILE)
    except Exception as e:
        logger.error(f"seen_deals 저장 에러: {e}")


def load_post_quota() -> Dict[str, Any]:
    today_str = datetime.now(KST).strftime("%Y%m%d")
    default_q = {
        "date": today_str,
        "community_sent": 0,
        "goldbox_sent": 0,
        "lowchart_sent": 0,
        "dealbago_sent": 0,
        "dealspot_sent": 0,
        "direct_tracker_sent": 0,
        "high_discount_solo_sent": 0,
        "toss_sent": 0,
        "toss_night_sent": 0,
        "last_toss_ts": 0,
        "toss_slot_counts": {},
        "last_community_ts": 0,
        "flushed_slots": [],
    }
    if os.path.exists(QUOTA_FILE):
        try:
            with open(QUOTA_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and data.get("date") == today_str:
                raw_slots = data.get("flushed_slots") if isinstance(data.get("flushed_slots"), list) else []
                raw_toss_slots = data.get("toss_slot_counts") if isinstance(data.get("toss_slot_counts"), dict) else {}
                toss_slot_counts = {
                    str(k): int(v or 0)
                    for k, v in raw_toss_slots.items()
                    if k in ("night", "morning", "afternoon", "evening")
                }
                return {
                    "date": today_str,
                    "community_sent": int(data.get("community_sent", 0) or 0),
                    "goldbox_sent": int(data.get("goldbox_sent", 0) or 0),
                    "lowchart_sent": int(data.get("lowchart_sent", 0) or 0),
                    "dealbago_sent": int(data.get("dealbago_sent", 0) or 0),
                    "dealspot_sent": int(data.get("dealspot_sent", 0) or 0),
                    "direct_tracker_sent": int(data.get("direct_tracker_sent", 0) or 0),
                    "high_discount_solo_sent": int(data.get("high_discount_solo_sent", 0) or 0),
                    "toss_sent": int(data.get("toss_sent", 0) or 0),
                    "toss_night_sent": int(data.get("toss_night_sent", 0) or 0),
                    "last_toss_ts": int(data.get("last_toss_ts", 0) or 0),
                    "toss_slot_counts": toss_slot_counts,
                    "last_community_ts": int(data.get("last_community_ts", 0) or 0),
                    "flushed_slots": [str(s).strip() for s in raw_slots if str(s).strip()][-12:],
                }
        except Exception:
            pass
    return default_q


def save_post_quota(q: Dict[str, Any]):
    try:
        out_q = dict(q)
        if isinstance(out_q.get("flushed_slots"), list):
            out_q["flushed_slots"] = [str(s).strip() for s in out_q["flushed_slots"] if str(s).strip()][-12:]
        tmp_path = QUOTA_FILE + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(out_q, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, QUOTA_FILE)
    except Exception as e:
        logger.error(f"post_quota 저장 에러: {e}")


def load_flyer_queue() -> List[Dict[str, Any]]:
    if os.path.exists(QUEUE_FILE):
        try:
            with open(QUEUE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                return [x for x in data if isinstance(x, dict)]
        except Exception:
            pass
    return []


def save_flyer_queue(queue: List[Dict[str, Any]]):
    try:
        tmp_path = QUEUE_FILE + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(queue, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, QUEUE_FILE)
    except Exception as e:
        logger.error(f"flyer_queue 저장 에러: {e}")


def _is_transient_http_status(status_code: int) -> bool:
    return status_code in (403, 408, 429) or status_code >= 500


def load_ocr_cache() -> Dict[str, Any]:
    """실행 간 OCR 가격 헤더 캐시 로드 (만료 항목 자동 제외)"""
    if not os.path.exists(OCR_CACHE_FILE):
        return {}
    try:
        with open(OCR_CACHE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return {}
        now_ts = int(time.time())
        cutoff = now_ts - OCR_CACHE_TTL_HOURS * 3600
        cleaned: Dict[str, Any] = {}
        for k, v in data.items():
            if not isinstance(v, dict):
                continue
            upd = int(v.get("updated_at", 0) or 0)
            ocr_txt = v.get("ocr_text")
            fp = v.get("fingerprint")
            if upd >= cutoff and isinstance(ocr_txt, str) and ocr_txt.strip() and isinstance(fp, str) and fp:
                cleaned[str(k)] = v
        return cleaned
    except Exception:
        return {}


def save_ocr_cache(cache: Dict[str, Any]):
    """OCR 캐시를 TTL/최대 개수 상한으로 정리해 원자적으로 저장"""
    try:
        now_ts = int(time.time())
        cutoff = now_ts - OCR_CACHE_TTL_HOURS * 3600
        valid_items = [
            (str(k), v)
            for k, v in cache.items()
            if isinstance(v, dict)
            and int(v.get("updated_at", 0) or 0) >= cutoff
            and isinstance(v.get("ocr_text"), str)
            and v["ocr_text"].strip()
        ]
        valid_items.sort(key=lambda kv: int(kv[1].get("updated_at", 0) or 0), reverse=True)
        trimmed = dict(valid_items[:OCR_CACHE_MAX_ENTRIES])
        cache.clear()
        cache.update(trimmed)

        tmp_path = OCR_CACHE_FILE + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(trimmed, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, OCR_CACHE_FILE)
    except Exception as e:
        logger.error(f"ocr_cache 저장 에러: {e}")


def _build_price_evidence_fingerprint(
    pricing_title: str,
    body_text: str,
    ocr_imgs: List[str],
    extra_shipping: str = "",
) -> str:
    """추천/댓글 수와 서명 쿼리(?expires= 등)를 제외한 제목·본문·배송·이미지 경로 기반 지문 생성"""
    norm_imgs: List[str] = []
    for raw_u in (ocr_imgs or [])[:2]:
        u = str(raw_u or "").strip()
        if not u:
            continue
        parsed = urlparse(u)
        if parsed.scheme in ("http", "https") and parsed.netloc:
            norm_imgs.append(f"{parsed.scheme}://{parsed.netloc}{parsed.path}")
        else:
            norm_imgs.append(u)
    payload = {
        "title": re.sub(r"\s+", " ", (pricing_title or "").strip()),
        "body": (body_text or "").strip(),
        "imgs": norm_imgs,
        "shipping": (extra_shipping or "").strip(),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def is_quiet_hours(now: Optional[datetime] = None) -> bool:
    if not ENABLE_QUIET_HOURS or "--ignore-quiet" in sys.argv:
        return False
    cur = now or datetime.now(KST)
    return QUIET_HOURS_START <= cur.hour < QUIET_HOURS_END


def _is_silent_channel_hours(now: Optional[datetime] = None) -> bool:
    """야간에는 발송은 유지하고 알림음만 끈다."""
    cur = now or datetime.now(KST)
    if PUBLIC_GUIDE:
        return cur.hour >= 23 or cur.hour < 8
    return QUIET_HOURS_START <= cur.hour < QUIET_HOURS_END


def can_send_community_now(
    quota: Dict[str, Any],
    run_comm_sent: int,
    now_ts: Optional[float] = None,
    now_dt: Optional[datetime] = None,
) -> Tuple[bool, str]:
    if is_quiet_hours(now_dt):
        return False, "quiet_hours"
    if run_comm_sent >= MAX_COMMUNITY_PER_RUN:
        return False, "per_run_cap"
    comm_cnt = int(quota.get("community_sent", 0) or 0)
    gb_cnt = int(quota.get("goldbox_sent", 0) or 0)
    if comm_cnt >= DAILY_MAX_COMMUNITY_DEALS:
        return False, "daily_comm_cap"
    if (comm_cnt + gb_cnt) >= DAILY_MAX_TOTAL_DEALS:
        return False, "daily_total_cap"
    if MIN_COMMUNITY_INTERVAL_MINUTES > 0:
        last_ts = int(quota.get("last_community_ts", 0) or 0)
        cur_ts = time.time() if now_ts is None else now_ts
        if last_ts > 0 and (cur_ts - last_ts) < MIN_COMMUNITY_INTERVAL_MINUTES * 60:
            return False, "cooldown"
    return True, "ok"


def clean_coupang_url(raw_url: str) -> Tuple[str, str]:
    """
    단축링크(link.coupang.com 등) 302 Location 헤더를 추적해 제3자 lptag를 제거하고
    정규 상품 URL(https://www.coupang.com/vp/products/{pid}?...) 및 (clean_url, product_id) 반환.
    """
    url = (raw_url or "").strip()
    if not url:
        return "", ""

    if "unsafelink.com/" in url:
        url = url.split("unsafelink.com/")[-1]
    if url.lower().startswith(("http%3a", "https%3a")):
        url = unquote(url)

    # link.coupang.com · coupa.ng 단축링크는 allow_redirects=False로 Location만 추적 (www.coupang.com 403 우회)
    for _ in range(2):
        if "link.coupang.com" not in url and "coupa.ng/" not in url:
            break
        try:
            r = _http_get(url, headers=HEADERS, allow_redirects=False, timeout=6)
            loc = r.headers.get("Location", "")
            if not loc:
                break
            url = loc
        except Exception:
            break

    m_pid = re.search(r"/products/(\d+)", url) or re.search(r"pageKey=(\d+)", url)
    if not m_pid:
        return url, ""

    product_id = m_pid.group(1)
    m_item = re.search(r"itemId=(\d+)", url)
    m_vendor = re.search(r"vendorItemId=(\d+)", url)

    clean_url = f"https://www.coupang.com/vp/products/{product_id}"
    qs: List[str] = []
    if m_item:
        qs.append(f"itemId={m_item.group(1)}")
    if m_vendor:
        qs.append(f"vendorItemId={m_vendor.group(1)}")
    if qs:
        clean_url += "?" + "&".join(qs)

    return clean_url, product_id


def is_product_recently_seen(product_id: str, seen: Set[str]) -> bool:
    """최근 14일 이내 동일 Coupang productId가 이미 송출되었는지 확인 (커뮤니티 간 중복 방지)"""
    if not product_id:
        return False
    now = datetime.now(KST)
    for delta in range(PRODUCT_DEDUP_DAYS):
        day_str = (now - timedelta(days=delta)).strftime("%Y%m%d")
        if f"cp_prod_{product_id}_{day_str}" in seen:
            return True
    return False


def mark_product_seen(product_id: str, seen: Set[str]):
    if not product_id:
        return
    day_str = datetime.now(KST).strftime("%Y%m%d")
    seen.add(f"cp_prod_{product_id}_{day_str}")


# ==========================================
# OCR 전처리 및 쿠팡 가격 헤더존 정밀 추출
# ==========================================
def _preprocess_image_for_price_ocr(img):
    """
    쿠팡 캡처 이미지의 2대 OCR 난점 해결:
    1) 빨간 할인율 배지(흰 글씨 '13%', '28%', '29%') 고대비 반전
    2) 회색 정상가 중앙을 가로지르는 1~2px 가로 취소선(strikethrough)만 선택 복원 ('0'->'e' 오인 방지)
    3) 3배 LANCZOS 업스케일링
    """
    from PIL import Image
    rgb_img = img.convert("RGB")
    w, h = rgb_img.size
    try:
        import numpy as np
        rgb = np.array(rgb_img, dtype=np.int16)

        # 1. 빨간 할인율 배지 영역 고대비 변환
        red_px = ((rgb[:, :, 0] - rgb[:, :, 1]) > 85) & (rgb[:, :, 0] > 140)
        cs = np.pad(red_px.astype(np.int32), ((1, 0), (1, 0))).cumsum(axis=0).cumsum(axis=1)
        ry, rx = 6, 10
        y1 = np.clip(np.arange(h) - ry, 0, h)
        y2 = np.clip(np.arange(h) + ry + 1, 0, h)
        x1 = np.clip(np.arange(w) - rx, 0, w)
        x2 = np.clip(np.arange(w) + rx + 1, 0, w)
        box_red = (
            cs[y2[:, None], x2[None, :]]
            - cs[y1[:, None], x2[None, :]]
            - cs[y2[:, None], x1[None, :]]
            + cs[y1[:, None], x1[None, :]]
        )
        area = (y2 - y1)[:, None] * (x2 - x1)[None, :]
        in_red_badge = box_red > (area * 0.25)

        out = rgb.copy()
        badge_val = 255 - rgb[:, :, 1]
        badge_val = np.where(badge_val > 140, 250, np.where(badge_val < 80, 15, badge_val))
        for c in range(3):
            out[:, :, c] = np.where(in_red_badge, badge_val, out[:, :, c])

        # 2. 가로 취소선 선택 제거 (위아래 배경인 구간의 가로선만 지워 세로 획 보존)
        gray = out.mean(axis=2)
        for thickness in (1, 2):
            dy = thickness + 1
            for y in range(dy, h - dy):
                row = gray[y, :]
                above = gray[y - dy, :]
                below = gray[y + dy, :]
                for is_fg, ab_is_bg in (
                    (row < 218, (above > 225) & (below > 225)),
                    (row > 65, (above < 48) & (below < 48)),
                ):
                    idx = 0
                    while idx < w:
                        if is_fg[idx]:
                            start = idx
                            while idx < w and is_fg[idx]:
                                idx += 1
                            if (idx - start) >= 22 and ab_is_bg[start:idx].mean() >= 0.35:
                                erase_mask = ab_is_bg[start:idx]
                                for yy in range(y, min(h, y + thickness)):
                                    for c in range(3):
                                        seg = out[yy, start:idx, c]
                                        bg_rep = (out[y - dy, start:idx, c] + out[y + dy, start:idx, c]) // 2
                                        out[yy, start:idx, c] = np.where(erase_mask, bg_rep, seg)
                        else:
                            idx += 1

        healed = Image.fromarray(np.clip(out, 0, 255).astype(np.uint8))
        return healed.resize((w * 3, h * 3), Image.Resampling.LANCZOS)
    except Exception:
        return rgb_img.resize((w * 3, h * 3), Image.Resampling.LANCZOS)


_RAPIDOCR_ENGINE: Any = None
_RAPIDOCR_INIT_FAILED = False


def _get_rapidocr_engine() -> Any:
    """RapidOCR 한국어 ONNX 엔진을 지연 초기화해 재사용한다."""
    global _RAPIDOCR_ENGINE, _RAPIDOCR_INIT_FAILED
    if _RAPIDOCR_ENGINE is not None:
        return _RAPIDOCR_ENGINE
    if _RAPIDOCR_INIT_FAILED:
        return None
    try:
        from rapidocr import LangRec, ModelType, OCRVersion, RapidOCR

        for ver in (OCRVersion.PPOCRV5, OCRVersion.PPOCRV4):
            try:
                _RAPIDOCR_ENGINE = RapidOCR(
                    params={
                        "Rec.lang_type": LangRec.KOREAN,
                        "Rec.ocr_version": ver,
                        "Rec.model_type": ModelType.MOBILE,
                    }
                )
                return _RAPIDOCR_ENGINE
            except Exception:
                continue
    except Exception:
        pass
    _RAPIDOCR_INIT_FAILED = True
    return None


def _ocr_lines_with_rapidocr(pil_img) -> Optional[List[str]]:
    """RapidOCR로 Y밴드·X순 정렬된 텍스트 줄을 추출한다(미설치·실패 시 None 반환)."""
    engine = _get_rapidocr_engine()
    if engine is None:
        return None
    try:
        import numpy as np

        res = engine(np.array(pil_img.convert("RGB")), use_cls=False)
        items: List[Tuple[int, float, str]] = []
        if res is None:
            return []
        if hasattr(res, "txts") and hasattr(res, "boxes"):
            boxes = res.boxes if res.boxes is not None else []
            txts = res.txts if res.txts is not None else []
            scores = res.scores if getattr(res, "scores", None) is not None else [1.0] * len(txts)
            triples = zip(boxes, txts, scores)
        elif isinstance(res, tuple) and res and isinstance(res[0], list):
            triples = ((row[0], row[1], row[2]) for row in res[0] if len(row) >= 3)
        else:
            return []
        for box, raw_txt, raw_score in triples:
            txt = str(raw_txt or "").strip()
            try:
                score = float(raw_score)
            except (TypeError, ValueError):
                score = 0.0
            if not txt or score < 0.45:
                continue
            ys = [float(pt[1]) for pt in box]
            xs = [float(pt[0]) for pt in box]
            y_center = sum(ys) / len(ys)
            x0 = min(xs)
            items.append((int(y_center // 14), x0, txt))
        if not items:
            return []
        items.sort(key=lambda t: (t[0], t[1]))
        lines: List[str] = []
        cur_band = items[0][0]
        cur_parts = [items[0][2]]
        for band, _, txt in items[1:]:
            if band == cur_band:
                cur_parts.append(txt)
            else:
                lines.append(" ".join(cur_parts))
                cur_band = band
                cur_parts = [txt]
        lines.append(" ".join(cur_parts))
        return lines
    except Exception:
        return None


def _ocr_single_image_lines(pil_img) -> List[str]:
    """단일 PIL 이미지에서 Y좌표(위->아래) 정렬된 텍스트 라인 리스트 추출"""
    global _LAST_OCR_HAD_ERROR
    # 1) 크로스 플랫폼 RapidOCR (PP-OCRv5/v4 ONNX 한국어 모델)
    rapid_lines = _ocr_lines_with_rapidocr(pil_img)
    if rapid_lines is not None:
        return rapid_lines

    # 2) Windows 환경: winocr (단어 바운딩박스 기준 정확한 상->하 정렬)
    try:
        import winocr
        import asyncio

        async def _winocr():
            return await winocr.recognize_pil(pil_img, lang="ko")

        res_obj = asyncio.run(_winocr())
        if res_obj is not None:
            if not getattr(res_obj, "lines", None):
                return []
            items = []
            for line in res_obj.lines:
                txt = (line.text or "").strip()
                if not txt:
                    continue
                if getattr(line, "words", None):
                    y0 = min(w.bounding_rect.y for w in line.words)
                    x0 = min(w.bounding_rect.x for w in line.words)
                else:
                    y0, x0 = 0.0, 0.0
                items.append((int(y0 // 8), int(x0), txt))
            items.sort(key=lambda t: (t[0], t[1]))
            return [t[2] for t in items]
    except Exception:
        pass

    # 2) Linux/GitHub Actions 환경: pytesseract
    try:
        import pytesseract
        text = pytesseract.image_to_string(pil_img, lang="kor+eng")
        if text:
            return [ln.strip() for ln in text.splitlines() if ln.strip()]
        return []
    except Exception:
        _LAST_OCR_HAD_ERROR = True

    return []


# 가격 블록 아래쪽(옵션/보험/적립/결제버튼) 시작을 알리는 경계 패턴
_OCR_STOP_BOUNDARY_RE = re.compile(
    r"(?:"
    r"색상\s*:|"
    r"저장용량\s*[:\s]|"
    r"운영체제\s*:|"
    r"스탠드/벽걸이|"
    r"사이즈\s*:|"
    r"선택안함|"
    r"applecare|ap하ecare|애플케어|"
    r"쿠팡안심케어|쿠광안심게어|안심케어|무상보증연장|"
    r"카드할인\s|카드\s*혜택|카드\s*하택|"
    r"장바구니\s*담기|바로구매"
    r")",
    re.IGNORECASE,
)


def _truncate_ocr_to_price_header(lines: List[str]) -> List[str]:
    """
    쿠팡 상세 캡처에서 상단 상품명~가격 영역만 남기고,
    옵션(+370,000원 등), AppleCare+(305,150원), 안심케어(5,000원), 캐시적립(50,410원) 등 하단 영역은 원천 절단.
    """
    kept: List[str] = []
    for ln in lines:
        if _OCR_STOP_BOUNDARY_RE.search(ln):
            break
        kept.append(ln)
    return kept


def extract_ocr_text(img_urls: Optional[Union[str, List[str]]]) -> str:
    """
    첨부된 이미지(최대 2장)에서 원본 패스 + 취소선/배지 복원 패스 듀얼 OCR 수행 후
    가격 헤더 영역 텍스트만 반환.
    """
    global _LAST_OCR_HAD_ERROR
    _LAST_OCR_HAD_ERROR = False
    if not img_urls:
        return ""
    urls = [img_urls] if isinstance(img_urls, str) else list(img_urls)

    from PIL import Image
    collected_blocks: List[str] = []

    for u in urls[:2]:
        if not u or u.endswith(".svg") or "twemoji" in u:
            continue
        try:
            res = _http_get(u, headers=HEADERS, timeout=7)
            if res.status_code != 200:
                _LAST_OCR_HAD_ERROR = True
                continue
            img = Image.open(io.BytesIO(res.content))
            if img.width < 120 or img.height < 80:
                continue

            raw_lines = _truncate_ocr_to_price_header(_ocr_single_image_lines(img))
            enh_img = _preprocess_image_for_price_ocr(img)
            enh_lines = _truncate_ocr_to_price_header(_ocr_single_image_lines(enh_img))

            if raw_lines or enh_lines:
                logger.info("📸 [OCR] 이미지 가격 헤더 영역 텍스트 인식 성공")
                block = "\n".join(raw_lines) + "\n---OCR_ENHANCED---\n" + "\n".join(enh_lines)
                collected_blocks.append(block)
        except Exception as e:
            _LAST_OCR_HAD_ERROR = True
            logger.debug(f"OCR 추출 실패 ({u}): {e}")

    return "\n===NEXT_IMAGE===\n".join(collected_blocks)


def get_or_extract_ocr_text(
    deal_id: str,
    pricing_title: str,
    body_text: str,
    ocr_imgs: List[str],
    ocr_cache: Dict[str, Any],
    extra_shipping: str = "",
) -> Tuple[str, bool]:
    """가격 근거가 동일하면 이전 실행의 OCR 결과를 재사용하고, 실패 시 재시도 가능하도록 캐시 제외"""
    global _LAST_OCR_HAD_ERROR
    if not ocr_imgs:
        return "", False

    fp = _build_price_evidence_fingerprint(pricing_title, body_text, ocr_imgs, extra_shipping=extra_shipping)
    now_ts = int(time.time())
    entry = ocr_cache.get(deal_id)
    if (
        isinstance(entry, dict)
        and entry.get("fingerprint") == fp
        and (now_ts - int(entry.get("updated_at", 0) or 0)) <= OCR_CACHE_TTL_HOURS * 3600
        and isinstance(entry.get("ocr_text"), str)
        and entry["ocr_text"].strip()
    ):
        logger.info(f"♻️ [OCR 캐시 재사용] {deal_id}")
        return entry["ocr_text"], False

    _LAST_OCR_HAD_ERROR = False
    try:
        ocr_text = extract_ocr_text(ocr_imgs)
    except Exception as e:
        logger.warning(f"⚠️ [OCR 실패] {deal_id}: {e}")
        if deal_id in ocr_cache:
            ocr_cache.pop(deal_id, None)
            save_ocr_cache(ocr_cache)
        return "", True

    had_err = bool(_LAST_OCR_HAD_ERROR)
    clean_ocr = (ocr_text or "").strip()
    if clean_ocr and not had_err:
        ocr_cache[deal_id] = {
            "fingerprint": fp,
            "ocr_text": ocr_text,
            "updated_at": now_ts,
        }
        save_ocr_cache(ocr_cache)
        return ocr_text, False

    if deal_id in ocr_cache:
        ocr_cache.pop(deal_id, None)
        save_ocr_cache(ocr_cache)
    return ocr_text or "", had_err


# ==========================================
# 상품명 정제 및 가성비 단가 계산
# ==========================================
_TITLE_HYPE_TOKEN = (
    r"(?:역대가|역대\s*최저(?:가)?|역대급|최저가|초특가|대박\s*특가|대박딜|미친\s*특가"
    r"|반값\s*특가|한정\s*특가|깜짝\s*특가|타임\s*특가|타임\s*세일|오늘의\s*특가|선착순\s*특가"
    r"|와우\s*특가|쿠팡\s*특가|로켓\s*특가|꿀딜|핫딜|끌올|재입고|가격\s*인하|가격\s*급락|긴급|속보|특가"
    r"|뜬금없는|갑자기|갑작스러운|진짜\s*싼|개꿀|존맛)"
)
_TITLE_HYPE_LEAD_RE = re.compile(rf"^{_TITLE_HYPE_TOKEN}(?:[?!？！~:\-/·|,\)\s]+|$)", re.IGNORECASE)
_TITLE_HYPE_PAREN_RE = re.compile(
    rf"\s*\(\s*{_TITLE_HYPE_TOKEN}(?:\s*[/·,|]\s*{_TITLE_HYPE_TOKEN})*\s*[?!？！~]*\s*\)",
    re.IGNORECASE,
)
_TITLE_HYPE_TRAIL_RE = re.compile(rf"\s+{_TITLE_HYPE_TOKEN}[?!？！~]*$", re.IGNORECASE)


_CITY_SITE_PREFIX_RE = re.compile(r"^(?:함께해서\s*즐거워지는\s*곳\s*[-–—|:]\s*)?(?:시티|CITY)\s*[-–—|:]\s*", re.IGNORECASE)
_CITY_GENERIC_HEADINGS = {"", "핫딜 정보", "핫딜정보", "쇼핑정보", "시티", "city"}


def _strip_city_title_prefix(text: str) -> str:
    s = " ".join(str(text or "").split()).strip()
    for _ in range(3):
        nxt = _CITY_SITE_PREFIX_RE.sub("", s).strip()
        nxt = re.sub(r"\s*[-–—|]\s*(?:시티|CITY)\s*$", "", nxt, flags=re.IGNORECASE).strip()
        if nxt == s:
            break
        s = nxt
    return s


def _extract_city_heading(soup: BeautifulSoup) -> Tuple[Optional[Any], str]:
    for cand in soup.select(".rd_hd h1, .np_18px_span, .rd_hd .hx, h1"):
        cleaned = _strip_city_title_prefix(cand.get_text(" ", strip=True))
        if cleaned and cleaned.lower() not in _CITY_GENERIC_HEADINGS:
            return cand, cleaned
    og_t = soup.select_one("meta[property='og:title']")
    if og_t and og_t.get("content"):
        cleaned = _strip_city_title_prefix(str(og_t.get("content")))
        if cleaned and cleaned.lower() not in _CITY_GENERIC_HEADINGS:
            return None, cleaned
    if soup.title:
        cleaned = _strip_city_title_prefix(soup.title.get_text(" ", strip=True))
        if cleaned and cleaned.lower() not in _CITY_GENERIC_HEADINGS:
            return None, cleaned
    return None, ""


def clean_display_title(raw_title: str) -> str:
    """커뮤니티 말머리/가격/배송비 꼬리표와 검증되지 않은 과장 수식어를 제거하고 실제 상품명만 남김"""
    t = _strip_city_title_prefix(raw_title)
    t = re.sub(r"^(?:뽐뿌::|제목\s*[:：])\s*", "", t)
    t = re.sub(r"^(?:\[[^\]]+\]\s*)+", "", t)
    # 끝에 붙은 댓글 수 제거: [12] 또는 (2)
    t = re.sub(r"\s*(?:\[\d+\]|\(\d+\))\s*$", "", t)
    # 끝에 붙은 (가격/배송) 괄호 제거: (23,100원/무료), (89,890/무료), (13,600원) (무배)
    for _ in range(3):
        t = re.sub(
            r"\s*\([^\)]*?(?:[\d,]{4,}\s*원?|무료|무배|와우|로켓|배송)[^\)]*?\)\s*$",
            "",
            t,
            flags=re.IGNORECASE,
        )
    # 슬래시 구분 가격 꼬리표 제거: / 9,370원(로켓 무료배송) / 11% 세일, /17,220원 와우 무료배송
    t = re.sub(r"\s*/\s*[\d,]+\s*원.*$", "", t)
    # 끝에 단독으로 붙은 배송비·가격 꼬리표 제거: 17,900원 배송비 3,000원 / 66030원
    t = re.sub(r"\s*(?:유료배송|배송비|택배비|배송료)\s*[:：\+\-]?\s*\d[\d,]*\s*원\s*$", "", t)
    t = re.sub(r"\s+\d[\d,]*\s*원\s*(?:배송비|택배비|배송료)\s*$", "", t)
    t = re.sub(r"\s+\d[\d,]{3,}\s*원(?:\s*(?:와우|무료|무배|로켓)\S*)*\s*$", "", t)
    for _ in range(4):
        cand = _TITLE_HYPE_LEAD_RE.sub("", t).strip(" /,-")
        if cand != t and len(cand) >= 2:
            t = cand
        else:
            break
    cand_paren = _TITLE_HYPE_PAREN_RE.sub("", t)
    cand_paren = re.sub(r"\s+", " ", cand_paren).strip(" /,-")
    if cand_paren != t and len(cand_paren) >= 2:
        t = cand_paren
    for _ in range(2):
        cand = _TITLE_HYPE_TRAIL_RE.sub("", t).strip(" /,-")
        if cand != t and len(cand) >= 2:
            t = cand
        else:
            break
    cand_claim = re.sub(
        r"(?:한번더\s*)?(?:\d+(?:\.\d+)?\s*(?:천|만)\s*원\s*(?:대|이하|미만|부터|초특가|특가)|만\s*원\s*(?:대|이하|미만))",
        " ",
        t,
        flags=re.IGNORECASE,
    )
    cand_claim = re.sub(r"\s+", " ", cand_claim).strip(" /,-")
    if cand_claim != t and len(re.sub(r"[^가-힣A-Za-z0-9]", "", cand_claim)) >= 2:
        t = cand_claim
    t = re.sub(r"\s+", " ", t).strip(" /,-")
    return t if len(t) >= 2 else raw_title.strip()


def compute_unit_pricing(name: str, price: int) -> str:
    """식품/생필품 전용 개당 단가 및 100g/100ml당 단가 계산 (전자기기·가전·잡화 철저 배제)"""
    if price <= 0:
        return ""

    low_name = name.lower()
    if any(k in low_name for k in ELECTRONICS_KEYWORDS):
        return ""
    # 용량 표기가 저장장치(GB, TB)나 배터리(mAh)인 경우 배제
    if re.search(r"\d+\s*(?:gb|tb|mah|wh|w|hz)\b", low_name):
        return ""
    metrics = compute_effective_unit_metrics(name, price)
    label = metrics.get("display_unit")
    return f"• <b>단가계산</b>: {label}\n" if label else ""


def _verified_unit_info(item: Dict[str, Any]) -> str:
    """대기열에 남은 예전 단가는 다시 계산하고, 규격이 불명확하면 단가만 생략한다."""
    raw = str(item.get("unit_info") or "").strip()
    price = int(item.get("sale_price") or 0)
    if price < 1000:
        return ""
    fee = max(0, int(item.get("shipping_fee") or 0))
    metrics = compute_effective_unit_metrics(
        str(item.get("clean_title") or item.get("title") or ""), price + fee,
    )
    label = str(metrics.get("display_unit") or "")
    if not label:
        return ""
    # L·kg 대신 100ml·100g으로 표시했던 값도 금액이 맞을 때만 유지한다.
    for unit, key in (("ml", "per_100ml"), ("g", "per_100g")):
        if metrics.get(key) and raw == f"100{unit}당 {round(metrics[key]):,}원":
            label = raw
    return f"{label} (배송포함)" if fee else label


# ==========================================
# 핵심 가격 분석 엔진 (100% 명시된 팩트만 추출, 역산/추측 절대 금지)
# ==========================================
_BLACKLIST_LINE_RE = re.compile(
    r"(?:"
    r"무이자|할부|\d+\s*개월|"
    r"^\s*월\s*[\d,]|"
    r"적립|석맆|적맇|쿠팡캐시|쿠팣개시|개시적립|개시석맆|최대적립|"
    r"안심케어|안심게어|무상보증|보증연장|보증기간|만원\s*한도|"
    r"applecare|ap하ecare|애플케어|"
    r"쿠폰\s*적용|구폰\s*적용|두든\s*적용|"
    r"원\s*(?:이상|미만)|배송비"
    r")",
    re.IGNORECASE,
)


def _strip_inline_non_prices(text: str) -> str:
    """한 줄 내부에 섞여 있는 단위가격, 할부금, 옵션추가금(+/-), 적립금, 상품평 수를 제거"""
    s = text
    # 괄호형 단위가격: (10g당 128원), (1정당 230원), (100ml당 830원)
    s = re.sub(r"\([^\)]*?당\s*[\d,\.\s]+원[^\)]*?\)", " ", s)
    s = re.sub(
        r"\d+\s*(?:g|kg|ml|l|정|개|매|포|입|캡슐|봉|팩|캔|병|롤)\s*당\s*[\d,\.\s]+원",
        " ",
        s,
        flags=re.IGNORECASE,
    )
    # 월 할부금 표기: 월266,333원~, 월 50,000원, 266,333원~
    s = re.sub(r"월\s*[\d,\.\s]+원\s*~?", " ", s)
    s = re.sub(r"[\d,\.\s]+원\s*~", " ", s)
    # +/- 부호 수식 금액 (옵션 추가금 +370,000원, 쿠폰 차감액 -48,950원)
    s = re.sub(r"[+\-]\s*\d[\d,\.\s]*원", " ", s)
    # 적립금 문구
    s = re.sub(r"(?:최대\s*)?\d[\d,\.\s]*원\s*(?:쿠팡캐시|캐시|최대적립|적립|개시적립)", " ", s)
    # 상품평/구매자수
    s = re.sub(r"[\d,]+\s*(?:개\s*상품평|명\s*이상)", " ", s)
    return s


_SHIPPING_THRESHOLD_SPAN_RE = re.compile(
    r"(?:(?:로켓(?:와우|배송|직구|프레시)?|와우|일반)?\s*(?:무료)?배송\s*)?"
    r"(?:\d[\d,\.\s]*원|\d+(?:\.\d+)?\s*만\s*원)\s*(?:이상|미만)"
    r"(?:\s*(?:구매|주문)?\s*(?:시\s*)?(?:무료배송|무배|배송비\s*무료|무료|할인|적용)?)?",
    re.IGNORECASE,
)
_SHIPPING_FEE_FORWARD_RE = re.compile(
    r"(?:유료배송|배송비|택배비|배송료|운송비)[ \t]*(?:은|는)?[ \t]*(?:별도[ \t]*)?[:：\+\-\(]?[ \t\r\n]*\d[\d,\. \t]*원\)?",
    re.IGNORECASE,
)
_SHIPPING_FEE_PAREN_REVERSE_RE = re.compile(
    r"[\(\[][ \t]*\d[\d,\. \t]*원[ \t]*(?:배송비|택배비|배송료|운송비)(?:[ \t]*(?:별도|착불))?[ \t]*[\)\]]",
    re.IGNORECASE,
)
_SHIPPING_FEE_REVERSE_RE = re.compile(
    r"\d[\d,\. \t]*원[ \t]*(?:배송비(?![ \t]*(?:무료|0[ \t]*원|없음))|택배비|배송료|운송비)(?:[ \t]*(?:별도|착불))?",
    re.IGNORECASE,
)


def _strip_pair_ship_fee(m: re.Match) -> str:
    open_b, left_s, _sep, right_s, close_b = m.groups()
    if re.search(r"판매가|할인가|특가|정가|정상가|쿠팡가|와우가|실구매가", right_s):
        return m.group(0)
    l_nums = re.findall(r"\d[\d,]*", left_s)
    r_nums = re.findall(r"\d[\d,]*", right_s)
    if not l_nums or not r_nums:
        return m.group(0)
    lv = int(l_nums[-1].replace(",", ""))
    rv = int(r_nums[0].replace(",", ""))
    if 1000 <= rv <= 10000 and rv < lv:
        return f"{open_b}{left_s.strip()}{close_b}"
    return m.group(0)


def _strip_shipping_and_threshold_phrases(text: str) -> str:
    """배송비·무료배송 기준 금액('29,800원 이상 무료배송', '배송비 3,000원', '(3,000원 배송비 별도)', '(12,000/3,000)') 순차 제거"""
    s = _SHIPPING_THRESHOLD_SPAN_RE.sub(" ", text or "")
    s = _SHIPPING_FEE_FORWARD_RE.sub(" ", s)
    s = _SHIPPING_FEE_PAREN_REVERSE_RE.sub(" ", s)
    s = re.sub(r"(?:유료배송|배송비|택배비|배송료|운송비)[ \t]*(?:은|는)?[ \t]*(?:무료|0[ \t]*원|없음|별도|착불|포함|제외|있음)", " ", s)
    s = _SHIPPING_FEE_REVERSE_RE.sub(" ", s)
    s = re.sub(
        r"([\(\[])([^\)\]/\r\n]+)(\s*/\s*)([^\)\]/\r\n]*\d[\d,]*\s*원?[^\)\]/\r\n]*)([\)\]])",
        _strip_pair_ship_fee,
        s,
    )
    return s


_NEGATED_FREE_SHIPPING_RE = re.compile(
    r"(?:(?:로켓|와우)\s*)?(?:무료배송|무배|배송비\s*무료|무료)\s*(?:아님|아니[며고라]?|불가|제외|미적용|없음|안\s*됨|안됨|X|x|×)",
    re.IGNORECASE,
)
_NEGATED_ROCKET_RE = re.compile(
    r"로켓\s*(?:와우|배송|프레시|직구)?\s*(?:아님|아니[며고라]?|불가|제외|미적용|없음|안\s*됨|안됨|X|x|×)",
    re.IGNORECASE,
)
_WOW_FREE_SPAN_RE = re.compile(
    r"(?:로켓\s*)?와우\s*(?:멤버십\s*)?(?:회원\s*)?(?:만|전용|한정|기준|시)?\s*"
    r"(?:(?:[\d,]+\s*원|\d+(?:\.\d+)?\s*만\s*원)\s*이상(?:\s*(?:구매|주문|결제)?\s*(?:시|일\s*때)?\s*)?)?"
    r"(?:무료배송|무배|배송비\s*무료|무료)",
    re.IGNORECASE,
)
_MEMBER_FREE_SPAN_RE = re.compile(
    r"(?:유료\s*회원|멤버십\s*회원?|회원\s*(?:만|전용|한정))\s*"
    r"(?:(?:[\d,]+\s*원|\d+(?:\.\d+)?\s*만\s*원)\s*이상(?:\s*(?:구매|주문|결제)?\s*(?:시|일\s*때)?\s*)?)?"
    r"(?:무료배송|무배|배송비\s*무료|무료)",
    re.IGNORECASE,
)
_RESTRICTED_FREE_RE = re.compile(
    r"([가-힣a-zA-Z0-9·]+(?:/[가-힣a-zA-Z0-9·]+)?(?:\s*(?:전용|한정|제외|일부)|만))"
    r"(?:\s+|(?=무료배송|무배|배송비))"
    r"(?:(?:[\d,]+\s*원|\d+(?:\.\d+)?\s*만\s*원)\s*이상(?:\s*(?:구매|주문|결제)?\s*(?:시|일\s*때)?\s*)?)?"
    r"(?:무료배송|무배|배송비\s*무료)",
    re.IGNORECASE,
)
_QTY_FREE_RE = re.compile(
    r"(\d+\s*(?:개|팩|박스|병|캔|세트|통|봉|포)\s*이상)\s*(?:구매\s*(?:시\s*)?)?(?:무료배송|무배|배송비\s*무료)",
    re.IGNORECASE,
)


_WOW_DEAL_CONTEXT_RE = re.compile(
    r"쿠팡\s*와우|로켓\s*와우|와우\s*할인(?:가)?|와우\s*회원|와우\s*전용|와우\s*한정|와우가|wow\s*!?\s*와우",
    re.IGNORECASE,
)
_COUPON_DEAL_CONTEXT_RE = re.compile(
    r"쿠폰\s*(?:할인|적용|다운|받기|가)|할인\s*쿠폰|와우\s*쿠폰",
    re.IGNORECASE,
)


def _detect_price_condition(title: str, body: str = "", ocr_text: str = "") -> str:
    """원문/OCR에서 와우가·쿠폰가 조건 근거 감지 ('wow' | 'coupon' | 'wow_coupon' | '')."""
    combined = "\n".join(p for p in (title, body, ocr_text) if p)
    if not combined.strip():
        return ""
    clean = _NEGATED_FREE_SHIPPING_RE.sub(" ", combined)
    has_wow = bool(_WOW_DEAL_CONTEXT_RE.search(clean))
    has_coupon = bool(_COUPON_DEAL_CONTEXT_RE.search(clean))
    if has_wow and has_coupon:
        return "wow_coupon"
    if has_wow:
        return "wow"
    if has_coupon:
        return "coupon"
    return ""


def _apply_rocket_fresh_shipping(ship_info: Dict[str, Any], sale_price: int = 0) -> None:
    lbl = format_rocket_fresh_shipping_label(sale_price)
    ship_info["shipping_type"] = "conditional"
    ship_info["shipping_condition"] = lbl
    ship_info["shipping_label"] = lbl


def _resolve_api_row_shipping(row: Dict[str, Any], price: int, title: str = "") -> Tuple[str, str, str]:
    """쿠팡 API 상품 행에서 (obs_ship_type, shipping_label, shipping_condition) 정규화."""
    if is_rocket_fresh_api_row(row, title):
        lbl = format_rocket_fresh_shipping_label(price)
        return "wow_free", lbl, lbl
    if row.get("isFreeShipping") is True:
        return "free", "무료배송", ""
    if row.get("isRocket") is True:
        return "wow_free", "와우 무료배송", "와우 무료배송"
    return "unknown", "", ""


def parse_shipping_details(
    title: str,
    body: str = "",
    ocr_text: str = "",
    extra_shipping: str = "",
    *,
    sale_price: int = 0,
) -> Dict[str, Any]:
    """원문(제목·본문·OCR·아카라이브 배송란)에서 근거가 확인된 배송비/배송유형 및 복합 조건까지 정밀 추출"""
    parts = [p for p in (extra_shipping, title, body, ocr_text) if p]
    combined = "\n".join(parts)
    if not combined.strip():
        return {"shipping_fee": 0, "shipping_type": "", "shipping_condition": "", "shipping_label": ""}

    # 부정 표현 먼저 감지·제거해 '무료배송 아님' / '로켓배송 아님' 오탐 방지
    has_negated_free = bool(_NEGATED_FREE_SHIPPING_RE.search(combined))
    clean_for_pos = _NEGATED_FREE_SHIPPING_RE.sub(" ", combined)
    clean_for_rocket = _NEGATED_ROCKET_RE.sub(" ", clean_for_pos)

    has_rocket_fresh = bool(re.search(r"로켓\s*프레시", clean_for_rocket))
    has_rocket = bool(re.search(r"로켓\s*(?:무료배송|무배|배송|와우|프레시|직구)|로켓배송|로켓와우", clean_for_rocket))
    has_wow_free = bool(_WOW_FREE_SPAN_RE.search(clean_for_pos))
    after_wow = _WOW_FREE_SPAN_RE.sub(" ", clean_for_pos)
    has_member_free = bool(_MEMBER_FREE_SPAN_RE.search(after_wow))
    after_member = _MEMBER_FREE_SPAN_RE.sub(" ", after_wow)

    restricted_cond = ""
    m_rest = _RESTRICTED_FREE_RE.search(after_member)
    if m_rest:
        cand_rest = re.sub(r"\s+", " ", m_rest.group(1)).strip()
        # 상품명 일반 수식어/부정어 오탐 제외
        if not any(bad in cand_rest for bad in ("오늘만", "이번만", "하루만")):
            restricted_cond = cand_rest

    qty_cond = ""
    m_qty = _QTY_FREE_RE.search(clean_for_pos)
    if m_qty:
        qty_cond = re.sub(r"\s+", " ", m_qty.group(1)).strip()

    # 무료배송 조건 금액 추출 (예: 29,800원 이상 무료배송 / 3만원 이상 무료배송)
    threshold_cond = ""
    threshold_won = 0
    m_thr = re.search(
        r"([\d,]+)\s*원\s*이상(?:\s*(?:구매|주문|결제)?\s*(?:시|일\s*때)?\s*)?(?:무료배송|무배|배송비\s*무료|무료)",
        clean_for_pos,
    )
    if m_thr:
        try:
            thr_val = int(m_thr.group(1).replace(",", ""))
            if thr_val >= 1000:
                threshold_won = thr_val
                threshold_cond = f"{thr_val:,}원 이상 무료배송"
        except Exception:
            pass
    if not threshold_cond:
        m_man = re.search(
            r"(\d+(?:\.\d+)?)\s*만\s*원\s*이상(?:\s*(?:구매|주문|결제)?\s*(?:시|일\s*때)?\s*)?(?:무료배송|무배|배송비\s*무료|무료)",
            clean_for_pos,
        )
        if m_man:
            try:
                thr_val = int(round(float(m_man.group(1)) * 10000))
                if thr_val >= 10000:
                    threshold_won = thr_val
                    threshold_cond = f"{thr_val:,}원 이상 무료배송"
            except Exception:
                pass

    # 무료배송 기준 금액('29,800원 이상 무료배송' 등) 및 '배송비 무료/0원'을 먼저 걷어낸 뒤에만 유료 배송비 추출
    combined_no_thr = _SHIPPING_THRESHOLD_SPAN_RE.sub(" ", combined)
    combined_no_thr = re.sub(r"(?:유료배송|배송비|택배비|배송료|운송비)[ \t]*(?:은|는)?[ \t]*(?:무료|0[ \t]*원|없음)", " ", combined_no_thr)
    extra_no_thr = _SHIPPING_THRESHOLD_SPAN_RE.sub(" ", extra_shipping or "")

    shipping_fee = 0
    for pat in (
        r"(?:유료배송|배송비|택배비|배송료|운송비)[ \t]*(?:은|는)?[ \t]*(?:별도[ \t]*)?[:：\+\-\(]?[ \t\r\n]*([\d,]+)[ \t]*원",
        r"[\(\[][ \t]*([\d,]+)[ \t]*원[ \t]*(?:배송비|택배비|배송료|운송비)",
    ):
        for fm in re.finditer(pat, combined_no_thr):
            val = int(fm.group(1).replace(",", ""))
            if 500 <= val <= 50000:
                shipping_fee = val
                break
        if shipping_fee:
            break

    if shipping_fee == 0:
        combined_rev_scan = re.sub(
            r"(?:유료배송|배송비|택배비|배송료|운송비)[ \t]*(?:은|는)?[ \t]*(?:무료|0[ \t]*원|없음|별도|착불|포함|제외|있음)",
            " ",
            combined_no_thr,
        )
        for fm in re.finditer(r"([\d,]+)[ \t]*원[ \t]*(?:배송비|택배비|배송료|운송비)", combined_rev_scan):
            val = int(fm.group(1).replace(",", ""))
            if 500 <= val <= 50000:
                shipping_fee = val
                break

    if shipping_fee == 0 and extra_no_thr:
        m_ex = re.search(r"([\d,]+)\s*원", extra_no_thr)
        if m_ex:
            val = int(m_ex.group(1).replace(",", ""))
            if 500 <= val <= 50000:
                shipping_fee = val

    if shipping_fee == 0:
        for pm in re.finditer(r"[\(\[][^\)\]/\r\n]*?(\d[\d,]*)\s*원?\s*/\s*(\d[\d,]*)\s*원?[^\)\]]*[\)\]]", combined_no_thr):
            right_ctx = pm.group(0).split("/", 1)[1]
            if re.search(r"판매가|할인가|특가|정가|정상가|쿠팡가|와우가|실구매가", right_ctx):
                continue
            lv = int(pm.group(1).replace(",", ""))
            rv = int(pm.group(2).replace(",", ""))
            if 1000 <= rv <= 10000 and rv < lv:
                shipping_fee = rv
                break

    has_paid_text = bool(re.search(r"배송비\s*별도|착불|유료배송", combined))

    # 부정/조건부/회원/지역제한/수량/배송비 문구를 모두 걷어낸 뒤에만 순수 무료배송 여부 판정
    uncond_scan = _NEGATED_FREE_SHIPPING_RE.sub(" ", combined)
    uncond_scan = _SHIPPING_THRESHOLD_SPAN_RE.sub(" ", uncond_scan)
    uncond_scan = _WOW_FREE_SPAN_RE.sub(" ", uncond_scan)
    uncond_scan = _MEMBER_FREE_SPAN_RE.sub(" ", uncond_scan)
    uncond_scan = _RESTRICTED_FREE_RE.sub(" ", uncond_scan)
    uncond_scan = _QTY_FREE_RE.sub(" ", uncond_scan)
    uncond_scan = _SHIPPING_FEE_FORWARD_RE.sub(" ", uncond_scan)
    uncond_scan = _SHIPPING_FEE_PAREN_REVERSE_RE.sub(" ", uncond_scan)
    uncond_scan = _SHIPPING_FEE_REVERSE_RE.sub(" ", uncond_scan)
    extra_ship_norm = re.sub(r"\s+", " ", extra_shipping or "").strip()
    has_unconditional_free = (shipping_fee == 0 and not has_paid_text and not has_negated_free) and (
        bool(re.search(r"로켓\s*무료배송|로켓\s*무배|로켓무배|무료배송|무배|배송비\s*무료|배송비\s*0\s*원|/\s*무료(?:\s*[\)\]]|$)|\(\s*무료\s*\)", uncond_scan))
        or extra_ship_norm in ("무료", "0원", "무배")
    )

    if has_unconditional_free and not has_wow_free and not has_member_free and _WOW_DEAL_CONTEXT_RE.search(clean_for_pos):
        has_wow_free = True

    # 복합 무료배송 조건 조합 (예: 와우 회원 29,800원 이상 무료배송 / 수도권만 무료배송)
    qualifiers: List[str] = []
    if has_wow_free:
        qualifiers.append("와우 회원")
    elif has_member_free:
        qualifiers.append("회원")
    if restricted_cond:
        qualifiers.append(restricted_cond)
    if qty_cond:
        qualifiers.append(qty_cond)

    free_cond_str = ""
    if threshold_cond and qualifiers:
        free_cond_str = f"{' '.join(qualifiers)} {threshold_cond}"
    elif threshold_cond:
        free_cond_str = threshold_cond
    elif qualifiers:
        if qualifiers == ["와우 회원"] and has_rocket:
            free_cond_str = "로켓와우 무료배송"
        elif qualifiers == ["와우 회원"]:
            free_cond_str = "와우 무료배송"
        else:
            free_cond_str = f"{' '.join(qualifiers)} 무료배송"

    shipping_type = ""
    shipping_condition = ""
    shipping_label = ""
    if shipping_fee > 0 and free_cond_str:
        shipping_type = "conditional"
        shipping_condition = free_cond_str
        short_cond = free_cond_str.replace("무료배송", "무료")
        shipping_label = f"배송비 {shipping_fee:,}원 ({short_cond})"
    elif shipping_fee > 0:
        shipping_type = "paid"
        shipping_label = f"로켓배송 · 배송비 {shipping_fee:,}원" if has_rocket else f"배송비 {shipping_fee:,}원"
    elif has_paid_text:
        shipping_type = "paid"
        shipping_label = "착불" if "착불" in combined else "배송비 별도"
    elif (
        has_rocket_fresh
        and not restricted_cond
        and not qty_cond
        and (not threshold_cond or threshold_won <= ROCKET_FRESH_MIN_ORDER_WON)
    ):
        rf_lbl = format_rocket_fresh_shipping_label(sale_price)
        shipping_type = "conditional"
        shipping_condition = rf_lbl
        shipping_label = rf_lbl
    elif free_cond_str:
        shipping_type = "conditional"
        shipping_condition = free_cond_str
        shipping_label = (
            f"로켓배송 · {free_cond_str}"
            if (has_rocket and "로켓" not in free_cond_str)
            else free_cond_str
        )
    elif has_unconditional_free:
        shipping_type = "rocket_free" if has_rocket else "free"
        shipping_label = "로켓 무료배송" if has_rocket else "무료배송"
    elif has_rocket:
        shipping_type = "rocket"
        shipping_label = "로켓배송"

    return {
        "shipping_fee": shipping_fee,
        "shipping_type": shipping_type,
        "shipping_condition": shipping_condition,
        "shipping_label": shipping_label,
    }


def _extract_clean_won_numbers(text: str, blacklisted_nums: Set[int]) -> List[int]:
    """정상 표기된 원화 금액 추출 (OCR 콤마 뒤 공백 '23, 100원' 포함)"""
    s = _strip_inline_non_prices(_strip_shipping_and_threshold_phrases(text))
    nums: List[int] = []
    for m in re.finditer(r"(?<![+\-\d월])(\d{1,3}(?:\s*,\s*\d{3})+|\d{4,8})\s*원", s):
        raw = re.sub(r"[\s,]", "", m.group(1))
        if raw.isdigit():
            val = int(raw)
            if val >= 1000 and val not in blacklisted_nums:
                nums.append(val)
    return nums


def _extract_strikethrough_candidates(text: str, blacklisted_nums: Set[int]) -> List[int]:
    """
    취소선이 그어진 정상가 후보 추출 (예: '899;eee원' -> 899000, '60;000원' -> 60000).
    ※ 이 후보들은 단독 사용되지 않으며, 반드시 명시된 할인율(%) 또는 쿠폰차액과 수학적으로 일치할 때만 채택됨!
    """
    s = _strip_inline_non_prices(_strip_shipping_and_threshold_phrases(text))
    cands: List[int] = []
    for m in re.finditer(r"(?<![+\-\d월])(\d{1,3}(?:[\s,;]+\d{3}|\s*[;,]\s*[0eEoO]{3})+)\s*원", s):
        cleaned = re.sub(r"[\s,;]", "", m.group(1)).lower().replace("e", "0").replace("o", "0")
        if cleaned.isdigit():
            val = int(cleaned)
            if val >= 1000 and val not in blacklisted_nums:
                cands.append(val)
    return cands


def _coupang_rate_matches(orig_p: int, sale_p: int, written_rate: int) -> bool:
    """쿠팡 공식 할인율(버림 floor) 또는 반올림(round)과 표기된 %가 일치하는지 검증"""
    if orig_p <= sale_p or sale_p <= 0 or not (3 <= written_rate <= 88):
        return False
    floor_r = (orig_p - sale_p) * 100 // orig_p
    round_r = round((orig_p - sale_p) / orig_p * 100)
    return written_rate in (floor_r, round_r) or abs(floor_r - written_rate) <= 1


def parse_pricing_details(title: str, body: str, ocr_text: str = "", extra_shipping: str = "") -> Dict[str, Any]:
    """
    제목, 본문, 이미지 OCR 헤더에서 명시적으로 적힌 정상가·할인가·할인율 및 배송 근거만 정밀 추출.
    [절대 원칙]
    1. 정가 역산(sale_price / (1 - r)) 절대 금지
    2. 임의 쿠폰 차감(sale_price - coupon) 절대 금지
    3. 할부금(월 XXX원~), 적립금(쿠팡캐시), 보험료(AppleCare+/안심케어), 옵션추가금(+XXX원), 배송비·기준금액 원천 배제
    """
    ship_info = parse_shipping_details(title, body, ocr_text, extra_shipping=extra_shipping)
    blacklisted_prices: Set[int] = set()

    # OCR 패스 분리 및 유효 라인 필터링
    ocr_lines_all: List[str] = []
    ocr_lines_raw: List[str] = []
    ocr_lines_enh: List[str] = []
    for img_block in ocr_text.split("===NEXT_IMAGE==="):
        if not img_block.strip():
            continue
        parts = img_block.split("---OCR_ENHANCED---")
        r_lns = [ln.strip() for ln in parts[0].splitlines() if ln.strip()]
        e_lns = [ln.strip() for ln in parts[1].splitlines() if ln.strip()] if len(parts) > 1 else []
        ocr_lines_raw.extend(r_lns)
        ocr_lines_enh.extend(e_lns)
        ocr_lines_all.extend(r_lns)
        ocr_lines_all.extend(e_lns)

    # ==========================================
    # 1단계: 판매가(할인가, sale_price) 확정
    # ==========================================
    sale_price = 0

    # 1-A) 제목에서 가격 최우선 추출 (작성자가 직접 명시한 핫딜가)
    title_clean = _strip_inline_non_prices(_strip_shipping_and_threshold_phrases(title))
    # 제목에 화살표(10,570원 -> 9,370원)가 있으면 뒤쪽 가격이 할인가
    m_title_arrow = re.search(r"([\d,]+)\s*원?\s*(?:에서|->|→|~>)\s*([\d,]+)\s*원", title_clean)
    if m_title_arrow:
        p_to = int(m_title_arrow.group(2).replace(",", ""))
        if p_to >= 1000:
            sale_price = p_to

    if sale_price == 0:
        m_title_lbl = re.search(
            r"(?<!일반)(?:최종가|최종특가|실구매가|와우할인가|와우가|쿠팡가|할인가|판매가|특가|혜택가|가격)\s*[:：\s]*([\d,]+)\s*원",
            title_clean,
        )
        if m_title_lbl:
            val = int(m_title_lbl.group(1).replace(",", ""))
            if val >= 1000 and val not in blacklisted_prices:
                sale_price = val

    if sale_price == 0:
        t_sale_scan = re.sub(
            r"(?:정가|정상가|기존가|소비자가|출고가|시중가|일반판매가)\s*[:：\s]*[\d,]+\s*원",
            " ",
            title_clean,
        )
        t_sale_scan = re.sub(r"[\d,]+\s*원\s*(?:할인|절약|쿠폰|적립)", " ", t_sale_scan)
        t_won = [
            int(p.replace(",", ""))
            for p in re.findall(r"(?<![+\-\d월])([\d,]+)\s*원", t_sale_scan)
            if int(p.replace(",", "")) >= 1000 and int(p.replace(",", "")) not in blacklisted_prices
        ]
        if t_won:
            sale_price = t_won[-1]

    # '원' 글자 없이 (89,890/무료), (14,630/와우무배) 형태로 적힌 제목 가격 지원
    if sale_price == 0:
        t_paren = re.findall(
            r"(?:[\(\[/]\s*|\s)(\d{1,3}(?:,\d{3})+|\d{4,7})\s*(?:/|\)|무료|무배|와우|로켓)",
            title_clean,
        )
        for p in reversed(t_paren):
            val = int(p.replace(",", ""))
            if val >= 1000 and val not in blacklisted_prices:
                sale_price = val
                break

    # 1-B) 본문(body)에서 명시적 판매가 추출
    body_clean = _strip_shipping_and_threshold_phrases(_strip_inline_non_prices(body))
    m_body_arrow = re.search(r"([\d,]+)\s*원?\s*(?:에서|->|→|~>)\s*([\d,]+)\s*원", body_clean)
    if sale_price == 0 and m_body_arrow:
        p_to = int(m_body_arrow.group(2).replace(",", ""))
        if p_to >= 1000 and p_to not in blacklisted_prices:
            sale_price = p_to

    if sale_price == 0:
        for pat in (
            r"(?<!일반)(?:최종가|최종특가|실구매가|와우할인가|와우가|쿠팡가|할인가|판매가|특가|혜택가|가격)\s*[:：\s]*([\d,]+)\s*원",
            r"([\d,]+)\s*원에\s*(?:판매|구매|구입)",
        ):
            m_lbl = re.search(pat, body_clean)
            if m_lbl:
                val = int(m_lbl.group(1).replace(",", ""))
                if val >= 1000 and val not in blacklisted_prices:
                    sale_price = val
                    break

    if sale_price == 0:
        # 정가/할인액/배송비 문구를 제외한 본문 일반 금액
        for line in body_clean.splitlines():
            if _BLACKLIST_LINE_RE.search(line):
                continue
            line_for_sale = re.sub(
                r"(?:정가|정상가|기존가|소비자가|출고가|시중가|일반판매가)\s*[:：\s]*[\d,]+\s*원",
                " ",
                line,
            )
            if re.search(r"(?:쿠폰할인|원\s*할인|체감)", line_for_sale):
                continue
            b_nums = _extract_clean_won_numbers(line_for_sale, blacklisted_prices)
            if b_nums:
                sale_price = b_nums[0]
                break

    # 1-C) 제목·본문에 가격이 없을 때만 OCR 가격 헤더(Raw 패스 우선)에서 추출
    if sale_price == 0:
        # '일반판매가' 또는 '일반할인가'가 나오기 전 상단 대표 가격(와우할인가/즉시할인가) 우선 탐색
        seen_wow_price = 0
        fallback_ocr_prices: List[int] = []
        skip_next_as_normal_label = False
        in_secondary_normal_disc = False

        for ln in ocr_lines_raw + ocr_lines_enh:
            if _BLACKLIST_LINE_RE.search(ln):
                continue
            # '일반판매가' 라벨 다음 줄은 정상가이므로 판매가 후보에서 제외
            if re.search(r"일[반\*\w]?\s*[판킨핀]매가", ln):
                skip_next_as_normal_label = True
                continue
            if re.search(r"일[반\*\w]?\s*할인가", ln):
                in_secondary_normal_disc = True
                continue
            # 쿠폰 할인폭 안내줄(예: '86,000원 웰컴백 쿠폰할인 · 2시간 남음 2,070,740원', '↓ 20,400원 할인 적용됨 · 15시간 남음 52,300원')은 판매가 줄이 아님
            if (
                re.search(r"(?:쿠폰할인|구폰할인|큰할인|할인\s*적용).*남음", ln)
                or re.search(r"[\d,]+\s*원\s*(?:할인\s*적용|할인됨|즉시\s*할인|쿠폰\s*할인|추가\s*할인|절약)", ln)
                or re.search(r"^\s*[↓十전\(,4]\s*[\d,]+\s*원\s*.*할인", ln)
            ):
                continue

            nums = _extract_clean_won_numbers(ln, blacklisted_prices)
            if skip_next_as_normal_label:
                skip_next_as_normal_label = False
                continue
            if not nums:
                continue

            # 한 줄에 '13% 1,984,740원 2,290,000원' 처럼 할인가와 정가가 같이 적힌 경우 작은 쪽이 할인가
            cand = min(nums) if len(nums) >= 2 else nums[0]
            if not in_secondary_normal_disc and seen_wow_price == 0:
                seen_wow_price = cand
                break
            fallback_ocr_prices.append(cand)

        if seen_wow_price >= 1000:
            sale_price = seen_wow_price
        elif fallback_ocr_prices:
            sale_price = fallback_ocr_prices[0]

    # ==========================================
    # 2단계: 정상가(orig_price) 및 할인율(discount_rate) 팩트 검증 추출
    # (오직 실제 적혀 있고 수학적으로 일치하는 경우만 인정, 역산 절대 금지!)
    # ==========================================
    orig_price = 0
    discount_rate = 0

    if sale_price >= 1000:
        # [증명 1] 제목 또는 본문의 명시적 가격 화살표 (예: 10,570원 -> 9,370원)
        for m_arr in (m_title_arrow, m_body_arrow):
            if m_arr:
                p1 = int(m_arr.group(1).replace(",", ""))
                p2 = int(m_arr.group(2).replace(",", ""))
                if p1 > sale_price and abs(p2 - sale_price) <= 100 and p1 not in blacklisted_prices:
                    fl_r = (p1 - sale_price) * 100 // p1
                    if 3 <= fl_r <= 85:
                        orig_price = p1
                        discount_rate = fl_r
                        break

        # [증명 2] 제목 또는 본문의 명시적 정가 키워드 (예: '정가 4,180원에서 22% 할인')
        if orig_price == 0:
            m_orig_txt = re.search(
                r"(?:정가|정상가|기존가|소비자가|출고가)\s*[:\s]*([\d,]+)\s*원",
                f"{title_clean}\n{body_clean}",
            )
            if m_orig_txt:
                p_o = int(m_orig_txt.group(1).replace(",", ""))
                if p_o > sale_price and p_o not in blacklisted_prices:
                    fl_r = (p_o - sale_price) * 100 // p_o
                    if 3 <= fl_r <= 85:
                        orig_price = p_o
                        # 본문/제목에 적힌 %가 일치하면 그 숫자를 그대로 사용
                        m_txt_r = re.search(r"(?<!\d)(\d{1,2})\s*%", f"{title_clean}\n{body_clean}")
                        if m_txt_r and _coupang_rate_matches(p_o, sale_price, int(m_txt_r.group(1))):
                            discount_rate = int(m_txt_r.group(1))
                        else:
                            discount_rate = fl_r

        # OCR에서 명시된 할인율(%) 후보들과 정상가(P_orig > sale_price) 후보 수집
        explicit_rates: List[int] = []
        # 1) 제목/본문 및 OCR의 표준 % 표기 (판매됨/진행/기준/적립 제외)
        for src_txt in [title_clean, body_clean] + ocr_lines_all:
            if re.search(r"적립|석맆|캐시", src_txt):
                continue
            for rm in re.finditer(r"(?<!\d)(\d{1,2})\s*(?:%|％|0/0)(?!\s*(?:판매|진행|기준|적립|남음))", src_txt):
                rv = int(rm.group(1))
                if 3 <= rv <= 85 and rv not in explicit_rates:
                    explicit_rates.append(rv)

        # 2) 3배 업스케일 OCR에서 '%' 기호가 '96'으로 인식된 배지 후보 (반드시 정가 후보와 수학 일치 시에만 작동)
        ocr96_rates: List[int] = []
        for ln in ocr_lines_enh:
            if _BLACKLIST_LINE_RE.search(ln):
                continue
            for rm in re.finditer(r"(?<!\d)(\d{1,2})96(?=\s|$|\d)", ln):
                rv = int(rm.group(1))
                if 5 <= rv <= 85 and rv not in explicit_rates and rv not in ocr96_rates:
                    ocr96_rates.append(rv)

        # OCR 헤더의 정상가 후보(P_orig > sale_price) 수집
        ocr_orig_candidates: List[int] = []
        labeled_normal_prices: List[int] = []
        coupon_delta_pairs: List[Tuple[int, int]] = []  # (delta, explicit_orig)

        expect_normal_next = False
        for ln in ocr_lines_all:
            if _BLACKLIST_LINE_RE.search(ln):
                expect_normal_next = False
                continue

            # '일반판매가' 명시 라벨 감지 ('일반할인가'와 엄격 구분!)
            if re.search(r"일[반\*\w]?\s*[판킨핀]매가", ln):
                expect_normal_next = True
                inline_n = _extract_clean_won_numbers(ln, blacklisted_prices)
                for v in inline_n:
                    if v > sale_price and v not in labeled_normal_prices:
                        labeled_normal_prices.append(v)
                continue

            # 쿠폰 할인폭 + 기준가 동시 표기 줄 감지 (예: '316,000원 와우쿠폰할인 · 20시간 남음 1,115,000원')
            m_cdelta = re.search(r"([\d,]+)\s*원\s*.*?(?:쿠폰할인|구폰할인|큰할인)", ln)
            if m_cdelta:
                delta_v = int(m_cdelta.group(1).replace(",", ""))
                all_in_ln = _extract_clean_won_numbers(ln, blacklisted_prices) + _extract_strikethrough_candidates(ln, blacklisted_prices)
                for v in all_in_ln:
                    if v != delta_v and v > sale_price:
                        coupon_delta_pairs.append((delta_v, v))
                        if v not in ocr_orig_candidates:
                            ocr_orig_candidates.append(v)
                expect_normal_next = False
                continue

            line_nums = _extract_clean_won_numbers(ln, blacklisted_prices)
            strike_nums = _extract_strikethrough_candidates(ln, blacklisted_prices)

            if expect_normal_next and line_nums:
                for v in line_nums:
                    if v > sale_price and v not in labeled_normal_prices:
                        labeled_normal_prices.append(v)
                expect_normal_next = False

            for v in line_nums + strike_nums:
                if v > sale_price and v not in ocr_orig_candidates:
                    ocr_orig_candidates.append(v)

        # [증명 3] 명시적 할인율(%) 배지 + 명시적 정상가(P_orig) 수학적 일치 검증 (가장 정확)
        if orig_price == 0 and ocr_orig_candidates:
            # 가장 큰 정상가(최초 정가, 예: 2,290,000원 vs 중간 쿠폰기준가 2,070,740원)부터 표준 %와 대조
            for r_cand in explicit_rates:
                for p_cand in sorted(ocr_orig_candidates, reverse=True):
                    if _coupang_rate_matches(p_cand, sale_price, r_cand):
                        orig_price = p_cand
                        discount_rate = r_cand
                        break
                if orig_price > 0:
                    break

        if orig_price == 0 and ocr_orig_candidates and ocr96_rates:
            for r_cand in ocr96_rates:
                for p_cand in sorted(ocr_orig_candidates, reverse=True):
                    if _coupang_rate_matches(p_cand, sale_price, r_cand):
                        orig_price = p_cand
                        discount_rate = r_cand
                        break
                if orig_price > 0:
                    break

        # [증명 4] 명시적 '일반판매가' 라벨 가격 (예: 레노버 일반판매가 899,000원)
        if orig_price == 0 and labeled_normal_prices:
            p_norm = max(labeled_normal_prices)
            fl_r = (p_norm - sale_price) * 100 // p_norm
            if 3 <= fl_r <= 85:
                orig_price = p_norm
                discount_rate = fl_r

        # [증명 5] 명시적 쿠폰할인액(D) + 명시적 정상가(P_orig)가 1원 단위까지 정확히 일치 (sale_price + D == P_orig)
        if orig_price == 0 and coupon_delta_pairs:
            for delta_v, p_orig_v in coupon_delta_pairs:
                if abs((sale_price + delta_v) - p_orig_v) <= 10:
                    fl_r = (p_orig_v - sale_price) * 100 // p_orig_v
                    if 3 <= fl_r <= 85:
                        orig_price = p_orig_v
                        discount_rate = fl_r
                        break

    # 최종 일관성 방어선: 정가와 할인가가 모두 검증되지 않았으면 둘 다 0으로 초기화 (절대 숫자 날조 금지)
    if orig_price > sale_price >= 1000:
        floor_rate = (orig_price - sale_price) * 100 // orig_price
        if not _coupang_rate_matches(orig_price, sale_price, discount_rate):
            discount_rate = floor_rate
        if not (3 <= discount_rate <= 85):
            orig_price = 0
            discount_rate = 0
    else:
        orig_price = 0
        discount_rate = 0

    final_price = sale_price
    if int(ship_info.get("shipping_fee", 0) or 0) == 0 and "로켓프레시" in str(ship_info.get("shipping_label") or ""):
        _apply_rocket_fresh_shipping(ship_info, final_price)

    # 단가 계산 (깔끔히 정제된 상품명 기준)
    unit_info = ""
    if final_price >= 1000:
        raw_unit = compute_unit_pricing(clean_display_title(title), final_price)
        if raw_unit:
            unit_info = raw_unit.replace("• <b>단가계산</b>: ", "").replace("\n", "").strip()

    # 커뮤니티 반응 (본문 추천 문장 중 스코어링·노이즈 필터 통과 후보 추출)
    scored_body: List[Tuple[int, str]] = []
    for cand in _extract_body_reaction_candidates(body, limit=12):
        sc = _score_reaction_candidate(cand, is_comment=False)
        if sc > 0:
            scored_body.append((sc, cand))
    scored_body.sort(key=lambda x: x[0], reverse=True)
    reaction_text = _truncate_reaction_quote(scored_body[0][1], 67) if scored_body else ""

    return {
        "orig_price": orig_price,
        "sale_price": sale_price,
        "final_price": final_price,
        "discount_rate": discount_rate,
        "unit_info": unit_info,
        "reaction_text": reaction_text,
        "shipping_fee": int(ship_info.get("shipping_fee", 0) or 0),
        "shipping_type": str(ship_info.get("shipping_type") or ""),
        "shipping_condition": str(ship_info.get("shipping_condition") or ""),
        "shipping_label": str(ship_info.get("shipping_label") or ""),
        "price_condition": _detect_price_condition(title, body, ocr_text),
    }


def send_telegram(
    chat_id: str,
    text: str,
    photo_url: Optional[str] = None,
    button_text: Optional[str] = None,
    button_url: Optional[str] = None,
    button_style: Optional[str] = None,
    inline_keyboard: Optional[List[List[Dict[str, Any]]]] = None,
    disable_notification: bool = False,
    return_detail: bool = False,
    link_preview_options: Optional[Dict[str, Any]] = None,
) -> Any:
    global _LAST_SENT_MESSAGE_ID
    channel_post = str(chat_id) == str(CHANNEL_ID)
    if channel_post:
        _LAST_SENT_MESSAGE_ID = 0
    payload: Dict[str, Any] = {
        "chat_id": chat_id,
        "parse_mode": "HTML",
    }
    if disable_notification or (str(chat_id).strip() == str(CHANNEL_ID).strip() and _is_silent_channel_hours()):
        payload["disable_notification"] = True
    if inline_keyboard:
        payload["reply_markup"] = {"inline_keyboard": inline_keyboard}
    elif button_text and button_url:
        btn: Dict[str, Any] = {"text": button_text, "url": button_url}
        if button_style:
            btn["style"] = button_style
        payload["reply_markup"] = {
            "inline_keyboard": [[btn]]
        }

    # 1. 사진이 있는 경우 sendPhoto 시도
    if photo_url:
        try:
            p_payload = dict(payload)
            p_payload["photo"] = photo_url
            p_payload["caption"] = text
            res = requests.post(
                f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto", json=p_payload, timeout=10
            ).json()
            if res.get("ok"):
                if channel_post:
                    _LAST_SENT_MESSAGE_ID = int((res.get("result") or {}).get("message_id") or 0)
                return (True, 0, "") if return_detail else True
            err_code = int(res.get("error_code", 0) or 0)
            err_desc = str(res.get("description") or "")
            low_desc = err_desc.lower()
            if err_code == 403 or "blocked" in low_desc or "deactivated" in low_desc or "chat not found" in low_desc:
                return (False, err_code, err_desc) if return_detail else False
        except Exception as e:
            logger.warning("사진 전송 실패, 텍스트로 재시도 · %s", type(e).__name__)

    # 2. 사진 없거나 사진 전송 실패 시 일반 텍스트 메시지로 자동 안전 전송
    try:
        t_payload = dict(payload)
        t_payload["text"] = text
        t_payload["link_preview_options"] = (
            link_preview_options if link_preview_options is not None else {"is_disabled": True}
        )
        res = requests.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage", json=t_payload, timeout=10
        ).json()
        ok = bool(res.get("ok", False))
        if ok and channel_post:
            _LAST_SENT_MESSAGE_ID = int((res.get("result") or {}).get("message_id") or 0)
        if return_detail:
            return ok, int(res.get("error_code", 0) or 0), str(res.get("description") or "")
        return ok
    except Exception as e:
        logger.error("텔레그램 메시지 전송 실패 · %s", type(e).__name__)
        return (False, 0, str(e)) if return_detail else False


_LAST_SENT_MESSAGE_ID: int = 0


def send_telegram_photo_bytes(
    chat_id: str,
    png_bytes: bytes,
    caption: str,
    inline_keyboard: Optional[List[List[Dict[str, Any]]]] = None,
    disable_notification: Optional[bool] = None,
    filename: str = "hotdeal_flyer.png",
    mime_type: str = "image/png",
) -> bool:
    """메모리 내 이미지 바이트를 멀티파트 sendPhoto로 전송(토스 원본 썸네일 무가공 지원)."""
    global _LAST_SENT_MESSAGE_ID
    _LAST_SENT_MESSAGE_ID = 0
    data: Dict[str, Any] = {
        "chat_id": chat_id,
        "caption": caption,
        "parse_mode": "HTML",
    }
    silent = (
        disable_notification
        if disable_notification is not None
        else (str(chat_id).strip() == str(CHANNEL_ID).strip() and _is_silent_channel_hours())
    )
    if silent:
        data["disable_notification"] = "true"
    if inline_keyboard:
        data["reply_markup"] = json.dumps({"inline_keyboard": inline_keyboard}, ensure_ascii=False)
    try:
        res = requests.post(
            f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto",
            data=data,
            files={"photo": (filename, png_bytes, mime_type)},
            timeout=15,
        ).json()
        if res.get("ok"):
            _LAST_SENT_MESSAGE_ID = int((res.get("result") or {}).get("message_id", 0) or 0)
            return True
        logger.warning("전단지 sendPhoto 응답 실패 (코드=%d)", int(res.get("error_code") or 0))
    except Exception as e:
        logger.error("전단지 sendPhoto 전송 예외 (%s)", type(e).__name__)
    return False


def edit_telegram_reply_markup(
    chat_id: str,
    message_id: int,
    inline_keyboard: List[List[Dict[str, Any]]],
) -> bool:
    """송출 완료된 게시물의 인라인 버튼만 수정(운영자 수동 캡션 편집 보존)."""
    if not BOT_TOKEN or not chat_id or not message_id:
        return False
    payload = {
        "chat_id": str(chat_id),
        "message_id": int(message_id),
        "reply_markup": {"inline_keyboard": inline_keyboard},
    }
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/editMessageReplyMarkup"
    for attempt in range(2):
        try:
            res = requests.post(url, json=payload, timeout=10).json()
            if res.get("ok"):
                return True
            desc = str(res.get("description") or "")
            if "message is not modified" in desc.lower():
                return True
            params = res.get("parameters") if isinstance(res.get("parameters"), dict) else {}
            retry_after = params.get("retry_after")
            if attempt == 0 and res.get("error_code") == 429 and isinstance(retry_after, (int, float)) and 0 < retry_after <= 6:
                time.sleep(float(retry_after) + 0.5)
                continue
            logger.warning("전단지 버튼 수정 실패 (코드=%d)", int(res.get("error_code") or 0))
            break
        except Exception as e:
            logger.warning("전단지 버튼 수정 예외 (%s)", type(e).__name__)
            break
    return False


def edit_telegram_caption(
    chat_id: str,
    message_id: int,
    caption: str,
    inline_keyboard: Optional[List[List[Dict[str, Any]]]] = None,
) -> bool:
    """자동 발행 게시물 전체 마감 시 첫 줄 [마감] 표시와 버튼을 함께 갱신."""
    if not BOT_TOKEN or not chat_id or not message_id or not caption:
        return False
    payload: Dict[str, Any] = {
        "chat_id": str(chat_id),
        "message_id": int(message_id),
        "caption": caption,
        "parse_mode": "HTML",
    }
    if inline_keyboard is not None:
        payload["reply_markup"] = {"inline_keyboard": inline_keyboard}
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/editMessageCaption"
    for attempt in range(2):
        try:
            res = requests.post(url, json=payload, timeout=10).json()
            if res.get("ok"):
                return True
            desc = str(res.get("description") or "")
            if "message is not modified" in desc.lower():
                return True
            params = res.get("parameters") if isinstance(res.get("parameters"), dict) else {}
            retry_after = params.get("retry_after")
            if attempt == 0 and res.get("error_code") == 429 and isinstance(retry_after, (int, float)) and 0 < retry_after <= 6:
                time.sleep(float(retry_after) + 0.5)
                continue
            logger.warning("전단지 마감 캡션 수정 실패 (코드=%d)", int(res.get("error_code") or 0))
            break
        except Exception as e:
            logger.warning("전단지 마감 캡션 수정 예외 (%s)", type(e).__name__)
            break
    return False


def edit_telegram_text(
    chat_id: str,
    message_id: int,
    text: str,
    inline_keyboard: Optional[List[List[Dict[str, Any]]]] = None,
    link_preview_options: Optional[Dict[str, Any]] = None,
) -> bool:
    """텍스트 게시물(예: 토스 Option B) 마감 시 본문과 버튼을 함께 갱신."""
    if not BOT_TOKEN or not chat_id or not message_id or not text:
        return False
    payload: Dict[str, Any] = {
        "chat_id": str(chat_id),
        "message_id": int(message_id),
        "text": text,
        "parse_mode": "HTML",
    }
    if inline_keyboard is not None:
        payload["reply_markup"] = {"inline_keyboard": inline_keyboard}
    if link_preview_options is not None:
        payload["link_preview_options"] = link_preview_options
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/editMessageText"
    for attempt in range(2):
        try:
            res = requests.post(url, json=payload, timeout=10).json()
            if res.get("ok"):
                return True
            desc = str(res.get("description") or "")
            if "message is not modified" in desc.lower():
                return True
            params = res.get("parameters") if isinstance(res.get("parameters"), dict) else {}
            retry_after = params.get("retry_after")
            if attempt == 0 and res.get("error_code") == 429 and isinstance(retry_after, (int, float)) and 0 < retry_after <= 6:
                time.sleep(float(retry_after) + 0.5)
                continue
            logger.warning("텍스트 게시물 마감 수정 실패 (코드=%d)", int(res.get("error_code") or 0))
            break
        except Exception as e:
            logger.warning("텍스트 게시물 마감 수정 예외 (%s)", type(e).__name__)
            break
    return False


_VALID_BROAD_FIELDS = frozenset({
    "it", "food", "clothes", "living", "pet", "beauty", "sports",
    "camp", "car", "interior", "books", "hobby", "tools", "garden",
})


def alert_category(item: Dict[str, Any]) -> str:
    explicit_bf = str(item.get("broad_field") or "").strip().lower()
    if explicit_bf in _VALID_BROAD_FIELDS:
        return explicit_bf
    title = str(item.get("clean_title") or "")
    coupang_cat = str(item.get("coupang_category") or item.get("category_name") or "")
    broad = classify_broad_field(title, coupang_cat)
    if broad in _VALID_BROAD_FIELDS:
        return broad
    category = str(item.get("category") or "").strip().lower()
    if category in _VALID_BROAD_FIELDS:
        return category
    return classify_deal_category(title)


def _build_category_alert_payload(
    item: Dict[str, Any],
    *,
    caption_override: str = "",
    event_key: Optional[str] = None,
) -> Dict[str, Any]:
    did = str(item.get("deal_id") or "").strip()
    pid = str(item.get("product_id") or "").strip()
    sale_p = int(item.get("sale_price", 0) or 0)
    ekey = event_key or (f"deal:{did}" if did else f"deal:{pid}:{sale_p}")
    cap = caption_override or format_flyer_caption_and_buttons([item])[0]
    return {
        "event_key": ekey,
        "mall": str(
            item.get("mall")
            or ("toss" if str(item.get("source") or "").strip().lower().startswith("toss_") else "coupang")
        ),
        "category": alert_category(item),
        "title": str(item.get("clean_title") or ""),
        "short_title": str(item.get("short_title") or shorten_card_title(str(item.get("clean_title") or ""), 13)),
        "product_id": pid,
        "source": str(item.get("source") or ""),
        "orig_price": int(item.get("orig_price", 0) or 0),
        "sale_price": sale_p,
        "discount_rate": int(item.get("discount_rate", 0) or 0),
        "comparison_label": str(item.get("comparison_label") or ""),
        "price_condition": str(item.get("price_condition") or ""),
        "shipping_label": str(item.get("shipping_label") or ""),
        "unit_info": _verified_unit_info(item),
        "deeplink": str(item.get("deeplink") or ""),
        "photo": str(item.get("img_url") or ""),
        "caption": cap,
    }


def _enqueue_immediate_category_dm(item: Dict[str, Any]) -> None:
    """채널 1·2·3차 대기와 별개로 분야·세부품목 DM 구독자에게 즉시 발송을 요청한다(식품 전체는 08·12·19시 대기)."""
    if not str(item.get("deeplink") or "").startswith("https://"):
        return
    try:
        enqueue_category_alerts([_build_category_alert_payload(item)])
    except Exception as e:
        logger.debug(f"즉시 분야 DM 적재 생략: {e}")


def _register_posted_batch(
    message_id: int,
    caption: str,
    batch: List[Dict[str, Any]],
    inline_kb: List[List[Dict[str, Any]]],
    *,
    batch_mode: str = "",
) -> None:
    """채널에 방금 송출된 전단지를 품절/정상화 감시 및 공개 피드 필터링용으로 기록."""
    if not message_id or not batch:
        return
    compact_items = []
    category_items = []
    for it in batch:
        cap_item = format_flyer_caption_and_buttons([it])[0] if len(batch) > 1 else caption
        category_items.append(_build_category_alert_payload(it, caption_override=cap_item))
        if str(it.get("source") or "").strip().lower() == "goldbox":
            continue
        compact_items.append({
            "collection_run": str(it.get("collection_run") or ""),
            "published_run": _COLLECTION_RUN_ID,
            "item_id": str(it.get("item_id") or ""),
            "shipping_type": str(it.get("shipping_type") or ""),
            "queued_at": int(it.get("queued_at") or 0),
            "deal_id": str(it.get("deal_id") or ""),
            "product_id": str(it.get("product_id") or ""),
            "option_key": str(it.get("option_key") or ""),
            "source": str(it.get("source") or ""),
            "source_url": str(it.get("source_url") or ""),
            "clean_title": str(it.get("clean_title") or ""),
            "short_title": str(it.get("short_title") or shorten_card_title(str(it.get("clean_title") or ""), 13)),
            "deeplink": str(it.get("deeplink") or ""),
            "sale_price": int(it.get("sale_price", 0) or 0),
            "orig_price": int(it.get("orig_price", 0) or 0),
            "discount_rate": int(it.get("discount_rate", 0) or 0),
            "comparison_label": str(it.get("comparison_label") or ""),
            "observed_days": int(it.get("observed_days") or it.get("history_observed_days") or 0),
            "category": alert_category(it),
            "broad_field": str(
                it.get("broad_field")
                or classify_broad_field(str(it.get("clean_title") or ""), str(it.get("coupang_category") or ""))
            ),
            "shipping_label": str(it.get("shipping_label") or ""),
            "shipping_fee": int(it.get("shipping_fee") or 0),
            "price_condition": str(it.get("price_condition") or ""),
            "unit_info": _verified_unit_info(it),
            "img_url": str(it.get("img_url") or ""),
            "ends_today": bool(
                it.get("ends_today")
                or str(it.get("source") or "").strip().lower() == "goldbox_auto"
            ),
            "deal_end_at": str(
                it.get("deal_end_at")
                or (
                    f"{_to_kst_dt().strftime('%Y-%m-%d')}T23:59:59+09:00"
                    if str(it.get("source") or "").strip().lower() == "goldbox_auto"
                    else ""
                )
            ),
            "closed": False,
        })
    # 기존 게시물·수동 포맷에는 캡션 자동 관리 권한을 부여하지 않는다.
    if len(batch) == len(compact_items) >= 1:
        expected_auto_cap = format_flyer_caption_and_buttons(batch, batch_mode=batch_mode)[0]
        _, expected_sanitized_cap, _ = validate_and_sanitize_caption_before_publish(expected_auto_cap, batch)
        if caption in (expected_auto_cap, expected_sanitized_cap):
            tpl = "auto-single-v1" if len(compact_items) == 1 else "auto-batch-v1"
            for ci in compact_items:
                ci["caption_template"] = tpl
    try:
        if not register_posted_message(int(message_id), CHANNEL_ID, caption, compact_items, inline_kb, category_items=category_items):
            logger.warning("채널 게시물 %s 등록 실패: 분야 알림 대기열을 확인하세요.", message_id)
    except Exception as e:
        logger.warning(f"송출 전단지 메타 등록 생략: {e}")


# ==========================================
# 1. 루리웹 핫딜 수집기
# ==========================================
RULIWEB_RSS_URL = "https://bbs.ruliweb.com/market/board/1020/rss"


def _collect_ruliweb_rss_fallback(existing_ids: Optional[Set[str]] = None) -> List[Dict[str, Any]]:
    """루리웹 HTML 게시판 실패/타임아웃 시 공식 RSS XML 피드에서 쿠팡 후보를 복구 수집한다."""
    deals: List[Dict[str, Any]] = []
    seen_ids = set(existing_ids or ())
    try:
        res = _http_get(RULIWEB_RSS_URL, headers=HEADERS, timeout=8)
        if res.status_code != 200:
            _record_source_http_block("ruliweb", res)
            return deals
        raw_xml = str(getattr(res, "text", "") or "").strip()
        if not raw_xml:
            return deals
        root = ET.fromstring(raw_xml)
    except (requests.RequestException, ET.ParseError, ValueError) as exc:
        logger.warning("루리웹 RSS 폴백 수집 실패 (%s)", type(exc).__name__)
        return deals

    now_utc = datetime.now(timezone.utc)
    max_age_sec = max(1, int(COMMUNITY_POST_MAX_AGE_HOURS)) * 3600
    for item in root.findall(".//item"):
        raw_t = " ".join(str(item.findtext("title") or "").split())
        title = re.sub(r"\s*\(\d+\)\s*$", "", raw_t).strip()
        link = str(item.findtext("link") or "").strip()
        if not title or not link:
            continue
        if "쿠팡" not in title and "coupang" not in title.lower():
            continue
        if is_closed_deal(title):
            continue
        pub_raw = str(item.findtext("pubDate") or "").strip()
        if pub_raw:
            try:
                pub_dt = email.utils.parsedate_to_datetime(pub_raw)
                if pub_dt.tzinfo is None:
                    pub_dt = pub_dt.replace(tzinfo=timezone.utc)
                age_sec = (now_utc - pub_dt.astimezone(timezone.utc)).total_seconds()
                if age_sec > max_age_sec or age_sec < -600:
                    continue
            except (TypeError, ValueError):
                pass
        m = re.search(r"/read/(\d+)", link)
        pid = f"ruliweb_{m.group(1)}" if m else f"ruliweb_{hashlib.sha1(link.encode('utf-8')).hexdigest()[:12]}"
        if pid in seen_ids:
            continue
        seen_ids.add(pid)
        comments = 0
        m_c = re.search(r"\((\d+)\)\s*$", raw_t)
        if m_c:
            comments = int(m_c.group(1))
        deals.append({
            "id": pid,
            "title": title,
            "link": link,
            "votes": 0,
            "hits": 0,
            "comments": comments,
            "downvotes": 0,
        })
    return deals


def collect_ruliweb_deals(max_pages: int = 3) -> List[Dict[str, Any]]:
    """루리웹 핫딜 게시판 일반 스캔(우선) 및 '쿠팡' 검색 결과 듀얼 수집 (HTML 실패/타임아웃 시 RSS 폴백)."""
    deals = []
    raw_post_cnt = 0
    html_failed = False
    urls = [
        f"https://bbs.ruliweb.com/market/board/1020?page={page}"
        for page in range(1, max_pages + 1)
    ]
    urls.append(
        "https://bbs.ruliweb.com/market/board/1020?search_type=subject&search_key=%EC%BF%A0%ED%8C%A1"
    )

    for url in urls:
        is_search_url = "search_key=" in url
        try:
            res = _http_get(url, headers=HEADERS, timeout=8)
            if res.status_code != 200:
                html_failed = True
                _record_source_http_block("ruliweb", res)
                if res.status_code in (403, 429):
                    break
                continue

            soup = BeautifulSoup(res.text, "html.parser")
            for row in soup.select("tr.table_body"):
                row_cls = {str(c).lower() for c in (row.get("class") or [])}
                if row_cls & {"notice", "best", "inside"}:
                    continue
                raw_post_cnt += 1
                if row.select_one("span.strike, del"):
                    continue
                s = row.select_one("a.subject_link, a.deco")
                if not s:
                    continue
                raw_t = " ".join(s.text.split())
                title = re.sub(r"\s*\(\d+\)\s*$", "", raw_t).strip()
                if "쿠팡" not in title and "coupang" not in title.lower():
                    continue
                if is_closed_deal(title):
                    continue
                time_el = row.select_one("td.time")
                if is_search_url:
                    if not time_el or _is_post_fresh_within_hours(time_el.get_text(" ", strip=True)) is not True:
                        continue
                elif time_el and _is_post_fresh_within_hours(time_el.get_text(" ", strip=True)) is False:
                    continue

                link = s.get("href", "")
                m = re.search(r"/read/(\d+)", link)
                pid = f"ruliweb_{m.group(1)}" if m else link

                votes = 0
                hits = 0
                comments = 0
                rec_el = row.select_one("td.recomd")
                if rec_el:
                    m_v = re.search(r"-?\d+", rec_el.get_text(strip=True))
                    if m_v:
                        votes = int(m_v.group(0))
                hit_el = row.select_one("td.hit")
                if hit_el:
                    m_h = re.search(r"\d+", hit_el.get_text(strip=True).replace(",", ""))
                    if m_h:
                        hits = int(m_h.group(0))
                nr_el = row.select_one("span.num_reply, a.num_reply")
                if nr_el:
                    m_c = re.search(r"\d+", nr_el.get_text(strip=True))
                    if m_c:
                        comments = int(m_c.group(0))
                elif re.search(r"\((\d+)\)\s*$", raw_t):
                    comments = int(re.search(r"\((\d+)\)\s*$", raw_t).group(1))

                if not any(d["id"] == pid for d in deals):
                    deals.append({
                        "id": pid, "title": title, "link": link,
                        "votes": votes, "hits": hits, "comments": comments, "downvotes": 0,
                    })
        except requests.exceptions.Timeout:
            html_failed = True
            logger.warning(f"⏳ 루리웹 접속 타임아웃 ({url}) — 금회 남은 페이지 중단")
            break
        except Exception as e:
            html_failed = True
            logger.error(f"루리웹 수집 오류 ({url}): {e}")

    if html_failed and not deals:
        rss_deals = _collect_ruliweb_rss_fallback({str(d.get("id") or "") for d in deals})
        if rss_deals:
            logger.info("📡 [루리웹 RSS 폴백] HTML 실패 복구 %d건 수집", len(rss_deals))
            deals.extend(rss_deals)
    _LAST_COLLECTOR_RAW_POSTS["ruliweb"] = raw_post_cnt
    return deals


def parse_ruliweb_detail(url: str) -> Optional[Dict[str, Any]]:
    try:
        res = _http_get(url, headers=HEADERS, timeout=8)
        if res.status_code != 200:
            _record_source_http_block("ruliweb", res)
            if _is_transient_http_status(res.status_code):
                logger.warning(f"⏳ 루리웹 상세 일시 오류 (HTTP {res.status_code}): {url}")
                return {"transient_error": True, "error_reason": f"http_{res.status_code}"}
            return None
        soup = BeautifulSoup(res.text, "html.parser")

        subj = soup.select_one("span.subject_inner_text") or soup.select_one("h4.subject, span.subject_text")
        if subj and is_closed_deal(subj.text):
            return None
        reg_el = soup.select_one("span.regdate")
        if reg_el and _is_post_fresh_within_hours(reg_el.get_text(" ", strip=True)) is False:
            return {"skip_reason": "expired"}

        cp_url = None
        vc = soup.select_one("div.view_content")
        src = soup.select_one("div.source_url a")
        if src:
            raw_src_href = str(src.get("href") or "")
            m = re.search(r"ol=([^&]+)", raw_src_href)
            if m:
                raw_src_href = unquote(m.group(1))
            cp_url = (
                _extract_coupang_url_from_href_or_text(raw_src_href)
                or _extract_coupang_url_from_href_or_text(src.get_text(" ", strip=True))
            )

        if not cp_url and vc:
            for a in vc.select("a[href]"):
                cand = (
                    _extract_coupang_url_from_href_or_text(str(a.get("href") or ""))
                    or _extract_coupang_url_from_href_or_text(a.get_text(" ", strip=True))
                )
                if cand:
                    cp_url = cand
                    break

        if not cp_url:
            all_cp = re.findall(
                r"https?://(?:(?:www\.|m\.)?coupang\.com/vp/products/\d+[^\s\"'<>]*|link\.coupang\.com/(?:a/[\w-]+|re/[^\s\"'<>]+)|coupa\.ng/[\w-]+)",
                res.text,
            )
            if all_cp:
                cp_url = all_cp[0]

        if not cp_url:
            return None

        body_text = ""
        img_urls: List[str] = []
        if vc:
            body_text = vc.get_text("\n", strip=True)
            for img in vc.select("img"):
                iu = img.get("src")
                if iu and not iu.endswith(".svg"):
                    if iu.startswith("//"):
                        iu = "https:" + iu
                    if iu not in img_urls:
                        img_urls.append(iu)

        return {
            "coupang_url": cp_url,
            "extracted_title": subj.get_text(" ", strip=True) if subj else "",
            "body_text": body_text,
            "img_url": img_urls[0] if img_urls else None,
            "ocr_img_urls": img_urls[:2],
            "comment_texts": _collect_comment_texts(
                soup, ".comment_view .text_wrapper .text, .comment_element .text", limit=20, include_tail=8
            ),
        }
    except requests.Timeout as e:
        logger.warning(f"⏳ 루리웹 상세 타임아웃 ({url}): {e}")
        return {"transient_error": True, "error_reason": "timeout"}
    except requests.RequestException as e:
        logger.warning(f"⏳ 루리웹 상세 네트워크 일시 오류 ({url}): {e}")
        return {"transient_error": True, "error_reason": "request_error"}
    except Exception as e:
        logger.error(f"루리웹 상세 파싱 오류 ({url}): {e}")
        return None


# ==========================================
# 2. 뽐뿌 핫딜 수집기
# ==========================================
_LAST_PPOMPPU_ROUTE_IDS: Dict[str, List[str]] = {"pc": [], "mobile": [], "rss": []}


def _collect_ppomppu_mobile_and_rss(max_pages: int = 2) -> Tuple[List[Dict[str, Any]], bool, Any, List[str], List[str]]:
    """데스크톱 403/차단 또는 빈 응답 시 뽐뿌 모바일 게시판 및 공개 RSS 피드로 폴백 수집."""
    deals: List[Dict[str, Any]] = []
    mobile_ids: List[str] = []
    rss_ids: List[str] = []
    got_200 = False
    last_block_resp = None

    for page in range(1, max_pages + 1):
        m_url = f"https://m.ppomppu.co.kr/new/bbs_list.php?id=ppomppu&page={page}"
        try:
            r = _http_get(m_url, headers=HEADERS, timeout=7)
            if r.status_code != 200:
                if r.status_code in (403, 429):
                    last_block_resp = r
                    break
                continue
            got_200 = True
            ctype = str(r.headers.get("content-type") or "").lower()
            r.encoding = "utf-8" if "utf-8" in ctype else (r.apparent_encoding or "euc-kr")
            soup = BeautifulSoup(r.text, "html.parser")
            for a in soup.select("a[href*='bbs_view.php']"):
                href = str(a.get("href") or "")
                if "id=ppomppu" not in href:
                    continue
                if a.select_one("strike, del, span[style*='line-through']"):
                    continue
                m_no = re.search(r"no=(\d+)", href)
                if not m_no:
                    continue
                title = " ".join(a.get_text(" ", strip=True).split())
                if not title or is_closed_deal(title):
                    continue
                if "쿠팡" not in title and "coupang" not in title.lower():
                    continue
                post_no = m_no.group(1)
                deal_id = f"ppomppu_{post_no}"
                if deal_id not in mobile_ids:
                    mobile_ids.append(deal_id)
                full_url = f"https://www.ppomppu.co.kr/zboard/view.php?id=ppomppu&no={post_no}"
                if not any(d["id"] == deal_id for d in deals):
                    deals.append({
                        "id": deal_id,
                        "title": title,
                        "link": full_url,
                        "votes": 0,
                        "downvotes": 0,
                        "comments": 0,
                        "hits": 0,
                    })
            time.sleep(0.2)
        except Exception as e:
            logger.debug(f"뽐뿌 모바일 폴백 오류 ({m_url}): {e}")

    rss_url = "https://www.ppomppu.co.kr/rss.php?id=ppomppu"
    try:
        r_rss = _http_get(rss_url, headers=HEADERS, timeout=7)
        if r_rss.status_code == 200:
            got_200 = True
            import xml.etree.ElementTree as ET
            root = ET.fromstring(r_rss.text)
            for item in root.findall(".//item"):
                t_el = item.find("title")
                l_el = item.find("link")
                title = " ".join(str(t_el.text or "").split()) if t_el is not None else ""
                link_raw = str(l_el.text or "").strip() if l_el is not None else ""
                if not title or is_closed_deal(title):
                    continue
                if "쿠팡" not in title and "coupang" not in title.lower():
                    continue
                m_no = re.search(r"no=(\d+)", link_raw)
                if not m_no:
                    continue
                post_no = m_no.group(1)
                deal_id = f"ppomppu_{post_no}"
                if deal_id not in rss_ids:
                    rss_ids.append(deal_id)
                full_url = f"https://www.ppomppu.co.kr/zboard/view.php?id=ppomppu&no={post_no}"
                if not any(d["id"] == deal_id for d in deals):
                    deals.append({
                        "id": deal_id,
                        "title": title,
                        "link": full_url,
                        "votes": 0,
                        "downvotes": 0,
                        "comments": 0,
                        "hits": 0,
                    })
        elif r_rss.status_code in (403, 429):
            last_block_resp = r_rss
    except Exception as e:
        logger.debug(f"뽐뿌 RSS 폴백 오류: {e}")

    return deals, got_200, last_block_resp, mobile_ids, rss_ids


def collect_ppomppu_deals(max_pages: int = 4) -> List[Dict[str, Any]]:
    """뽐뿌 핫딜 게시판 일반 스캔 및 '쿠팡' 검색 결과 듀얼 수집 (+모바일·RSS 폴백)"""
    global _LAST_PPOMPPU_ROUTE_IDS
    _LAST_PPOMPPU_ROUTE_IDS = {"pc": [], "mobile": [], "rss": []}
    deals = []
    raw_post_cnt = 0
    pc_ids: List[str] = []
    import urllib.parse
    kw = urllib.parse.quote("쿠팡", encoding="euc-kr")
    urls = [
        f"https://www.ppomppu.co.kr/zboard/zboard.php?id=ppomppu&page={page}"
        for page in range(1, max_pages + 1)
    ]
    urls.append(
        f"https://www.ppomppu.co.kr/zboard/zboard.php?id=ppomppu&keyword={kw}&page=1"
    )

    desktop_got_200 = False
    desktop_blocked_resp = None
    for url in urls:
        try:
            r = _http_get(url, headers=HEADERS, timeout=6)
            if r.status_code != 200:
                if r.status_code in (403, 429):
                    desktop_blocked_resp = r
                    break
                continue
            desktop_got_200 = True
            r.encoding = "euc-kr"
            soup = BeautifulSoup(r.text, "html.parser")
            rows = soup.select("tr.baseList")
            if rows:
                raw_post_cnt += len(rows)
                for tr in rows:
                    a = tr.select_one("a.baseList-title")
                    if not a or not a.text.strip():
                        continue
                    href = a.get("href", "")
                    if "view.php?id=ppomppu&" not in href:
                        continue
                    if tr.select_one("span.baseList-end, img[src*='end'], strike, del, span[style*='line-through']") or a.select_one("strike, del, span[style*='line-through']"):
                        continue
                    title = " ".join(a.text.split())
                    if is_closed_deal(title):
                        continue
                    if "쿠팡" not in title and "coupang" not in title.lower():
                        continue
                    m = re.search(r"no=(\d+)", href)
                    if not m:
                        continue
                    deal_id = f"ppomppu_{m.group(1)}"
                    if deal_id not in pc_ids:
                        pc_ids.append(deal_id)
                    full_url = f"https://www.ppomppu.co.kr/zboard/view.php?id=ppomppu&no={m.group(1)}"

                    votes = 0
                    downvotes = 0
                    rec_el = tr.select_one("td.baseList-rec")
                    if rec_el:
                        rec_nums = re.findall(r"\d+", rec_el.get_text(" ", strip=True))
                        if len(rec_nums) >= 2:
                            votes = int(rec_nums[0])
                            downvotes = int(rec_nums[1])
                        elif len(rec_nums) == 1:
                            votes = int(rec_nums[0])
                    comments = 0
                    c_el = tr.select_one("span.baseList-c")
                    if c_el:
                        m_c = re.search(r"\d+", c_el.get_text(strip=True))
                        if m_c:
                            comments = int(m_c.group(0))

                    if not any(d["id"] == deal_id for d in deals):
                        deals.append({
                            "id": deal_id, "title": title, "link": full_url,
                            "votes": votes, "downvotes": downvotes, "comments": comments, "hits": 0,
                        })
            else:
                for a in soup.select("a"):
                    href = a.get("href", "")
                    if "view.php?id=ppomppu&" in href and a.text.strip():
                        if a.select_one("strike, del, span[style*='line-through']"):
                            continue
                        title = " ".join(a.text.split())
                        if is_closed_deal(title):
                            continue
                        if "쿠팡" in title or "coupang" in title.lower():
                            m = re.search(r"no=(\d+)", href)
                            if not m:
                                continue
                            deal_id = f"ppomppu_{m.group(1)}"
                            if deal_id not in pc_ids:
                                pc_ids.append(deal_id)
                            full_url = f"https://www.ppomppu.co.kr/zboard/view.php?id=ppomppu&no={m.group(1)}"
                            if not any(d["id"] == deal_id for d in deals):
                                deals.append({"id": deal_id, "title": title, "link": full_url, "votes": 0, "downvotes": 0, "comments": 0, "hits": 0})
            time.sleep(0.2)
        except Exception as e:
            logger.error(f"뽐뿌 수집 오류 ({url}): {e}")

    _LAST_PPOMPPU_ROUTE_IDS["pc"] = pc_ids
    if not desktop_got_200 or not deals:
        fb_deals, fb_ok, fb_block, mobile_ids, rss_ids = _collect_ppomppu_mobile_and_rss(max_pages=2)
        _LAST_PPOMPPU_ROUTE_IDS["mobile"] = mobile_ids
        _LAST_PPOMPPU_ROUTE_IDS["rss"] = rss_ids
        for fd in fb_deals:
            if not any(d["id"] == fd["id"] for d in deals):
                deals.append(fd)
        if not desktop_got_200 and not fb_ok and (desktop_blocked_resp is not None or fb_block is not None):
            _record_source_http_block("ppomppu", fb_block if fb_block is not None else desktop_blocked_resp)
    _LAST_COLLECTOR_RAW_POSTS["ppomppu"] = raw_post_cnt
    return deals


def _fetch_ppomppu_comments(
    post_no: str,
    referer_url: str,
    limit: int = 15,
) -> List[str]:
    """뽐뿌 게시글 AJAX(comment.php)에서 실제 댓글 텍스트 목록 추출 (실패 시 빈 목록 반환)"""
    if not post_no:
        return []
    try:
        res = _http_get(
            "https://www.ppomppu.co.kr/zboard/comment.php",
            params={
                "id": "ppomppu",
                "no": str(post_no),
                "c_page": 1,
                "comment_mode": "sort_desc",
                "cmd": "get_comment_json",
            },
            headers={**HEADERS, "Referer": referer_url},
            timeout=5,
        )
        if res.status_code != 200:
            return []
        data = res.json()
        rows = data.get("comments") or []
        out: List[str] = []
        seen_txt: Set[str] = set()
        for c in rows:
            if not isinstance(c, dict) or c.get("is_accuse"):
                continue
            raw_html = str(c.get("memo") or "").strip()
            if not raw_html:
                continue
            txt = BeautifulSoup(raw_html, "html.parser").get_text(" ", strip=True)
            txt = " ".join(txt.replace("\xa0", " ").split()).strip()
            if not txt or txt in seen_txt:
                continue
            seen_txt.add(txt)
            out.append(txt)
            if len(out) >= limit:
                break
        return out
    except Exception:
        return []


_PPOMPPU_PRODUCT_URL = re.compile(
    r"https?://(?:(?:(?:www|m)\.)?coupang\.com/(?:vp|vm)/products/\d+(?:\?[^\s\"'<>]*)?"
    r"|link\.coupang\.com/[\w/?=&%.-]+"
    r"|coupa\.ng/[\w-]+)"
)


def _decode_ppomppu_redirect(href: str) -> str:
    """s.ppomppu.co.kr 리다이렉트 URL의 base64 target 쿼리를 원본 상품 URL로 복원한다."""
    raw = str(href or "").strip()
    if not raw:
        return ""
    try:
        parsed = urlparse(raw)
    except ValueError:
        return raw
    if (parsed.hostname or "").lower() != "s.ppomppu.co.kr":
        return raw
    target = (parse_qs(parsed.query).get("target") or [""])[0].strip()
    if not target:
        return raw
    if target.startswith(("http://", "https://")):
        return target
    padded = target + "=" * (-len(target) % 4)
    for decoder in (base64.b64decode, base64.urlsafe_b64decode):
        try:
            decoded = decoder(padded.encode("ascii")).decode("utf-8", errors="ignore").strip()
        except Exception:
            continue
        if "%3A" in decoded or "%2F" in decoded:
            decoded = unquote(decoded).strip()
        if decoded.startswith(("http://", "https://")):
            return decoded
    return raw


def parse_ppomppu_detail(url: str) -> Optional[Dict[str, Any]]:
    try:
        time.sleep(0.25)
        m_no_url = re.search(r"no=(\d+)", url)
        is_mobile_fallback = False
        try:
            res = _http_get(url, headers=HEADERS, timeout=7)
        except requests.RequestException:
            if not m_no_url:
                raise
            m_view_url = f"https://m.ppomppu.co.kr/new/bbs_view.php?id=ppomppu&no={m_no_url.group(1)}"
            res = _http_get(m_view_url, headers=HEADERS, timeout=7)
            if res.status_code != 200:
                _record_source_http_block("ppomppu", res)
                return {"transient_error": True, "error_reason": f"http_{res.status_code}"}
            is_mobile_fallback = True
        if not is_mobile_fallback and res.status_code in (403, 429) and m_no_url:
            m_view_url = f"https://m.ppomppu.co.kr/new/bbs_view.php?id=ppomppu&no={m_no_url.group(1)}"
            m_res = _http_get(m_view_url, headers=HEADERS, timeout=7)
            if m_res.status_code == 200:
                res = m_res
                is_mobile_fallback = True
            else:
                _record_source_http_block("ppomppu", res)
                return {"transient_error": True, "error_reason": f"http_{res.status_code}"}
        elif res.status_code != 200:
            _record_source_http_block("ppomppu", res)
            if _is_transient_http_status(res.status_code):
                logger.warning(f"⏳ 뽐뿌 상세 일시 오류 (HTTP {res.status_code}): {url}")
                return {"transient_error": True, "error_reason": f"http_{res.status_code}"}
            return None
        ctype = str(res.headers.get("content-type") or "").lower()
        if "utf-8" in ctype:
            res.encoding = "utf-8"
        elif is_mobile_fallback:
            res.encoding = res.apparent_encoding or "euc-kr"
        else:
            res.encoding = "euc-kr"
        soup = BeautifulSoup(res.text, "html.parser")

        # 상단 제목 및 종료 배지/안내문구 종료 여부 확인
        if _is_ppomppu_soup_closed(soup):
            return None
        top_box = soup.select_one("#topTitle .topTitle-title h1") or soup.select_one("div.sub-top-text-box, div.info_bg, h4")
        if top_box and is_closed_deal(top_box.text[:200]):
            return None

        content_el = soup.select_one(".board-contents, .view_content") or soup.select_one("td.han, div.cont")
        # 게시글 구매란(PC topTitle-link / 모바일 div.link-box)을 우선하고 본문 링크·텍스트도 처리한다.
        # 댓글·배너에 붙은 별도 상품 URL을 해당 딜로 발송하지 않는다.
        purchase_link = soup.select_one(
            "#topTitle .topTitle-link, .sub-top-text-box .topTitle-link, div.link-box"
        )
        product_match = None
        for section in (purchase_link, content_el):
            if section is None:
                continue
            for a in section.select("a[href]"):
                raw_href = str(a.get("href") or "").strip()
                decoded_href = _decode_ppomppu_redirect(raw_href)
                product_match = (
                    _PPOMPPU_PRODUCT_URL.fullmatch(decoded_href)
                    or _PPOMPPU_PRODUCT_URL.fullmatch(raw_href)
                    or _PPOMPPU_PRODUCT_URL.search(a.get_text(" ", strip=True))
                )
                if product_match:
                    break
            product_match = product_match or _PPOMPPU_PRODUCT_URL.search(section.get_text(" ", strip=True))
            if product_match:
                break
        if not product_match:
            return None
        cp_url = product_match.group().rstrip(").,;'\"\\]>")

        if "link.coupang.com" in cp_url:
            clean_cp, _ = clean_coupang_url(cp_url)
            if "coupang.com" in clean_cp:
                cp_url = clean_cp

        body_text = ""
        if content_el:
            body_text = content_el.get_text("\n", strip=True)

        # 본문 첨부 캡처 이미지(가격표 포함) 우선 수집 + 썸네일 보조
        content_imgs: List[str] = []
        if content_el:
            for img in content_el.select("img"):
                src = img.get("src")
                if src and not src.endswith(".svg") and "icon" not in src.lower():
                    iu = ("https:" + src) if src.startswith("//") else src
                    if iu.startswith("http") and iu not in content_imgs:
                        content_imgs.append(iu)

        thumb_candidates = re.findall(
            r"https?://[^\s\"\'<>]*(?:coupangcdn|thumbnail)[^\s\"\'<>]*\.(?:jpg|jpeg|png|webp)",
            res.text,
        )
        photo_url = content_imgs[0] if content_imgs else (thumb_candidates[0] if thumb_candidates else None)

        m_no = re.search(r"no=(\d+)", url)
        cmt_cnt_m = re.search(r"var\s+G_CMT_CNT\s*=\s*(\d+)", res.text)
        has_cmts = True if (not cmt_cnt_m or int(cmt_cnt_m.group(1)) > 0) else False
        ppom_comments = (
            _fetch_ppomppu_comments(m_no.group(1), url, limit=15)
            if (m_no and has_cmts)
            else []
        )

        def _parse_int_el(el) -> int:
            if el is None:
                return 0
            m_i = re.search(r"-?\d+", el.get_text(" ", strip=True).replace(",", ""))
            return int(m_i.group(0)) if m_i else 0

        extracted_votes = _parse_int_el(soup.select_one("#vote_list_btn_txt"))
        extracted_downvotes = _parse_int_el(soup.select_one("#vote_anti_list_btn_txt"))
        extracted_comments = max(
            int(cmt_cnt_m.group(1)) if cmt_cnt_m else 0,
            len(ppom_comments),
        )

        return {
            "coupang_url": cp_url,
            "body_text": body_text,
            "img_url": photo_url,
            "ocr_img_urls": content_imgs[:2],
            "extracted_votes": extracted_votes,
            "extracted_downvotes": extracted_downvotes,
            "extracted_comments": extracted_comments,
            "comment_texts": ppom_comments,
        }
    except requests.Timeout as e:
        logger.warning(f"⏳ 뽐뿌 상세 타임아웃 ({url}): {e}")
        return {"transient_error": True, "error_reason": "timeout"}
    except requests.RequestException as e:
        logger.warning(f"⏳ 뽐뿌 상세 네트워크 일시 오류 ({url}): {e}")
        return {"transient_error": True, "error_reason": "request_error"}
    except Exception as e:
        logger.error(f"뽐뿌 상세 파싱 오류 ({url}): {e}")
        return None


# ==========================================
# 3. 아카라이브 핫딜 수집기 (메인 게시판 스토어 태그 + 검색 듀얼 수집)
# ==========================================
def collect_arcalive_deals() -> List[Dict[str, Any]]:
    """아카라이브 핫딜 채널 메인 게시판(쿠팡 스토어 태그) 및 검색 결과 듀얼 수집"""
    deals = []
    raw_post_cnt = 0
    import urllib.parse
    kw = urllib.parse.quote("쿠팡")

    # 1) 메인 게시판 1~4페이지 스캔 (제목에 '쿠팡' 없어도 스토어 태그가 쿠팡인 딜 전량 포착)
    blocked = False
    for page in (1, 2, 3, 4):
        url = f"https://arca.live/b/hotdeal?p={page}"
        try:
            r = _http_get(url, headers=HEADERS, timeout=8)
            if r.status_code != 200:
                _record_source_http_block("arca", r)
                if r.status_code in (403, 429):
                    blocked = True
                    break
                continue
            soup = BeautifulSoup(r.text, "html.parser")
            for row in soup.select("div.vrow.hybrid"):
                row_classes = row.get("class") or []
                if "notice" in row_classes or "deal-close" in row_classes or "close-deal" in row_classes:
                    continue
                raw_post_cnt += 1
                if row.select_one(".deal-close, .close-deal, .close, del, s"):
                    continue
                store_el = row.select_one(".deal-store")
                store_txt = store_el.get_text(strip=True) if store_el else ""
                a = row.select_one("a.title, a.hybrid-title")
                if not a:
                    continue
                raw_t = " ".join(a.get_text(" ", strip=True).split())
                if "쿠팡" not in store_txt and "쿠팡" not in raw_t and "coupang" not in raw_t.lower():
                    continue
                m = re.search(r"/b/hotdeal/(\d+)", a.get("href", ""))
                if not m:
                    continue

                comments = 0
                m_c = re.search(r"\[(\d+)\]\s*$", raw_t)
                if m_c:
                    comments = int(m_c.group(1))
                title = re.sub(r"\s*\[\d+\]$", "", raw_t).strip()
                if not title or is_closed_deal(title):
                    continue
                time_el = row.select_one("time")
                if time_el:
                    t_raw = str(time_el.get("datetime") or time_el.get_text(" ", strip=True))
                    if _is_post_fresh_within_hours(t_raw) is False:
                        continue

                votes = 0
                rate_el = row.select_one(".col-rate")
                if rate_el:
                    m_v = re.search(r"-?\d+", rate_el.get_text(strip=True))
                    if m_v:
                        votes = int(m_v.group(0))

                deal_id = f"arca_{m.group(1)}"
                full_url = f"https://arca.live/b/hotdeal/{m.group(1)}"
                if not any(d["id"] == deal_id for d in deals):
                    deals.append({
                        "id": deal_id, "title": title, "link": full_url,
                        "votes": votes, "downvotes": 0, "comments": comments, "hits": 0,
                    })
        except Exception as e:
            logger.error(f"아카라이브 메인 수집 오류 (p={page}): {e}")

    # 2) 키워드 검색 보조 수집
    if blocked:
        _LAST_COLLECTOR_RAW_POSTS["arca"] = raw_post_cnt
        return deals
    search_url = f"https://arca.live/b/hotdeal?target=all&keyword={kw}"
    try:
        r = _http_get(search_url, headers=HEADERS, timeout=8)
        if r.status_code != 200:
            _record_source_http_block("arca", r)
        elif r.status_code == 200:
            soup = BeautifulSoup(r.text, "html.parser")
            for a in soup.select("a.title, div.vrow-top a.hybrid-title, a.vrow"):
                if "notice" in (a.get("class") or []):
                    continue
                href = a.get("href", "")
                m = re.search(r"/b/hotdeal/(\d+)", href)
                if not m:
                    continue
                vrow_top = a.find_parent("div", class_="vrow-top")
                if a.select_one(".deal-close, .close-deal, del, s") or (
                    vrow_top is not None and vrow_top.select_one(".deal-close, .close-deal")
                ):
                    continue
                raw_t = " ".join(a.text.split())
                comments = 0
                m_c = re.search(r"\[(\d+)\]\s*$", raw_t)
                if m_c:
                    comments = int(m_c.group(1))
                title = re.sub(r"\s*\[\d+\]$", "", raw_t).strip()
                if not title or is_closed_deal(title):
                    continue
                vrow_p = a.find_parent("div", class_="vrow")
                time_el = a.select_one("time") or (vrow_p.select_one("time") if vrow_p else None)
                if time_el:
                    t_raw = str(time_el.get("datetime") or time_el.get_text(" ", strip=True))
                    if _is_post_fresh_within_hours(t_raw) is False:
                        continue
                deal_id = f"arca_{m.group(1)}"
                full_url = f"https://arca.live/b/hotdeal/{m.group(1)}"
                if not any(d["id"] == deal_id for d in deals):
                    deals.append({
                        "id": deal_id, "title": title, "link": full_url,
                        "votes": 0, "downvotes": 0, "comments": comments, "hits": 0,
                    })
    except Exception as e:
        logger.error(f"아카라이브 검색 수집 오류: {e}")

    _LAST_COLLECTOR_RAW_POSTS["arca"] = raw_post_cnt
    return deals


def parse_arcalive_detail(url: str) -> Optional[Dict[str, Any]]:
    """아카라이브 핫딜 본문 파싱 (종료 딜 필터링 + 전용 테이블 정밀 추출)"""
    try:
        res = _http_get(url, headers=HEADERS, timeout=8)
        if res.status_code != 200:
            _record_source_http_block("arca", res)
            if _is_transient_http_status(res.status_code):
                logger.warning(f"⏳ 아카라이브 상세 일시 오류 (HTTP {res.status_code}): {url}")
                return {"transient_error": True, "error_reason": f"http_{res.status_code}"}
            return None
        soup = BeautifulSoup(res.text, "html.parser")

        title_row = soup.select_one("div.title-row")
        if title_row:
            if title_row.select_one(".deal-close, .close-deal, del, s") or is_closed_deal(title_row.text):
                return None
        art_time = soup.select_one("div.article-info time, .info-row time, time[datetime]")
        if art_time:
            t_raw = str(art_time.get("datetime") or art_time.get_text(" ", strip=True))
            if _is_post_fresh_within_hours(t_raw) is False:
                return {"skip_reason": "expired"}

        cp_url = None
        extracted_title = ""
        extracted_price = 0
        extracted_shipping = ""

        for tr in soup.select("table.article-options tr, table.article-info tr"):
            th = tr.select_one("th, td:first-child")
            td = tr.select_one("td:last-child")
            if th and td:
                lbl = th.text.strip()
                val = td.text.strip()
                if "링크" in lbl:
                    a = td.select_one("a")
                    if a:
                        cp_url = (
                            _extract_coupang_url_from_href_or_text(str(a.get("href") or ""))
                            or _extract_coupang_url_from_href_or_text(a.get_text(" ", strip=True))
                        )
                elif "상품명" in lbl and val:
                    extracted_title = val
                elif "배송" in lbl and val:
                    extracted_shipping = val
                elif "가격" in lbl and val:
                    clean_val = _strip_shipping_and_threshold_phrases(val)
                    m = re.search(r"([\d,]+)\s*원?", clean_val)
                    if m:
                        p_val = int(m.group(1).replace(",", ""))
                        if p_val >= 1000:
                            extracted_price = p_val

        if is_closed_deal(extracted_title):
            return None

        if extracted_price == 0 and any(kw in extracted_title for kw in ["쿠폰 예고", "선착쿠폰", "이벤트", "출석체크"]):
            return None

        if not cp_url:
            for a in soup.select("table.article-info a, div.article-body a, a"):
                cand = (
                    _extract_coupang_url_from_href_or_text(str(a.get("href") or ""))
                    or _extract_coupang_url_from_href_or_text(a.get_text(" ", strip=True))
                )
                if cand:
                    cp_url = cand
                    break

        if not cp_url:
            all_cp = re.findall(
                r"https?://(?:(?:www\.|m\.)?coupang\.com/vp/products/\d+[^\s\"'<>]*|link\.coupang\.com/(?:a/[\w-]+|re/[^\s\"'<>]+)|coupa\.ng/[\w-]+)",
                res.text,
            )
            if all_cp:
                cp_url = all_cp[0]

        if not cp_url:
            return None

        img_urls: List[str] = []
        body_text = ""
        body_el = soup.select_one("div.article-body")
        if body_el:
            for img in body_el.select("img"):
                iu = img.get("src")
                if iu and not iu.endswith(".svg") and "twemoji" not in iu:
                    if iu.startswith("//"):
                        iu = "https:" + iu
                    if iu not in img_urls:
                        img_urls.append(iu)
            # 테이블 텍스트 중복 제거 후 순수 본문만 추출
            for tbl in body_el.select("table"):
                tbl.decompose()
            body_text = body_el.get_text("\n", strip=True)

        extracted_votes = 0
        vote_el = soup.select_one("#ratingUp, .rate-up, .vote-up .num")
        if vote_el:
            m_ev = re.search(r"-?\d+", vote_el.get_text(" ", strip=True))
            if m_ev:
                extracted_votes = int(m_ev.group(0))

        return {
            "coupang_url": cp_url,
            "body_text": body_text,
            "img_url": img_urls[0] if img_urls else None,
            "ocr_img_urls": img_urls[:2],
            "extracted_title": extracted_title,
            "extracted_price": extracted_price,
            "extracted_shipping": extracted_shipping,
            "extracted_votes": extracted_votes,
            "comment_texts": _collect_comment_texts(
                soup, ".comment-item .message .text", limit=20, include_tail=8
            ),
        }
    except requests.Timeout as e:
        logger.warning(f"⏳ 아카라이브 상세 타임아웃 ({url}): {e}")
        return {"transient_error": True, "error_reason": "timeout"}
    except requests.RequestException as e:
        logger.warning(f"⏳ 아카라이브 상세 네트워크 일시 오류 ({url}): {e}")
        return {"transient_error": True, "error_reason": "request_error"}
    except Exception as e:
        logger.error(f"아카라이브 상세 파싱 오류 ({url}): {e}")
        return None


# ==========================================
# 3-B. 딜바다 국내핫딜 수집기 및 출처 쿨다운 헬퍼
# ==========================================
def get_price_db() -> PriceHistoryDB:
    """현재 설정된 PRICE_DB_FILE 경로에 대한 SQLite DB 인스턴스 반환"""
    db_path = os.path.abspath(PRICE_DB_FILE)
    db = _PRICE_DB_CACHE.get(db_path)
    if db is None:
        db = PriceHistoryDB(db_path)
        _PRICE_DB_CACHE[db_path] = db
    return db


def _resolve_sub_id(source_name: str = "", track: str = "A") -> str:
    return str(os.getenv("COUPANG_SUB_ID", "") or "").strip()


def _use_click_tracker_redirect() -> bool:
    return os.getenv("USE_CLICK_TRACKER_REDIRECT", "0").strip().lower() in ("1", "true", "yes")


def _parse_retry_after_minutes(res: Any, default_minutes: int = SOURCE_429_DEFAULT_COOLDOWN_MINUTES) -> int:
    try:
        raw = str((getattr(res, "headers", None) or {}).get("Retry-After") or "").strip()
        if raw.isdigit():
            secs = max(60, int(raw))
            return max(1, (secs + 59) // 60)
    except Exception:
        pass
    return default_minutes


_PERSISTENT_HTTP_COOLDOWN_SOURCES = {"fmkorea", "etoland", "dogdrip", "coolenjoy", "jirum", "dealbago", "dealbago_comm", "whatdeal", "ohmyget", "ohmyget_rss", "hotdealmoeum", "geniealert", "city", "enuri", "dealspot", "lowchart"}
_CI_SINGLE_RUN_403_SOURCES = {"dealbago", "lowchart"}
_PUBLIC_COUPANG_PRODUCT_LINK = re.compile(
    r"https?://(?:(?:(?:www|m)\.)?coupang\.com/(?:vp|vm)/products/\d+(?:[?#][^\s\"'<>]*)?|link\.coupang\.com/(?:a/[\w-]+|re/[^\s\"'<>]+)|coupa\.ng/[\w-]+)"
)


def _list_failure_reason(error: Exception) -> str:
    if isinstance(error, requests.Timeout):
        return "list_timeout"
    if isinstance(error, requests.HTTPError) and error.response is not None:
        return f"list_http_{error.response.status_code}"
    if isinstance(error, requests.ConnectionError):
        return "list_connection_error"
    if isinstance(error, ValueError):
        return "list_format_error"
    return "list_error"


def _is_source_blocked_this_run(source_name: str, price_db: PriceHistoryDB) -> Optional[Dict[str, Any]]:
    """현재 실행 회차 차단 또는 유효한 출처 쿨다운 조회 (CI 환경의 이전 403/429 쿨다운은 자동 해제)."""
    if source_name in _RUN_BLOCKED_SOURCES:
        return {"status_code": 403, "reason": "run_block"}
    if price_db is None:
        return None
    cd = price_db.get_source_cooldown(source_name)
    if cd and os.getenv("GITHUB_ACTIONS"):
        st_code = int(cd.get("status_code", 0) or 0)
        auto_clear = (
            (source_name not in _PERSISTENT_HTTP_COOLDOWN_SOURCES and st_code in (403, 429))
            or (source_name in _CI_SINGLE_RUN_403_SOURCES and st_code == 403)
        )
        if auto_clear:
            price_db.clear_source_cooldown(source_name)
            logger.info(f"🔓 [{source_name}] 이전 임시 IP HTTP {st_code} 쿨다운 자동 해제")
            return None
    return cd


def _is_http_block_cooldown(cd: Optional[Dict[str, Any]]) -> bool:
    """실제 HTTP 차단(403/429/430/run_block) 여부만 반환한다. 빈결과 자동 일시정지(HTTP 0)는 차단으로 보지 않는다."""
    if not cd or not isinstance(cd, dict):
        return False
    reason = str(cd.get("reason") or "").strip().lower()
    st_code = int(cd.get("status_code", 0) or 0)
    if reason == "auto_pause_empty_or_stale" or (st_code == 0 and reason != "run_block"):
        return False
    return True


def _compute_403_cooldown_minutes(source_name: str, blocked_minutes: int = 0) -> int:
    """고정 IP의 지속적 403 차단 시 쿨다운을 단계적으로 늘려 IP 자연 회복을 유도한다."""
    base = int(SOURCE_403_COOLDOWN_OVERRIDES.get(source_name, SOURCE_403_COOLDOWN_MINUTES))
    b_mins = max(0, int(blocked_minutes or 0))
    if b_mins >= 1080:
        return max(base, SOURCE_403_ESCALATION_STEP2_MINUTES)
    if b_mins >= 300:
        return max(base, SOURCE_403_ESCALATION_STEP1_MINUTES)
    return base


def _record_source_http_block(source_name: str, res: Any) -> None:
    status = int(getattr(res, "status_code", 0) or 0)
    if status not in (403, 429) and not (source_name == "fmkorea" and status == 430):
        return
    _RUN_BLOCKED_SOURCES.add(source_name)
    blk_st = get_price_db().record_source_poll_result(
        source_name, ok=False, blocked=True, status_code=status
    )
    b_mins = int((blk_st or {}).get("blocked_minutes") or 0)
    dur_note = f" (차단 지속 약 {b_mins}분)" if b_mins > 0 else ""
    if os.getenv("GITHUB_ACTIONS"):
        single_run_only = (
            source_name not in _PERSISTENT_HTTP_COOLDOWN_SOURCES
            or (source_name in _CI_SINGLE_RUN_403_SOURCES and status == 403)
        )
        if single_run_only:
            logger.warning(f"🛑 [{source_name}] HTTP {status} 감지(임시 CI IP) — 금회만 중단, 다음 회차 새 IP에서 재시도{dur_note}")
            return
    if status == 429:
        default_429 = SOURCE_429_COOLDOWN_OVERRIDES.get(source_name, SOURCE_429_DEFAULT_COOLDOWN_MINUTES)
        mins = _parse_retry_after_minutes(res, default_minutes=default_429)
        get_price_db().set_source_cooldown(source_name, 429, mins, reason="http_429")
        logger.warning(f"⏸️ [{source_name}] HTTP 429 수신 — {mins}분 쿨다운 설정{dur_note}")
    else:
        mins_403 = _compute_403_cooldown_minutes(source_name, b_mins)
        get_price_db().set_source_cooldown(source_name, status, mins_403, reason=f"http_{status}")
        logger.warning(f"🛑 [{source_name}] HTTP {status} 차단 감지 — {mins_403}분 쿨다운 설정{dur_note}")


def _extract_coupang_url_from_href_or_text(raw: str) -> Optional[str]:
    s = (raw or "").strip()
    if not s:
        return None
    if "unsafelink.com/" in s:
        s = s.split("unsafelink.com/")[-1]
        if s.lower().startswith(("http%3a", "https%3a")):
            s = unquote(s)
    if "ppomppu.co.kr" in s.lower() and "target=" in s:
        s = _decode_ppomppu_redirect(s)
    low = s.lower()
    if ("coupang.com" in low or "coupa.ng/" in low) and not ("tu=" in low and "linkprice" in low):
        m = re.search(
            r"https?://(?:(?:www\.|m\.|link\.)?coupang\.com[^\s\"'<>]*|coupa\.ng/[\w-]+)",
            s,
            re.IGNORECASE,
        )
        if m:
            return m.group(0)
    try:
        qs = parse_qs(urlparse(s).query or "")
        for key in ("tu", "url", "target", "linkp"):
            for val in qs.get(key, []):
                decoded = unquote(val)
                if "coupang.com" in decoded.lower() or "coupa.ng/" in decoded.lower():
                    return decoded
    except Exception:
        pass
    return None


_DISCOVERY_ALLOWED_HOSTS = {
    "jirum-alarm.com": "jirum",
    "dealbago.com": "dealbago",
    "whatdeal.kr": "whatdeal",
    "ohmyget.com": "ohmyget",
    "hotdealmoeum.com": "hotdealmoeum",
    "www.hotdealmoeum.com": "hotdealmoeum",
    "geniealert.co.kr": "geniealert",
    "www.geniealert.co.kr": "geniealert",
    "etoland.co.kr": "etoland",
    "www.etoland.co.kr": "etoland",
    "m.etoland.co.kr": "etoland",
    "dogdrip.net": "dogdrip",
    "www.dogdrip.net": "dogdrip",
    "bbasak.com": "bbasak",
    "www.bbasak.com": "bbasak",
    "city.kr": "city",
    "www.city.kr": "city",
    "eomisae.co.kr": "eomisae",
    "www.eomisae.co.kr": "eomisae",
    "arca.live": "arca",
    "ppomppu.co.kr": "ppomppu",
    "www.ppomppu.co.kr": "ppomppu",
    "m.ppomppu.co.kr": "ppomppu",
    "bbs.ruliweb.com": "ruliweb",
    "m.ruliweb.com": "ruliweb",
    "dealbada.com": "dealbada",
    "www.dealbada.com": "dealbada",
    "clien.net": "clien",
    "www.clien.net": "clien",
    "m.clien.net": "clien",
    "coolenjoy.net": "coolenjoy",
    "www.coolenjoy.net": "coolenjoy",
    "quasarzone.com": "quasarzone",
    "www.quasarzone.com": "quasarzone",
    "theqoo.net": "theqoo",
    "www.theqoo.net": "theqoo",
    "inven.co.kr": "inven",
    "www.inven.co.kr": "inven",
    "m.inven.co.kr": "inven",
    "bobaedream.co.kr": "bobaedream",
    "www.bobaedream.co.kr": "bobaedream",
    "m.bobaedream.co.kr": "bobaedream",
    "cafe.naver.com": "momibebe",
    "cafe.daum.net": "dotax",
    "m.cafe.daum.net": "dotax",
    "dpg.danawa.com": "danawa",
    "danawa.com": "danawa",
    "fmkorea.com": "fmkorea",
    "www.fmkorea.com": "fmkorea",
    "m.fmkorea.com": "fmkorea",
    "price.enuri.com": "enuri",
    "deal.korea-inc.com": "dealspot",
    "www.lowchart.com": "lowchart",
}


def _pace_host_request(site: str, *, force: bool = False, now_fn=None, sleep_fn=None) -> float:
    """로컬 고정 IP 환경에서 동일 호스트 연속 요청 사이에 랜덤 간격을 둔다."""
    if not force and (
        os.getenv("GITHUB_ACTIONS")
        or requests.get is not _ORIG_REQUESTS_GET
        or _http_get is not _ORIG_HTTP_GET
        or os.getenv("DISABLE_HOST_PACING") == "1"
    ):
        return 0.0
    lo, hi = _HOST_PACING_SECONDS.get(site, (0.0, 0.0))
    if hi <= 0:
        return 0.0
    clock = now_fn or time.monotonic
    sleeper = sleep_fn or time.sleep
    now_val = float(clock())
    prev = _LAST_HOST_REQUEST_TS.get(site)
    target_gap = random.uniform(lo, hi)
    if prev is not None:
        wait = target_gap - (now_val - prev)
        if wait > 0.01:
            sleeper(wait)
            _LAST_HOST_REQUEST_TS[site] = float(clock())
            return wait
    _LAST_HOST_REQUEST_TS[site] = now_val
    return 0.0


def _fetch_discovery_page(url: str) -> bytes:
    host = (urlparse(url).hostname or "").lower()
    site = _DISCOVERY_ALLOWED_HOSTS.get(host)
    if not site:
        raise ValueError(f"허용되지 않은 탐색 호스트: {host}")
    if _is_http_block_cooldown(_is_source_blocked_this_run(site, get_price_db())):
        raise requests.RequestException("출처 쿨다운 중")
    _pace_host_request(site)
    response = _http_get(url, headers=HEADERS, timeout=7)
    if not getattr(response, "from_cache", False):
        _RUN_HOST_REQUEST_COUNTS[site] = _RUN_HOST_REQUEST_COUNTS.get(site, 0) + 1
    if response.status_code != 200:
        _record_source_http_block(site, response)
        response.raise_for_status()
    return response.content


_TOSS_ALLOWED_HOSTS = {
    "jirum-alarm.com": "jirum",
    "ohmyget.com": "ohmyget",
    "hotdealmoeum.com": "hotdealmoeum",
    "www.hotdealmoeum.com": "hotdealmoeum",
    "whatdeal.kr": "whatdeal",
    "dealbago.com": "dealbago",
    "eomisae.co.kr": "eomisae",
    "www.eomisae.co.kr": "eomisae",
    "www.ppomppu.co.kr": "ppomppu",
    "ppomppu.co.kr": "ppomppu",
    "m.ppomppu.co.kr": "ppomppu",
    "arca.live": "arca",
    "bbs.ruliweb.com": "ruliweb",
    "m.ruliweb.com": "ruliweb",
    "www.clien.net": "clien",
    "clien.net": "clien",
    "m.clien.net": "clien",
    "www.dealbada.com": "dealbada",
    "dealbada.com": "dealbada",
    "etoland.co.kr": "etoland",
    "www.etoland.co.kr": "etoland",
    "m.etoland.co.kr": "etoland",
    "dogdrip.net": "dogdrip",
    "www.dogdrip.net": "dogdrip",
    "bbasak.com": "bbasak",
    "www.bbasak.com": "bbasak",
    "city.kr": "city",
    "www.city.kr": "city",
    "coolenjoy.net": "coolenjoy",
    "www.coolenjoy.net": "coolenjoy",
    "quasarzone.com": "quasarzone",
    "www.quasarzone.com": "quasarzone",
    "theqoo.net": "theqoo",
    "www.theqoo.net": "theqoo",
    "inven.co.kr": "inven",
    "www.inven.co.kr": "inven",
    "m.inven.co.kr": "inven",
    "bobaedream.co.kr": "bobaedream",
    "www.bobaedream.co.kr": "bobaedream",
    "m.bobaedream.co.kr": "bobaedream",
    "cafe.naver.com": "momibebe",
    "cafe.daum.net": "dotax",
    "m.cafe.daum.net": "dotax",
    "dpg.danawa.com": "danawa",
    "danawa.com": "danawa",
}


def _local_comparison_baseline_lookup(price_db: Optional[PriceHistoryDB]):
    """외부 시세 오라클 전멸 시 로컬 comparison_prices(>=3일)만 Tier-4 폴백으로 반환(배송비 추정 금지)."""
    if price_db is None:
        return None

    def _lookup(pid: str, iid: str, vid: str, price: int, now: Any = None) -> Optional[Dict[str, Any]]:
        _ = price
        pid_s = str(pid or "").strip()
        iid_s = str(iid or "").strip()
        vid_s = str(vid or "").strip()
        if not pid_s.isdigit():
            return None
        keys = []
        if vid_s.isdigit():
            keys.append(f"pid:{pid_s}:vid:{vid_s}")
        if iid_s.isdigit():
            keys.append(f"pid:{pid_s}:iid:{iid_s}")
        for opt_k in keys:
            try:
                st = price_db.get_prior_price_stats(
                    opt_k, shipping_type=("free", "wow_free"), days=30, now=now
                )
            except Exception:
                st = None
            if not st:
                continue
            d_days = int(st.get("distinct_days", 0) or 0)
            s_cnt = int(st.get("sample_count", 0) or 0)
            med_p = int(st.get("median_price", 0) or 0)
            min_p = int(st.get("min_price", 0) or 0)
            med_lbl = format_observed_median_label(d_days, s_cnt)
            if d_days >= 7 and s_cnt >= 10 and med_lbl and med_p >= 1000:
                return {
                    "comparison_price": med_p,
                    "observed_min": min_p or med_p,
                    "observed_days": d_days,
                    "sample_count": s_cnt,
                    "comparison_label": med_lbl,
                    "baseline_source": "local_db",
                    "shipping_unconfirmed": True,
                    "extracted_shipping": "",
                }
        return None

    return _lookup


def _oracle_skip_flags(price_db: Optional[PriceHistoryDB]) -> Dict[str, Any]:
    db = price_db if price_db is not None else get_price_db()
    local_lowchart_capped = (
        (not os.getenv("GITHUB_ACTIONS"))
        and (_RUN_HOST_REQUEST_COUNTS.get("lowchart", 0) >= _LOCAL_LOWCHART_MAX_CALLS_PER_RUN)
    )
    return {
        "skip_lowchart": bool(_is_http_block_cooldown(_is_source_blocked_this_run("lowchart", db)) or local_lowchart_capped),
        "skip_geniealert": _is_http_block_cooldown(_is_source_blocked_this_run("geniealert", db)),
        "skip_dealbago": _is_http_block_cooldown(_is_source_blocked_this_run("dealbago", db)),
        "local_baseline_lookup": _local_comparison_baseline_lookup(db),
    }


def _fetch_toss_page(url: str) -> bytes:
    """토스 13개 수집 경로 전용 HTTP 페처(호스트 화이트리스트 + 출처 쿨다운 연동)."""
    host = (urlparse(url).hostname or "").lower()
    site = _TOSS_ALLOWED_HOSTS.get(host)
    if not site:
        raise ValueError(f"허용되지 않은 토스 수집 호스트: {host}")
    if _is_http_block_cooldown(_is_source_blocked_this_run(site, get_price_db())):
        raise requests.RequestException("출처 쿨다운 중")
    _pace_host_request(site)
    response = _http_get(url, headers=HEADERS, timeout=7)
    if response.status_code != 200:
        _record_source_http_block(site, response)
        response.raise_for_status()
    return response.content


def parse_discovery_detail(url: str, *, live_price_search=None, pre_search_filter=None):
    return deal_discovery.parse_candidate(
        url,
        _fetch_discovery_page,
        clean_coupang_url,
        allow_coupon_rescue=False,
        live_price_search=live_price_search,
        pre_search_filter=pre_search_filter,
        **_oracle_skip_flags(get_price_db()),
    )


def collect_fmkorea_deals() -> List[Dict[str, Any]]:
    """최신 목록에서 쇼핑몰이 쿠팡으로 표시된 글만 읽는다."""
    res = _http_get("https://www.fmkorea.com/hotdeal", headers=HEADERS, timeout=8)
    if res.status_code != 200:
        _record_source_http_block("fmkorea", res)
        res.raise_for_status()
    soup = BeautifulSoup(res.content, "html.parser")
    if not soup.select_one("li.li .hotdeal_info"):
        raise ValueError("에펨코리아 핫딜 목록 형식을 확인할 수 없음")
    deals = []
    for row in soup.select("li.li"):
        shop = row.select_one(".hotdeal_info span:first-child a")
        anchor = row.select_one("h3.title a")
        if not shop or not anchor or not shop.get_text(strip=True).startswith("쿠팡"):
            continue
        path = str(anchor.get("href") or "")
        if not re.fullmatch(r"/\d+", path) or row.select_one(
            "h3 del,h3 s,h3 strike,.hotdeal_end"
        ):
            continue
        title = (anchor.select_one(".ellipsis-target") or anchor).get_text(
            " ", strip=True
        )
        if is_closed_deal(title):
            continue
        votes = row.select_one(".pc_voted_count .count")
        vote_text = votes.get_text(strip=True) if votes else ""
        reply = re.search(r"\[(\d+)\]\s*$", anchor.get_text(" ", strip=True))
        deals.append(
            {
                "id": "fmkorea_" + path[1:],
                "title": title,
                "link": "https://www.fmkorea.com" + path,
                "votes": int(vote_text) if vote_text.isdigit() else 0,
                "hits": 0,
                "comments": int(reply[1]) if reply else 0,
                "downvotes": 0,
            }
        )
    return deals


def collect_coolenjoy_deals() -> List[Dict[str, Any]]:
    res = _http_get("https://coolenjoy.net/bbs/jirum", headers=HEADERS, timeout=8)
    if res.status_code != 200:
        _record_source_http_block("coolenjoy", res)
        res.raise_for_status()
    deals = {}
    anchors = BeautifulSoup(res.content, "html.parser").select("a.na-subject[href]")
    if not anchors:
        raise ValueError("쿨엔조이 지름게시판 목록 형식을 확인할 수 없음")
    _LAST_COLLECTOR_RAW_POSTS["coolenjoy"] = len(anchors)
    for anchor in anchors:
        clean_link = str(anchor["href"] or "").split("?", 1)[0]
        match = re.fullmatch(r"https://coolenjoy\.net/bbs/jirum/(\d+)", clean_link)
        title = anchor.get_text(" ", strip=True)
        if match and "쿠팡" in title and not re.search(r"쿠팡\s*(?:플레이|이츠)", title) and not is_closed_deal(title):
            deal_id = "coolenjoy_" + match[1]
            deals[deal_id] = {
                "id": deal_id,
                "title": title,
                "link": clean_link,
                "votes": 0,
                "comments": 0,
                "hits": 0,
                "downvotes": 0,
            }
    return list(deals.values())


def parse_coolenjoy_detail(url: str) -> Optional[Dict[str, Any]]:
    res = _http_get(url, headers=HEADERS, timeout=8)
    if res.status_code in (404, 410):
        return None
    if res.status_code != 200:
        _record_source_http_block("coolenjoy", res)
        return {"transient_error": True, "error_reason": f"http_{res.status_code}"}
    soup = BeautifulSoup(res.content, "html.parser")
    heading, article, stamp = (
        soup.select_one(s)
        for s in ("#bo_v_title", "#bo_v_con", "#bo_v_info time[datetime]")
    )
    if not heading or not article or not stamp:
        return {"transient_error": True, "error_reason": "unrecognized_detail"}
    try:
        published = datetime.fromisoformat(stamp["datetime"])
        published = (
            published.astimezone(KST)
            if published.tzinfo
            else published.replace(tzinfo=KST)
        )
    except ValueError:
        return {"transient_error": True, "error_reason": "unknown_date"}
    title = heading.get_text(" ", strip=True).split("|", 1)[-1].strip()
    if is_closed_deal(title):
        return {"skip_reason": "sold_out"}
    if datetime.now(KST) - published > timedelta(hours=24):
        return {"skip_reason": "expired"}
    cp_url: Optional[str] = None
    for anchor in article.select("a[href]"):
        href = anchor["href"]
        parsed = urlparse(href)
        if parsed.hostname == "coolenjoy.net" and parsed.path == "/bbs/link2.php":
            href = parse_qs(parsed.query).get("linkp", [""])[0]
        if _PUBLIC_COUPANG_PRODUCT_LINK.fullmatch(href):
            cp_url = href
            break
    if not cp_url:
        cp_url = _extract_coupang_url_from_href_or_text(article.get_text("\n", strip=True))
    if cp_url:
        clean, pid = clean_coupang_url(cp_url)
        if not pid:
            return {"transient_error": True, "error_reason": "unresolved_product"}
        images = [img["src"] for img in article.select("img[src^='https://']")][:2]
        return {
            "coupang_url": clean,
            "extracted_title": title,
            "body_text": article.get_text("\n", strip=True),
            "img_url": images[0] if images else None,
            "ocr_img_urls": images,
            "comment_texts": [],
        }
    return None


def parse_fmkorea_detail(url: str) -> Optional[Dict[str, Any]]:
    res = _http_get(url, headers=HEADERS, timeout=8)
    if res.status_code in (404, 410):
        return None
    if res.status_code != 200:
        _record_source_http_block("fmkorea", res)
        return {"transient_error": True, "error_reason": f"http_{res.status_code}"}
    if "에펨코리아 보안 시스템" in getattr(res, "text", ""):
        class _Blocked430:
            status_code = 430
            headers = {}
            text = ""
        _record_source_http_block("fmkorea", _Blocked430())
        return {"transient_error": True, "error_reason": "http_430"}
    soup = BeautifulSoup(res.content, "html.parser")
    header = soup.select_one(".rd_hd")
    fields = {}
    for tr in soup.select("table.board tr"):
        th, td = tr.find("th"), tr.find("td")
        if th and td:
            fields[th.get_text(strip=True)] = td
    if not header or not all(
        key in fields for key in ("쇼핑몰", "상품명", "링크", "가격")
    ):
        return {"transient_error": True, "error_reason": "unrecognized_detail"}
    shop = fields["쇼핑몰"].get_text(strip=True)
    if not shop.startswith("쿠팡"):
        return None
    heading = header.select_one("h1")
    if heading and (
        is_closed_deal(heading.get_text(" ", strip=True))
        or heading.select_one("del,s,strike")
    ):
        return None
    stamp = header.select_one(".date")
    try:
        published = datetime.strptime(
            stamp.get_text(strip=True) if stamp else "", "%Y.%m.%d %H:%M"
        ).replace(tzinfo=KST)
    except ValueError:
        return {"transient_error": True, "error_reason": "unknown_date"}
    if datetime.now(KST) - published > timedelta(hours=24):
        return {"skip_reason": "expired"}
    anchor = fields["링크"].select_one("a[href]")
    link = str(anchor.get("href", "")) if anchor else ""
    if not _PUBLIC_COUPANG_PRODUCT_LINK.fullmatch(link):
        return None
    clean_url, pid = clean_coupang_url(link)
    if not pid:
        return {"transient_error": True, "error_reason": "unresolved_product"}
    price = re.fullmatch(r"([\d,]+)\s*원", fields["가격"].get_text(strip=True))
    if not price:
        return None
    body = soup.select_one(".rd_body .xe_content")
    images = []
    if body:
        for img in body.select("img"):
            src = str(img.get("data-original") or img.get("src") or "")
            if src.startswith("//"):
                src = "https:" + src
            if (
                src.startswith("https://")
                and "transparent.gif" not in src
                and src not in images
            ):
                images.append(src)
    title = fields["상품명"].get_text(" ", strip=True)
    if "와우" in shop and "와우" not in title:
        title = f"{title} (와우 회원가)"
    return {
        "coupang_url": clean_url,
        "extracted_title": title,
        "extracted_price": int(price[1].replace(",", "")),
        "extracted_shipping": fields["배송"].get_text(" ", strip=True)
        if "배송" in fields
        else "",
        "body_text": body.get_text("\n", strip=True) if body else "",
        "img_url": images[0] if images else None,
        "ocr_img_urls": images[:2],
        "comment_texts": [],
    }


_ETOLAND_WR_ID_RE = re.compile(r"-(\d+)$")
_ETOLAND_ROUNDUP_RE = re.compile(r"BEST\s*\d+|핫딜\s*모음|베스트\s*\d+", re.IGNORECASE)
_ETOLAND_SHIP_RE = re.compile(
    r"(로켓와우\s*무료배송|로켓프레시\s*무료|로켓배송|무료배송|무배|와우\s*무료|배송비\s*포함|착불|유료배송|배송비\s*[\d,]+\s*원)"
)


def _extract_row_price_and_shipping(text: str) -> Tuple[int, str]:
    """게시판 제목·요약 텍스트에서 가격(원)과 배송 표기를 보수적으로 추출한다."""
    s = str(text or "")
    m_p = re.search(r"([\d,]{3,9})\s*원", s)
    price_v = 0
    if m_p:
        try:
            cand = int(m_p.group(1).replace(",", ""))
            if cand >= 1000:
                price_v = cand
        except ValueError:
            price_v = 0
    m_s = _ETOLAND_SHIP_RE.search(s)
    ship_s = m_s.group(1).strip() if m_s else ""
    return price_v, ship_s


def collect_etoland_deals() -> List[Dict[str, Any]]:
    """이토랜드 핫딜 목록(/b/hotdeal/list)에서 쿠팡 단건 게시글을 전체 슬러그 그대로 수집한다."""
    list_url = "https://www.etoland.co.kr/b/hotdeal/list"
    res = _http_get(list_url, headers=HEADERS, timeout=8)
    if res.status_code != 200:
        _record_source_http_block("etoland", res)
        res.raise_for_status()
    soup = BeautifulSoup(res.content, "html.parser")
    deals: List[Dict[str, Any]] = []
    seen_ids: Set[str] = set()
    etoland_anchors = soup.select("a[href^='/b/hotdeal/view/']")
    _LAST_COLLECTOR_RAW_POSTS["etoland"] = len(etoland_anchors)
    for a in etoland_anchors:
        raw_href = str(a.get("href") or "").strip().split("?", 1)[0]
        if not raw_href.startswith("/b/hotdeal/view/"):
            continue
        # 이토랜드는 축약 슬러그 요청 시 HTTP 500을 반환하므로 전체 슬러그 URL을 보존한다.
        full_url = urljoin(list_url, raw_href)
        m_id = _ETOLAND_WR_ID_RE.search(unquote(raw_href))
        wr_id = m_id.group(1) if m_id else hashlib.sha1(raw_href.encode("utf-8")).hexdigest()[:12]
        deal_id = f"etoland_{wr_id}"
        if deal_id in seen_ids:
            continue
        raw_title = " ".join(a.get_text(" ", strip=True).split())
        row_node = a
        for _ in range(4):
            parent = row_node.parent
            if not parent:
                break
            unique_views = {
                str(pa.get("href") or "").split("?", 1)[0]
                for pa in parent.select("a[href^='/b/hotdeal/view/']")
            }
            if len(unique_views) > 1:
                break
            row_node = parent
        row_txt = " ".join(row_node.get_text(" ", strip=True).split())
        scope_txt = f"{raw_title} {row_txt}"
        if "쿠팡" not in scope_txt or "쿠팡이츠" in scope_txt:
            continue
        if _ETOLAND_ROUNDUP_RE.search(raw_title) or is_closed_deal(raw_title):
            continue
        title = re.sub(
            r"\s*(?:[\d,]{3,9}\s*원\s*[·|].*|·\s*·\s*무료배송.*|\|\s*\d+\s*(?:분|시간|일)\s*전.*)$",
            "",
            raw_title,
        ).strip()
        title = re.sub(r"\s+[\d,]{3,9}\s*원(?:\s*[·/]\s*.*)?$", "", title).strip()
        title = re.sub(r"\s*\(\s*\d+\s*\)\s*$", "", title).strip()
        title = re.sub(r"\s*\(\s*\d*\s*$", "", title).strip()
        if not title:
            continue
        comments = 0
        m_cmt = re.search(r"\(\s*(\d+)\s*\)\s*$", raw_title)
        if m_cmt:
            comments = int(m_cmt.group(1))
        votes = 0
        m_vv = re.search(r"(\d+)\s*\|\s*(\d+)", row_txt)
        if m_vv:
            votes = int(m_vv.group(1))
        seen_ids.add(deal_id)
        deals.append({
            "id": deal_id,
            "wr_id": wr_id,
            "title": title,
            "link": full_url,
            "votes": votes,
            "downvotes": 0,
            "comments": comments,
            "hits": int(m_vv.group(2)) if m_vv else 0,
        })
    return deals


def parse_etoland_detail(url: str) -> Optional[Dict[str, Any]]:
    """이토랜드 상세 본문(wrId 일치 링크 행 또는 단일 본문 컨테이너)에서만 쿠팡 링크를 추출한다."""
    try:
        res = _http_get(url, headers=HEADERS, timeout=8)
        if res.status_code in (404, 410):
            return None
        if res.status_code != 200:
            _record_source_http_block("etoland", res)
            if _is_transient_http_status(res.status_code):
                return {"transient_error": True, "error_reason": f"http_{res.status_code}"}
            return None
        soup = BeautifulSoup(res.content, "html.parser")
        path_tail = unquote(urlparse(url).path.rstrip("/"))
        m_wr = _ETOLAND_WR_ID_RE.search(path_tail)
        wr_id = m_wr.group(1) if m_wr else ""

        heading = soup.select_one("main h1, h1")
        extracted_title = " ".join(heading.get_text(" ", strip=True).split()) if heading else ""
        if heading and (heading.select_one("del, s, strike") or is_closed_deal(extracted_title)):
            return None
        if _ETOLAND_ROUNDUP_RE.search(extracted_title):
            return None

        # 사이드바·추천 위젯의 쿠팡 링크 혼입을 막기 위해 wrId가 일치하는 본문 영역만 검사한다.
        body_container = None
        cp_url: Optional[str] = None
        search_root = soup.select_one("main") or soup
        wr_anchors = []
        if wr_id:
            for a in search_root.select("a[href*='/link/hotdeal']"):
                qs = parse_qs(urlparse(str(a.get("href") or "")).query)
                if (qs.get("wrId") or [""])[0] == wr_id:
                    wr_anchors.append(a)
        if wr_anchors:
            meta_a = wr_anchors[0]
            cand_raw = html.unescape(meta_a.get_text(" ", strip=True))
            if "coupang.com" in cand_raw.lower() or "coupa.ng/" in cand_raw.lower():
                cp_url = _extract_coupang_url_from_href_or_text(cand_raw)
            root = meta_a
            for _ in range(4):
                parent = root.parent
                if not parent or len(parent.get_text(" ", strip=True)) > 1500:
                    break
                other_wrs = {
                    (parse_qs(urlparse(str(pa.get("href") or "")).query).get("wrId") or [""])[0]
                    for pa in parent.select("a[href*='/link/hotdeal']")
                }
                other_wrs.discard("")
                if any(ow != wr_id for ow in other_wrs):
                    break
                root = parent
            body_container = root
            if not cp_url:
                for a in body_container.select("a[href]"):
                    href = str(a.get("href") or "")
                    qs_a = parse_qs(urlparse(href).query)
                    if "/link/hotdeal" in href and (qs_a.get("wrId") or [""])[0] not in ("", wr_id):
                        continue
                    cand = _extract_coupang_url_from_href_or_text(href) or _extract_coupang_url_from_href_or_text(a.get_text(" ", strip=True))
                    if cand:
                        cp_url = cand
                        break
        else:
            for sel in (".board-view-content", "#bo_v_con", ".view-content", ".article-content", "[data-post-body]"):
                el = soup.select_one(sel)
                if not el:
                    continue
                body_container = el
                for a in el.select("a[href]"):
                    cand = _extract_coupang_url_from_href_or_text(str(a.get("href") or "")) or _extract_coupang_url_from_href_or_text(a.get_text(" ", strip=True))
                    if cand:
                        cp_url = cand
                        break
                if cp_url:
                    break
        if not cp_url or not _PUBLIC_COUPANG_PRODUCT_LINK.match(cp_url):
            return None
        clean_url, pid = clean_coupang_url(cp_url)
        if not pid:
            return None

        body_text = body_container.get_text("\n", strip=True) if body_container is not None else ""
        if re.search(r"품절|판매\s*종료|종료됨", body_text):
            return None
        img_urls: List[str] = []
        if body_container is not None:
            for img in body_container.select("img[src]"):
                iu = str(img.get("data-original") or img.get("src") or "").strip()
                if not iu or iu.endswith(".svg") or "emoticon" in iu.lower():
                    continue
                if iu.startswith("//"):
                    iu = "https:" + iu
                elif iu.startswith("/"):
                    iu = urljoin("https://www.etoland.co.kr", iu)
                if iu.startswith("https://") and iu not in img_urls:
                    img_urls.append(iu)
        ext_price, ext_ship = _extract_row_price_and_shipping(f"{extracted_title}\n{body_text[:600]}")
        out: Dict[str, Any] = {
            "coupang_url": clean_url,
            "extracted_title": extracted_title,
            "extracted_shipping": ext_ship,
            "body_text": body_text,
            "img_url": img_urls[0] if img_urls else None,
            "ocr_img_urls": img_urls[:2],
            "comment_texts": [],
        }
        if ext_price >= 1000:
            out["extracted_price"] = ext_price
        return out
    except requests.Timeout as e:
        logger.warning("⏳ 이토랜드 상세 타임아웃 (%s): %s", url, e)
        return {"transient_error": True, "error_reason": "timeout"}
    except requests.RequestException as e:
        logger.warning("⏳ 이토랜드 상세 네트워크 오류 (%s): %s", url, e)
        return {"transient_error": True, "error_reason": "request_error"}
    except Exception as e:
        logger.error("이토랜드 상세 파싱 오류 (%s): %s", url, e)
        return None


def collect_dogdrip_deals() -> List[Dict[str, Any]]:
    """개드립 핫딜 HTML 목록(/hotdeal)에서 쿠팡 딜을 수집한다(RSS 403 회피, HTML 전용)."""
    list_url = "https://www.dogdrip.net/hotdeal"
    res = _http_get(list_url, headers=HEADERS, timeout=8)
    if res.status_code != 200:
        _record_source_http_block("dogdrip", res)
        res.raise_for_status()
    soup = BeautifulSoup(res.content, "html.parser")
    deals: List[Dict[str, Any]] = []
    seen_ids: Set[str] = set()
    dogdrip_rows = soup.select("ul.ed.list > li")
    _LAST_COLLECTOR_RAW_POSTS["dogdrip"] = len(dogdrip_rows)
    for li in dogdrip_rows:
        a = li.select_one("a.title-link[href]") or li.select_one("a[data-document-srl][href]") or li.select_one("a[href*='/hotdeal/']")
        if not a or not a.get("href"):
            continue
        href = urljoin(list_url, str(a["href"]).split("?", 1)[0])
        doc_srl = str(a.get("data-document-srl") or "").strip()
        if not doc_srl.isdigit():
            m_id = re.search(r"/(\d+)$", href)
            doc_srl = m_id.group(1) if m_id else ""
        if not doc_srl:
            continue
        deal_id = f"dogdrip_{doc_srl}"
        if deal_id in seen_ids:
            continue
        row_txt = " ".join(li.get_text(" ", strip=True).split())
        title = " ".join(a.get_text(" ", strip=True).split())
        scope_txt = f"{title} {row_txt}"
        if "쿠팡" not in scope_txt or "쿠팡이츠" in scope_txt or is_closed_deal(title):
            continue
        votes = 0
        vote_el = li.select_one(".ed.vote-count, .vote-count, .ed.text-primary")
        if vote_el:
            m_v = re.search(r"\d+", vote_el.get_text(strip=True))
            if m_v:
                votes = int(m_v.group(0))
        comments = 0
        cmt_el = li.select_one(".comment-count, .ed.text-muted")
        if cmt_el:
            m_c = re.search(r"\d+", cmt_el.get_text(strip=True))
            if m_c:
                comments = int(m_c.group(0))
        seen_ids.add(deal_id)
        deals.append({
            "id": deal_id,
            "title": title,
            "link": href,
            "votes": votes,
            "downvotes": 0,
            "comments": comments,
            "hits": 0,
        })
    return deals


def parse_dogdrip_detail(url: str) -> Optional[Dict[str, Any]]:
    """개드립 상세 본문(table.ed.extra-value + .xe_content/.rhymix_content)에서만 쿠팡 링크를 추출한다."""
    try:
        res = _http_get(url, headers=HEADERS, timeout=8)
        if res.status_code in (404, 410):
            return None
        if res.status_code != 200:
            _record_source_http_block("dogdrip", res)
            if _is_transient_http_status(res.status_code):
                return {"transient_error": True, "error_reason": f"http_{res.status_code}"}
            return None
        soup = BeautifulSoup(res.content, "html.parser")
        extra_tbl = soup.select_one("table.ed.extra-value")
        body_el = soup.select_one(".xe_content, .rhymix_content, .ed.article-content")
        if extra_tbl is None and body_el is None:
            return None

        extra_kv: Dict[str, str] = {}
        if extra_tbl is not None:
            for tr in extra_tbl.select("tr"):
                cells = [" ".join(c.get_text(" ", strip=True).split()) for c in tr.select("th, td")]
                if len(cells) >= 2:
                    extra_kv[cells[0]] = cells[-1]
        shop = str(extra_kv.get("쇼핑몰") or "")
        if shop and ("쿠팡" not in shop or "쿠팡이츠" in shop):
            return None

        heading = soup.select_one("h4.ed.title-link, .ed.article-head h4, h1")
        extracted_title = str(extra_kv.get("상품명") or (heading.get_text(" ", strip=True) if heading else "")).strip()
        if is_closed_deal(extracted_title):
            return None

        # 사이드바 오매칭 방지를 위해 extra-value 표와 본문(.xe_content/.rhymix_content)만 탐색한다.
        cp_url: Optional[str] = None
        for container in (extra_tbl, body_el):
            if container is None:
                continue
            for a in container.select("a[href]"):
                cand = _extract_coupang_url_from_href_or_text(str(a.get("href") or "")) or _extract_coupang_url_from_href_or_text(a.get_text(" ", strip=True))
                if cand:
                    cp_url = cand
                    break
            if not cp_url:
                m_raw = _PUBLIC_COUPANG_PRODUCT_LINK.search(container.get_text(" ", strip=True))
                if m_raw:
                    cp_url = m_raw.group(0)
            if cp_url:
                break
        if not cp_url:
            return None
        clean_url, pid = clean_coupang_url(cp_url)
        if not pid:
            return None

        body_text = body_el.get_text("\n", strip=True) if body_el is not None else ""
        if re.search(r"품절|판매\s*종료|종료됨", f"{extra_kv}\n{body_text}"):
            return None
        img_urls: List[str] = []
        if body_el is not None:
            for img in body_el.select("img[src]"):
                iu = str(img.get("src") or "").strip()
                if not iu or iu.endswith(".svg") or "emoticon" in iu.lower():
                    continue
                if iu.startswith("//"):
                    iu = "https:" + iu
                elif iu.startswith("/"):
                    iu = urljoin("https://www.dogdrip.net", iu)
                if iu.startswith("https://") and iu not in img_urls:
                    img_urls.append(iu)
        price_src = f"{extra_kv.get('가격', '')} {extracted_title} {body_text[:400]}"
        ship_src = f"{extra_kv.get('배송', '')} {extra_kv.get('배송비', '')} {extracted_title} {body_text[:400]}"
        ext_price, _ = _extract_row_price_and_shipping(price_src)
        _, ext_ship = _extract_row_price_and_shipping(ship_src)
        out: Dict[str, Any] = {
            "coupang_url": clean_url,
            "extracted_title": extracted_title,
            "extracted_shipping": ext_ship,
            "body_text": body_text,
            "img_url": img_urls[0] if img_urls else None,
            "ocr_img_urls": img_urls[:2],
            "comment_texts": [],
        }
        if ext_price >= 1000:
            out["extracted_price"] = ext_price
        return out
    except requests.Timeout as e:
        logger.warning("⏳ 개드립 상세 타임아웃 (%s): %s", url, e)
        return {"transient_error": True, "error_reason": "timeout"}
    except requests.RequestException as e:
        logger.warning("⏳ 개드립 상세 네트워크 오류 (%s): %s", url, e)
        return {"transient_error": True, "error_reason": "request_error"}
    except Exception as e:
        logger.error("개드립 상세 파싱 오류 (%s): %s", url, e)
        return None


def collect_dealbada_deals() -> List[Dict[str, Any]]:
    """딜바다 국내핫딜 게시판 1~2페이지 쿠팡 핫딜 수집 (빈 썸네일 앵커 우회)"""
    deals: List[Dict[str, Any]] = []
    raw_post_cnt = 0
    for page in (1, 2):
        url = f"https://www.dealbada.com/bbs/board.php?bo_table=deal_domestic&page={page}"
        try:
            r = _http_get(url, headers=HEADERS, timeout=10)
            if r.status_code != 200:
                _record_source_http_block("dealbada", r)
                if r.status_code in (403, 429):
                    break
                continue
            soup = BeautifulSoup(r.text, "html.parser")
            for row in soup.select("table tbody tr"):
                row_cls = row.get("class") or []
                if "bo_notice" in row_cls or "notice" in row_cls:
                    continue
                raw_post_cnt += 1
                if row.select_one(".deal_end, del, s, strike"):
                    continue

                subj_a = row.select_one("td.td_subject a[href*='wr_id=']")
                if not subj_a:
                    for cand_a in row.select("a[href*='bo_table=deal_domestic'][href*='wr_id=']"):
                        if cand_a.get_text(strip=True):
                            subj_a = cand_a
                            break
                if not subj_a:
                    continue
                href = str(subj_a.get("href") or "").strip()
                m_id = re.search(r"wr_id=(\d+)", href)
                if not m_id:
                    continue

                row_txt = " ".join(row.get_text(" ", strip=True).split())
                raw_t = " ".join(subj_a.get_text(" ", strip=True).split())
                if not raw_t:
                    continue
                if "쿠팡" not in raw_t and "쿠팡" not in row_txt and "coupang" not in row_txt.lower():
                    continue

                comments = 0
                cmt_el = row.select_one(".cnt_cmt")
                if cmt_el:
                    m_c = re.search(r"\d+", cmt_el.get_text(strip=True))
                    if m_c:
                        comments = int(m_c.group(0))

                title = re.sub(r"\s*\[\d+\]\s*$", "", raw_t).strip()
                if not title or is_closed_deal(title):
                    continue
                date_el = row.select_one("td.td_date")
                if date_el and _is_post_fresh_within_hours(date_el.get_text(" ", strip=True)) is False:
                    continue

                votes = downvotes = 0
                reaction = row.select_one("td.td_num_g")
                if reaction:
                    counts = re.fullmatch(r"([\d,]+)\s*/\s*([\d,]+)", reaction.get_text(" ", strip=True))
                    if counts:
                        votes, downvotes = (int(value.replace(",", "")) for value in counts.groups())
                else:
                    good = row.select_one(".bo_v_good")
                    if good and good.get_text(strip=True).isdigit():
                        votes = int(good.get_text(strip=True))

                wr_id = m_id.group(1)
                deal_id = f"dealbada_{wr_id}"
                full_url = f"https://www.dealbada.com/bbs/board.php?bo_table=deal_domestic&wr_id={wr_id}"
                if not any(d["id"] == deal_id for d in deals):
                    deals.append({
                        "id": deal_id,
                        "title": title,
                        "link": full_url,
                        "votes": votes,
                        "downvotes": downvotes,
                        "comments": comments,
                        "hits": 0,
                    })
        except Exception as e:
            logger.error(f"딜바다 수집 오류 (page={page}): {e}")
    _LAST_COLLECTOR_RAW_POSTS["dealbada"] = raw_post_cnt
    return deals


def _dealbada_heading(soup: BeautifulSoup):
    return soup.select_one("#bo_v_title, .bo_v_tit") or soup.select_one("h1#hd_h1") or soup.select_one("h1")


def parse_dealbada_detail(url: str) -> Optional[Dict[str, Any]]:
    """딜바다 국내핫딜 본문 파싱 (#bo_v_link 직접 쿠팡 URL + linkprice tu 디코딩)"""
    try:
        res = _http_get(url, headers=HEADERS, timeout=10)
        if res.status_code != 200:
            _record_source_http_block("dealbada", res)
            if _is_transient_http_status(res.status_code):
                logger.warning(f"⏳ 딜바다 상세 일시 오류 (HTTP {res.status_code}): {url}")
                return {"transient_error": True, "error_reason": f"http_{res.status_code}"}
            return None

        soup = BeautifulSoup(res.text, "html.parser")
        title_el = _dealbada_heading(soup)
        extracted_title = " ".join(title_el.get_text(" ", strip=True).split()) if title_el else ""
        if title_el and title_el.get("id") == "hd_h1":
            extracted_title = extracted_title.removesuffix(" > 국내핫딜")
        if title_el and (title_el.select_one(".deal_end, del, s, strike") or is_closed_deal(extracted_title)):
            return None

        cp_url: Optional[str] = None
        for a in soup.select("#bo_v_link a, #bo_v_atc a, #bo_v_con a, a"):
            cand = _extract_coupang_url_from_href_or_text(a.get("href", ""))
            if not cand:
                cand = _extract_coupang_url_from_href_or_text(a.get_text(" ", strip=True))
            if cand:
                cp_url = cand
                break

        if not cp_url:
            m_raw = re.search(r"https?://(?:www\.|m\.|link\.)?coupang\.com/(?:vp/products/\d+|re/[^\s\"'<>]+|go/[^\s\"'<>]+)[^\s\"'<>]*", res.text)
            if m_raw:
                cp_url = m_raw.group(0)

        if not cp_url:
            return None

        body_el = soup.select_one("#bo_v_con") or soup.select_one("#bo_v_atc")
        img_urls: List[str] = []
        body_text = ""
        if body_el:
            for img in body_el.select("img"):
                iu = str(img.get("src") or "").strip()
                if not iu or iu.endswith(".svg") or "emoticon" in iu.lower() or "twemoji" in iu.lower():
                    continue
                if iu.startswith("//"):
                    iu = "https:" + iu
                elif iu.startswith("/"):
                    iu = "https://www.dealbada.com" + iu
                if iu not in img_urls:
                    img_urls.append(iu)
            body_text = body_el.get_text("\n", strip=True)

        info_el = soup.select_one("#bo_v_info")
        info_txt = " ".join(info_el.get_text(" ", strip=True).split()) if info_el else ""
        ext_price, ext_ship = _extract_row_price_and_shipping(f"{extracted_title}\n{info_txt}\n{body_text[:400]}")
        out_db: Dict[str, Any] = {
            "coupang_url": cp_url,
            "body_text": body_text,
            "img_url": img_urls[0] if img_urls else None,
            "ocr_img_urls": img_urls[:2],
            "extracted_title": extracted_title,
            "comment_texts": _collect_comment_texts(
                soup, "#bo_vc article p", limit=20, include_tail=8
            ),
        }
        if ext_price >= 1000:
            out_db["extracted_price"] = ext_price
        if ext_ship:
            out_db["extracted_shipping"] = ext_ship
        return out_db
    except requests.Timeout as e:
        logger.warning(f"⏳ 딜바다 상세 타임아웃 ({url}): {e}")
        return {"transient_error": True, "error_reason": "timeout"}
    except requests.RequestException as e:
        logger.warning(f"⏳ 딜바다 상세 네트워크 일시 오류 ({url}): {e}")
        return {"transient_error": True, "error_reason": "request_error"}
    except Exception as e:
        logger.error(f"딜바다 상세 파싱 오류 ({url}): {e}")
        return None


# ==========================================
# 3-B2. 씨티(city.kr/ln) 핫딜 수집기 (공식 RSS 우선 + HTML 폴백)
# ==========================================
def _parse_city_rss_items(xml_text: str, now_dt: Optional[datetime] = None) -> List[Dict[str, Any]]:
    import xml.etree.ElementTree as ET
    from email.utils import parsedate_to_datetime

    deals: List[Dict[str, Any]] = []
    if not xml_text:
        return deals
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return deals
    now_kst = (now_dt or datetime.now(KST))
    now_kst = now_kst.astimezone(KST) if now_kst.tzinfo else now_kst.replace(tzinfo=KST)
    for item in root.findall(".//item"):
        raw_t = " ".join(str(item.findtext("title") or "").split())
        link = str(item.findtext("link") or "").strip()
        m_id = re.search(r"/ln/(\d+)$", urlparse(link).path)
        if not m_id or not raw_t:
            continue
        if ("쿠팡" not in raw_t and "쿠팡와우" not in raw_t) or "쿠팡이츠" in raw_t:
            continue
        title = re.sub(r"\s*\[\d+\]\s*$", "", raw_t).strip()
        if not title or is_closed_deal(title):
            continue
        pub_raw = str(item.findtext("pubDate") or "").strip()
        if pub_raw:
            try:
                pub_dt = parsedate_to_datetime(pub_raw)
                pub_kst = pub_dt.astimezone(KST) if pub_dt.tzinfo else pub_dt.replace(tzinfo=KST)
                if (now_kst - pub_kst).total_seconds() > 86400:
                    continue
            except Exception:
                pass
        post_id = m_id.group(1)
        deal_id = f"city_{post_id}"
        full_url = f"https://www.city.kr/ln/{post_id}"
        if not any(d["id"] == deal_id for d in deals):
            deals.append({
                "id": deal_id,
                "title": title,
                "link": full_url,
                "votes": 0,
                "downvotes": 0,
                "comments": 0,
                "hits": 0,
            })
    return deals


def _parse_city_html_items(html_text: str) -> List[Dict[str, Any]]:
    deals: List[Dict[str, Any]] = []
    soup = BeautifulSoup(html_text, "html.parser")
    for row in soup.select("table tbody tr"):
        row_cls = row.get("class") or []
        if "notice" in row_cls:
            continue
        if row.select_one("del, s, strike, .ended, .soldout, .deal_end"):
            continue
        subj_a = None
        post_id = ""
        for cand_a in row.select("a[href*='/ln/']"):
            href = str(cand_a.get("href") or "").strip()
            m_id = re.search(r"/ln/(\d+)$", urlparse(href).path)
            if m_id and cand_a.get_text(strip=True):
                subj_a = cand_a
                post_id = m_id.group(1)
                break
        if not subj_a or not post_id:
            continue
        raw_t = " ".join(subj_a.get_text(" ", strip=True).split())
        if not raw_t or ("쿠팡" not in raw_t and "쿠팡와우" not in raw_t) or "쿠팡이츠" in raw_t:
            continue
        title = re.sub(r"\s*\[\d+\]\s*$", "", raw_t).strip()
        if not title or is_closed_deal(title):
            continue
        tds = row.select("td")
        if len(tds) >= 6:
            date_txt = tds[5].get_text(" ", strip=True)
            if date_txt and _is_post_fresh_within_hours(date_txt) is False:
                continue
        deal_id = f"city_{post_id}"
        full_url = f"https://www.city.kr/ln/{post_id}"
        if not any(d["id"] == deal_id for d in deals):
            deals.append({
                "id": deal_id,
                "title": title,
                "link": full_url,
                "votes": 0,
                "downvotes": 0,
                "comments": 0,
                "hits": 0,
            })
    return deals


def collect_city_deals() -> List[Dict[str, Any]]:
    """씨티 공식 RSS(/ln/rss)에서 쿠팡 핫딜을 수집하고, 실패 시 /ln HTML 목록으로 폴백한다."""
    if _is_source_blocked_this_run("city", get_price_db()):
        return []
    try:
        r = _http_get("https://www.city.kr/ln/rss", headers=HEADERS, timeout=10)
        if r.status_code == 200:
            body = str(r.text or "")
            if body.lstrip().startswith(("<?xml", "<rss")):
                try:
                    _LAST_COLLECTOR_RAW_POSTS["city"] = len(ET.fromstring(body).findall(".//item"))
                except Exception:
                    pass
                return _parse_city_rss_items(body)
            _LAST_COLLECTOR_RAW_POSTS["city"] = len(BeautifulSoup(body, "html.parser").select("table tbody tr"))
            return _parse_city_html_items(body)
        r2 = _http_get("https://www.city.kr/ln", headers=HEADERS, timeout=10)
        if r2.status_code != 200:
            _record_source_http_block("city", r2)
            return []
        _LAST_COLLECTOR_RAW_POSTS["city"] = len(BeautifulSoup(r2.text, "html.parser").select("table tbody tr"))
        return _parse_city_html_items(r2.text)
    except Exception as e:
        logger.error(f"씨티 수집 오류: {e}")
        return []


def parse_city_detail(url: str) -> Optional[Dict[str, Any]]:
    """씨티(/ln/<id>) 본문에서 쿠팡 링크·이미지·추천·마감 상태를 파싱한다."""
    parsed_u = urlparse(str(url or "").strip())
    if parsed_u.hostname not in ("www.city.kr", "city.kr") or not re.fullmatch(r"/ln/\d+", parsed_u.path):
        return None
    try:
        res = _http_get(f"https://www.city.kr{parsed_u.path}", headers=HEADERS, timeout=10)
        if res.status_code != 200:
            _record_source_http_block("city", res)
            if _is_transient_http_status(res.status_code):
                logger.warning(f"⏳ 씨티 상세 일시 오류 (HTTP {res.status_code}): {url}")
                return {"transient_error": True, "error_reason": f"http_{res.status_code}"}
            return None

        soup = BeautifulSoup(res.text, "html.parser")
        heading, extracted_title = _extract_city_heading(soup)
        if (
            (heading and heading.select_one(".ended, .soldout, .deal_end, del, s, strike"))
            or is_closed_deal(extracted_title)
        ):
            return None

        body_el = soup.select_one(".xe_content") or soup.select_one(".rd_body") or soup.select_one("article")
        cp_url: Optional[str] = None
        if body_el:
            for a in body_el.select("a"):
                cand = _extract_coupang_url_from_href_or_text(a.get("href", ""))
                if not cand:
                    cand = _extract_coupang_url_from_href_or_text(a.get_text(" ", strip=True))
                if cand:
                    cp_url = cand
                    break
        if not cp_url:
            for a in soup.select("a[href*='coupang.com'], a[href*='coupa.ng']"):
                cand = _extract_coupang_url_from_href_or_text(a.get("href", ""))
                if cand:
                    cp_url = cand
                    break
        if not cp_url and body_el:
            m_raw = re.search(
                r"https?://(?:www\.|m\.|link\.)?(?:coupang\.com/(?:vp/products/\d+|re/[^\s\"'<>]+|a/[\w-]+|go/[^\s\"'<>]+)|coupa\.ng/[\w-]+)[^\s\"'<>]*",
                body_el.get_text("\n", strip=True),
            )
            if m_raw:
                cp_url = m_raw.group(0)
        if not cp_url:
            return None

        img_urls: List[str] = []
        body_text = ""
        if body_el:
            for img in body_el.select("img"):
                iu = str(img.get("src") or "").strip()
                if not iu or iu.endswith(".svg") or "emoticon" in iu.lower() or "twemoji" in iu.lower():
                    continue
                if iu.startswith("//"):
                    iu = "https:" + iu
                elif iu.startswith("/"):
                    iu = "https://www.city.kr" + iu
                if iu not in img_urls:
                    img_urls.append(iu)
            body_text = body_el.get_text("\n", strip=True)

        votes = 0
        m_vote = re.search(r"추천\s*수\s*(\d+)", soup.get_text(" ", strip=True))
        if m_vote:
            votes = int(m_vote.group(1))

        return {
            "coupang_url": cp_url,
            "body_text": body_text,
            "img_url": img_urls[0] if img_urls else None,
            "ocr_img_urls": img_urls[:2],
            "extracted_title": extracted_title,
            "votes": votes,
            "comment_texts": _collect_comment_texts(
                soup, ".fdb_lst_ul .xe_content, .comment-content", limit=20, include_tail=8
            ),
        }
    except requests.Timeout as e:
        logger.warning(f"⏳ 씨티 상세 타임아웃 ({url}): {e}")
        return {"transient_error": True, "error_reason": "timeout"}
    except requests.RequestException as e:
        logger.warning(f"⏳ 씨티 상세 네트워크 일시 오류 ({url}): {e}")
        return {"transient_error": True, "error_reason": "request_error"}
    except Exception as e:
        logger.error(f"씨티 상세 파싱 오류 ({url}): {e}")
        return None


# ==========================================
# 3-B3. 어미새(eomisae.co.kr /os, /fs) 핫딜 수집기 (robots.txt 허용: 클린 경로만 조회)
# ==========================================
_EOMISAE_TITLE_SUFFIX_RE = re.compile(
    r"\s*[-–—|]\s*(?:패션정보|쇼핑정보|기타쇼핑정보|기타\s*쇼핑정보|국내|해외)?\s*(?:[-–—|]\s*)?어미새\s*$",
    re.IGNORECASE,
)
_EOMISAE_HEADING_PREFIX_RE = re.compile(r"^(?:패션\s*국내|패션\s*해외|패션국내|패션해외|국내|해외|기타)\s+")
_EOMISAE_DATE_RE = re.compile(r"\b(\d{2})\.(\d{2})\.(\d{2})\b")
_EOMISAE_SKIP_TEXTS = ("광고", "공지", "list_ad_link", "전체 공개로 전환", "미달 조건")


def _extract_eomisae_heading(soup: BeautifulSoup) -> Tuple[Optional[Any], str]:
    og_t = soup.select_one("meta[property='og:title']")
    if og_t and og_t.get("content"):
        cleaned = _EOMISAE_TITLE_SUFFIX_RE.sub("", " ".join(str(og_t.get("content")).split())).strip()
        if cleaned and not any(tok in cleaned for tok in ("전체 공개로 전환", "미달 조건")):
            heading = soup.select_one(".rd_hd h1, .rd_hd h2, h2, h1")
            return heading, cleaned
    for cand in soup.select(".rd_hd h1, .rd_hd h2, h2, h1"):
        raw = " ".join(cand.get_text(" ", strip=True).split())
        cleaned = _EOMISAE_HEADING_PREFIX_RE.sub("", raw).strip()
        if cleaned and cleaned != "어미새":
            return cand, cleaned
    return None, ""


def collect_eomisae_deals() -> List[Dict[str, Any]]:
    """어미새(/os, /fs) 클린 목록 페이지에서 쿠팡 핫딜 글만 수집한다."""
    deals: List[Dict[str, Any]] = []
    raw_post_cnt = 0
    if _is_source_blocked_this_run("eomisae", get_price_db()):
        return deals
    today_kst = datetime.now(KST).date()
    for board in ("os", "fs"):
        url = f"https://eomisae.co.kr/{board}"
        try:
            r = _http_get(url, headers=HEADERS, timeout=10)
            if r.status_code != 200:
                _record_source_http_block("eomisae", r)
                break
            soup = BeautifulSoup(r.text, "html.parser")
            rows = soup.select("div.card_el.n_ntc") or soup.select("table.bd_lst tbody tr")
            raw_post_cnt += len(rows)
            for row in rows:
                row_txt = " ".join(row.get_text(" ", strip=True).split())
                if not row_txt or any(tok in row_txt for tok in _EOMISAE_SKIP_TEXTS):
                    continue
                if row.select_one("del, s, strike, .ended, .soldout, .deal_end"):
                    continue
                subj_a = None
                post_id = ""
                for cand_a in row.select(f"a[href*='/{board}/']"):
                    cls = cand_a.get("class") or []
                    if "hx" in cls:
                        continue
                    href = str(cand_a.get("href") or "").strip()
                    m_id = re.search(rf"/{board}/(\d+)$", urlparse(href).path)
                    txt = " ".join(cand_a.get_text(" ", strip=True).split())
                    if m_id and txt and txt.lower() != "read more":
                        subj_a = cand_a
                        post_id = m_id.group(1)
                        break
                if not subj_a or not post_id:
                    continue
                raw_t = " ".join(subj_a.get_text(" ", strip=True).split())
                if not raw_t or ("쿠팡" not in raw_t and "쿠팡와우" not in raw_t and "로켓" not in raw_t) or "쿠팡이츠" in raw_t:
                    continue
                title = re.sub(r"\s*\[\d+\]\s*$", "", raw_t).strip()
                if not title or is_closed_deal(title):
                    continue
                m_date = _EOMISAE_DATE_RE.search(row_txt)
                if m_date:
                    try:
                        yy, mm, dd_v = int(m_date.group(1)), int(m_date.group(2)), int(m_date.group(3))
                        post_d = datetime(2000 + yy, mm, dd_v).date()
                        if (today_kst - post_d).days > 1:
                            continue
                    except ValueError:
                        pass
                deal_id = f"eomisae_{post_id}"
                full_url = f"https://eomisae.co.kr/{board}/{post_id}"
                if not any(d["id"] == deal_id for d in deals):
                    deals.append({
                        "id": deal_id,
                        "title": title,
                        "link": full_url,
                        "votes": 0,
                        "downvotes": 0,
                        "comments": 0,
                        "hits": 0,
                    })
        except Exception as e:
            logger.error(f"어미새 수집 오류 ({board}): {e}")
    _LAST_COLLECTOR_RAW_POSTS["eomisae"] = raw_post_cnt
    return deals


def parse_eomisae_detail(url: str) -> Optional[Dict[str, Any]]:
    """어미새(/os/<id>, /fs/<id>) 본문에서 타사 제휴 리다이렉트를 제거한 쿠팡 링크·이미지·추천을 파싱한다."""
    parsed_u = urlparse(str(url or "").strip())
    if parsed_u.hostname not in ("eomisae.co.kr", "www.eomisae.co.kr") or not re.fullmatch(r"/(?:os|fs)/\d+", parsed_u.path):
        return None
    try:
        res = _http_get(f"https://eomisae.co.kr{parsed_u.path}", headers=HEADERS, timeout=10)
        if res.status_code != 200:
            _record_source_http_block("eomisae", res)
            if _is_transient_http_status(res.status_code):
                logger.warning(f"⏳ 어미새 상세 일시 오류 (HTTP {res.status_code}): {url}")
                return {"transient_error": True, "error_reason": f"http_{res.status_code}"}
            return None

        soup = BeautifulSoup(res.text, "html.parser")
        heading, extracted_title = _extract_eomisae_heading(soup)
        if any(tok in extracted_title for tok in ("전체 공개로 전환", "미달 조건")):
            return {"transient_error": True, "error_reason": "level_gated"}
        if not extracted_title:
            page_h3 = " ".join((soup.select_one("h3").get_text(" ", strip=True) if soup.select_one("h3") else "").split())
            if any(tok in page_h3 for tok in ("전체 공개로 전환", "미달 조건")):
                return {"transient_error": True, "error_reason": "level_gated"}
        if (
            (heading and heading.select_one(".ended, .soldout, .deal_end, del, s, strike"))
            or is_closed_deal(extracted_title)
        ):
            return None

        body_el = soup.select_one(".rd_body") or soup.select_one(".xe_content") or soup.select_one("article")
        cp_url: Optional[str] = None
        for a in soup.select("td.extra_url a[href]"):
            cand = _extract_coupang_url_from_href_or_text(a.get("href", ""))
            if cand:
                cp_url = cand
                break
        if not cp_url and body_el:
            for a in body_el.select("a[href]"):
                cand = _extract_coupang_url_from_href_or_text(a.get("href", ""))
                if not cand:
                    cand = _extract_coupang_url_from_href_or_text(a.get_text(" ", strip=True))
                if cand:
                    cp_url = cand
                    break
        if not cp_url:
            for a in soup.select("a[href*='coupang'], a[href*='coupa.ng'], a[href*='linkprice']"):
                cand = _extract_coupang_url_from_href_or_text(a.get("href", ""))
                if cand:
                    cp_url = cand
                    break
        if not cp_url and body_el:
            m_raw = re.search(
                r"https?://(?:www\.|m\.|link\.)?(?:coupang\.com/(?:vp/products/\d+|re/[^\s\"'<>]+|a/[\w-]+|go/[^\s\"'<>]+)|coupa\.ng/[\w-]+)[^\s\"'<>]*",
                body_el.get_text("\n", strip=True),
            )
            if m_raw:
                cp_url = m_raw.group(0)
        if not cp_url:
            return None

        img_urls: List[str] = []
        for img in soup.select("article img, .xe_content img, .rd_body img"):
            iu = str(img.get("src") or "").strip()
            if not iu or iu.endswith(".svg") or any(tok in iu.lower() for tok in ("/modules/", "emoticon", "twemoji")):
                continue
            if iu.startswith("//"):
                iu = "https:" + iu
            elif iu.startswith("/"):
                iu = "https://eomisae.co.kr" + iu
            if iu not in img_urls:
                img_urls.append(iu)

        body_text = body_el.get_text("\n", strip=True) if body_el else ""
        art_txt = (soup.select_one("article") or soup).get_text(" ", strip=True)
        votes = 0
        m_v = re.search(r"추천\s*(\d+)", art_txt)
        if m_v:
            votes += int(m_v.group(1))
        m_b = re.search(r"샀어요\s*(\d+)", art_txt)
        if m_b:
            votes += int(m_b.group(1))
        comments = len(soup.select(".fdb_lst_ul li, .comment_item, [id^='comment_']"))

        return {
            "coupang_url": cp_url,
            "body_text": body_text,
            "img_url": img_urls[0] if img_urls else None,
            "ocr_img_urls": img_urls[:2],
            "extracted_title": extracted_title,
            "votes": votes,
            "comments": comments,
            "comment_texts": _collect_comment_texts(
                soup, ".fdb_lst_ul .xe_content, [id^='comment_'] .xe_content", limit=20, include_tail=8
            ),
        }
    except requests.Timeout as e:
        logger.warning(f"⏳ 어미새 상세 타임아웃 ({url}): {e}")
        return {"transient_error": True, "error_reason": "timeout"}
    except requests.RequestException as e:
        logger.warning(f"⏳ 어미새 상세 네트워크 일시 오류 ({url}): {e}")
        return {"transient_error": True, "error_reason": "request_error"}
    except Exception as e:
        logger.error(f"어미새 상세 파싱 오류 ({url}): {e}")
        return None


# ==========================================
# 3-C. 클리앙 알뜰구매 수집기
# ==========================================
def collect_clien_deals(max_pages: int = 3) -> List[Dict[str, Any]]:
    """클리앙 알뜰구매 게시판에서 쿠팡 관련 핫딜 수집"""
    deals: List[Dict[str, Any]] = []
    raw_post_cnt = 0
    seen_ids: Set[str] = set()
    for po in range(max_pages):
        url = f"https://www.clien.net/service/board/jirum?&od=T31&category=0&po={po}"
        try:
            r = _http_get(url, headers=HEADERS, timeout=8)
            if r.status_code != 200:
                _record_source_http_block("clien", r)
                if r.status_code in (403, 429):
                    break
                continue
            soup = BeautifulSoup(r.text, "html.parser")
            rows = soup.select("div.list_item[data-role='list-row']")
            if not rows:
                continue
            raw_post_cnt += len(rows)
            for row in rows:
                a = row.select_one("a[href*='/service/board/jirum/']")
                if not a:
                    continue
                href = str(a.get("href") or "").split("?")[0]
                m_id = re.search(r"/jirum/(\d+)", href)
                if not m_id:
                    continue
                post_no = m_id.group(1)
                deal_id = f"clien_{post_no}"
                if deal_id in seen_ids:
                    continue
                if row.select_one("strike, del, s"):
                    continue
                sold_el = row.select_one(".icon_info, .soldout")
                if sold_el and "품절" in sold_el.get_text(" ", strip=True):
                    continue
                title = " ".join(a.get_text(" ", strip=True).split())
                if not title or is_closed_deal(title):
                    continue
                ts_el = row.select_one("span.timestamp, .list_time")
                if ts_el and _is_post_fresh_within_hours(ts_el.get_text(" ", strip=True)) is False:
                    continue
                row_txt = " ".join(row.get_text(" ", strip=True).split())
                if "쿠팡" not in title and "coupang" not in row_txt.lower() and "쿠팡" not in row_txt:
                    continue

                votes = 0
                sym_el = row.select_one(".list_symph span, .list_symph")
                if sym_el:
                    m_v = re.search(r"(\d+)", sym_el.get_text(strip=True))
                    if m_v:
                        votes = int(m_v.group(1))
                comments = 0
                rep_el = row.select_one(".rSymph05, .list_reply")
                if rep_el:
                    m_c = re.search(r"(\d+)", rep_el.get_text(strip=True))
                    if m_c:
                        comments = int(m_c.group(1))

                full_url = f"https://www.clien.net{href}" if href.startswith("/") else href
                seen_ids.add(deal_id)
                deals.append({
                    "id": deal_id,
                    "title": title,
                    "link": full_url,
                    "votes": votes,
                    "downvotes": 0,
                    "comments": comments,
                    "hits": 0,
                })
            time.sleep(0.25)
        except Exception as e:
            logger.error(f"클리앙 알뜰구매 목록 수집 오류 ({url}): {e}")
    _LAST_COLLECTOR_RAW_POSTS["clien"] = raw_post_cnt
    return deals


def parse_clien_detail(url: str) -> Optional[Dict[str, Any]]:
    """클리앙 알뜰구매 상세에서 쿠팡 링크·본문·이미지·댓글 추출"""
    try:
        time.sleep(0.25)
        res = _http_get(url, headers=HEADERS, timeout=8)
        if res.status_code != 200:
            _record_source_http_block("clien", res)
            if _is_transient_http_status(res.status_code):
                logger.warning(f"⏳ 클리앙 상세 일시 오류 (HTTP {res.status_code}): {url}")
                return {"transient_error": True, "error_reason": f"http_{res.status_code}"}
            return None
        soup = BeautifulSoup(res.text, "html.parser")

        subj_el = soup.select_one(".post_subject")
        subj_txt = " ".join(subj_el.get_text(" ", strip=True).split()) if subj_el else ""
        if subj_el and (subj_el.select_one("del, s, strike, .soldout") or is_closed_deal(subj_txt)):
            return None
        time_el = soup.select_one(".post_author .fa-clock-o, .post_author, .post_time")
        if time_el:
            t_txt = time_el.parent.get_text(" ", strip=True) if "fa-clock-o" in (time_el.get("class") or []) and time_el.parent else time_el.get_text(" ", strip=True)
            if _is_post_fresh_within_hours(t_txt) is False:
                return {"skip_reason": "expired"}

        cp_url: Optional[str] = None
        art_el = soup.select_one("div.post_article")
        search_els = art_el.select("a[href]") if art_el else soup.select("a[href]")
        for a in search_els:
            cand = _extract_coupang_url_from_href_or_text(a.get("href", ""))
            if not cand:
                cand = _extract_coupang_url_from_href_or_text(a.get_text(" ", strip=True))
            if cand:
                cp_url = cand
                break
        if not cp_url:
            m_raw = re.search(
                r"https?://(?:www\.|m\.|link\.)?coupang\.com/(?:vp/products/\d+|re/[^\s\"'<>]+|go/[^\s\"'<>]+)[^\s\"'<>]*",
                res.text,
            )
            if m_raw:
                cp_url = m_raw.group(0)
        if not cp_url:
            return None

        img_urls: List[str] = []
        body_text = ""
        if art_el:
            for img in art_el.select("img"):
                iu = str(img.get("src") or "").strip()
                if not iu or iu.endswith(".svg") or "emoticon" in iu.lower():
                    continue
                if iu.startswith("//"):
                    iu = "https:" + iu
                elif iu.startswith("/"):
                    iu = "https://www.clien.net" + iu
                if iu not in img_urls:
                    img_urls.append(iu)
            body_text = art_el.get_text("\n", strip=True)

        return {
            "coupang_url": cp_url,
            "body_text": body_text,
            "img_url": img_urls[0] if img_urls else None,
            "ocr_img_urls": img_urls[:2],
            "comment_texts": _collect_comment_texts(soup, "div.comment_view", limit=20, include_tail=8),
        }
    except requests.Timeout as e:
        logger.warning(f"⏳ 클리앙 상세 타임아웃 ({url}): {e}")
        return {"transient_error": True, "error_reason": "timeout"}
    except requests.RequestException as e:
        logger.warning(f"⏳ 클리앙 상세 네트워크 일시 오류 ({url}): {e}")
        return {"transient_error": True, "error_reason": "request_error"}
    except Exception as e:
        logger.error(f"클리앙 상세 파싱 오류 ({url}): {e}")
        return None


# ==========================================
# 4. 핫딜 송출 엔진
# ==========================================
def get_discount_badge(disc_rate: int) -> Tuple[str, str]:
    """할인율 구간별 강조 이모지 및 문구 반환"""
    if disc_rate >= 60:
        return "🚨", "폭탄할인"
    if disc_rate >= 50:
        return "💥", "반값특가"
    if disc_rate >= STRONG_HOTDEAL_DISCOUNT_RATE:
        return "⚡", "파격할인"
    if disc_rate >= 30:
        return "🔥", "특가할인"
    if disc_rate >= MIN_HOTDEAL_DISCOUNT_RATE:
        return "🏷️", "알뜰할인"
    return "🏷️", "할인"


def format_deal_message(clean_title: str, p_info: Dict[str, Any], deal_url: str = "") -> str:
    """검증된 가격 정보만으로 텔레그램 HTML 메시지 생성"""
    orig_p = p_info["orig_price"]
    best_price = p_info["final_price"]
    disc_rate = p_info["discount_rate"]

    if orig_p > best_price >= 1000:
        if not _coupang_rate_matches(orig_p, best_price, disc_rate):
            disc_rate = (orig_p - best_price) * 100 // orig_p
        if not (3 <= disc_rate <= 85):
            orig_p = 0
            disc_rate = 0
    else:
        orig_p = 0
        disc_rate = 0

    header_line = "🔥 <b>[실시간 검증 특가]</b>"
    if MIN_HOTDEAL_DISCOUNT_RATE <= disc_rate <= 85 and orig_p > best_price > 0:
        badge_emoji, badge_label = get_discount_badge(disc_rate)
        header_line = f"{badge_emoji} <b>[{disc_rate}% {badge_label}] 정상가 <s>{orig_p:,}원</s> ➡️ 특가 {best_price:,}원!</b>"

    price_lines = []
    if orig_p > best_price > 0:
        save_amt = orig_p - best_price
        price_lines.append(f"• <b>정상가격</b>: <s>{orig_p:,}원</s> (<b>{save_amt:,}원 절약!</b>)")

    if best_price > 0:
        if 3 <= disc_rate <= 85 and orig_p > best_price:
            badge_emoji, _ = get_discount_badge(disc_rate)
            disc_text = f" ({badge_emoji} <b>{disc_rate}% 할인</b>)"
        else:
            disc_text = ""
        price_lines.append(f"• <b>최종특가</b>: <b>{best_price:,}원</b>{disc_text}")
    else:
        price_lines.append("• <b>판매가</b>: <b>쿠팡에서 가격 확인</b>")

    if p_info["unit_info"]:
        price_lines.append(f"• <b>단가계산</b>: <b>{p_info['unit_info']}</b>")

    price_block = "\n".join(price_lines)
    link_block = (
        f'🔗 <b><a href="{html.escape(deal_url, quote=True)}">👉 쿠팡 특가 바로가기 (클릭)</a></b>\n\n'
        if deal_url
        else ""
    )
    reaction_block = (
        f"💬 <b>커뮤니티 반응</b>: <code>{esc(p_info['reaction_text'])}</code>\n\n"
        if p_info["reaction_text"]
        else ""
    )

    ship_lbl = str(p_info.get("shipping_label") or "").strip()
    shipping_block = f"🚚 <b>{esc(ship_lbl)}</b>\n" if ship_lbl else ""

    return (
        f"{header_line}\n"
        f"{TOP_DISCLOSURE_HTML}\n\n"
        f"📌 <b>{esc(clean_title)}</b>\n\n"
        f"💵 <b>특가 정보</b>\n"
        f"{price_block}\n\n"
        f"{link_block}"
        f"{reaction_block}"
        f"{shipping_block}"
        f"━━━━━━━━━━━━━━━━━━━\n"
        f"⚠️ <i>핫딜 특성상 가격 변동 및 조기 품절될 수 있습니다.</i>"
    )


_AMBIGUOUS_TRACK_B_RE = re.compile(
    r"\d[\d,]*\s*원\s*(?:부터|~)|최대\s*할인|체감가|적립\s*(?:포함|후)\s*[\d,]+\s*원"
)


def _has_verified_reaction(
    d: Dict[str, Any],
    source_name: str,
    base_title: str,
    body_text: str,
) -> bool:
    votes = int(d.get("votes", 0) or 0)
    downvotes = int(d.get("downvotes", 0) or 0)
    comments = int(d.get("comments", 0) or 0)

    if (
        int(d.get("trap_hits", 0) or 0) < 2
        and int(d.get("cross_source_count", 0) or 0) >= 2
        and int(d.get("combined_votes", 0) or 0) >= 3
        and int(d.get("combined_comments", 0) or 0) >= 2
        and int(d.get("combined_downvotes", 0) or 0) == 0
    ):
        return True

    if (
        downvotes == 0
        and int(d.get("trap_hits", 0) or 0) == 0
        and votes >= 0
        and (
            (source_name in ("arca", "eomisae") and comments >= 8)
            or (source_name in ("ruliweb", "clien", "coolenjoy") and comments >= 10)
        )
    ):
        return True

    # 일반 커뮤니티는 1계정 1회 추천 신뢰도가 높으므로 비추·함정 0일 때 추천만으로 통과 허용
    # (이토랜드는 포인트작 고정 추천 구조이므로 제외)
    if (
        downvotes == 0
        and int(d.get("trap_hits", 0) or 0) == 0
        and source_name != "etoland"
        and (
            (source_name in ("arca", "eomisae") and votes >= 4)
            or (
                source_name in ("ppomppu", "ruliweb", "clien", "coolenjoy", "dogdrip", "dealbada", "fmkorea")
                and votes >= 5
            )
        )
    ):
        return True

    if votes <= 0 or comments <= 0:
        return False
    if downvotes >= 1 and (votes < 3 or votes < downvotes * 3):
        return False

    if source_name == "arca":
        return (votes >= 2 and comments >= 1) or (votes >= 1 and comments >= 4)
    if source_name == "ruliweb":
        return (votes >= 3 and comments >= 1) or (votes >= 1 and comments >= 4)
    if source_name == "ppomppu":
        return votes >= 3 and comments >= 2
    if source_name == "eomisae":
        return (votes >= 2 and comments >= 1) or (votes >= 1 and comments >= 2)
    if source_name in ("dealbada", "clien", "fmkorea", "etoland", "dogdrip", "coolenjoy"):
        return (votes >= 3 and comments >= 1) or (votes >= 2 and comments >= 3)
    return votes >= 2 and comments >= 2


def _has_market_verified_community_bypass(
    d: Dict[str, Any],
    base_title: str,
    *,
    category: str,
    obs_ship_type: str,
    option_key: str,
    is_ambig: bool,
    has_real_market_baseline: bool,
) -> bool:
    """실측 시세 검증이 끝난 비IT 커뮤니티 딜에 한해 엄격 안전선 하에서 추천 대기를 완화한다."""
    if not has_real_market_baseline:
        return False
    if category == "it" or classify_broad_field(base_title) == "it":
        return False
    if is_ambig or _AMBIGUOUS_TRACK_B_RE.search(base_title):
        return False
    if obs_ship_type not in ("free", "wow_free"):
        return False
    if not is_comparable_option_key(option_key):
        return False
    votes = int(d.get("votes", 0) or 0)
    downvotes = int(d.get("downvotes", 0) or 0)
    comments = int(d.get("comments", 0) or 0)
    trap_hits = int(d.get("trap_hits", 0) or 0)
    if votes < 0 or downvotes > 0 or trap_hits > 0:
        return False
    review_cnt = int(d.get("review_count", 0) or 0)
    rating_val = float(d.get("rating_value", 0.0) or 0.0)
    trusted_product = _is_recognized_retail_brand(base_title) or (review_cnt >= 100 and rating_val >= 4.4)
    if trusted_product:
        return True
    return comments >= 2 or (votes >= 1 and comments >= 1)


def _has_track_b_food_reaction(
    d: Dict[str, Any],
    source_name: str,
    base_title: str,
    body_text: str,
) -> bool:
    votes = int(d.get("votes", 0) or 0)
    downvotes = int(d.get("downvotes", 0) or 0)
    comments = int(d.get("comments", 0) or 0)
    if votes < 0:
        return False
    if downvotes >= 2 and not (votes >= 8 and votes >= downvotes * 4):
        return False
    if downvotes >= 1 and votes < 5:
        return False
    if votes >= 5:
        return True
    if downvotes == 0 and votes >= 3 and comments >= 10:
        return True
    if source_name == "dealbada" and downvotes == 0 and votes >= 4 and comments >= 3:
        return True
    return False


def _has_community_hot_reaction(
    d: Dict[str, Any],
    source_name: str,
) -> bool:
    """정가 미표기 딜의 커뮤니티 호응도(비추천 차단 + 추천/댓글 합의) 검증"""
    votes = int(d.get("votes", 0) or 0)
    downvotes = int(d.get("downvotes", 0) or 0)
    comments = int(d.get("comments", 0) or 0)
    if votes < 0:
        return False
    if downvotes >= 1 and votes < 5:
        return False
    if downvotes >= 2 and not (votes >= 8 and votes >= downvotes * 4):
        return False
    if votes >= 5:
        return True
    if downvotes == 0 and (votes >= 3 or (votes >= 1 and comments >= 4)):
        return True
    if source_name == "dealbada" and downvotes == 0 and votes >= 4 and comments >= 3:
        return True
    if source_name == "clien" and downvotes == 0 and (votes >= 4 or (votes >= 3 and comments >= 5)):
        return True
    return False


def _non_it_discount_minimums(sale_price: int, category: str = "general") -> Tuple[int, int]:
    """비-IT 상품의 가격대별 최소 할인율(%)과 최소 절약액(원) 반환. 소액 상품일수록 더 높은 할인율 요구."""
    cat_floor = CATEGORY_MIN_DISCOUNT_MAP.get(category, MIN_HOTDEAL_DISCOUNT_RATE)
    if sale_price < 5_000:
        return max(cat_floor, 30), 1_500
    if sale_price < 10_000:
        return max(cat_floor, 25), 2_000
    if sale_price < 20_000:
        return max(cat_floor, 20), 2_500
    return max(cat_floor, 20), 4_000


def _is_high_ticket_discount(orig_price: int, save_won: int, disc_rate: int) -> bool:
    """30만+ 고가 상품(8%↑ & 3만원↑) 및 100만+ 초고가 상품(7%↑ & 7만원↑) 할인 예외 판별."""
    if orig_price < HIGH_TICKET_MIN_ORIG_PRICE or save_won <= 0 or disc_rate <= 0:
        return False
    if save_won >= IT_HIGH_SAVINGS_MIN_WON and disc_rate >= IT_HIGH_SAVINGS_MIN_RATE:
        return True
    if (
        orig_price >= HIGH_TICKET_LARGE_ORIG_PRICE
        and save_won >= HIGH_TICKET_LARGE_SAVE_MIN_WON
        and disc_rate >= HIGH_TICKET_LARGE_SAVE_MIN_RATE
    ):
        return True
    return False


def _is_paid_shipping_deal(p_info: Dict[str, Any]) -> bool:
    """배송비가 발생하거나 미충족 조건부·유료 배송이면 True 반환."""
    if int(p_info.get("shipping_fee", 0) or 0) > 0:
        return True
    ship_type = str(p_info.get("shipping_type") or "").strip().lower()
    if ship_type == "paid":
        return True
    if ship_type == "conditional":
        cond = str(p_info.get("shipping_condition") or "").strip()
        if cond in ("와우 무료배송", "로켓와우 무료배송") or cond in ROCKET_FRESH_CONDITIONS:
            return False
        m_thr = re.fullmatch(r"([\d,]+)\s*원\s*이상\s*무료배송", cond)
        final_p = int(p_info.get("final_price", 0) or 0)
        if m_thr and final_p >= int(m_thr.group(1).replace(",", "")):
            return False
        return True
    ship_lbl = str(p_info.get("shipping_label") or "").strip()
    if any(k in ship_lbl for k in ("배송비", "착불", "별도", "유료")):
        return True
    return False


def _is_it_item(item: Dict[str, Any]) -> bool:
    return item.get("category") == "it" or item.get("broad_field") == "it"


def _it_shipping(item: Dict[str, Any]) -> str:
    st = str(item.get("shipping_type") or "")
    if int(item.get("shipping_fee") or 0):
        return "paid"
    if st in ("wow_free", "rocket_free", "rocket"):
        return "wow_free"
    return normalize_observed_shipping_type(st, 0, str(item.get("shipping_condition") or ""))


def _resolve_ext_avg_label(raw_label: str, baseline_src: str, obs_days: int) -> str:
    raw = str(raw_label or "").strip()
    src = str(baseline_src or "").strip().lower()
    days = int(obs_days or 0)
    if raw:
        return resolve_verified_comparison_label({"comparison_label": raw, "observed_days": days})
    if src == "lowchart":
        return "3주 평균" if days >= 21 else format_observed_average_label(days)
    return format_observed_average_label(days)


def _it_evidence(proof, price):
    base, low = proof["base"], proof["low"]
    rate = (base - price) * 100 // base
    if proof.get("source") == "lowchart":
        return {
            "it_market": proof, "comparison_label": "3주 평균",
            "observed_days": 21,
            "is_30d_low": price <= low,
            "observed_low_label": "최근 3주 관측 최저가" if price <= low else "최근 3주 관측",
            "evidence_badge": f"3주 평균 {base:,}원보다 {rate}% 저렴",
            "evidence_note": f"로우차트 3주 평균 {base:,}원",
        }
    days = int(proof.get("days") or 0)
    comp_lbl = "30일 관측 중앙값" if days >= 30 else (f"최근 {days}일 관측 중앙값" if days >= 7 else "")
    obs_low_lbl = (
        ("30일 관측 최저가" if days >= 30 else f"최근 {days}일 관측 최저가")
        if (days >= 7 and price <= low)
        else ""
    )
    return {
        "it_market": proof,
        "comparison_label": comp_lbl,
        "observed_days": days,
        "is_30d_low": days >= 7 and price <= low,
        "observed_low_label": obs_low_lbl,
        "evidence_badge": f"{comp_lbl} {base:,}원보다 {rate}% 저렴" if comp_lbl else "",
        "evidence_note": f"{comp_lbl} {base:,}원" if comp_lbl else "",
    }


def evaluate_deal_quality(
    d: Dict[str, Any],
    source_name: str,
    p_info: Dict[str, Any],
    base_title: str,
    body_text: str,
    option_key: str = "",
    price_db: Optional[PriceHistoryDB] = None,
    comment_texts: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    투트랙 + 카테고리별 품질 게이트 평가.
    - Track A: 명시적 정상가 검증 + 기본 전 카테고리 최소 20% 할인
      (30%+ 검증 할인은 비추천 가드만 통과하면 추천/댓글 수와 무관하게 즉시 통과,
       15,000원 이하 식품/생필품 무료·와우배송 미끼 상품은 15%+ 허용,
       정가 30만원 이상 고가 상품은 12%+ & 5만원+ 절약 또는 10%+ & 10만원+ 절약 예외 허용)
    - Track B1: 정상가 미확인 딜 중 30일 DB 관측(5일+ 중앙값) 대비 20%+ 하락 검증
    - Track B2: ENABLE_TRACK_B2_NO_ORIG_FOOD 활성화 시에만 동작 (기본 False)
    - Track B3: ENABLE_COMMUNITY_HOT_NO_ORIG 활성화 시 커뮤니티 고호응 + 가치신호 확인 인기딜 통과 ('커뮤니티 반응 높음' 배지)
    반환 dict: {passed, reason, track, category, evidence_badge, evidence_note, baseline_price, observed_disc_rate, effective_unit_display, is_30d_low}
    """
    category = classify_deal_category(base_title, body_text)
    ship_fee = int(p_info.get("shipping_fee", 0) or 0)
    final_p = int(p_info.get("final_price", 0) or 0)
    orig_p = int(p_info.get("orig_price", 0) or 0)
    disc_rate = int(p_info.get("discount_rate", 0) or 0)
    ship_type = str(p_info.get("shipping_type") or "")
    total_p = final_p + ship_fee if ship_fee > 0 else final_p

    is_ambig, _ = has_ambiguous_option_or_price(base_title, body_text, sale_price=final_p)
    obs_ship_type = normalize_observed_shipping_type(
        ship_type,
        ship_fee,
        shipping_condition=str(p_info.get("shipping_condition") or ""),
    )
    unit_metrics = compute_effective_unit_metrics(base_title, total_p, body_text=body_text)
    effective_unit_display = str(unit_metrics.get("display_unit") or "")
    sentiment = analyze_comment_sentiment(comment_texts)
    unit_bucket = ""
    unit_vs_median_ratio = 0.0
    unit_percentile_p10 = False
    ub_stats: Optional[Dict[str, Any]] = None
    cur_u = 0.0
    if price_db is not None and not is_ambig and isinstance(unit_metrics, dict):
        mt = str(unit_metrics.get("metric_type") or "").strip()
        mv = unit_metrics.get("metric_value")
        if mt and mv is not None:
            try:
                cur_u = float(mv)
            except (TypeError, ValueError):
                cur_u = 0.0
            if cur_u > 0:
                cand_ub = classify_unit_bucket(base_title, mt)
                if cand_ub and is_valid_unit_bucket_value(cand_ub, mt, cur_u):
                    ub_stats = price_db.get_unit_bucket_stats(
                        cand_ub,
                        mt,
                        days=30,
                        min_samples=6,
                        exclude_option_key=option_key,
                    )
                    if ub_stats and float(ub_stats.get("p50") or 0) > 0:
                        unit_bucket = cand_ub
                        unit_vs_median_ratio = round(cur_u / float(ub_stats["p50"]), 3)
                        unit_percentile_p10 = bool(cur_u <= float(ub_stats.get("p10") or 0))

    eval_ctx = dict(d)
    if "trap_hits" not in eval_ctx:
        eval_ctx["trap_hits"] = sentiment["trap_hits"]

    is_30d_low = False
    observed_low_label = ""
    price_rarity: Dict[str, Any] = {}
    rarity_label = ""
    if (
        price_db is not None
        and not is_ambig
        and is_comparable_option_key(option_key)
        and obs_ship_type in ("free", "paid", "wow_free")
        and total_p >= 1000
    ):
        low_base = price_db.get_observed_baseline(
            option_key,
            shipping_type=obs_ship_type,
            days=30,
            min_days=2,
        )
        if low_base and total_p < int(low_base["min_price"]):
            obs_days = int(low_base.get("distinct_days", 0) or 0)
            drop_won = int(low_base["min_price"]) - total_p
            if obs_days >= 7:
                is_30d_low = True
                observed_low_label = "30일 관측 최저가" if obs_days >= 30 else f"{obs_days}일 관측 최저가"
            elif obs_days >= 2 and drop_won >= 500:
                is_30d_low = False
                observed_low_label = f"직전 관측가보다 {drop_won:,}원↓ ({obs_days}일)"
        rarity_fn = getattr(price_db, "get_price_rarity", None)
        if callable(rarity_fn):
            price_rarity = rarity_fn(option_key, obs_ship_type, total_p) or {}
            rarity_label = str(price_rarity.get("rarity_label") or "")

    base_res: Dict[str, Any] = {
        "passed": False,
        "reason": "low_discount",
        "track": "",
        "category": category,
        "evidence_badge": observed_low_label if is_30d_low else "",
        "evidence_note": (
            f"🏆 {observed_low_label}"
            if is_30d_low
            else (f"📉 {observed_low_label}" if observed_low_label else "")
        ),
        "baseline_price": 0,
        "observed_disc_rate": 0,
        "effective_unit_display": effective_unit_display,
        "total_price": total_p,
        "unit_metrics": unit_metrics,
        "is_ambiguous": is_ambig,
        "obs_ship_type": obs_ship_type,
        "is_30d_low": is_30d_low,
        "observed_low_label": observed_low_label,
        "price_rarity": price_rarity,
        "rarity_label": rarity_label,
        "positive_hits": sentiment["positive_hits"],
        "trap_hits": sentiment["trap_hits"],
        "sentiment_bonus": sentiment["sentiment_bonus"],
        "unit_bucket": unit_bucket,
        "unit_vs_median_ratio": unit_vs_median_ratio,
        "unit_percentile_p10": unit_percentile_p10,
    }

    low_title = base_title.lower()
    if any(kw in low_title for kw in PROMO_SKIP_KEYWORDS) or toss_sharelink.TOSS_ROUNDUP_TITLE_RE.search(base_title):
        base_res["reason"] = "permanent"
        return base_res

    votes = int(d.get("votes", 0) or 0)
    downvotes = int(d.get("downvotes", 0) or 0)
    if (
        votes < 0
        or (downvotes >= 2 and votes < downvotes * 2)
        or (downvotes >= 6 and downvotes >= votes * 2)
    ):
        base_res["reason"] = "permanent"
        return base_res

    if not ALLOW_PAID_SHIPPING and _is_paid_shipping_deal(p_info):
        base_res["reason"] = "paid_shipping"
        return base_res

    # IT는 판매자 정가, 추천 수, 고가 예외만으로 통과시키지 않는다.
    if category == "it" or classify_broad_field(base_title) == "it":
        base_res.update(category="it", is_30d_low=False, observed_low_label="", rarity_label="",
                        price_rarity={}, evidence_badge="", evidence_note="", obs_ship_type=_it_shipping(p_info))
        em_it = d.get("enuri_market") if isinstance(d.get("enuri_market"), dict) else {}
        if em_it.get("is_fake_discount"):
            base_res["reason"] = "low_discount"
            return base_res
        if is_ambig or _AMBIGUOUS_TRACK_B_RE.search(base_title) or final_p < 1000 or sentiment["trap_hits"] >= 2:
            base_res["reason"] = "wait"
            base_res["wait_reason"] = "wait_ambiguous_option" if (is_ambig or _AMBIGUOUS_TRACK_B_RE.search(base_title)) else "wait_it_unverified"
            return base_res
        if source_name in COMMUNITY_REACTION_SOURCES and not _has_verified_reaction(
                eval_ctx, source_name, base_title, body_text):
            base_res["reason"] = "wait"
            base_res["wait_reason"] = "wait_low_reaction"
            return base_res
        def _it_live_search(keyword: str, limit: int = 10):
            if not _consume_search_api_budget(f"it_verify:{keyword}"):
                return {"rCode": "-1", "message": "search_budget_exceeded"}
            return coupang_api.search_products(keyword, limit=limit, caller=f"it_verify:{keyword}", purpose="verify")

        proof, reason = it_market.verify(
            price_db, option_key, d.get("item_id"), base_res["obs_ship_type"],
            final_p, datetime.now(KST), _fetch_discovery_page, require_quote=True,
            live_price_search=_it_live_search if price_db is not None else None,
            title=base_title,
            skip_lowchart=_is_http_block_cooldown(_is_source_blocked_this_run("lowchart", price_db)),
        )
        if reason:
            base_res["reason"] = reason
            return base_res
        base = proof["base"]
        base_res.update(_it_evidence(proof, final_p))
        base_res.update(passed=True, reason="ok", track="B1", use_market_baseline=True,
                        baseline_price=base, observed_disc_rate=(base - final_p) * 100 // base)
        return base_res

    # Track A: 명시적 정상가 + 판매가 검증 구간
    if orig_p > final_p >= 1000:
        req_rate, req_save = _non_it_discount_minimums(final_p, category)
        save_amt = orig_p - final_p
        has_own_3d_prior = False
        own_med_2x_cap = 0
        own_med_days = 0
        own_med_samples = 0
        if price_db is not None and is_comparable_option_key(option_key) and obs_ship_type in ("free", "paid", "wow_free"):
            ship_filter: Any = ("free", "wow_free") if obs_ship_type in ("free", "wow_free") else obs_ship_type
            own_prior = price_db.get_prior_price_stats(option_key, shipping_type=ship_filter, days=30)
            if own_prior and own_prior["distinct_days"] >= 3 and own_prior["median_price"] >= 1000:
                has_own_3d_prior = True
                own_med = int(own_prior["median_price"])
                own_med_days = int(own_prior.get("distinct_days", 0) or 0)
                own_med_samples = int(own_prior.get("sample_count", 0) or 0)
                if orig_p >= own_med * 2:
                    if total_p * 100 > own_med * 90:
                        base_res["reason"] = "low_discount"
                        base_res["baseline_price"] = own_med
                        base_res["observed_disc_rate"] = max(0, (own_med - total_p) * 100 // own_med)
                        return base_res
                    own_med_2x_cap = own_med
                elif own_med < orig_p:
                    # 2배 미만 부풀린 판매자 정가(#942 유형)도 로컬 3일+ 실측 중앙값으로 보정해 반값 과장 차단
                    own_med_2x_cap = own_med
        high_ticket_save = _is_high_ticket_discount(orig_p, save_amt, disc_rate)

        if (disc_rate < req_rate or save_amt < req_save) and not high_ticket_save:
            base_res["reason"] = "low_discount"
            return base_res

        eff_orig = orig_p
        eff_disc = disc_rate
        eff_save = save_amt
        is_recognized_brand = _is_recognized_retail_brand(base_title)
        comp_price = int(d.get("comparison_price") or 0)
        comments_cnt = int(d.get("comments", 0) or 0)
        price_cond = str(p_info.get("price_condition") or "")
        has_coupon_flag = ("쿠폰" in price_cond) or ("쿠폰" in base_title)

        # 검증된 시장 평소 판매가(로우차트 3주 평균·딜바고 30일 평균)로 모든 브랜드·가격대 검증 및 기준가 보정
        if comp_price >= 1000:
            baseline_src_str = str(d.get("baseline_source") or "").strip()
            obs_days_a = int(d.get("observed_days") or 0) or (21 if baseline_src_str.lower() == "lowchart" else 0)
            comp_lbl = _resolve_ext_avg_label(str(d.get("comparison_label") or ""), baseline_src_str, obs_days_a)
            if comp_price <= final_p:
                base_res["reason"] = "low_discount"
                base_res["baseline_price"] = comp_price
                base_res["observed_disc_rate"] = 0
                base_res["use_market_baseline"] = True
                base_res["comparison_label"] = comp_lbl
                base_res["observed_days"] = obs_days_a
                if baseline_src_str:
                    base_res["baseline_source"] = baseline_src_str
                return base_res
            if comp_price < orig_p:
                real_disc = (comp_price - final_p) * 100 // comp_price
                real_save = comp_price - final_p
                real_high_ticket = _is_high_ticket_discount(comp_price, real_save, real_disc)
                if (real_disc < req_rate or real_save < req_save) and not real_high_ticket:
                    base_res["reason"] = "low_discount"
                    base_res["baseline_price"] = comp_price
                    base_res["observed_disc_rate"] = max(0, real_disc)
                    base_res["use_market_baseline"] = True
                    base_res["comparison_label"] = comp_lbl
                    base_res["observed_days"] = obs_days_a
                    if baseline_src_str:
                        base_res["baseline_source"] = baseline_src_str
                    return base_res
                eff_orig = comp_price
                eff_disc = real_disc
                eff_save = real_save
                base_res["baseline_price"] = comp_price
                base_res["observed_disc_rate"] = max(0, real_disc)
                base_res["use_market_baseline"] = True
                base_res["comparison_label"] = comp_lbl
                base_res["observed_days"] = obs_days_a
                if baseline_src_str:
                    base_res["baseline_source"] = baseline_src_str
            else:
                base_res["comparison_label"] = comp_lbl
                base_res["observed_days"] = obs_days_a
                if baseline_src_str:
                    base_res["baseline_source"] = baseline_src_str
        elif own_med_2x_cap > final_p:
            real_disc = (own_med_2x_cap - final_p) * 100 // own_med_2x_cap
            real_save = own_med_2x_cap - final_p
            own_med_lbl = format_observed_median_label(own_med_days, own_med_samples)
            if (real_disc >= req_rate and real_save >= req_save) or _is_high_ticket_discount(own_med_2x_cap, real_save, real_disc):
                eff_orig = own_med_2x_cap
                eff_disc = real_disc
                eff_save = real_save
                base_res["baseline_price"] = own_med_2x_cap
                base_res["observed_disc_rate"] = max(0, real_disc)
                base_res["use_market_baseline"] = bool(own_med_lbl)
                base_res["comparison_label"] = own_med_lbl
                base_res["observed_days"] = own_med_days
                base_res["sample_count"] = own_med_samples
                base_res["list_price"] = orig_p
            else:
                base_res["reason"] = "low_discount"
                base_res["baseline_price"] = own_med_2x_cap
                base_res["observed_disc_rate"] = max(0, real_disc)
                base_res["use_market_baseline"] = bool(own_med_lbl)
                base_res["comparison_label"] = own_med_lbl
                base_res["observed_days"] = own_med_days
                base_res["sample_count"] = own_med_samples
                base_res["list_price"] = orig_p
                return base_res
        elif not is_recognized_brand and disc_rate >= 40:
            nm = d.get("naver_market") if isinstance(d.get("naver_market"), dict) else {}
            em = d.get("enuri_market") if isinstance(d.get("enuri_market"), dict) else {}
            if nm.get("is_fake_discount") or em.get("is_fake_discount"):
                base_res["reason"] = "low_discount"
                return base_res
            if (
                not has_own_3d_prior
                and disc_rate >= 45
                and unit_vs_median_ratio >= 1.15
                and votes < 5
            ):
                base_res["reason"] = "low_discount"
                return base_res
            if not has_own_3d_prior and not (nm.get("is_strong_market_deal") or em.get("is_strong_market_deal")):
                if (disc_rate >= 55 or (disc_rate >= 50 and has_coupon_flag)) and votes < 10 and comments_cnt < 20:
                    base_res["reason"] = "wait"
                    base_res["wait_reason"] = "wait_unverified_high_disc"
                    return base_res

        nm_top = d.get("naver_market") if isinstance(d.get("naver_market"), dict) else {}
        em_top = d.get("enuri_market") if isinstance(d.get("enuri_market"), dict) else {}
        ext_fake_top = bool(nm_top.get("is_fake_discount") or em_top.get("is_fake_discount"))
        ext_strong_top = bool(nm_top.get("is_strong_market_deal") or em_top.get("is_strong_market_deal"))
        if comp_price < 1000 and own_med_2x_cap <= final_p and ext_fake_top:
            base_res["reason"] = "low_discount"
            return base_res

        eff_high_ticket_save = _is_high_ticket_discount(eff_orig, eff_save, eff_disc)

        has_real_market_baseline = bool(
            (comp_price >= 1000 and comp_price > final_p)
            or has_own_3d_prior
            or ext_strong_top
        )
        if source_name in COMMUNITY_REACTION_SOURCES:
            if _has_verified_reaction(eval_ctx, source_name, base_title, body_text) or _has_market_verified_community_bypass(
                eval_ctx,
                base_title,
                category=category,
                obs_ship_type=obs_ship_type,
                option_key=option_key,
                is_ambig=is_ambig,
                has_real_market_baseline=has_real_market_baseline,
            ):
                base_res.update({"passed": True, "reason": "ok", "track": "A"})
                return base_res
            base_res["reason"] = "wait"
            base_res["wait_reason"] = "wait_low_reaction"
            return base_res

        if eff_disc >= STRONG_HOTDEAL_DISCOUNT_RATE and (downvotes < 3 or votes >= 2):
            base_res.update({"passed": True, "reason": "ok", "track": "A"})
            return base_res
        if eff_disc >= AUTO_PASS_DISCOUNT_RATE and (downvotes < 2 or votes >= 2):
            base_res.update({"passed": True, "reason": "ok", "track": "A"})
            return base_res
        if (eff_orig >= 1_000_000 or final_p >= 1_000_000) and eff_disc >= MIN_HOTDEAL_DISCOUNT_RATE and (downvotes < 3 or votes >= 2):
            base_res.update({"passed": True, "reason": "ok", "track": "A"})
            return base_res
        if eff_high_ticket_save and (downvotes < 3 or votes >= 2):
            base_res.update({"passed": True, "reason": "ok", "track": "A"})
            return base_res
        if _has_verified_reaction(eval_ctx, source_name, base_title, body_text):
            base_res.update({"passed": True, "reason": "ok", "track": "A"})
            return base_res

        base_res["reason"] = "wait"
        base_res["wait_reason"] = "wait_low_reaction"
        return base_res

    # Track B: 정상가 미확인 딜 (판매가 >= 1,000원 필수)
    if final_p < 1000:
        base_res["reason"] = "low_discount"
        return base_res

    if is_ambig or _AMBIGUOUS_TRACK_B_RE.search(base_title):
        base_res["reason"] = "wait"
        base_res["wait_reason"] = "wait_ambiguous_option"
        return base_res

    if source_name in ("jirum", "dealbago", "dealbago_comm", "whatdeal", "ohmyget", "ohmyget_rss", "hotdealmoeum", "lowchart", "dealspot") or int(d.get("comparison_price") or 0) >= 1000:
        avg = int(d.get("comparison_price") or 0)
        baseline_src = str(d.get("baseline_source") or "").strip().lower()
        obs_days_b = int(d.get("observed_days") or 0) or (21 if baseline_src == "lowchart" else 0)
        comparison_label = _resolve_ext_avg_label(str(d.get("comparison_label") or ""), baseline_src, obs_days_b)
        comparison_source = "딜바고 동일 옵션" if baseline_src == "dealbago" else "로우차트 동일 옵션"
        base_res["observed_days"] = obs_days_b
        if price_db is not None and avg > final_p and obs_ship_type in ("free", "wow_free") and is_comparable_option_key(option_key):
            own_base = price_db.get_prior_price_stats(
                option_key,
                shipping_type=("free", "wow_free"),
                days=30,
            )
            if own_base and own_base["distinct_days"] >= 3 and 1000 <= own_base["median_price"] < avg:
                own_days_b = int(own_base.get("distinct_days", 0) or 0)
                own_samples_b = int(own_base.get("sample_count", 0) or 0)
                avg = int(own_base["median_price"])
                comparison_label = format_observed_median_label(own_days_b, own_samples_b)
                comparison_source = f"자체 {own_days_b}일 관측"
                base_res["observed_days"] = own_days_b
                base_res["sample_count"] = own_samples_b
        if avg > final_p and obs_ship_type in ("free", "wow_free") and is_comparable_option_key(option_key):
            drop = (avg - final_p) * 100 // avg
            save_won = avg - final_p
            base_res["baseline_price"] = avg
            base_res["observed_disc_rate"] = drop
            high_ticket_drop = _is_high_ticket_discount(avg, save_won, drop)
            tier_rate, tier_save = _non_it_discount_minimums(final_p, category)
            if source_name == "lowchart":
                if not _lowchart_candidate_allowed(base_title, category, d):
                    return base_res
                req_drop = max(LOWCHART_MIN_DISCOUNT_RATE, tier_rate)
                req_savings = max(LOWCHART_MIN_SAVINGS_WON, tier_save)
            elif source_name == "dealbago":
                req_drop = DEALBAGO_IT_MIN_DISCOUNT_RATE if category == "it" else max(DEALBAGO_MIN_DISCOUNT_RATE, tier_rate)
                req_savings = max(DEALBAGO_MIN_SAVINGS_WON, tier_save)
            else:
                req_drop = tier_rate
                req_savings = tier_save
            if (drop >= req_drop and save_won >= req_savings) or high_ticket_drop:
                if source_name in COMMUNITY_REACTION_SOURCES and not (
                    _has_verified_reaction(eval_ctx, source_name, base_title, body_text)
                    or _has_market_verified_community_bypass(
                        eval_ctx,
                        base_title,
                        category=category,
                        obs_ship_type=obs_ship_type,
                        option_key=option_key,
                        is_ambig=is_ambig,
                        has_real_market_baseline=True,
                    )
                ):
                    base_res["reason"] = "wait"
                    base_res["wait_reason"] = "wait_low_reaction"
                    return base_res
                base_res.update(passed=True, reason="ok", track="B", comparison_label=comparison_label,
                                evidence_badge=f"{comparison_label} 대비 {drop}%↓" if comparison_label else "",
                                evidence_note=f"{comparison_source} {comparison_label} {avg:,}원" if comparison_label else "")
        elif 0 < avg <= final_p:
            base_res["baseline_price"] = avg
            base_res["observed_disc_rate"] = 0
            base_res["use_market_baseline"] = True
            base_res["comparison_label"] = comparison_label
            if baseline_src:
                base_res["baseline_source"] = baseline_src
        return base_res

    # Track B1: 동일 확정 옵션/구성 + 확정 배송 조건 30일(7일·10회 이상 관측) 중앙값 대비 할인 검증
    if price_db is not None and is_comparable_option_key(option_key) and obs_ship_type in ("free", "paid", "wow_free"):
        baseline = price_db.get_observed_baseline(
            option_key,
            shipping_type=obs_ship_type,
            days=30,
            min_days=7,
        )
        b_days = int(baseline.get("distinct_days", 0) or 0) if baseline else 0
        b_samples = int(baseline.get("sample_count", 0) or 0) if baseline else 0
        b_comp_lbl = format_observed_median_label(b_days, b_samples) if baseline else ""
        if baseline and b_comp_lbl and baseline["median_price"] > total_p:
            med_p = int(baseline["median_price"])
            b_min = int(baseline.get("min_price") or 0)
            b_max = int(baseline.get("max_price") or 0)
            b_spike = b_min >= 1000 and (
                (b_max >= b_min * 4 and med_p * 10 >= b_min * 25)
                or (med_p * 10 >= b_min * 30)
            )
            obs_disc = (med_p - total_p) * 100 // med_p
            obs_save = med_p - total_p
            req_obs_disc, req_obs_save = _non_it_discount_minimums(total_p, category)
            high_ticket_b1 = _is_high_ticket_discount(med_p, obs_save, obs_disc)
            if not b_spike and ((obs_disc >= req_obs_disc and obs_save >= req_obs_save) or high_ticket_b1):
                if source_name in COMMUNITY_REACTION_SOURCES and not (
                    _has_verified_reaction(eval_ctx, source_name, base_title, body_text)
                    or _has_market_verified_community_bypass(
                        eval_ctx,
                        base_title,
                        category=category,
                        obs_ship_type=obs_ship_type,
                        option_key=option_key,
                        is_ambig=is_ambig,
                        has_real_market_baseline=True,
                    )
                ):
                    base_res["reason"] = "wait"
                    base_res["wait_reason"] = "wait_low_reaction"
                    return base_res
                base_res.update({
                    "passed": True,
                    "reason": "ok",
                    "track": "B",
                    "comparison_label": b_comp_lbl,
                    "evidence_badge": f"{b_comp_lbl} {obs_disc}%↓",
                    "evidence_note": f"{b_comp_lbl} {med_p:,}원 ({b_days}일 관측)",
                    "baseline_price": med_p,
                    "observed_days": b_days,
                    "sample_count": b_samples,
                    "observed_disc_rate": obs_disc,
                })
                return base_res

    # Track B4: 정가 미표기 딜 중 동종 표준 단가(30일 6종+ 중앙값) 대비 22%+ 저렴 시 구출
    if (
        price_db is not None
        and obs_ship_type in ("free", "wow_free")
        and final_p >= 5000
        and not _UNIT_ANOMALY_NOISE_RE.search(low_title)
        and ub_stats is not None
        and float(ub_stats.get("p50") or 0) > 0
        and cur_u > 0
        and cur_u <= float(ub_stats["p50"]) * 0.78
    ):
        b4_own_prior = (
            price_db.get_prior_price_stats(
                option_key,
                shipping_type=("free", "wow_free"),
                days=30,
            )
            if is_comparable_option_key(option_key)
            else None
        )
        b4_own_blocked = False
        if b4_own_prior:
            b4_own_days = int(b4_own_prior.get("distinct_days", 0) or 0)
            b4_own_med = int(b4_own_prior.get("median_price", 0) or 0)
            if b4_own_days >= 5 or (b4_own_med >= 1000 and total_p > int(b4_own_med * 0.88)):
                b4_own_blocked = True
        est_base = int(round(final_p * (float(ub_stats["p50"]) / cur_u)))
        raw_unit_disc = (est_base - final_p) * 100 // est_base if est_base > final_p else 0
        if not b4_own_blocked and est_base > final_p and 22 <= raw_unit_disc <= UNIT_ANOMALY_MAX_PLAUSIBLE_DROP_PCT:
            unit_disc = raw_unit_disc
            if source_name in COMMUNITY_REACTION_SOURCES and not _has_verified_reaction(eval_ctx, source_name, base_title, body_text):
                base_res["reason"] = "wait"
                return base_res
            sample_cnt = int(ub_stats.get("sample_count", 0) or 0)
            base_res.update({
                "passed": True,
                "reason": "ok",
                "track": "B4",
                "baseline_price": est_base,
                "observed_disc_rate": unit_disc,
                "comparison_label": "동종 평균단가",
                "evidence_badge": f"동종 단가 대비 {unit_disc}%↓",
                "evidence_note": f"동종 {sample_cnt}종 평균단가 대비 {unit_disc}%↓",
            })
            return base_res

    # Track B2: 식품/반복소비재 단일 구성 단가 + 확정 배송 + 반응 게이트 (기본 비활성화)
    if ENABLE_TRACK_B2_NO_ORIG_FOOD and category == "food" and effective_unit_display:
        if obs_ship_type not in ("free", "paid", "wow_free"):
            base_res["reason"] = "wait"
            base_res["wait_reason"] = "wait_shipping_unclear"
            return base_res
        if _has_track_b_food_reaction(d, source_name, base_title, body_text):
            ship_note = f"배송포함 {effective_unit_display}" if ship_fee > 0 else effective_unit_display
            src_kr = get_source_label(source_name)
            votes_n = int(d.get("votes", 0) or 0)
            comments_n = int(d.get("comments", 0) or 0)
            stat_parts: List[str] = []
            if votes_n > 0:
                stat_parts.append(f"추천 {votes_n}")
            if comments_n > 0:
                stat_parts.append(f"댓글 {comments_n}")
            stat_str = " · ".join(stat_parts) if stat_parts else "반응 확인"
            base_res.update({
                "passed": True,
                "reason": "ok",
                "track": "B",
                "evidence_badge": f"{src_kr} 인기",
                "evidence_note": f"{ship_note} · {src_kr} {stat_str}",
            })
            return base_res
        base_res["reason"] = "wait"
        base_res["wait_reason"] = "wait_low_reaction"
        return base_res

    # Track B3: 정가 미표기라도 커뮤니티 추천·댓글 호응이 확실한 인기딜 ('반응 높음' 솔직 표기)
    if ENABLE_COMMUNITY_HOT_NO_ORIG:
        if obs_ship_type not in ("free", "paid", "wow_free"):
            base_res["reason"] = "wait"
            base_res["wait_reason"] = "wait_shipping_unclear"
            return base_res
        if not effective_unit_display and re.search(
            r"\d+(?:\.\d+)?\s*(?:kg|g|ml|l|개입|개|병|팩|봉|캔|롤|매)\s*[,/]\s*\d+(?:\.\d+)?\s*(?:kg|g|ml|l|개입|개|병|팩|봉|캔|롤|매)",
            base_title.lower(),
        ):
            base_res["reason"] = "wait"
            base_res["wait_reason"] = "wait_unit_parse_failed"
            return base_res
        votes_n = int(d.get("votes", 0) or 0)
        downvotes_n = int(d.get("downvotes", 0) or 0)
        comments_n = int(d.get("comments", 0) or 0)
        unit_consumable_hot = (
            category in ("food", "living")
            and bool(effective_unit_display)
            and downvotes_n == 0
            and (comments_n >= 3 or votes_n >= 2)
        )
        if _has_community_hot_reaction(d, source_name) or unit_consumable_hot:
            has_value_signal = bool(effective_unit_display) or bool(
                extract_best_reaction_quote(comment_texts or [], body_text=body_text)
            )
            if votes_n >= 5 or has_value_signal:
                src_kr = get_source_label(source_name)
                stat_parts: List[str] = []
                if votes_n > 0:
                    stat_parts.append(f"추천 {votes_n}")
                if comments_n > 0:
                    stat_parts.append(f"댓글 {comments_n}")
                stat_str = " · ".join(stat_parts) if stat_parts else "반응 확인"
                ship_note = ""
                if effective_unit_display:
                    ship_note = f"배송포함 {effective_unit_display}" if ship_fee > 0 else effective_unit_display
                ev_note = f"{ship_note} · {src_kr} {stat_str}" if ship_note else f"{src_kr} {stat_str}"
                base_res.update({
                    "passed": True,
                    "reason": "ok",
                    "track": "B",
                    "evidence_badge": f"{src_kr} 반응 높음",
                    "evidence_note": ev_note,
                })
                return base_res
        elif downvotes_n == 0 and (votes_n >= 2 or comments_n >= 4):
            base_res["reason"] = "wait"
            base_res["wait_reason"] = "wait_no_baseline"
            return base_res

    base_res["reason"] = "low_discount"
    return base_res


def is_quality_hotdeal(
    d: Dict[str, Any],
    source_name: str,
    p_info: Dict[str, Any],
    base_title: str,
    body_text: str,
) -> Tuple[bool, str]:
    """기존 2-튜플 시그니처 호환 래퍼"""
    res = evaluate_deal_quality(d, source_name, p_info, base_title, body_text)
    return bool(res["passed"]), str(res["reason"])


def _drop_ocr_cache_entry(ocr_cache: Dict[str, Any], deal_id: str) -> None:
    if deal_id in ocr_cache:
        ocr_cache.pop(deal_id, None)
        save_ocr_cache(ocr_cache)


def _can_reenter_recent_product(
    product_id: str,
    option_key: str,
    total_price: int,
    price_db: PriceHistoryDB,
) -> Tuple[bool, float]:
    """최근 14일 내 동일 product_id라도 같은 옵션 5%+ 추가 하락 또는 확실히 다른 옵션이면 재진입 허용"""
    last_pub = price_db.get_last_published(option_key)
    if last_pub is not None:
        return price_db.should_reenter_price_drop(
            option_key,
            total_price,
            drop_pct=PRICE_DROP_REENTRY_PCT,
            window_days=PRODUCT_DEDUP_DAYS,
        )
    if (":vid:" in option_key or ":iid:" in option_key) and product_id:
        now_dt = datetime.now(KST)
        with price_db._connect() as conn:
            rows = conn.execute(
                "SELECT option_key, total_price, published_at FROM published_prices "
                "WHERE product_id = ? ORDER BY published_at DESC",
                (str(product_id),),
            ).fetchall()
        recent_rows: List[Tuple[str, int]] = []
        for row in rows:
            prev_p = int(row["total_price"] or 0)
            if prev_p <= 0:
                continue
            try:
                pub_dt = datetime.fromisoformat(str(row["published_at"] or ""))
                if pub_dt.tzinfo is None:
                    pub_dt = pub_dt.replace(tzinfo=KST)
            except Exception:
                continue
            if (now_dt - pub_dt).total_seconds() <= PRODUCT_DEDUP_DAYS * 86400:
                recent_rows.append((str(row["option_key"] or ""), prev_p))
        if not recent_rows:
            return False, 0.0

        def _opt_kind(k: str) -> str:
            if ":vid:" in k:
                return "vid"
            if ":iid:" in k:
                return "iid"
            return ""

        cur_kind = _opt_kind(option_key)
        if (
            cur_kind
            and all(_opt_kind(ok) == cur_kind for ok, _ in recent_rows)
            and total_price > 0
            and all(abs(total_price - pp) * 100.0 / pp >= 10.0 for _, pp in recent_rows)
        ):
            return True, 0.0

        min_prev = min(pp for _, pp in recent_rows)
        if total_price > 0 and total_price < min_prev:
            actual_drop = (min_prev - total_price) * 100.0 / min_prev
            if actual_drop >= PRICE_DROP_REENTRY_PCT:
                return True, round(actual_drop, 1)
    return False, 0.0


def _format_mega_log_tag(item: Dict[str, Any]) -> str:
    reason = _build_breaking_reason(item)
    if "동시" in reason:
        return "다중 커뮤니티 동시 대란"
    if "급폭발" in reason:
        return "단시간 반응 급폭발 대란"
    if reason:
        return "커뮤니티 대란"
    if is_low_price_solo_bait(item):
        return "초저가 35%+ 미끼"
    return "대란 속보"


def _safe_cb_data(prefix: str, value: str, max_bytes: int = 64) -> str:
    """Telegram callback_data 64 UTF-8 바이트 제한 안전 절삭."""
    raw = str(value or "").strip()
    prefix_bytes = len(prefix.encode("utf-8"))
    budget = max(1, max_bytes - prefix_bytes)
    out = []
    used = 0
    for ch in raw:
        ch_b = len(ch.encode("utf-8"))
        if used + ch_b > budget:
            break
        out.append(ch)
        used += ch_b
    return prefix + "".join(out)


def _keyword_dm_dedup_info(item: Dict[str, Any]) -> Tuple[str, float]:
    offer = deal_quality.unit_offer(item)
    if offer:
        return "unit:" + offer[0], float(offer[1])
    total = int(item.get("sale_price") or 0) + int(item.get("shipping_fee") or 0)
    opt = str(item.get("option_key") or "").strip()
    if opt:
        return "opt:" + opt, float(total)
    pid = str(item.get("product_id") or "").strip()
    if pid:
        return "pid:" + pid, float(total)
    title_norm = normalize_alert_keyword(str(item.get("clean_title") or ""))
    return ("title:" + title_norm if title_norm else ""), float(total)


def notify_keyword_subscribers(
    item: Dict[str, Any],
    alerts: Optional[List[Dict[str, Any]]] = None,
    notified_deal_ids: Optional[Set[str]] = None,
    *,
    price_db: Optional[PriceHistoryDB] = None,
    now_ts: Optional[float] = None,
) -> int:
    """등록된 구독자 맞춤 키워드(동의어·가격상한·할인율·제외어 반영) 매칭 시 리치 DM 즉시 발송."""
    if alerts is None or not alerts:
        return 0
    clean_title = str(item.get("clean_title") or "").strip()
    deeplink = str(item.get("deeplink") or "").strip()
    if not clean_title or not deeplink:
        return 0
    dm_title = deal_quality.display_title(clean_title) or clean_title

    deal_id = str(item.get("deal_id") or "").strip()
    if notified_deal_ids is not None and deal_id and deal_id in notified_deal_ids:
        return 0

    sale_p = int(item.get("sale_price", 0) or 0)
    orig_p = int(item.get("orig_price", 0) or 0)
    disc_r = int(item.get("discount_rate", 0) or 0)
    prod_id = str(item.get("product_id") or "").strip()

    matched = match_alerts_for_deal(
        clean_title,
        alerts,
        sale_price=sale_p,
        discount_rate=disc_r,
        product_id=prod_id,
        option_key=str(item.get("option_key") or ""),
        shipping_fee=int(item.get("shipping_fee", 0) or 0),
    )
    if not matched:
        return 0

    dedup_key, dedup_unit_price = _keyword_dm_dedup_info(item)
    ts_val = float(now_ts if now_ts is not None else time.time())

    ship_lbl = str(item.get("shipping_label") or "").strip()
    unit_info = _verified_unit_info(item)
    reaction_txt = str(item.get("reaction_text") or "").strip()
    if len(reaction_txt) > 70:
        reaction_txt = reaction_txt[:69].rstrip() + "…"
    raw_img = str(item.get("img_url") or "").strip()
    img_url = raw_img if raw_img.startswith(("http://", "https://")) else None
    src_kr = get_source_label(str(item.get("source") or ""))

    comp_label_dm = str(item.get("comparison_label") or "").strip()
    is_toss_dm = (
        str(item.get("mall") or "").strip().lower() == "toss"
        or toss_sharelink.is_official_toss_sharelink(deeplink)
    )
    has_meas_dm = has_verified_market_baseline(item)
    ship_fee_dm = max(0, int(item.get("shipping_fee", 0) or 0))
    eff_price_dm = sale_p + ship_fee_dm if (sale_p >= 1000 and ship_fee_dm > 0) else sale_p
    if sale_p >= 1000 and ship_fee_dm > 0:
        price_str = f"<b>총 {eff_price_dm:,}원</b> (상품 {sale_p:,}원 + 배송비 {ship_fee_dm:,}원)"
    else:
        price_str = f"<b>{sale_p:,}원</b>" if sale_p >= 1000 else "<b>가격 확인</b>"
    if is_toss_dm:
        orig_part = ""
        rate_part = ""
    elif orig_p > eff_price_dm >= 1000 and disc_r >= 3:
        if has_meas_dm:
            orig_part = f"{esc(comp_label_dm)} <s>{orig_p:,}원</s> → "
            rate_part = f"<b>{disc_r}%↓</b> "
        elif comp_label_dm in ("", "표기정가", "정가") and disc_r >= 50:
            orig_part = f"<s>{orig_p:,}원</s> → "
            rate_part = "<b>표기정가 대비</b> "
        elif not comp_label_dm:
            orig_part = f"<s>{orig_p:,}원</s> → "
            rate_part = f"<b>정가대비 {disc_r}%↓</b> "
        else:
            orig_part = f"{esc(comp_label_dm)} <s>{orig_p:,}원</s> → "
            rate_part = ""
    else:
        orig_part = ""
        rate_part = ""
    cond_tag_dm = "" if is_toss_dm else format_price_condition_tag(item)
    cond_part_dm = f" · {esc_cond}" if (esc_cond := (esc(cond_tag_dm) if cond_tag_dm else "")) else ""
    unit_part = f" · {esc(unit_info)}" if unit_info else ""
    ship_part = "" if (sale_p >= 1000 and ship_fee_dm > 0) else (f" · {esc(ship_lbl)}" if ship_lbl else "")
    src_part = f" ({esc(src_kr)})" if (src_kr and not is_toss_dm) else ""
    btn_price_txt = f"총 {eff_price_dm:,}원" if (sale_p >= 1000 and ship_fee_dm > 0) else f"{sale_p:,}원"
    if is_toss_dm:
        btn_text = f"🛒 {btn_price_txt} 토스쇼핑 바로가기 ↗" if sale_p >= 1000 else "🛒 토스쇼핑 바로가기 ↗"
    else:
        btn_text = f"🛒 {btn_price_txt} 바로가기 ↗" if sale_p >= 1000 else "🛒 쿠팡 바로가기 ↗"
    dm_disclosure_html = toss_sharelink.TOSS_TOP_DISCLOSURE_HTML if is_toss_dm else TOP_DISCLOSURE_HTML

    now_hour = datetime.now(KST).hour
    is_night = now_hour >= 23 or now_hour < 8

    sent_cnt = 0
    sent_hits: List[Tuple[str, str]] = []
    dead_chat_ids: Set[str] = set()

    for idx, (chat_id, info) in enumerate(matched.items()):
        if price_db is not None and dedup_key:
            try:
                if price_db.is_keyword_dm_duplicate(
                    chat_id, dedup_key, dedup_unit_price, disc_r, now_ts=ts_val
                ):
                    continue
            except Exception as exc:
                logger.warning("키워드 DM 중복 조회 보류 (%s)", type(exc).__name__)
        kws = list(info.get("keywords") or [])
        kw_norms = list(info.get("keyword_norms") or [])
        alert_ids = list(info.get("alert_ids") or [])
        quiet_night = bool(info.get("quiet_night", True))

        kw_str = ", ".join(kws[:3])
        first_kw = kws[0] if kws else "키워드"
        first_kw_short = (first_kw[:9] + "…") if len(first_kw) > 10 else first_kw
        if alert_ids:
            mute_cb = f"alert:muteid:{alert_ids[0]}"
        else:
            mute_cb = _safe_cb_data("alert:mute:", first_kw)

        react_block = f'\n💬 <i>"{esc(reaction_txt)}"</i>' if reaction_txt else ""
        dm_text = (
            f"⚡ <b>[초고속 키워드 알림: {esc(kw_str)}]</b>\n"
            f"{dm_disclosure_html}\n\n"
            f"📌 <b>{esc(dm_title)}</b>\n"
            f"💵 {rate_part}{orig_part}{price_str}{cond_part_dm}{unit_part}{ship_part}{src_part}"
            f"{react_block}"
        )
        ctrl_row = [{"text": f"🔕 '{first_kw_short}' 끄기", "callback_data": mute_cb}]
        is_pid_match = any(kn.startswith(("pid:", "opt:")) for kn in kw_norms)
        if prod_id and sale_p >= 2000 and not is_pid_match and not is_toss_dm:
            watch_p = max(1000, int(round(sale_p * 0.95 / 100.0) * 100))
            watch_cb = f"alert:watch:{prod_id}:{watch_p}"
            if len(watch_cb.encode("utf-8")) <= 64:
                ctrl_row.append({"text": f"📉 {watch_p:,}원↓ 재알림", "callback_data": watch_cb})
            ctrl_row_3 = [{"text": "⚙️ 키워드 관리", "callback_data": "alert:menu"}]
            inline_kb = [
                [{"text": btn_text, "url": deeplink, "style": "success"}],
                ctrl_row,
                ctrl_row_3,
            ]
        else:
            ctrl_row.append({"text": "⚙️ 키워드 관리", "callback_data": "alert:menu"})
            inline_kb = [
                [{"text": btn_text, "url": deeplink, "style": "success"}],
                ctrl_row,
            ]
        disable_notif = bool(is_night and quiet_night)

        try:
            dm_photo = None if is_toss_dm else img_url
            dm_preview = (
                toss_sharelink.build_toss_link_preview_options(deeplink)
                if is_toss_dm
                else None
            )
            res = send_telegram(
                chat_id=chat_id,
                text=dm_text,
                photo_url=dm_photo,
                inline_keyboard=inline_kb,
                disable_notification=disable_notif,
                return_detail=True,
                link_preview_options=dm_preview,
            )
            if isinstance(res, tuple):
                ok, err_code, err_desc = bool(res[0]), int(res[1] or 0), str(res[2] or "")
            else:
                ok, err_code, err_desc = bool(res), 0, ""

            if not ok and err_code == 429:
                m_wait = re.search(r"retry after (\d+)", err_desc, re.I)
                wait_s = min(3.0, max(0.5, float(m_wait.group(1)) if m_wait else 1.0))
                time.sleep(wait_s)
                res2 = send_telegram(
                    chat_id=chat_id,
                    text=dm_text,
                    photo_url=dm_photo,
                    inline_keyboard=inline_kb,
                    disable_notification=disable_notif,
                    return_detail=True,
                    link_preview_options=dm_preview,
                )
                if isinstance(res2, tuple):
                    ok, err_code, err_desc = bool(res2[0]), int(res2[1] or 0), str(res2[2] or "")
                else:
                    ok, err_code, err_desc = bool(res2), 0, ""

            if ok:
                sent_cnt += 1
                if price_db is not None and dedup_key:
                    try:
                        price_db.record_keyword_dm_sent(
                            chat_id, dedup_key, dedup_unit_price, disc_r, now_ts=ts_val
                        )
                    except Exception as exc:
                        logger.warning("키워드 DM 중복 기록 보류 (%s)", type(exc).__name__)
                for kn in kw_norms:
                    sent_hits.append((chat_id, kn))
            else:
                low_err = err_desc.lower()
                if (
                    err_code == 403
                    or "blocked" in low_err
                    or "deactivated" in low_err
                    or "chat not found" in low_err
                ):
                    dead_chat_ids.add(chat_id)
        except Exception as e:
            logger.warning("키워드 알림 DM 실패 (%s)", type(e).__name__)

        if idx + 1 < len(matched):
            time.sleep(0.05)

    if dead_chat_ids:
        for dead_cid in dead_chat_ids:
            try:
                remove_keyword_alert(dead_cid, remove_all=True, purge_prefs=True)
            except Exception:
                pass
        alerts[:] = [r for r in alerts if str(r.get("chat_id") or "").strip() not in dead_chat_ids]
        logger.info(f"🧹 [키워드 알림] 봇 차단/탈퇴 구독자 {len(dead_chat_ids)}명 자동 정리 완료")

    if sent_hits:
        try:
            record_alert_hits(sent_hits)
        except Exception:
            pass

    if notified_deal_ids is not None and deal_id:
        notified_deal_ids.add(deal_id)

    if sent_cnt > 0:
        logger.info(f"🔔 [키워드 알림] {clean_title[:30]} -> {sent_cnt}명 DM 발송")
    return sent_cnt


def _toss_time_slot(
    now_dt: Optional[datetime] = None,
    *,
    is_night: Optional[bool] = None,
) -> Tuple[str, int]:
    """토스 송출 시간대 슬롯명과 슬롯 상한을 반환한다."""
    cur_dt = now_dt if isinstance(now_dt, datetime) else datetime.now(KST)
    cur_dt = cur_dt.astimezone(KST) if cur_dt.tzinfo else cur_dt.replace(tzinfo=KST)
    if is_night is True or (is_night is None and (cur_dt.hour >= 23 or cur_dt.hour < 8)):
        return "night", min(int(NIGHT_MAX_TOSS_DEALS), int(TOSS_SLOT_CAPS.get("night", NIGHT_MAX_TOSS_DEALS)))
    if 8 <= cur_dt.hour < 12:
        return "morning", int(TOSS_SLOT_CAPS["morning"])
    if 12 <= cur_dt.hour < 18:
        return "afternoon", int(TOSS_SLOT_CAPS["afternoon"])
    if 18 <= cur_dt.hour < 23:
        return "evening", int(TOSS_SLOT_CAPS["evening"])
    return "morning", int(TOSS_SLOT_CAPS["morning"])


def _active_toss_prod_ids(seen: Set[str], today_kst: Any) -> Set[str]:
    """만료되지 않은 toss_prod_{taca_id}_{YYYYMMDD} 키에서 최근 중복 발행 상품 ID 집합을 복원."""
    active: Set[str] = set()
    for k in seen:
        if not isinstance(k, str) or not k.startswith("toss_prod_"):
            continue
        parts = k.split("_")
        if len(parts) < 4:
            continue
        tid_str = parts[2]
        day_str = parts[-1]
        if not tid_str.isdigit() or len(day_str) != 8 or not day_str.isdigit():
            continue
        try:
            d_val = datetime.strptime(day_str, "%Y%m%d").date()
            if 0 <= (today_kst - d_val).days < PRODUCT_DEDUP_DAYS:
                active.add(f"toss_{tid_str}")
        except ValueError:
            continue
    return active


def run_toss_deal_pipeline(
    seen: Set[str],
    quota: Dict[str, Any],
    *,
    alerts_cache: Optional[List[Dict[str, Any]]] = None,
    notified_deal_ids: Optional[Set[str]] = None,
    price_db: Optional[PriceHistoryDB] = None,
    local_kr_only: bool = False,
    funnel_by_source: Optional[Dict[str, Dict[str, Any]]] = None,
    failover_state: Optional[Dict[str, Any]] = None,
    sources_allowlist: Optional[Set[str]] = None,
) -> int:
    """토스쇼핑 쉐어링크 딜 수집·검증·발행 파이프라인(기본 OFF: ENABLE_TOSS_DEALS=0)."""
    if not ENABLE_TOSS_DEALS or not local_kr_only or not toss_sharelink.is_configured():
        return 0
    toss_sharelink.reset_run_state()
    now_dt = datetime.now(KST)
    now_ts = int(time.time())
    is_night = _is_silent_channel_hours()
    slot_name, slot_cap = _toss_time_slot(now_dt, is_night=is_night)
    eff_failover = failover_state if isinstance(failover_state, dict) else (fetch_failover_state() or {})
    d1_toss = eff_failover.get("d1_toss_counts") if isinstance(eff_failover.get("d1_toss_counts"), dict) else {}
    local_toss_sent = int(quota.get("toss_sent", 0) or 0)
    local_toss_night = int(quota.get("toss_night_sent", 0) or 0)
    toss_sent_today = max(local_toss_sent, int(d1_toss.get("today_sent", 0) or 0))
    toss_night_sent = max(local_toss_night, int(d1_toss.get("night_sent", 0) or 0))
    toss_slots = dict(quota.get("toss_slot_counts") or {})
    d1_slots = d1_toss.get("slot_counts") if isinstance(d1_toss.get("slot_counts"), dict) else {}
    local_slot = int(toss_slots.get(slot_name, local_toss_night if slot_name == "night" else 0) or 0)
    d1_slot = int(d1_slots.get(slot_name, int(d1_toss.get("night_sent", 0) or 0) if slot_name == "night" else 0) or 0)
    slot_sent = max(local_slot, d1_slot)
    last_toss_ts = max(int(quota.get("last_toss_ts", 0) or 0), int(d1_toss.get("last_ts", 0) or 0))
    elapsed_sec = max(0, now_ts - last_toss_ts) if last_toss_ts > 0 else TOSS_MIN_INTERVAL_MINUTES * 60
    cooldown_ok = (TOSS_MIN_INTERVAL_MINUTES <= 0) or (last_toss_ts <= 0) or (elapsed_sec >= TOSS_MIN_INTERVAL_MINUTES * 60)
    sending_allowed = (
        (toss_sent_today < DAILY_MAX_TOSS_DEALS)
        and (not is_night or toss_night_sent < NIGHT_MAX_TOSS_DEALS)
        and (slot_sent < slot_cap)
        and cooldown_ok
    )
    if not sending_allowed:
        rem_min = max(0, (TOSS_MIN_INTERVAL_MINUTES * 60 - elapsed_sec + 59) // 60) if not cooldown_ok else 0
        logger.info(
            "⏸️ [토스쇼핑] 송출 대기/상한 (일일=%d/%d, %s=%d/%d, 쿨다운잔여=%d분) — 관측 이력만 축적",
            toss_sent_today,
            DAILY_MAX_TOSS_DEALS,
            slot_name,
            slot_sent,
            slot_cap,
            rem_min,
        )

    pub_ids: Set[str] = set()
    try:
        pub_ids, _ = fetch_published_deal_history(hours=PRODUCT_DEDUP_HOURS)
    except Exception:
        pass

    toss_row_seen = {
        str(k)
        for k in seen
        if not re.fullmatch(r"toss_\d+", str(k)) and not str(k).startswith("toss_prod_")
    }
    recent_toss_prod_ids = set(pub_ids) | _active_toss_prod_ids(seen, now_dt.date())

    eff_allowlist = sources_allowlist
    if eff_allowlist is None and os.getenv("TOSS_CLOUD_SAFE_ONLY", "0") == "1":
        eff_allowlist = set(toss_sharelink.CLOUD_SAFE_TOSS_SOURCES)

    detail_rejects: Set[str] = set()
    collect_kwargs: Dict[str, Any] = {
        "seen": toss_row_seen,
        "max_deals": 20,
        "per_source_limit": 4,
        "meta_fetcher": toss_sharelink.fetch_toss_official_meta,
        "rejected_row_ids": detail_rejects,
    }
    if eff_allowlist is not None:
        collect_kwargs["sources_allowlist"] = set(eff_allowlist)
    candidates, src_counts = toss_sharelink.collect_all_toss_deals(
        _fetch_toss_page,
        **collect_kwargs,
    )
    logger.info("💙 [토스쇼핑 수집] %s (후보=%d건, 상세제외=%d건)", src_counts, len(candidates), len(detail_rejects))
    enuri_market.reserve_toss_budget(8)
    naver_market.reserve_toss_budget(8)

    active_price_db = price_db if price_db is not None else get_price_db()
    recent_unit_history = []
    try:
        recent_unit_history = deal_quality.history_from_posts(published_products(), time.time())
    except Exception:
        pass

    # Phase 1: 모든 신규 후보의 시세 이력을 먼저 축적하고 적격 후보를 모은다.
    toss_reasons: Dict[str, int] = {}
    toss_found = len(candidates)
    toss_new = 0
    toss_price_ok = 0
    eligible_entries: List[Tuple[Dict[str, Any], str]] = []
    newly_seen_rejected = False
    for rej_id in detail_rejects:
        if rej_id and not re.fullmatch(r"toss_\d+", rej_id) and rej_id not in seen:
            seen.add(rej_id)
            newly_seen_rejected = True

    def _mark_toss_row_seen(rid: str) -> None:
        nonlocal newly_seen_rejected
        if rid and not re.fullmatch(r"toss_\d+", rid) and rid not in seen:
            seen.add(rid)
            newly_seen_rejected = True

    for deal in candidates:
        row_id = str(deal.get("row_id") or "")
        deal_id = str(deal.get("deal_id") or "")
        taca_id_int = int(deal.get("taca_id") or 0)
        if taca_id_int > 0 and f"toss_link_fail_{taca_id_int}_{now_dt:%Y%m%d}" in seen:
            toss_reasons["link_fail_cached"] = toss_reasons.get("link_fail_cached", 0) + 1
            _mark_toss_row_seen(row_id)
            continue
        toss_new += 1
        deal = toss_sharelink.enrich_toss_market_basis(deal)
        # 당일 관측치를 기록하기 전에 이전 누적 이력을 먼저 조회해 기준 왜곡을 막는다.
        if deal.get("market_rejected"):
            rk = str(deal["market_rejected"])
            toss_reasons[rk] = toss_reasons.get(rk, 0) + 1
            _mark_toss_row_seen(row_id)
            logger.info("[토스쇼핑] 시세 제외 %s (%s)", deal.get("clean_title", "")[:30], rk)
            continue
        toss_price_ok += 1
        deal = toss_sharelink.attach_toss_own_price_history(deal, active_price_db)
        toss_sharelink.record_toss_price_observation(deal, active_price_db)
        if deal_id in recent_toss_prod_ids:
            toss_reasons["recent_duplicate"] = toss_reasons.get("recent_duplicate", 0) + 1
            _mark_toss_row_seen(row_id)
            continue
        if not sending_allowed:
            toss_reasons["cap_or_cooldown"] = toss_reasons.get("cap_or_cooldown", 0) + 1
            continue
        if recent_unit_history and deal_quality.duplicate(deal, recent_unit_history, time.time()):
            toss_reasons["coupang_72h_duplicate"] = toss_reasons.get("coupang_72h_duplicate", 0) + 1
            _mark_toss_row_seen(row_id)
            logger.info("[토스쇼핑] 제외 %s (coupang_72h_duplicate)", deal.get("clean_title", "")[:30])
            continue
        eligible, reason = toss_sharelink.is_toss_deal_eligible(deal)
        if not eligible:
            rk = str(reason or "ineligible")
            toss_reasons[rk] = toss_reasons.get(rk, 0) + 1
            _mark_toss_row_seen(row_id)
            logger.info("[토스쇼핑] 제외 %s (%s)", deal.get("clean_title", "")[:30], reason)
            continue
        deal["row_id"] = row_id
        eligible_entries.append((deal, reason))
    if newly_seen_rejected:
        save_seen(seen)

    # Phase 2: 품질·신뢰도 최상위 후보부터 회차/슬롯/일일 한도 내에서 발행한다.
    sent_this_run = 0
    if sending_allowed and eligible_entries:
        reason_by_id = {str(d.get("deal_id") or ""): r for d, r in eligible_entries}
        ranked_deals = toss_sharelink.rank_toss_candidates([d for d, _ in eligible_entries])
        for deal in ranked_deals:
            if (
                toss_sent_today >= DAILY_MAX_TOSS_DEALS
                or (is_night and toss_night_sent >= NIGHT_MAX_TOSS_DEALS)
                or slot_sent >= slot_cap
                or sent_this_run >= TOSS_MAX_PER_RUN
            ):
                break
            row_id = str(deal.get("row_id") or "")
            deal_id = str(deal.get("deal_id") or "")
            reason = reason_by_id.get(deal_id, "community_signal")
            link_res = toss_sharelink.create_product_sharelink(int(deal["taca_id"]))
            if not link_res:
                err_kind = toss_sharelink.get_last_link_error_kind()
                toss_reasons["link_fail"] = toss_reasons.get("link_fail", 0) + 1
                if err_kind == "product_rejected":
                    seen.add(f"toss_link_fail_{int(deal['taca_id'])}_{now_dt:%Y%m%d}")
                    if row_id and not re.fullmatch(r"toss_\d+", row_id):
                        seen.add(row_id)
                    save_seen(seen)
                continue
            short_url = str(link_res.get("short_url") or "")
            deal["deeplink"] = short_url
            deal["short_url"] = short_url

            caption, inline_kb = toss_sharelink.format_toss_caption_and_buttons(deal)
            gate_ok, caption, gate_notes = validate_and_sanitize_caption_before_publish(caption, [deal])
            if gate_notes and gate_ok:
                logger.info("🧹 [토스 게시 전 검사 보정] %s", ",".join(gate_notes))
            if not gate_ok:
                logger.warning(
                    "🚫 [토스 게시 전 검사 차단] 사유=%s | 상품=%s",
                    ",".join(gate_notes),
                    str(deal.get("clean_title") or "")[:40],
                )
                toss_reasons["pre_publish_gate"] = toss_reasons.get("pre_publish_gate", 0) + 1
                if row_id and not re.fullmatch(r"toss_\d+", row_id):
                    seen.add(row_id)
                    save_seen(seen)
                continue
            # Option B: 이미지 파일 다운로드/가공 없이 공식 쉐어링크 작은 미리보기 카드(글 아래) 사용
            ok = bool(
                send_telegram(
                    CHANNEL_ID,
                    caption,
                    inline_keyboard=inline_kb,
                    link_preview_options=toss_sharelink.build_toss_link_preview_options(short_url),
                )
            )
            if not ok:
                toss_reasons["send_fail"] = toss_reasons.get("send_fail", 0) + 1
                continue

            msg_id = int(_LAST_SENT_MESSAGE_ID or 0)
            seen.add(f"toss_prod_{int(deal['taca_id'])}_{now_dt:%Y%m%d}")
            recent_toss_prod_ids.add(deal_id)
            if row_id and not re.fullmatch(r"toss_\d+", row_id):
                seen.add(row_id)
            save_seen(seen)
            if active_price_db is not None:
                try:
                    t_sale = int(deal.get("sale_price") or 0)
                    t_ship = max(0, int(deal.get("shipping_fee") or 0))
                    t_opt = str(deal.get("option_key") or toss_sharelink.toss_option_key(int(deal["taca_id"])))
                    t_pid = str(deal.get("product_id") or int(deal["taca_id"]))
                    if t_sale >= 1000:
                        active_price_db.record_published(t_opt, t_pid, t_sale + t_ship, t_sale, track="toss")
                except Exception as exc:
                    logger.warning("토스 송출 이력 DB 기록 생략 (%s)", type(exc).__name__)
            toss_sent_today += 1
            sent_this_run += 1
            slot_sent += 1
            quota["toss_sent"] = toss_sent_today
            quota["last_toss_ts"] = int(time.time())
            toss_slots[slot_name] = slot_sent
            quota["toss_slot_counts"] = toss_slots
            if is_night:
                toss_night_sent += 1
                quota["toss_night_sent"] = toss_night_sent
            save_post_quota(quota)

            if msg_id > 0:
                toss_bf = alert_category(deal)
                compact_item = {
                    "deal_id": deal_id,
                    "option_key": str(deal.get("option_key") or toss_sharelink.toss_option_key(int(deal["taca_id"]))),
                    "product_id": str(deal.get("product_id") or ""),
                    "mall": "toss",
                    "source": str(deal.get("source") or "toss_jirum"),
                    "source_url": str(deal.get("source_url") or ""),
                    "clean_title": str(deal.get("clean_title") or ""),
                    "short_title": str(deal.get("short_title") or ""),
                    "deeplink": short_url,
                    "sale_price": int(deal.get("sale_price") or 0),
                    "orig_price": int(deal.get("orig_price") or 0),
                    "discount_rate": int(deal.get("discount_rate") or 0),
                    "comparison_label": str(deal.get("comparison_label") or ""),
                    "comparison_price": int(deal.get("comparison_price") or deal.get("own_median_price") or 0),
                    "own_obs_days": int(deal.get("own_obs_days") or 0),
                    "own_discount_rate": int(deal.get("own_discount_rate") or 0),
                    "category": toss_bf,
                    "broad_field": toss_bf,
                    "shipping_label": str(deal.get("shipping_label") or ""),
                    "shipping_fee": int(deal.get("shipping_fee") or 0),
                    "unit_info": str(deal.get("unit_info") or ""),
                    "img_url": str(deal.get("img_url") or ""),
                    "review_score": float(deal.get("review_score") or 0.0),
                    "review_count": int(deal.get("review_count") or 0),
                    "ends_today": bool(deal.get("ends_today") or deal.get("is_today_deal")),
                    "deal_end_at": str(deal.get("deal_end_at") or ""),
                    "caption_template": "auto-toss-v1",
                    "closed": False,
                }
                try:
                    cat_payload = _build_category_alert_payload(
                        {**deal, "mall": "toss", "img_url": ""},
                        caption_override=caption,
                    )
                    register_posted_message(
                        msg_id,
                        CHANNEL_ID,
                        caption,
                        [compact_item],
                        inline_kb,
                        category_items=[cat_payload],
                    )
                except Exception as exc:
                    logger.warning("토스 게시물 메타 등록 생략 (%s)", type(exc).__name__)

            try:
                notify_keyword_subscribers(
                    deal,
                    alerts=alerts_cache,
                    notified_deal_ids=notified_deal_ids,
                    price_db=price_db,
                )
            except Exception as exc:
                logger.warning("토스 키워드 알림 생략 (%s)", type(exc).__name__)

            logger.info(
                "💙 [토스쇼핑] 송출 완료 (%s, %s=%d/%d): %s (%s원, 할인근거=%s)",
                reason,
                slot_name,
                slot_sent,
                slot_cap,
                str(deal.get("clean_title") or "")[:30],
                f"{int(deal.get('sale_price') or 0):,}",
                deal.get("comparison_label") or "없음",
            )
    if funnel_by_source is not None and (toss_found > 0 or sent_this_run > 0 or toss_reasons):
        funnel_by_source["toss"] = {
            "found": toss_found,
            "new": toss_new,
            "price_ok": toss_price_ok,
            "passed": sent_this_run,
            "blocked": 0,
            "reasons": toss_reasons,
        }
    return sent_this_run


def _verify_community_shipping_via_api(
    p_info: Dict[str, Any],
    source_name: str,
    product_id: str,
    clean_title: str,
    option_key: str = "",
) -> str:
    """커뮤니티 딜의 실제 쿠팡 배송조건 확인 ('ok' | 'upgraded_wow' | 'paid_blocked')."""
    src = str(source_name or "").strip().lower()
    if src in ("lowchart", "dealbago", "dealbago_comm", "whatdeal", "ohmyget", "ohmyget_rss", "hotdealmoeum", "geniealert", "dealspot", "jirum", "direct_tracker", "goldbox", "goldbox_auto", "rank_surge", "unit_anomaly"):
        return "ok"
    if int(p_info.get("shipping_fee", 0) or 0) > 0:
        return "ok"
    ship_type = str(p_info.get("shipping_type") or "")
    ship_cond = str(p_info.get("shipping_condition") or "").strip()
    final_p = int(p_info.get("final_price", 0) or 0)
    if final_p < 1000:
        return "ok"
    if ship_type not in ("", "free", "rocket_free", "rocket") and not (
        ship_type == "conditional"
        and ship_cond in ("와우 무료배송", "로켓와우 무료배송")
        and final_p < ROCKET_FRESH_MIN_ORDER_WON
        and classify_deal_category(clean_title, "") == "food"
    ):
        return "ok"
    pid = str(product_id or "").strip()
    if not pid or not pid.isdigit() or not clean_title:
        return "ok"
    query = _build_watchlist_search_query(clean_title)
    if not query:
        return "ok"
    if not _consume_search_api_budget(f"shipping:{pid}"):
        return "ok"
    try:
        res = _call_search_products(query, limit=10, caller=f"shipping:{pid}", purpose="verify")
    except Exception as e:
        logger.debug("로켓 배송조건 보정 조회 생략 (%s): %s", pid, type(e).__name__)
        return "ok"
    if not isinstance(res, dict) or str(res.get("rCode")) != "0":
        return "ok"
    payload = res.get("data")
    rows = payload.get("productData") if isinstance(payload, dict) else payload
    if not isinstance(rows, list) or not rows:
        return "ok"

    pid_rows = [r for r in rows if isinstance(r, dict) and str(r.get("productId") or "").strip() == pid]
    if not pid_rows:
        return "ok"

    matched = pid_rows
    m_opt = re.fullmatch(rf"pid:{pid}:(vid|iid):(\d+)", str(option_key or ""))
    if m_opt:
        param_name = "vendorItemId" if m_opt.group(1) == "vid" else "itemId"
        opt_val = m_opt.group(2)
        opt_rows = [
            r for r in pid_rows
            if parse_qs(urlparse(str(r.get("productUrl") or "")).query).get(param_name) == [opt_val]
        ]
        if opt_rows:
            matched = opt_rows

    if not matched:
        return "ok"
    if not ALLOW_PAID_SHIPPING and all(r.get("isRocket") is False and r.get("isFreeShipping") is False for r in matched):
        return "paid_blocked"
    if all(is_rocket_fresh_api_row(r, clean_title) for r in matched):
        _apply_rocket_fresh_shipping(p_info, final_p)
        return "upgraded_rocket_fresh"
    if all(r.get("isRocket") is True and r.get("isFreeShipping") is not True for r in matched):
        if final_p < 19800:
            p_info["shipping_type"] = "conditional"
            p_info["shipping_condition"] = "로켓와우 무료배송"
            p_info["shipping_label"] = "로켓와우 무료배송"
            return "upgraded_wow"
        if not p_info.get("shipping_type"):
            p_info["shipping_type"] = "rocket_free"
            p_info["shipping_label"] = "로켓 무료배송"
        return "ok"
    if not p_info.get("shipping_type") and all(r.get("isFreeShipping") is True for r in matched):
        p_info["shipping_type"] = "free"
        p_info["shipping_label"] = "무료배송"
    return "ok"


def _refine_community_rocket_shipping(
    p_info: Dict[str, Any],
    source_name: str,
    product_id: str,
    clean_title: str,
    option_key: str = "",
) -> bool:
    """19,800원 미만 커뮤니티 로켓상품이 '무료배송'으로만 표기된 경우 쿠팡 API로 와우 무료 조건 보정."""
    final_p = int(p_info.get("final_price", 0) or 0)
    if not (1000 <= final_p < 19800):
        return False
    return (
        _verify_community_shipping_via_api(
            p_info,
            source_name,
            product_id,
            clean_title,
            option_key=option_key,
        )
        in ("upgraded_wow", "upgraded_rocket_fresh")
    )


def _collect_item_price_history_points(
    price_db: Optional[PriceHistoryDB],
    option_key: str,
    shipping_type: Any,
    sale_price: int,
    chart_points: Any = None,
    now_dt: Optional[datetime] = None,
) -> List[List[Any]]:
    """카드 미니 30일 그래프용 실관측 일자별 가격 시계열([[YYYY-MM-DD, price], ...]) 반환(7일+ & 변동 있을 때만)."""
    raw_pts = list(chart_points) if isinstance(chart_points, (list, tuple)) else []
    if len(raw_pts) < 7 and price_db is not None and option_key:
        try:
            stype_s = str(shipping_type or "").strip().lower()
            ship_filter: Any = ("free", "wow_free") if stype_s in ("free", "wow_free") else (stype_s or None)
            raw_pts = price_db.get_option_price_series(
                option_key,
                shipping_type=ship_filter,
                days=30,
                now=now_dt,
            )
        except Exception:
            raw_pts = []
    by_date: Dict[str, int] = {}
    for entry in raw_pts:
        if isinstance(entry, (list, tuple)) and len(entry) >= 2:
            d_str = str(entry[0] or "").strip()
            try:
                p_val = int(entry[1] or 0)
            except (TypeError, ValueError):
                p_val = 0
            if len(d_str) >= 10 and p_val >= 1000:
                by_date[d_str[:10]] = p_val
    sale_int = int(sale_price or 0)
    if sale_int >= 1000 and by_date:
        today_str = _to_kst_dt(now_dt).strftime("%Y-%m-%d")
        if today_str in by_date or max(by_date) <= today_str:
            by_date[today_str] = sale_int
    pts = [[d, by_date[d]] for d in sorted(by_date)[-30:]]
    if len(pts) < 7:
        return []
    prices = [int(p) for _, p in pts]
    return pts if max(prices) > min(prices) else []


def _ensure_batch_price_history_points(
    batch: List[Dict[str, Any]],
    price_db: Optional[PriceHistoryDB] = None,
    now_dt: Optional[datetime] = None,
) -> None:
    """렌더링 직전 배치 내 각 상품에 실관측 30일 가격 추이 시계열(DB -> 딜바고 폴백, 쿠팡 API 미사용)을 보강한다."""
    cur_dt = _to_kst_dt(now_dt)
    for it in batch:
        if not isinstance(it, dict):
            continue
        if len(it.get("price_history_points") or []) >= 7:
            continue
        opt_key = str(it.get("option_key") or "").strip()
        sale_p = int(it.get("sale_price", 0) or 0)
        ship_type = str(it.get("shipping_type") or "").strip()
        chart_pts = _collect_item_price_history_points(
            price_db,
            opt_key,
            ship_type,
            sale_p,
            now_dt=cur_dt,
        )
        if not chart_pts and sale_p >= 1000 and not _is_http_block_cooldown(_is_source_blocked_this_run("dealbago", price_db)):
            pid = str(it.get("product_id") or "").strip()
            m_vid = re.search(r":vid:(\d+)", opt_key)
            m_iid = re.search(r":iid:(\d+)", opt_key)
            vid = m_vid.group(1) if m_vid else ""
            iid = str(it.get("item_id") or "").strip() or (m_iid.group(1) if m_iid else "")
            if pid.isdigit() and len(pid) >= 6 and (vid or iid):
                db_pts = deal_discovery.fetch_dealbago_chart_series(
                    pid,
                    iid,
                    vid,
                    sale_p,
                    _fetch_discovery_page,
                    now=cur_dt,
                )
                if db_pts:
                    chart_pts = _collect_item_price_history_points(
                        None,
                        opt_key,
                        ship_type,
                        sale_p,
                        chart_points=db_pts,
                        now_dt=cur_dt,
                    )
        if chart_pts:
            it["price_history_points"] = chart_pts
        elif not it.get("price_range_summary") and sale_p >= 1000 and not _is_http_block_cooldown(_is_source_blocked_this_run("lowchart", price_db)):
            pid = str(it.get("product_id") or "").strip()
            m_vid = re.search(r":vid:(\d+)", opt_key)
            m_iid = re.search(r":iid:(\d+)", opt_key)
            vid = m_vid.group(1) if m_vid else ""
            iid = str(it.get("item_id") or "").strip() or (m_iid.group(1) if m_iid else "")
            if pid.isdigit() and iid.isdigit():
                summary = deal_discovery.fetch_lowchart_price_summary(
                    pid, iid, vid, sale_p, _fetch_discovery_page,
                )
                if summary:
                    it["price_range_summary"] = summary


def _extract_coupang_option_ids(clean_url: str, raw_url: str) -> Tuple[str, str, str]:
    qs = parse_qs(urlparse(clean_url).query)
    if not qs.get("itemId"):
        qs = parse_qs(urlparse(raw_url).query)
    pid = (qs.get("pageKey") or [""])[0]
    if not pid:
        m_pid = re.search(r"/products/(\d+)", clean_url) or re.search(r"/products/(\d+)", raw_url)
        pid = m_pid.group(1) if m_pid else ""
    iid = (qs.get("itemId") or [""])[0]
    vid = (qs.get("vendorItemId") or [""])[0]
    if not vid:
        vid = (parse_qs(urlparse(raw_url).query).get("vendorItemId") or [""])[0]
    return str(pid or "").strip(), str(iid or "").strip(), str(vid or "").strip()


def _apply_market_baseline_to_eval_deal(eval_deal: Dict[str, Any], res: Dict[str, Any]) -> None:
    """검증된 시장 평균가·차트 메타데이터를 eval_deal에 안전하게 반영한다."""
    if not isinstance(res, dict):
        return
    comp_p = int(res.get("comparison_price") or 0)
    if comp_p < 1000:
        return
    eval_deal["comparison_price"] = comp_p
    if res.get("comparison_label"):
        eval_deal["comparison_label"] = str(res["comparison_label"])
    if int(res.get("observed_days") or 0) > 0:
        eval_deal["observed_days"] = int(res["observed_days"])
    if res.get("baseline_source"):
        eval_deal["baseline_source"] = str(res["baseline_source"])
    if res.get("price_history_points"):
        eval_deal["price_history_points"] = list(res["price_history_points"])
    if isinstance(res.get("price_range_summary"), dict) and res["price_range_summary"]:
        eval_deal["price_range_summary"] = dict(res["price_range_summary"])
    if res.get("img_url"):
        eval_deal["market_img_url"] = str(res["img_url"]).strip()
    if not int(eval_deal.get("review_count") or 0) and int(res.get("review_count") or 0) > 0:
        eval_deal["review_count"] = int(res["review_count"])
    if not float(eval_deal.get("rating_value") or 0.0) and float(res.get("rating_value") or 0.0) > 0.0:
        eval_deal["rating_value"] = float(res["rating_value"])


def _lookup_and_attach_chart_baseline(
    eval_deal: Dict[str, Any],
    final_p: int,
    clean_url: str,
    raw_url: str,
    price_db: Optional[PriceHistoryDB],
) -> None:
    """로우차트/딜바고 차트 시세를 조회해 comparison_price와 라벨을 eval_deal에 보강한다."""
    if final_p < 1000 or int(eval_deal.get("comparison_price") or 0) >= 1000:
        return
    if (
        _is_http_block_cooldown(_is_source_blocked_this_run("lowchart", price_db))
        and _is_http_block_cooldown(_is_source_blocked_this_run("dealbago", price_db))
        and _is_http_block_cooldown(_is_source_blocked_this_run("geniealert", price_db))
    ):
        return
    skip_lc = _is_http_block_cooldown(_is_source_blocked_this_run("lowchart", price_db))
    pid, iid, vid = _extract_coupang_option_ids(clean_url, raw_url)
    if not pid.isdigit() or not iid.isdigit():
        return
    raw_cache: Dict[str, Any] = {}

    def _cached_fetch(url: str) -> Any:
        if url in raw_cache:
            val = raw_cache[url]
            if isinstance(val, Exception):
                raise val
            return val
        try:
            data = _fetch_discovery_page(url)
        except Exception as exc:
            raw_cache[url] = exc
            raise
        raw_cache[url] = data
        return data

    oracle_flags = _oracle_skip_flags(price_db)
    try:
        res = deal_discovery.lookup_chart_baseline(pid, iid, vid, final_p, _cached_fetch, **oracle_flags)
    except Exception:
        res = {}
    if isinstance(res, dict) and int(res.get("comparison_price") or 0) > final_p:
        _apply_market_baseline_to_eval_deal(eval_deal, res)
        return
    if (
        isinstance(res, dict)
        and res.get("skip_reason") in ("unconfirmed_price", "stale_quote", "no_baseline_yet")
        and len(pid) >= 6
        and len(iid) >= 6
    ):
        try:
            ref = deal_discovery.lookup_market_price_reference(pid, iid, vid, final_p, _cached_fetch, **oracle_flags)
        except Exception:
            return
        if isinstance(ref, dict) and int(ref.get("comparison_price") or 0) >= 1000:
            _apply_market_baseline_to_eval_deal(eval_deal, ref)


def _enrich_community_lowchart_comparison(
    eval_deal: Dict[str, Any],
    source_name: str,
    p_info: Dict[str, Any],
    clean_url: str,
    raw_url: str,
    price_db: Optional[PriceHistoryDB],
) -> None:
    """정가가 누락된(0%) 커뮤니티 딜은 쿠팡 검색 API 대신 로우차트 3주 평균가로 Track B 기준가를 보강한다."""
    if source_name not in ("arca", "ruliweb", "ppomppu", "dealbada", "clien", "city", "eomisae", "fmkorea", "etoland", "dogdrip", "coolenjoy"):
        return
    final_p = int(p_info.get("final_price", 0) or 0)
    if final_p < 1000 or int(p_info.get("orig_price", 0) or 0) > final_p:
        return
    _lookup_and_attach_chart_baseline(eval_deal, final_p, clean_url, raw_url, price_db)


def _enrich_track_a_market_baseline(
    eval_deal: Dict[str, Any],
    source_name: str,
    p_info: Dict[str, Any],
    base_title: str,
    clean_url: str,
    raw_url: str,
    price_db: Optional[PriceHistoryDB],
) -> None:
    """모든 정가 표기 딜을 로우차트·딜바고 실제 평소 판매가로 교차 검증해 기준가를 보강한다."""
    final_p = int(p_info.get("final_price", 0) or 0)
    orig_p = int(p_info.get("orig_price", 0) or 0)
    if final_p < 1000 or orig_p <= final_p:
        return
    if int(eval_deal.get("comparison_price") or 0) >= 1000:
        return
    if (
        price_db is None
        and _is_http_block_cooldown(_is_source_blocked_this_run("lowchart", price_db))
        and _is_http_block_cooldown(_is_source_blocked_this_run("dealbago", price_db))
        and _is_http_block_cooldown(_is_source_blocked_this_run("geniealert", price_db))
    ):
        return
    pid, iid, vid = _extract_coupang_option_ids(clean_url, raw_url)
    if not (pid.isdigit() and len(pid) >= 5 and (iid.isdigit() or vid.isdigit())):
        return
    try:
        ref = deal_discovery.lookup_market_price_reference(
            pid, iid, vid, final_p, _fetch_discovery_page, **_oracle_skip_flags(price_db)
        )
    except Exception:
        return
    if isinstance(ref, dict) and int(ref.get("comparison_price") or 0) >= 1000:
        _apply_market_baseline_to_eval_deal(eval_deal, ref)


def _is_vip_solo_eligible(item: Dict[str, Any]) -> bool:
    """단독 즉시 송출 대상 VIP 고가 판별 (배치 규칙 승인 전에는 기존 100만+ & 20%↓ 유지)."""
    if ENABLE_RELAXED_VIP_SOLO:
        return is_high_ticket_mega(item)
    orig_p = int(item.get("orig_price", 0) or 0)
    sale_p = int(item.get("sale_price", 0) or 0)
    disc_r = int(item.get("discount_rate", 0) or 0)
    return orig_p > sale_p >= 1000 and (orig_p >= 1_000_000 or sale_p >= 1_000_000) and disc_r >= 20


def _build_breaking_reason(item: Dict[str, Any]) -> str:
    """대란 속보 근거 문자열 생성. 단순 쿠팡 정가만으로는 빈 문자열을 반환한다."""
    reaction = build_breaking_reason_text(
        item,
        min_votes=BREAKING_SOLO_MIN_VOTES,
        min_comments=BREAKING_SOLO_MIN_COMMENTS,
        high_ticket_orig=BREAKING_SOLO_HIGH_TICKET_ORIG,
        high_ticket_save=BREAKING_SOLO_HIGH_TICKET_SAVE,
        high_ticket_min_disc=BREAKING_SOLO_HIGH_TICKET_MIN_DISC,
        high_ticket_low_min_disc=BREAKING_SOLO_HIGH_TICKET_LOW_MIN_DISC,
        relaxed_vip_solo=ENABLE_RELAXED_VIP_SOLO,
    )
    return it_market.breaking(item, reaction) if _is_it_item(item) else reaction


def _is_breaking_solo_eligible(item: Dict[str, Any]) -> bool:
    """대란 속보 단독 즉시 송출 기준: 커뮤니티 실반응 폭발 또는 시세 검증된 고가 급락만 허용."""
    if _is_it_item(item):
        return bool(_build_breaking_reason(item))
    src = str(item.get("source") or "").strip().lower()
    if src in ("lowchart", "dealbago", "dealbago_comm", "whatdeal", "ohmyget", "ohmyget_rss", "hotdealmoeum", "dealspot"):
        return False
    if ENABLE_LOW_PRICE_SOLO_BAIT and is_low_price_solo_bait(item):
        return True
    return bool(_build_breaking_reason(item))


def _is_high_discount_solo_candidate_precheck(
    item: Dict[str, Any],
    quota: Optional[Dict[str, Any]] = None,
) -> bool:
    """옵션 1(⚡ 초특가 단독) 1차 자격 판별(가격 차트 조회 전 무료/신뢰/할인율/한도 검증)."""
    if not ENABLE_HIGH_DISCOUNT_SOLO:
        return False
    if quota is not None and int(quota.get("high_discount_solo_sent", 0) or 0) >= DAILY_MAX_HIGH_DISCOUNT_SOLO:
        return False

    votes = int(item.get("votes", 0) or 0)
    comments = int(item.get("comments", 0) or 0)
    downvotes = int(item.get("downvotes", 0) or 0)
    trap_hits = int(item.get("trap_hits", 0) or 0)
    if trap_hits >= 1 or downvotes >= 3 or (downvotes > 0 and votes < downvotes * 4):
        return False

    ship_fee = int(item.get("shipping_fee", 0) or 0)
    ship_lbl = str(item.get("shipping_label") or "")
    if ship_fee != 0 or any(k in ship_lbl for k in ("배송비", "착불", "별도")):
        return False

    comp_lbl = str(item.get("comparison_label") or "").strip()
    if not comp_lbl or "동종" in comp_lbl:
        return False

    orig_p = int(item.get("orig_price", 0) or 0)
    sale_p = int(item.get("sale_price", 0) or 0)
    disc_r = int(item.get("discount_rate", 0) or 0)
    if orig_p <= sale_p or sale_p < 1000:
        return False
    save_amt = orig_p - sale_p
    is_general_hit = disc_r >= HIGH_DISCOUNT_SOLO_MIN_RATE and save_amt >= HIGH_DISCOUNT_SOLO_MIN_SAVINGS
    is_it_hit = (
        orig_p >= HIGH_DISCOUNT_SOLO_IT_ORIG
        and disc_r >= HIGH_DISCOUNT_SOLO_IT_MIN_RATE
        and save_amt >= HIGH_DISCOUNT_SOLO_IT_MIN_SAVINGS
    )
    if not (is_general_hit or is_it_hit):
        return False

    title = str(item.get("clean_title") or "").strip()
    src = str(item.get("source") or "").strip().lower()
    rev_cnt = int(item.get("review_count", 0) or 0)
    rating_v = float(item.get("rating_value", 0.0) or 0.0)
    recognized = bool(item.get("is_recognized_brand")) or _is_recognized_retail_brand(title)
    review_trusted = rev_cnt >= 150 and rating_v >= 4.4
    comm_trusted = src in COMMUNITY_REACTION_SOURCES and votes >= 5 and comments >= 2
    return recognized or review_trusted or comm_trusted


def _is_high_discount_solo_eligible(
    item: Dict[str, Any],
    quota: Optional[Dict[str, Any]] = None,
) -> bool:
    """옵션 1(⚡ 초특가 단독) 최종 자격 판별: 실측 시계열 차트·최저가 근접·스파이크 차단을 모두 확인한다."""
    if not _is_high_discount_solo_candidate_precheck(item, quota=quota):
        return False

    raw_pts = item.get("price_history_points") or []
    prices = []
    for pt in raw_pts:
        if isinstance(pt, (list, tuple)) and len(pt) >= 2:
            try:
                pv = int(pt[1] or 0)
            except (TypeError, ValueError):
                continue
            if pv >= 1000:
                prices.append(pv)
    if len(prices) < 7 or max(prices) <= min(prices):
        return False

    prior_prices = prices[:-1]
    if not prior_prices:
        return False
    p_min = min(prior_prices)
    p_max = max(prior_prices)
    if p_min < 1000 or p_max >= p_min * 3:
        return False

    orig_p = int(item.get("orig_price", 0) or 0)
    sale_p = int(item.get("sale_price", 0) or 0)
    if orig_p > int(p_max * 1.05):
        return False
    if not bool(item.get("is_30d_low")) and sale_p * 100 > p_min * 103:
        return False
    return bool(build_high_discount_solo_reason(item))


def _send_verified_solo_flyer(
    item: Dict[str, Any],
    *,
    solo_mode: str,
    source_name: str,
    deal_id: str,
    product_id: str,
    option_key: str,
    total_price: int,
    sale_price: int,
    track: str,
    seen: Set[str],
    price_db: Optional[PriceHistoryDB],
    quota: Optional[Dict[str, Any]] = None,
    ocr_cache: Optional[Dict[str, Any]] = None,
    funnel_stats: Optional[Dict[str, Dict[str, Any]]] = None,
    run_stats: Optional[Dict[str, int]] = None,
    fb: Optional[Dict[str, Any]] = None,
    drop_key: str = "",
) -> str:
    """검증된 단독 카드(대란 속보/초특가 단독) 즉시 송출 공통 헬퍼 ('sent'|'duplicate'|'fallback'|'cap_exceeded')."""
    if (
        source_name == "direct_tracker"
        and quota is not None
        and int(quota.get("direct_tracker_sent", 0) or 0) >= DAILY_MAX_DIRECT_TRACKER_DEALS
    ):
        return "cap_exceeded"
    if not _filter_d1_already_published([item], seen=seen, funnel_stats=funnel_stats):
        save_seen(seen)
        if ocr_cache is not None and deal_id:
            _drop_ocr_cache_entry(ocr_cache, deal_id)
        return "duplicate"
    try:
        if PUBLIC_GUIDE:
            item["guide_v2"] = True
            item.setdefault("observed_at", int(time.time()))
        if solo_mode == "breaking_solo":
            breaking_reason = _build_breaking_reason(item)
            if not breaking_reason:
                raise ValueError("missing_breaking_reason")
            item["breaking_reason"] = breaking_reason
        elif solo_mode == "high_discount_solo":
            high_reason = build_high_discount_solo_reason(item)
            if not high_reason:
                raise ValueError("missing_high_discount_reason")
            item["high_discount_reason"] = high_reason

        _refresh_expired_arca_image(item, time.time())
        _ensure_batch_price_history_points([item], price_db=price_db)
        png_bytes = render_hotdeal_flyer([item], coupang_api=coupang_api, batch_mode=solo_mode)
        caption, inline_kb = format_flyer_caption_and_buttons(
            [item], include_bot_footer=True, batch_mode=solo_mode
        )
        gate_ok, caption, gate_notes = validate_and_sanitize_caption_before_publish(caption, [item])
        if gate_notes and gate_ok:
            logger.info("🧹 [단독 게시 전 검사 보정] %s", ",".join(gate_notes))
        if not gate_ok:
            logger.warning(
                "🚫 [단독 게시 전 검사 차단] 사유=%s | 상품=%s",
                ",".join(gate_notes),
                str(item.get("clean_title") or "")[:40],
            )
            if deal_id:
                seen.add(deal_id)
            if drop_key:
                seen.add(drop_key)
            save_seen(seen)
            if ocr_cache is not None and deal_id:
                _drop_ocr_cache_entry(ocr_cache, deal_id)
            return "gate_blocked"
        if not send_telegram_photo_bytes(CHANNEL_ID, png_bytes, caption, inline_kb):
            return "fallback"

        _remember_packs([item])
        _log_small_deal(source_name, deal_id, int(sale_price), "단독발송완료")
        try:
            _register_posted_batch(_LAST_SENT_MESSAGE_ID, caption, [item], inline_kb, batch_mode=solo_mode)
        except Exception as exc:
            logger.warning("단독 전송 완료 후 게시물 등록 실패 (%s)", type(exc).__name__)
        if deal_id:
            seen.add(deal_id)
        if drop_key:
            seen.add(drop_key)
        mark_product_seen(product_id, seen)
        save_seen(seen)
        if ocr_cache is not None and deal_id:
            _drop_ocr_cache_entry(ocr_cache, deal_id)
        if price_db is not None:
            try:
                price_db.record_published(option_key, product_id, total_price, int(sale_price), track=track)
            except Exception as exc:
                logger.warning("단독 송출 가격 이력 기록 실패 (%s)", type(exc).__name__)
        if quota is not None:
            if source_name == "goldbox_auto":
                quota["goldbox_sent"] = int(quota.get("goldbox_sent", 0) or 0) + 1
            else:
                quota["community_sent"] = int(quota.get("community_sent", 0) or 0) + 1
                if source_name == "lowchart":
                    quota["lowchart_sent"] = int(quota.get("lowchart_sent", 0) or 0) + 1
                elif source_name == "dealbago":
                    quota["dealbago_sent"] = int(quota.get("dealbago_sent", 0) or 0) + 1
                elif source_name == "dealspot":
                    quota["dealspot_sent"] = int(quota.get("dealspot_sent", 0) or 0) + 1
                elif source_name == "direct_tracker":
                    quota["direct_tracker_sent"] = int(quota.get("direct_tracker_sent", 0) or 0) + 1
            if solo_mode == "high_discount_solo":
                quota["high_discount_solo_sent"] = int(quota.get("high_discount_solo_sent", 0) or 0) + 1
            quota["last_community_ts"] = int(time.time())
            save_post_quota(quota)
        if run_stats is not None:
            run_stats["sent"] = run_stats.get("sent", 0) + 1
        if fb is not None:
            fb["passed"] = int(fb.get("passed", 0) or 0) + 1
        clean_title = str(item.get("clean_title") or "쿠팡 상품")
        if solo_mode == "high_discount_solo":
            logger.info(
                f"⚡ [{source_name}] 초특가 단독 즉시 송출 완료: {clean_title} "
                f"(기준={item['orig_price']:,}원, 특가={item['sale_price']:,}원, 할인율={item['discount_rate']}%, 배송={item.get('shipping_label') or '미확인'})"
            )
        else:
            tag = _format_mega_log_tag(item)
            logger.info(
                f"🚨 [{source_name}] {tag} 단독 리치전단지 즉시 송출 완료: {clean_title} "
                f"(정가={item['orig_price']:,}원, 특가={item['sale_price']:,}원, 할인율={item['discount_rate']}%, 배송={item.get('shipping_label') or '미확인'})"
            )
        return "sent"
    except Exception as e:
        logger.warning(f"단독 전단지 즉시 송출 실패 (큐 폴백): {e}")
        return "fallback"


def _sync_cross_community_queue_item(
    price_db: Optional[PriceHistoryDB],
    flyer_queue: Optional[List[Dict[str, Any]]],
    product_id: str,
    source_name: str,
    deal_id: str,
    option_key: str,
    sale_price: int,
    d: Dict[str, Any],
    alerts_cache: Optional[List[Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    """다중 커뮤니티 동시 등장 신호를 기록하고, 이미 큐에 대기 중인 동일 상품의 교차 검증 점수를 상향한다."""
    if price_db is None or source_name not in COMMUNITY_REACTION_SOURCES or not str(product_id or "").isdigit():
        return None
    sighting = price_db.record_and_summarize_community_sighting(
        str(product_id),
        source_name,
        str(deal_id),
        option_key=option_key,
        sale_price=int(sale_price or 0),
        votes=int(d.get("votes", 0) or 0),
        comments=int(d.get("comments", 0) or 0),
        downvotes=int(d.get("downvotes", 0) or 0),
    )
    if flyer_queue:
        updated = False
        for q_it in flyer_queue:
            if str(q_it.get("product_id") or "") == str(product_id):
                q_it["cross_source_count"] = int(sighting.get("cross_source_count", 1) or 1)
                q_it["cross_sources"] = list(sighting.get("cross_sources") or [])
                q_it["combined_votes"] = int(sighting.get("combined_votes", q_it.get("votes", 0)) or 0)
                q_it["combined_comments"] = int(sighting.get("combined_comments", q_it.get("comments", 0)) or 0)
                _score_flyer_item(q_it, alerts_cache=alerts_cache)
                updated = True
        if updated:
            save_flyer_queue(flyer_queue)
    return sighting


def _log_small_deal(source: str, deal_id: str, price: int, stage: str) -> None:
    """저가 딜의 재조회와 단계별 이탈을 구분한다. 상품명·URL·주문 정보는 넣지 않는다."""
    if deal_id and 0 < price < 20_000:
        key = hashlib.sha256(f"{source}/{deal_id}".encode()).hexdigest()[:16]
        logger.info("[2만원 미만] 출처=%s 후보=%s 처리=%s", source, key, stage)


def _community_price_issue(source, title, detail, text_price, parsed, ocr_text):
    """본문 근거 없이 잘린 숫자나 이미지 한 줄만으로 최저가가 확정되는 것을 막는다."""
    if source not in {"arca", "ruliweb", "ppomppu", "dealbada", "clien", "city", "fmkorea", "etoland", "dogdrip", "coolenjoy"}:
        return ""
    sale = int(parsed.get("final_price") or 0)
    if sale < 1000:
        return ""
    if text_price < 1000:
        if re.search(r"\d[\d,]*\s*(?:\.{2,}|…)", title):
            return "truncated_price"
        clean_t = re.sub(r"[\d.]+\s*만\s*원?\s*(?:이상|이하|미만|할인|쿠폰|적립|절약)", " ", title or "")
        clean_t = re.sub(r"[\d.]+\s*만\s*(?:개|명|회|건|원\s*할인)", " ", clean_t)
        man_vals = re.findall(r"(?<!\d)(\d+(?:\.\d+)?)\s*만(?:\s*원)?(?=$|[\s\)/,\]~·])", clean_t)
        man_prices = [int(round(float(v) * 10000)) for v in man_vals if int(round(float(v) * 10000)) >= 10000]
        if len(man_prices) == 1:
            mp = man_prices[0]
            if max(mp, sale) >= 1.4 * min(mp, sale):
                return "title_man_mismatch"
        if not parsed.get("discount_rate") or int(parsed.get("orig_price") or 0) <= sale:
            return "ocr_only"
    field = int(detail.get("extracted_price") or 0)
    if field >= 1000 and field != sale:
        return "field_mismatch"
    # 할인 배지 바로 뒤의 원화만 대조한다. 단가·캐시·할부금·광고/연관상품 줄은 비교하지 않는다.
    # OCR이 '44% 1 5,100원'처럼 분리해도 표기값을 복원하되 판매가로 추정하지 않는다.
    amounts = set()
    _ocr_ignore_re = re.compile(
        r"적립|캐시|할부|쿠폰할인|배송비|할인\s*적용|"
        r"광고|추천|연관|배너|카드|무이자|최대\s*적립|멤버십|정가|원가|시중가|"
        r"다른\s*상품|함께\s*구매|인기\s*상품|베스트|실시간|순위|이벤트|구독|렌탈|최저가\s*알림"
    )
    _ocr_unit_re = re.compile(r"원\s*/\s*(?:개|매|입|g|kg|ml|l|봉|팩|병|캔|롤|포)", re.IGNORECASE)
    for line in ocr_text.splitlines():
        if _ocr_ignore_re.search(line) or _ocr_unit_re.search(line):
            continue
        match = re.search(
            r"(?<!\d)\d{1,2}\s*[%％]\s*([0-9]{1,3}(?:,[0-9]{3})+|[0-9]{4,7}|[0-9]{1,2}\s+[0-9],[0-9]{3})\s*원",
            line,
        )
        if match:
            amount = int(re.sub(r"\D", "", match[1]))
            if amount >= 1000:
                amounts.add(amount)
    if amounts and sale not in amounts and any(
        max(amount, sale) >= 3 * min(amount, sale) for amount in amounts
    ):
        return "image_mismatch"
    return ""


def _is_uncorroborated_community_price_outlier(
    price_db,
    source_name: str,
    option_key: str,
    shipping_type: str,
    total_price: int,
    eval_deal: Dict[str, Any],
) -> bool:
    """외부 시세·타 커뮤니티 교차 근거 없이 기존 실측 중앙값과 3배+ 어긋난 커뮤니티 가격을 격리한다."""
    if source_name not in {"arca", "ruliweb", "ppomppu", "dealbada", "clien", "city", "fmkorea", "etoland", "dogdrip", "coolenjoy"}:
        return False
    if total_price < 1000 or not option_key or shipping_type not in ("free", "paid", "wow_free"):
        return False
    if str(eval_deal.get("baseline_source") or "") in {"lowchart", "dealbago", "coupang_api", "direct_tracker"}:
        return False
    if int(eval_deal.get("cross_source_count") or 1) >= 2:
        return False
    today_str = datetime.now(timezone(timedelta(hours=9))).strftime("%Y-%m-%d")
    series = price_db.get_option_price_series(option_key, shipping_type, days=30, measured_only=True)
    prior_prices = [int(p) for d, p in series if d < today_str and int(p) > 0]
    if len(prior_prices) >= 2:
        med = statistics.median(prior_prices)
        if med > 0 and (total_price * 3 <= med or total_price >= med * 3):
            return True
    return False


def process_deal(
    d: Dict[str, Any],
    detail_parser,
    source_name: str,
    seen: Set[str],
    flyer_queue: Optional[List[Dict[str, Any]]] = None,
    quota: Optional[Dict[str, Any]] = None,
    run_stats: Optional[Dict[str, int]] = None,
    ocr_cache: Optional[Dict[str, Any]] = None,
    alerts_cache: Optional[List[Dict[str, Any]]] = None,
    notified_deal_ids: Optional[Set[str]] = None,
    funnel_stats: Optional[Dict[str, Dict[str, Any]]] = None,
) -> bool:
    def _funnel_bucket() -> Optional[Dict[str, Any]]:
        if funnel_stats is None:
            return None
        b = funnel_stats.setdefault(
            source_name,
            {"found": 0, "new": 0, "price_ok": 0, "passed": 0, "blocked": 0, "reasons": {}},
        )
        return b

    def _funnel_drop(reason_key: str) -> None:
        b = _funnel_bucket()
        if b is not None and reason_key:
            rs = b.setdefault("reasons", {})
            rs[reason_key] = int(rs.get(reason_key, 0) or 0) + 1

    deal_id = d["id"]
    if deal_id in seen:
        return False

    price_db = get_price_db()
    if _is_discovery_blocked(source_name, price_db):
        return False
    wait_key = f"{source_name}:{deal_id}"
    pending_wait = price_db.get_pending_wait(wait_key)
    skip_wait, skip_reason = price_db.should_skip_wait_recheck(
        wait_key, _wait_recheck_min_minutes(pending_wait)
    )
    if skip_wait:
        if skip_reason == "expired":
            logger.info(f"⏰ [대기 만료 제외] 대기 시간 만료로 재확인 종료: {d.get('title', '')[:40]}")
            seen.add(deal_id)
            save_seen(seen)
            if ocr_cache is not None:
                _drop_ocr_cache_entry(ocr_cache, deal_id)
            price_db.delete_pending_wait(wait_key)
        return False

    if ocr_cache is None:
        ocr_cache = load_ocr_cache()

    try:
        detail = detail_parser(d) if source_name in ("lowchart", "dealspot", "whatdeal", "ohmyget", "ohmyget_rss", "hotdealmoeum", "geniealert") else detail_parser(d["link"])
    except requests.RequestException as e:
        logger.warning(f"⏳ [{source_name}] 상세 조회 일시 오류 (다음 회차 재시도): {deal_id} ({e})")
        _funnel_drop("detail_network_error")
        return False

    if isinstance(detail, dict) and detail.get("transient_error"):
        _funnel_drop("detail_transient")
        logger.warning(
            f"⏳ [{source_name}] 상세 조회 일시 실패 ({detail.get('error_reason', 'unknown')}) — 다음 회차 재시도: {deal_id}"
        )
        return False

    if not detail or not detail.get("coupang_url"):
        reason = (detail or {}).get("skip_reason") or "no_link"
        check = (detail or {}).get("price_check")
        if check:
            logger.info(
                "[가격 대조] 출처=%s 후보=%s 옵션=%s 제보가=%s 비교가=%s 추가 사유=%s",
                source_name, deal_id, check["option"], check["reported"], check["observed"],
                ",".join(check.get("other_reasons") or []) or "없음",
            )
        other_reasons = set((check or {}).get("other_reasons") or [])
        permanent_mismatch = bool(other_reasons & {
            "unverified_option",
            "unconfirmed_shipping",
            "price_manipulation_spike",
            "above_observed_low",
            "extreme_discount_bait",
            "low_review_trust",
        })
        lc_cooling_down = bool(reason == "stale_quote" and _is_http_block_cooldown(_is_source_blocked_this_run("lowchart", price_db)))
        if (
            source_name in ("jirum", "dealbago", "dealbago_comm", "whatdeal", "ohmyget", "ohmyget_rss", "hotdealmoeum", "geniealert")
            and reason in ("unconfirmed_price", "stale_quote")
            and not permanent_mismatch
            and not lc_cooling_down
        ):
            pending = price_db.get_pending_wait(wait_key)
            if not pending or int(pending["recheck_count"]) < DISCOVERY_PRICE_MISMATCH_MAX_RECHECKS:
                price_db.upsert_pending_wait(
                    wait_key, source_name, deal_id, "", d["link"], d["title"], "", reason,
                    max_wait_minutes=WAIT_EXPIRE_MINUTES,
                )
                _funnel_drop(reason + "_wait")
                return False
        seen.add(deal_id)
        save_seen(seen)
        _drop_ocr_cache_entry(ocr_cache, deal_id)
        price_db.delete_pending_wait(wait_key)
        _funnel_drop("stale_quote_lowchart_cooldown" if lc_cooling_down else reason)
        return False

    raw_url = detail["coupang_url"]
    clean_url, product_id = clean_coupang_url(raw_url)
    body_text = detail.get("body_text", "")
    img_url = detail.get("img_url")
    ocr_imgs = detail.get("ocr_img_urls") or ([img_url] if img_url else [])
    extra_shipping = str(detail.get("extracted_shipping") or "")

    base_title = detail.get("extracted_title") or d["title"]
    if is_closed_deal(base_title) or any(kw in base_title for kw in PROMO_SKIP_KEYWORDS):
        seen.add(deal_id)
        save_seen(seen)
        _drop_ocr_cache_entry(ocr_cache, deal_id)
        price_db.delete_pending_wait(wait_key)
        _funnel_drop("sold_out" if is_closed_deal(base_title) else "permanent")
        return False
    if _has_closure_comments(detail.get("comment_texts") or []):
        logger.info(f"⏭️ [댓글 종료 감지 스킵] {deal_id}: {base_title[:40]}")
        seen.add(deal_id)
        save_seen(seen)
        _drop_ocr_cache_entry(ocr_cache, deal_id)
        price_db.delete_pending_wait(wait_key)
        _funnel_drop("sold_out")
        return False

    option_key = build_option_key(product_id=product_id, url=clean_url, title=base_title, body_text=body_text)
    pricing_title = base_title
    if source_name in ("jirum", "dealbago", "dealbago_comm", "whatdeal", "ohmyget", "ohmyget_rss", "hotdealmoeum", "geniealert", "lowchart", "dealspot"):
        pricing_title = ""
        ocr_imgs = []
    if detail.get("extracted_price") and detail["extracted_price"] >= 1000:
        if not parse_pricing_details(pricing_title, "", "")["final_price"]:
            pricing_title = f"{pricing_title} ({detail['extracted_price']:,}원)"

    clean_title = clean_display_title(base_title)

    # 최근 3일 동일 상품 중복 확인 (단, 동일 옵션 5%+ 추가 하락 또는 별도 옵션은 재진입 판단)
    recently_seen = is_product_recently_seen(product_id, seen)
    allow_pid_reentry = False
    quick_p = parse_pricing_details(pricing_title, body_text, "", extra_shipping=extra_shipping)
    quick_total = int(quick_p["final_price"]) + int(quick_p.get("shipping_fee", 0) or 0)
    # 대기 중인 상품은 큐 안에서만 중복을 막는다. 선행 후보가 탈락하면 다른 원글로 다시 검증한다.
    if product_id and any(str(it.get("product_id") or "") == str(product_id) for it in flyer_queue or []):
        _sync_cross_community_queue_item(
            price_db, flyer_queue, product_id, source_name, deal_id, option_key, quick_total, d, alerts_cache
        )
        _funnel_drop("pending_duplicate")
        return False
    if recently_seen and quick_total >= 1000:
        can_reenter, drop_pct = _can_reenter_recent_product(product_id, option_key, quick_total, price_db)
        if not can_reenter:
            _sync_cross_community_queue_item(
                price_db, flyer_queue, product_id, source_name, deal_id, option_key, quick_total, d, alerts_cache
            )
            logger.info(f"⏭️ [중복상품 스킵] 최근 3일 내 동일 productId({product_id}) 이미 송출됨: {d['title'][:40]}")
            seen.add(deal_id)
            save_seen(seen)
            _drop_ocr_cache_entry(ocr_cache, deal_id)
            price_db.delete_pending_wait(wait_key)
            _funnel_drop("duplicate")
            return False
        allow_pid_reentry = True
        if drop_pct > 0:
            logger.info(f"📉 [가격하락 재진입 후보] {option_key} 추가 {drop_pct}%↓: {clean_title[:35]}")

    # 이미지 OCR 가격 헤더 추출(캐시 재사용) 및 팩트 기반 가격·배송 분석
    ocr_text, ocr_failed = get_or_extract_ocr_text(
        deal_id,
        pricing_title,
        body_text,
        ocr_imgs,
        ocr_cache,
        extra_shipping=extra_shipping,
    )
    p_info = parse_pricing_details(pricing_title, body_text, ocr_text, extra_shipping=extra_shipping)
    observed_at = int(time.time())
    evidence_issue = _community_price_issue(
        source_name, pricing_title, detail, int(quick_p["final_price"]), p_info, ocr_text or ""
    )
    if evidence_issue:
        # image_mismatch는 최대 1회만 재확인한 뒤 seen 처리해 무한 OCR 재시도 루프를 차단한다.
        if (
            evidence_issue == "image_mismatch"
            and isinstance(pending_wait, dict)
            and str(pending_wait.get("reason") or "") == "image_mismatch"
            and int(pending_wait.get("recheck_count", 0) or 0) >= 1
        ):
            seen.add(deal_id)
            save_seen(seen)
            _drop_ocr_cache_entry(ocr_cache, deal_id)
            price_db.delete_pending_wait(wait_key)
            _funnel_drop("price_conflict_dropped")
            logger.info("판매가 이미지 불일치 재확인 상한(1회) 도달 — 영구 제외 (%s, %s)", source_name, deal_id)
            return False
        price_db.upsert_pending_wait(
            wait_key, source_name, deal_id, option_key, d["link"], clean_title,
            classify_deal_category(base_title, body_text), evidence_issue,
            max_wait_minutes=_compute_wait_expire_minutes(), product_id=product_id,
        )
        if evidence_issue != "image_mismatch":
            _drop_ocr_cache_entry(ocr_cache, deal_id)
        _funnel_drop("price_conflict")
        logger.info("판매가 근거 재확인 대기 (%s, %s)", source_name, evidence_issue)
        return False
    if int(p_info.get("shipping_fee", 0) or 0) == 0 and str(p_info.get("shipping_type") or "") != "paid":
        cur_cond = str(p_info.get("shipping_condition") or "").strip()
        cur_lbl = str(p_info.get("shipping_label") or "").strip()
        cur_st = str(p_info.get("shipping_type") or "").strip()
        can_promote_rf = (
            not cur_cond
            or cur_cond in ("와우 무료배송", "로켓와우 무료배송")
            or cur_cond in ROCKET_FRESH_CONDITIONS
        )
        clean_base_for_rf = _NEGATED_ROCKET_RE.sub(" ", base_title or "")
        if can_promote_rf and (
            re.search(r"로켓\s*프레시", clean_base_for_rf)
            or (
                is_cold_chain_food_title(base_title)
                and (cur_st in ("rocket", "rocket_free") or "로켓" in cur_lbl or "와우" in cur_lbl)
            )
        ):
            _apply_rocket_fresh_shipping(p_info, int(p_info.get("final_price") or 0))
    if not p_info.get("price_condition") and detail.get("price_condition"):
        p_info["price_condition"] = str(detail["price_condition"])
    total_price = int(p_info["final_price"]) + int(p_info.get("shipping_fee", 0) or 0)

    if recently_seen:
        if p_info["sale_price"] < 1000:
            if ocr_failed and ocr_imgs:
                return False
            seen.add(deal_id)
            save_seen(seen)
            _drop_ocr_cache_entry(ocr_cache, deal_id)
            price_db.delete_pending_wait(wait_key)
            _funnel_drop("price_fail")
            return False
        can_reenter, drop_pct = _can_reenter_recent_product(product_id, option_key, total_price, price_db)
        if not can_reenter:
            _sync_cross_community_queue_item(
                price_db, flyer_queue, product_id, source_name, deal_id, option_key, total_price, d, alerts_cache
            )
            logger.info(f"⏭️ [중복상품 스킵] 최근 3일 내 동일 productId({product_id}) 이미 송출됨: {d['title'][:40]}")
            seen.add(deal_id)
            save_seen(seen)
            _drop_ocr_cache_entry(ocr_cache, deal_id)
            price_db.delete_pending_wait(wait_key)
            _funnel_drop("duplicate")
            return False
        allow_pid_reentry = True
        if drop_pct > 0:
            logger.info(f"📉 [가격하락 재진입 확정] {option_key} 추가 {drop_pct}%↓ ({total_price:,}원)")

    if p_info["sale_price"] < 1000:
        if ocr_failed and ocr_imgs:
            logger.warning(f"⏳ [OCR 일시 실패] 이미지 판독 미완료로 다음 회차 재시도: {base_title}")
            return False
        logger.info(f"⏭️ [스킵] 유효 가격 식별 불가: {base_title}")
        seen.add(deal_id)
        save_seen(seen)
        _drop_ocr_cache_entry(ocr_cache, deal_id)
        price_db.delete_pending_wait(wait_key)
        _funnel_drop("price_fail")
        return False

    fb = _funnel_bucket()
    if fb is not None:
        fb["price_ok"] = int(fb.get("price_ok", 0) or 0) + 1

    eval_deal = dict(d)
    eval_deal["comparison_price"] = detail.get("comparison_price", 0)
    if detail.get("comparison_label"):
        eval_deal["comparison_label"] = str(detail["comparison_label"])
    if int(detail.get("observed_days") or 0) > 0:
        eval_deal["observed_days"] = int(detail["observed_days"])
    if detail.get("baseline_source"):
        eval_deal["baseline_source"] = str(detail["baseline_source"])
    if detail.get("price_history_points"):
        eval_deal["price_history_points"] = list(detail["price_history_points"])
    if not int(eval_deal.get("review_count") or 0) and int(detail.get("review_count") or 0) > 0:
        eval_deal["review_count"] = int(detail["review_count"])
    if not float(eval_deal.get("rating_value") or 0.0) and float(detail.get("rating_value") or 0.0) > 0.0:
        eval_deal["rating_value"] = float(detail["rating_value"])
    eval_deal["votes"] = max(
        int(d.get("votes", 0) or 0),
        int(detail.get("extracted_votes", 0) or 0),
    )
    eval_deal["downvotes"] = max(
        int(d.get("downvotes", 0) or 0),
        int(detail.get("extracted_downvotes", 0) or 0),
    )
    eval_deal["comments"] = max(
        int(d.get("comments", 0) or 0),
        int(detail.get("extracted_comments", 0) or 0),
        len(detail.get("comment_texts") or []),
    )
    sighting = _sync_cross_community_queue_item(
        price_db, flyer_queue, product_id, source_name, deal_id, option_key, total_price, eval_deal, alerts_cache
    )
    if isinstance(sighting, dict):
        eval_deal["cross_source_count"] = int(sighting.get("cross_source_count", 1) or 1)
        eval_deal["cross_sources"] = list(sighting.get("cross_sources") or [])
        eval_deal["combined_votes"] = int(sighting.get("combined_votes", eval_deal["votes"]) or 0)
        eval_deal["combined_comments"] = int(sighting.get("combined_comments", eval_deal["comments"]) or 0)
        eval_deal["combined_downvotes"] = int(sighting.get("combined_downvotes", eval_deal["downvotes"]) or 0)
        eval_deal["earliest_seen_at"] = str(sighting.get("earliest_seen_at") or "")
    vel_info = compute_reaction_velocity(
        eval_deal["votes"],
        eval_deal["comments"],
        pending_wait,
        first_seen_iso=str(eval_deal.get("earliest_seen_at") or ""),
    )
    def _enuri_search_fetch(q: str) -> Tuple[int, str]:
        try:
            raw = _fetch_discovery_page(f"{enuri_market.ENURI_SEARCH_URL}?keyword={quote_plus(q)}")
            return 200, deal_discovery._raw_to_text(raw)
        except requests.HTTPError as he:
            code = int(getattr(getattr(he, "response", None), "status_code", 0) or 0)
            return code or 500, ""
        except Exception:
            return 0, ""

    if classify_deal_category(base_title, body_text) == "it" or classify_broad_field(base_title) == "it":
        eval_deal["item_id"] = _extract_coupang_option_ids(clean_url, raw_url)[1]
        if ENABLE_ENURI_MARKET and total_price >= 1000:
            em_res = enuri_market.query_enuri_market(base_title, total_price, fetch=_enuri_search_fetch)
            if em_res.get("is_fake_discount"):
                eval_deal["enuri_market"] = em_res
    else:
        _enrich_community_lowchart_comparison(
            eval_deal, source_name, p_info, clean_url, raw_url, price_db
        )
        _enrich_track_a_market_baseline(
            eval_deal, source_name, p_info, base_title, clean_url, raw_url, price_db
        )
        if (
            naver_market.is_configured()
            and not int(eval_deal.get("comparison_price") or 0)
            and int(p_info.get("orig_price") or 0) > total_price >= 1000
        ):
            nm_res = naver_market.query_naver_market(base_title, total_price)
            if int(nm_res.get("matched_count") or 0) >= 2:
                eval_deal["naver_market"] = nm_res
        if (
            ENABLE_ENURI_MARKET
            and not eval_deal.get("naver_market")
            and not int(eval_deal.get("comparison_price") or 0)
            and int(p_info.get("orig_price") or 0) > total_price >= 1000
        ):
            em_res = enuri_market.query_enuri_market(base_title, total_price, fetch=_enuri_search_fetch)
            if em_res:
                eval_deal["enuri_market"] = em_res

    if eval_deal.get("market_img_url") and not deal_discovery._trusted_chart_img_url(img_url):
        img_url = str(eval_deal["market_img_url"]).strip()

    # 유효 가격 관측 이력 적재 (확정 옵션/구성 + 확정 배송 조건 'free'|'paid'만 1일 최저가 기록)
    eval_res = evaluate_deal_quality(
        eval_deal,
        source_name,
        p_info,
        base_title,
        body_text,
        option_key=option_key,
        price_db=price_db,
        comment_texts=detail.get("comment_texts") or [],
    )
    if (
        is_comparable_option_key(option_key)
        and eval_res.get("obs_ship_type") in ("free", "paid", "wow_free")
        and _is_uncorroborated_community_price_outlier(
            price_db,
            source_name,
            option_key,
            str(eval_res["obs_ship_type"]),
            total_price,
            eval_deal,
        )
    ):
        logger.warning(
            "⚠️ [커뮤니티 가격 이상치 관측 보류] %s %s: %s원 vs 기존 중앙값",
            source_name,
            option_key,
            f"{total_price:,}",
        )
        price_db.upsert_pending_wait(
            wait_key,
            source_name,
            deal_id,
            option_key,
            d["link"],
            clean_title,
            str(eval_res["category"]),
            "history_price_anomaly",
            max_wait_minutes=_compute_wait_expire_minutes(),
            product_id=product_id,
        )
        _drop_ocr_cache_entry(ocr_cache, deal_id)
        _funnel_drop("history_price_anomaly")
        return False

    if (
        eval_res["reason"] != "permanent"
        and not (
            source_name == "arca" and detail.get("extracted_price")
            and not eval_res["passed"] and not p_info.get("discount_rate")
            and not eval_res.get("use_market_baseline")
        )
        and (eval_res["category"] != "it" or eval_res.get("it_market"))
        and not eval_res.get("is_ambiguous")
        and is_comparable_option_key(option_key)
        and eval_res.get("obs_ship_type") in ("free", "paid", "wow_free")
    ):
        um = eval_res.get("unit_metrics") or {}
        price_db.record_observation(
            option_key=option_key,
            product_id=product_id,
            total_price=total_price,
            sale_price=int(p_info["final_price"]),
            shipping_fee=int(p_info.get("shipping_fee", 0) or 0),
            orig_price=int(p_info["orig_price"]),
            shipping_type=str(eval_res["obs_ship_type"]),
            price_condition=str(p_info.get("price_condition") or ""),
            category=str(eval_res["category"]),
            source=source_name,
            metric_type=str(um.get("metric_type") or ""),
            metric_value=um.get("metric_value"),
            unit_bucket=classify_unit_bucket(base_title or clean_title, str(um.get("metric_type") or "")),
        )

    ok_q = bool(eval_res["passed"])
    reason = str(eval_res["reason"])
    if reason.startswith("it_"):
        logger.info("IT 시세 검증 보류 (%s) %s", reason, source_name)
        if reason in ("it_rate", "it_savings", "it_above_low", "it_unstable", "it_option"):
            _funnel_drop(reason)
            seen.add(deal_id)
            save_seen(seen)
            price_db.delete_pending_wait(wait_key)
            _drop_ocr_cache_entry(ocr_cache, deal_id)
            return False
    _log_small_deal(source_name, deal_id, int(p_info["final_price"]), "품질통과" if ok_q else reason)
    if not ok_q:
        if reason == "permanent":
            logger.info(f"🚫 [영구제외] 비핫딜/비추천 과다: {clean_title}")
            seen.add(deal_id)
            save_seen(seen)
            _drop_ocr_cache_entry(ocr_cache, deal_id)
            price_db.delete_pending_wait(wait_key)
            _funnel_drop("permanent")
        elif reason == "paid_shipping":
            logger.info(f"⏭️ [유료배송 제외] {clean_title} ({p_info.get('shipping_label') or '유료/조건부배송'})")
            seen.add(deal_id)
            save_seen(seen)
            _drop_ocr_cache_entry(ocr_cache, deal_id)
            price_db.delete_pending_wait(wait_key)
            _funnel_drop("paid_shipping")
        elif reason == "low_discount":
            min_cat_rate = _non_it_discount_minimums(int(p_info["final_price"] or 0), eval_res["category"])[0]
            used_market_base = bool(eval_res.get("use_market_baseline")) and int(eval_res.get("baseline_price") or 0) >= 1000
            if not used_market_base and ocr_failed and ocr_imgs and (
                p_info["orig_price"] <= p_info["final_price"]
                or p_info["discount_rate"] < min_cat_rate
            ):
                logger.warning(f"⏳ [OCR 일시 실패] 정상가/할인 근거 미확보로 다음 회차 재시도: {clean_title}")
                return False
            if used_market_base:
                base_p = int(eval_res["baseline_price"])
                obs_disc = int(eval_res.get("observed_disc_rate", 0) or 0)
                logger.info(
                    f"🚫 [평소 판매가 기준 미달 차단] cat={eval_res['category']}, "
                    f"평소판매가={base_p:,}원 vs 특가={int(p_info['final_price']):,}원 "
                    f"(실할인={obs_disc}% < {min_cat_rate}%, 표기정가={int(p_info['orig_price']):,}원): {clean_title}"
                )
            else:
                logged_disc = int(p_info["discount_rate"]) or int(eval_res.get("observed_disc_rate", 0) or 0)
                logger.info(
                    f"⏭️ [기준 미달 스킵] cat={eval_res['category']}, 할인={logged_disc}% (<{min_cat_rate}%): {clean_title}"
                )
            seen.add(deal_id)
            save_seen(seen)
            _drop_ocr_cache_entry(ocr_cache, deal_id)
            price_db.delete_pending_wait(wait_key)
            _funnel_drop("low_discount")
        else:
            wait_detail = str(eval_res.get("wait_reason") or "").strip()
            log_wait_reason = reason if reason.startswith("it_") else (wait_detail or "wait")
            price_db.upsert_pending_wait(
                wait_key=wait_key,
                source=source_name,
                post_id=deal_id,
                option_key=option_key,
                url=d["link"],
                title=clean_title,
                category=str(eval_res["category"]),
                reason="wait",
                max_wait_minutes=_compute_wait_expire_minutes(),
                product_id=product_id,
                votes=int(eval_deal.get("votes", 0) or 0),
                comments=int(eval_deal.get("comments", 0) or 0),
            )
            _funnel_drop(log_wait_reason)
            logger.info(
                f"⏳ [검증대기/{eval_res['category']}/{log_wait_reason}] 기준 미달(추천={eval_deal.get('votes',0)}, 댓글={eval_deal.get('comments',0)}, 할인={p_info['discount_rate']}%): {clean_title}"
            )
        return False

    price_db.delete_pending_wait(wait_key)
    track = str(eval_res["track"] or "A")
    ship_api_status = _verify_community_shipping_via_api(p_info, source_name, product_id, clean_title, option_key)
    if ship_api_status == "paid_blocked":
        logger.info(f"⏭️ [쿠팡 API 유료배송 차단] {clean_title} (pid={product_id})")
        seen.add(deal_id)
        save_seen(seen)
        _drop_ocr_cache_entry(ocr_cache, deal_id)
        _funnel_drop("paid_shipping")
        return False

    if eval_res.get("it_market"):
        proof = eval_res["it_market"]
        if _it_shipping(p_info) != proof["shipping"]:
            _funnel_drop("it_shipping")
            return False
        p_info.update(orig_price=proof["base"], discount_rate=eval_res["observed_disc_rate"])
        eval_deal["price_history_points"] = proof["points"]

    # 파트너스 딥링크 생성 (제3자 lptag 제거된 정규 URL 사용, 미등록 subId 기본 미전달)
    try:
        sub_id = _resolve_sub_id(source_name, track=track)
        deeplink = coupang_api.create_verified_product_link(clean_url, sub_id)
    except ValueError as e:
        logger.warning(f"⏭️ [{source_name}] 제휴 링크 검증 불일치 스킵: {deal_id} ({e})")
        seen.add(deal_id)
        save_seen(seen)
        _drop_ocr_cache_entry(ocr_cache, deal_id)
        price_db.delete_pending_wait(wait_key)
        _funnel_drop("link_fail")
        return False
    except Exception as e:
        logger.error(f"딥링크 생성 실패: {e}")
        _funnel_drop("link_fail")
        return False

    display_unit = ""
    eff_unit = str(eval_res.get("effective_unit_display") or "")
    if eval_res.get("is_ambiguous"):
        display_unit = ""
    elif eff_unit:
        display_unit = f"{eff_unit} (배송포함)" if int(p_info.get("shipping_fee", 0) or 0) > 0 else eff_unit

    p_info["unit_info"] = display_unit
    if eval_res.get("use_market_baseline") and int(eval_res.get("baseline_price") or 0) > int(p_info["final_price"]):
        effective_orig = int(eval_res["baseline_price"])
        effective_disc = int(eval_res.get("observed_disc_rate", 0) or 0)
    else:
        effective_orig = int(p_info["orig_price"]) or int(eval_res.get("baseline_price", 0) or 0)
        effective_disc = int(p_info["discount_rate"]) or int(eval_res.get("observed_disc_rate", 0) or 0)

    tracked_url = register_tracked_link(
        deeplink,
        deal_id=deal_id,
        product_id=product_id,
        source=source_name,
        track=track,
        title=clean_title,
        sale_price=int(p_info["final_price"]),
        discount_rate=effective_disc,
        unit_info=display_unit,
        shipping_label=str(p_info.get("shipping_label") or ""),
        option_key=option_key,
    )
    if _use_click_tracker_redirect():
        deeplink = tracked_url

    reaction_quote = extract_best_reaction_quote(
        detail.get("comment_texts") or [],
        fallback_reaction=str(p_info.get("reaction_text") or ""),
        max_len=40,
        body_text=body_text,
    )

    # 원글 처리 여부와 실제 상품 발송 이력은 별개다.
    if flyer_queue is not None:
        item_qs = parse_qs(urlparse(clean_url).query)
        if not item_qs.get("itemId"):
            item_qs = parse_qs(urlparse(raw_url).query)
        item_id_val = str((item_qs.get("itemId") or [""])[0] or "").strip()
        if not item_id_val.isdigit():
            item_id_val = ""
        item = {
            "deal_id": deal_id,
            "product_id": product_id,
            "item_id": item_id_val,
            "option_key": option_key,
            "source": source_name,
            "source_url": d["link"],
            "track": track,
            "comparison_label": eval_res.get("comparison_label", ""),
            "observed_days": int(eval_res.get("observed_days") or eval_deal.get("observed_days") or 0),
            "observed_at": observed_at,
            "obs_ship_type": str(eval_res.get("obs_ship_type") or p_info.get("shipping_type") or ""),
            "category": eval_res["category"],
            "evidence_badge": eval_res["evidence_badge"],
            "evidence_note": eval_res["evidence_note"],
            "is_30d_low": bool(eval_res.get("is_30d_low")),
            "observed_low_label": str(eval_res.get("observed_low_label") or ""),
            "rarity_label": str(eval_res.get("rarity_label") or ""),
            "clean_title": clean_title,
            "short_title": shorten_card_title(clean_title),
            "orig_price": effective_orig,
            "sale_price": int(p_info["final_price"]),
            "discount_rate": effective_disc,
            "unit_info": display_unit,
            "votes": int(eval_deal.get("votes", 0) or 0),
            "downvotes": int(eval_deal.get("downvotes", 0) or 0),
            "comments": int(eval_deal.get("comments", 0) or 0),
            "reaction_text": reaction_quote,
            "shipping_fee": int(p_info.get("shipping_fee", 0) or 0),
            "shipping_type": str(p_info.get("shipping_type") or ""),
            "shipping_condition": str(p_info.get("shipping_condition") or ""),
            "shipping_label": str(p_info.get("shipping_label") or ""),
            "price_condition": str(p_info.get("price_condition") or ""),
            "chip": build_card_chip(
                clean_title,
                effective_orig,
                int(p_info["final_price"]),
                display_unit,
                shipping_label=str(p_info.get("shipping_label") or ""),
                shipping_fee=int(p_info.get("shipping_fee") or 0),
            ),
            "deeplink": deeplink,
            "img_url": img_url,
            "queued_at": int(time.time()),
            "collection_run": _COLLECTION_RUN_ID,
            "broad_field": alert_category({"clean_title": clean_title, "category": eval_res["category"]}),
            "is_recognized_brand": _is_recognized_retail_brand(clean_title),
            "cross_source_count": int(eval_deal.get("cross_source_count", 1 if source_name in COMMUNITY_REACTION_SOURCES else 0) or 0),
            "cross_sources": list(eval_deal.get("cross_sources") or []),
            "combined_votes": int(eval_deal.get("combined_votes", eval_deal.get("votes", 0)) or 0),
            "combined_comments": int(eval_deal.get("combined_comments", eval_deal.get("comments", 0)) or 0),
            "combined_downvotes": int(eval_deal.get("combined_downvotes", eval_deal.get("downvotes", 0)) or 0),
            "is_fast_surge": bool(vel_info.get("is_fast_surge")),
            "positive_hits": int(eval_res.get("positive_hits", 0) or 0),
            "trap_hits": int(eval_res.get("trap_hits", 0) or 0),
            "sentiment_bonus": int(eval_res.get("sentiment_bonus", 0) or 0),
            "unit_vs_median_ratio": float(eval_res.get("unit_vs_median_ratio", 0.0) or 0.0),
            "unit_percentile_p10": bool(eval_res.get("unit_percentile_p10")),
            "review_count": int(eval_deal.get("review_count", 0) or 0),
            "rating_value": float(eval_deal.get("rating_value", 0.0) or 0.0),
        }
        chart_pts = _collect_item_price_history_points(
            price_db,
            option_key,
            str(eval_res.get("obs_ship_type") or p_info.get("shipping_type") or ""),
            int(p_info["final_price"]),
            chart_points=eval_deal.get("price_history_points"),
        )
        if chart_pts:
            item["price_history_points"] = chart_pts
        range_sum = eval_deal.get("price_range_summary") or detail.get("price_range_summary")
        if eval_res.get("it_market"):
            item["it_market"] = eval_res["it_market"]
        elif isinstance(range_sum, dict) and range_sum:
            item["price_range_summary"] = dict(range_sum)
        if _prepare_quality(item, price_db, datetime.now(KST)):
            seen.add(deal_id)
            save_seen(seen)
            _drop_ocr_cache_entry(ocr_cache, deal_id)
            _funnel_drop("duplicate_unit")
            return False
        _score_flyer_item(item, alerts_cache=alerts_cache)
        if allow_pid_reentry:
            item["allow_pid_reentry"] = True
        is_breaking = _is_breaking_solo_eligible(item)
        is_high_disc_solo = False
        if not is_breaking and not is_quiet_hours() and _is_high_discount_solo_candidate_precheck(item, quota=quota):
            _ensure_batch_price_history_points([item], price_db=price_db)
            is_high_disc_solo = _is_high_discount_solo_eligible(item, quota=quota)

        if (is_breaking or is_high_disc_solo) and not is_quiet_hours():
            solo_mode = (
                ("" if (ENABLE_LOW_PRICE_SOLO_BAIT and is_low_price_solo_bait(item)) else "breaking_solo")
                if is_breaking
                else "high_discount_solo"
            )
            solo_status = _send_verified_solo_flyer(
                item,
                solo_mode=solo_mode,
                source_name=source_name,
                deal_id=deal_id,
                product_id=product_id,
                option_key=option_key,
                total_price=total_price,
                sale_price=int(p_info["final_price"]),
                track=track,
                seen=seen,
                price_db=price_db,
                quota=quota,
                ocr_cache=ocr_cache,
                funnel_stats=funnel_stats,
                run_stats=run_stats,
                fb=fb,
            )
            if solo_status == "duplicate":
                return False
            if solo_status == "gate_blocked":
                return False
            if solo_status == "sent":
                notify_keyword_subscribers(
                    item,
                    alerts=alerts_cache,
                    notified_deal_ids=notified_deal_ids,
                    price_db=price_db,
                )
                time.sleep(2)
                return True

        flyer_queue.append(item)
        _log_small_deal(source_name, deal_id, item["sale_price"], "발송대기")
        seen.add(deal_id)
        save_flyer_queue(flyer_queue)
        save_seen(seen)
        _drop_ocr_cache_entry(ocr_cache, deal_id)
        if run_stats is not None:
            run_stats["queued"] = run_stats.get("queued", 0) + 1
        if fb is not None:
            fb["passed"] = int(fb.get("passed", 0) or 0) + 1
        logger.info(
            f"📥 [{source_name}/Track{track}] 전단지 큐 적재 ({len(flyer_queue)}/{FLYER_BATCH_SIZE}): {clean_title} "
            f"(정가={item['orig_price']:,}원, 특가={item['sale_price']:,}원, 할인율={item['discount_rate']}%, 배송={item['shipping_label'] or '미확인'})"
        )
        _enqueue_immediate_category_dm(item)
        notify_keyword_subscribers(
            item,
            alerts=alerts_cache,
            notified_deal_ids=notified_deal_ids,
            price_db=price_db,
        )
        return True

    p_info["reaction_text"] = reaction_quote
    msg = format_deal_message(clean_title, p_info, deal_url=deeplink)
    btn_price = p_info["final_price"]
    btn_text = f"🛒 쿠팡에서 {btn_price:,}원에 구매하기 ↗" if btn_price >= 1000 else "🛒 쿠팡에서 보기 ↗"

    direct_buttons = [
        [{"text": btn_text, "url": deeplink, "style": "success"}],
        [{"text": "🔔 원하는 품목만 알림 받기", "url": "https://t.me/coupang_deal_hub_bot?start=categories"}],
    ]
    if not _filter_d1_already_published(
        [{"deal_id": deal_id, "product_id": product_id, "source": source_name, "allow_pid_reentry": allow_pid_reentry}],
        seen=seen,
        funnel_stats=funnel_stats,
    ):
        save_seen(seen)
        _drop_ocr_cache_entry(ocr_cache, deal_id)
        return False
    ok = send_telegram(
        chat_id=CHANNEL_ID,
        text=msg,
        photo_url=img_url,
        inline_keyboard=direct_buttons,
    )

    if ok:
        _register_posted_batch(_LAST_SENT_MESSAGE_ID, msg, [{
            "deal_id": deal_id, "product_id": product_id, "clean_title": clean_title,
            "option_key": option_key, "sale_price": int(btn_price),
            "category": eval_res["category"], "source": source_name, "source_url": d["link"],
            "deeplink": deeplink, "img_url": img_url,
        }], direct_buttons)
        seen.add(deal_id)
        mark_product_seen(product_id, seen)
        save_seen(seen)
        _drop_ocr_cache_entry(ocr_cache, deal_id)
        price_db.record_published(option_key, product_id, total_price, int(p_info["final_price"]), track=track)
        logger.info(
            f"✅ [{source_name}/Track{track}] 송출 완료: {clean_title} "
            f"(정가={p_info['orig_price']:,}원, 특가={p_info['final_price']:,}원, 할인율={p_info['discount_rate']}%)"
        )
        notify_keyword_subscribers(
            {
                "deal_id": deal_id,
                "product_id": product_id,
                "option_key": option_key,
                "clean_title": clean_title,
                "orig_price": effective_orig,
                "sale_price": int(p_info["final_price"]),
                "discount_rate": effective_disc,
                "unit_info": display_unit,
                "shipping_label": str(p_info.get("shipping_label") or ""),
                "reaction_text": reaction_quote,
                "img_url": img_url,
                "source": source_name,
                "deeplink": deeplink,
            },
            alerts=alerts_cache,
            notified_deal_ids=notified_deal_ids,
            price_db=price_db,
        )
        time.sleep(2)
        return True

    return False


def _prune_flyer_queue(queue: List[Dict[str, Any]], cur_ts: float) -> bool:
    """만료(TTL 초과) 또는 중복 product_id 항목 정리. 변경 시 True 반환"""
    cutoff = cur_ts - FLYER_ITEM_TTL_HOURS * 3600
    kept: List[Dict[str, Any]] = []
    seen_pids: Set[str] = set()
    seen_dids: Set[str] = set()
    changed = False
    for it in queue:
        q_ts = int(it.get("queued_at", cur_ts) or cur_ts)
        did = str(it.get("deal_id") or "")
        pid = str(it.get("product_id") or "")
        if q_ts < cutoff:
            _log_small_deal(it.get("source"), did, int(it.get("sale_price") or 0), "대기만료")
            changed = True
            continue
        if int(it.get("recheck_fail_count", 0) or 0) >= FLYER_QUEUE_MAX_RECHECK_FAILS:
            _log_small_deal(it.get("source"), did, int(it.get("sale_price") or 0), "재조회초과")
            changed = True
            continue
        if (
            not ENABLE_COMMUNITY_HOT_NO_ORIG
            and not ENABLE_TRACK_B2_NO_ORIG_FOOD
            and int(it.get("discount_rate", 0) or 0) <= 0
            and not it.get("is_goldbox_curated")
        ):
            changed = True
            continue
        if (did and did in seen_dids) or (pid and pid in seen_pids):
            _log_small_deal(it.get("source"), did, int(it.get("sale_price") or 0), "대기중복")
            changed = True
            continue
        if did:
            seen_dids.add(did)
        if pid:
            seen_pids.add(pid)
        kept.append(it)
    if changed:
        queue[:] = kept
    return changed


def _to_kst_dt(dt: Optional[datetime] = None) -> datetime:
    cur = dt or datetime.now(KST)
    return cur.astimezone(KST) if cur.tzinfo else cur.replace(tzinfo=KST)


def _get_active_scheduled_slot(
    now_dt: Optional[datetime] = None,
    quota: Optional[Dict[str, Any]] = None,
) -> Optional[Tuple[int, str, str, datetime]]:
    """현재 KST 시각이 1·2·3차 정기 송출 윈도우 안에 있고 아직 미발송이면 (차수, 라벨, 키, 시작시각) 반환."""
    cur_dt = _to_kst_dt(now_dt)
    today_key = cur_dt.strftime("%Y%m%d")
    already = {str(s).strip() for s in (quota.get("flushed_slots") or [])} if isinstance(quota, dict) else set()
    for slot_idx, slot_hour, slot_label in SCHEDULED_FLYER_SLOTS:
        slot_start = cur_dt.replace(hour=slot_hour, minute=0, second=0, microsecond=0)
        slot_end = slot_start + timedelta(minutes=SCHEDULED_SLOT_WINDOW_MINUTES)
        slot_key = f"{today_key}:{slot_idx}"
        if slot_start <= cur_dt < slot_end and slot_key not in already:
            return slot_idx, slot_label, slot_key, slot_start
    return None


def _resolve_channel_slot_bucket(item: Dict[str, Any]) -> str:
    """공개 채널 슬롯용 3대 분류(food / it / living) 반환."""
    bf = alert_category(item)
    if bf == "it":
        return "it"
    if bf == "food":
        return "food"
    return "living"


def _flyer_priority_score(item: Dict[str, Any]) -> Tuple[float, int, int, int]:
    """100점 핫딜 종합 점수·메이저 브랜드·할인율·대기순으로 정렬 키(작을수록 우선) 생성."""
    title = str(item.get("clean_title") or "")
    is_major = _is_recognized_retail_brand(title)
    if item.get("selection_score") is not None:
        sc = float(item["selection_score"])
    elif item.get("hotdeal_score") is not None:
        sc = float(item.get("hotdeal_score") or 0.0)
    else:
        sc = float(_score_flyer_item(item).get("score") or 0.0)
    disc = int(item.get("discount_rate", 0) or 0)
    return (
        -round(sc, 1),
        0 if is_major else 1,
        -disc,
        int(item.get("queued_at", 0) or 0),
    )


_OFFICIAL_COUPANG_LINK_RE = re.compile(r"^https://link\.coupang\.com/(?:a/[A-Za-z0-9]+$|re/AFFSDP\?)")


def _serialize_waiting_flyer_items(
    queue: List[Dict[str, Any]],
    max_items: int = 20,
) -> List[Dict[str, Any]]:
    """관리자 전단지 현황(D1) 동기화용 대기 상품 요약 목록 생성 (공식 쿠팡 제휴 링크만 허용)."""
    items: List[Dict[str, Any]] = []
    ordered = sorted((x for x in (queue or []) if isinstance(x, dict)), key=_flyer_priority_score)
    for it in ordered[: max(0, int(max_items))]:
        raw_url = str(it.get("deeplink") or "").strip()
        safe_url = raw_url if _OFFICIAL_COUPANG_LINK_RE.match(raw_url) else ""
        pts = it.get("price_history_points")
        chart_days = len(pts) if isinstance(pts, list) else 0
        items.append(
            {
                "title": str(it.get("clean_title") or it.get("short_title") or "쿠팡 핫딜").strip()[:48],
                "bucket": _resolve_channel_slot_bucket(it),
                "sale_price": int(it.get("sale_price", 0) or 0),
                "orig_price": int(it.get("orig_price", 0) or 0),
                "discount_rate": int(it.get("discount_rate", 0) or 0),
                "comparison_label": str(it.get("comparison_label") or "").strip()[:16],
                "shipping_label": str(it.get("shipping_label") or "").strip()[:48],
                "source": str(it.get("source") or "").strip()[:24],
                "is_30d_low": bool(it.get("is_30d_low")),
                "chart_days": chart_days,
                "queued_at": int(it.get("queued_at", 0) or 0),
                "url": safe_url,
            }
        )
    return items


def should_flush_partial_queue(
    queue: List[Dict[str, Any]],
    now_dt: Optional[datetime] = None,
    now_ts: Optional[float] = None,
    quota: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, str]:
    """회차별 송출에서는 한 건만 있어도 즉시 송출 대상으로 판정한다."""
    if not queue:
        return False, "empty"
    cur_dt = _to_kst_dt(now_dt)

    if ENABLE_SCHEDULED_FLYER_SLOTS:
        slot_info = _get_active_scheduled_slot(now_dt=cur_dt, quota=quota)
        if slot_info is not None:
            return True, f"scheduled_slot_{slot_info[0]}"
        return False, "waiting_scheduled_slot"

    return True, "collection_run"



def _flyer_brand_token(title: str) -> str:
    cleaned = re.sub(r"^\[[^\]]*\]\s*", "", str(title or "").strip())
    tokens = [tok.strip().lower() for tok in cleaned.split() if tok.strip()]
    return tokens[0] if tokens else ""


def _flyer_product_family_key(title: str) -> str:
    """'오리온 포카칩 어니언'과 '포카칩 오리온 황치즈'처럼 같은 제품군을 묶어 연속 도배를 막는다."""
    cleaned = re.sub(r"^[^)]{1,10}\)\s*", "", str(title or "").strip())
    cleaned = re.sub(r"^\[[^\]]*\]\s*", "", cleaned)
    cleaned = re.sub(r"\d+(?:\.\d+)?\s*(?:kg|g|ml|l|개입|개|매|팩|입|봉|병|캔|롤|포|캡슐)", " ", cleaned, flags=re.IGNORECASE)
    tokens = [re.sub(r"[^가-힣a-z0-9]", "", t.lower()) for t in cleaned.split()]
    tokens = [t for t in tokens if len(t) >= 2 and t not in ("오리지널", "어니언", "어니언맛", "황치즈", "스윗", "마일드", "리필", "본품", "대용량")]
    known_families = ("포카칩", "초코파이", "몽쉘", "빈츠", "마가렛트", "진라면", "신라면", "비빔면", "불닭", "햇반", "스팸", "연세우유", "유한락스", "크리넥스")
    joined = " ".join(tokens)
    for fam in known_families:
        if fam in joined:
            return fam
    return tokens[0] if tokens else ""


def _select_diverse_flyer_batch(
    queue: List[Dict[str, Any]],
    take_n: int,
    score_fn: Optional[Any] = None,
) -> List[Dict[str, Any]]:
    """할인율·우선순위·대기순으로 정렬하되 한 전단지(4칸) 내 동일 분야(최대 2칸)·브랜드·제품군 도배를 완화."""
    key_fn = score_fn or (lambda x: (-int(x.get("discount_rate", 0) or 0), int(x.get("queued_at", 0) or 0)))
    ordered = sorted(queue, key=key_fn)
    if take_n <= 1 or len(ordered) <= 2:
        return ordered[:take_n]

    picked: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    field_counts: Dict[str, int] = {}
    brand_counts: Dict[str, int] = {}
    family_counts: Dict[str, int] = {}

    for it in ordered:
        if len(picked) >= take_n:
            break
        bf = alert_category(it)
        if bf == "general":
            bf = str(it.get("category") or "general")
        brand = _flyer_brand_token(str(it.get("clean_title") or ""))
        fam = _flyer_product_family_key(str(it.get("clean_title") or ""))
        if field_counts.get(bf, 0) >= 2:
            skipped.append(it)
            continue
        if brand and len(brand) >= 2 and brand_counts.get(brand, 0) >= 1:
            skipped.append(it)
            continue
        if fam and len(fam) >= 2 and family_counts.get(fam, 0) >= 1:
            skipped.append(it)
            continue
        picked.append(it)
        field_counts[bf] = field_counts.get(bf, 0) + 1
        if brand:
            brand_counts[brand] = brand_counts.get(brand, 0) + 1
        if fam:
            family_counts[fam] = family_counts.get(fam, 0) + 1

    if len(picked) < take_n and skipped:
        still_skipped: List[Dict[str, Any]] = []
        for it in skipped:
            if len(picked) >= take_n:
                break
            bf = alert_category(it)
            if field_counts.get(bf, 0) < 2:
                picked.append(it)
                field_counts[bf] = field_counts.get(bf, 0) + 1
            else:
                still_skipped.append(it)
        for it in still_skipped:
            if len(picked) >= take_n:
                break
            picked.append(it)

    return picked


def _count_d1_slot_posts_sent(slot_start_dt: datetime) -> Tuple[int, int, Set[str]]:
    """D1 posted_messages를 조회해 해당 슬롯(local_kr+gha 합산) 내 기송출 (묶음 전단지 수, IT 단독 카드 수, 기송출 버킷 집합) 반환."""
    try:
        rows = fetch_active_posted_messages(hours=2, min_recheck_min=0, limit=12)
    except Exception:
        return 0, 0, set()
    if not isinstance(rows, list):
        return 0, 0, set()
    slot_start_kst = _to_kst_dt(slot_start_dt)
    batch_cnt = 0
    it_cnt = 0
    sent_buckets: Set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        posted_raw = str(row.get("posted_at") or "").strip()
        if not posted_raw:
            continue
        try:
            posted_dt = datetime.fromisoformat(posted_raw.replace("Z", "+00:00"))
            posted_kst = _to_kst_dt(posted_dt)
        except Exception:
            continue
        if posted_kst < slot_start_kst:
            continue
        cap = str(row.get("caption") or "")
        if "[대란 속보" in cap:
            continue
        if re.search(r"\[[123]차 (?:아침|점심|저녁)\s*·", cap):
            batch_cnt += 1
            if re.search(r"\[[123]차 (?:아침|점심|저녁)\s*·\s*식품", cap):
                sent_buckets.add("food")
            else:
                sent_buckets.add("living")
        elif cap.startswith("💻") or "[IT" in cap[:40]:
            it_cnt += 1
    return batch_cnt, it_cnt, sent_buckets


def should_flush_slot_before_background_observe(
    queue: List[Dict[str, Any]],
    quota: Optional[Dict[str, Any]],
    now_dt: Optional[datetime] = None,
) -> bool:
    """정기 슬롯이 열려 있고 대기 큐에 상품이 있으면 백그라운드 관측 전에 먼저 송출해 검색 API 검증 한도를 우선 확보한다."""
    if not ENABLE_SCHEDULED_FLYER_SLOTS or not queue:
        return False
    cur_dt = _to_kst_dt(now_dt)
    if is_quiet_hours(cur_dt):
        return False
    return _get_active_scheduled_slot(now_dt=cur_dt, quota=quota) is not None


def _filter_surviving_queue_items(
    queue: List[Dict[str, Any]],
    now_dt: datetime,
    *,
    seen: Optional[Set[str]] = None,
    funnel_stats: Optional[Dict[str, Dict[str, Any]]] = None,
    skip_buckets: Optional[Set[str]] = None,
    retry_items: Optional[Set[int]] = None,
) -> List[Dict[str, Any]]:
    """정기 슬롯 송출 직전 D1 중복·원글 품절·가격 +5%/정가 복귀·API 미확인 상품을 제외하고 최상위 생존 딜을 추린다."""
    fresh = _filter_d1_already_published(queue, seen=seen, funnel_stats=funnel_stats)
    if not fresh:
        return []
    def _record_queue_reason(src_name: str, reason_key: str) -> None:
        if funnel_stats is None or not reason_key:
            return
        key = src_name or "unknown"
        bucket_st = funnel_stats.setdefault(
            key,
            {"found": 0, "new": 0, "price_ok": 0, "passed": 0, "blocked": 0, "reasons": {}},
        )
        reasons_map = bucket_st.setdefault("reasons", {})
        reasons_map[reason_key] = int(reasons_map.get(reason_key, 0) or 0) + 1

    now_ts_int = int(now_dt.timestamp())
    bucket_caps = {
        "food": FLYER_BATCH_SIZE,
        "living": FLYER_BATCH_SIZE,
        "it": SCHEDULED_SLOT_MAX_IT_SOLO,
    }
    bucket_counts = {"food": 0, "living": 0, "it": 0}
    survivors: List[Dict[str, Any]] = []
    for it in sorted(fresh, key=_flyer_priority_score):
        src = str(it.get("source") or "").strip().lower()
        sale_p = int(it.get("sale_price", 0) or 0)
        q_ts = int(it.get("queued_at") or 0)
        if q_ts > 0 and (now_ts_int - q_ts) >= FLYER_ITEM_TTL_HOURS * 3600:
            _log_small_deal(src, it.get("deal_id"), sale_p, "대기만료")
            _record_queue_reason(src, "queue_expired")
            continue
        if int(it.get("recheck_fail_count", 0) or 0) >= FLYER_QUEUE_MAX_RECHECK_FAILS:
            _log_small_deal(src, it.get("deal_id"), sale_p, "재조회초과")
            _record_queue_reason(src, "queue_recheck_fail_drop")
            continue
        if (src == "direct_tracker" and not _is_it_item(it) and int(it.get("discount_rate") or 0) >= 50
                and not it.get("direct_chart_checked") and not _verified_unit_info(it)):
            # 배포 전 적재된 근거 없는 반값 상품도 검색 예산을 쓰기 전에 제외한다.
            _record_queue_reason(src, "dt_unverified_half_off")
            continue
        if _is_it_item(it) and not it.get("is_goldbox_curated") and (not it_market.eligible(it, now_dt)
                               or _it_shipping(it) != it["it_market"]["shipping"]):
            logger.info("IT 발송 제외 (유효한 당일 시세 검증 없음)")
            continue
        bucket = _resolve_channel_slot_bucket(it)
        if (skip_buckets and bucket in skip_buckets) or (
            ENABLE_SCHEDULED_FLYER_SLOTS and bucket_counts.get(bucket, 0) >= bucket_caps[bucket]
        ):
            if retry_items is not None:
                retry_items.add(id(it))
            continue
        next_at = int(it.get("recheck_next_at") or 0)
        if next_at > now_ts_int:
            if retry_items is not None:
                retry_items.add(id(it))
            continue
        src_url = str(it.get("source_url") or "").strip()
        opt_key = str(it.get("option_key") or "").strip()
        if src and src_url and src != "dealbago":
            try:
                if _is_source_post_closed(src, src_url, option_key=opt_key) is True:
                    _log_small_deal(src, it.get("deal_id"), sale_p, "원글종료")
                    logger.info(f"🛑 [슬롯 직전 품절 제외] {it.get('clean_title', '')}")
                    continue
            except Exception:
                pass
        obs_ts = int(it.get("observed_at") or q_ts or 0)
        fresh_goldbox = (
            src == "goldbox_auto"
            and sale_p >= 1000
            and obs_ts > 0
            and 0 <= (now_ts_int - obs_ts) <= 600
        )
        orig_p = int(it.get("orig_price", 0) or 0)
        probe = dict(it)
        if fresh_goldbox:
            probe["verified_live_price"] = sale_p
        elif src != "dealbago":
            probe.pop("verified_live_price", None)
            # 한 회차에 한 번만 조회한다. 재시도 회차에는 제목 뒷부분의 품목명도 번갈아 사용한다.
            if q_ts > 0:
                elapsed = max(0, now_ts_int - q_ts)
                probe["_alternate_query"] = bool(((elapsed + 90) // 300) % 2)
            _refresh_posted_price(probe, now_dt)
        if src == "dealbago" or src in _COUPANG_API_PRICE_REFRESH_SOURCES:
            if src == "dealbago":
                live_p = _fetch_dealbago_live_price(it)
            else:
                live_p = int(probe.get("verified_live_price") or 0)
            if live_p < 0:
                _log_small_deal(src, it.get("deal_id"), sale_p, "옵션품절")
                _record_queue_reason(src, "queue_sold_out")
                continue
            if live_p == 0:
                refresh_status = str(probe.get("_price_refresh_status") or "")
                if refresh_status == "budget_limited":
                    _log_small_deal(src, it.get("deal_id"), sale_p, "예산대기")
                    _record_queue_reason(src, "queue_budget_wait")
                    if retry_items is not None:
                        retry_items.add(id(it))
                elif refresh_status == "option_not_found":
                    fails = int(it.get("recheck_fail_count") or 0) + 1
                    it["recheck_fail_count"] = fails
                    if fails >= FLYER_QUEUE_MAX_RECHECK_FAILS:
                        _log_small_deal(src, it.get("deal_id"), sale_p, "재조회초과")
                        _record_queue_reason(src, "queue_recheck_fail_drop")
                    else:
                        backoff_min = _QUEUE_RECHECK_BACKOFF_MINUTES[
                            min(fails - 1, len(_QUEUE_RECHECK_BACKOFF_MINUTES) - 1)
                        ]
                        it["recheck_next_at"] = now_ts_int + backoff_min * 60
                        _log_small_deal(src, it.get("deal_id"), sale_p, "재조회보류")
                        if retry_items is not None:
                            retry_items.add(id(it))
                else:
                    err_cnt = int(it.get("recheck_error_count") or 0) + 1
                    it["recheck_error_count"] = err_cnt
                    backoff_min = _QUEUE_RECHECK_BACKOFF_MINUTES[
                        min(err_cnt - 1, len(_QUEUE_RECHECK_BACKOFF_MINUTES) - 1)
                    ]
                    it["recheck_next_at"] = now_ts_int + backoff_min * 60
                    _log_small_deal(src, it.get("deal_id"), sale_p, "재조회보류")
                    _record_queue_reason(src, "queue_transient_retry")
                    if retry_items is not None:
                        retry_items.add(id(it))
                continue
            it.pop("recheck_next_at", None)
            it.pop("recheck_fail_count", None)
            it.pop("recheck_error_count", None)
            if sale_p > 0 and ((orig_p > sale_p and live_p >= orig_p) or (live_p * 100 >= sale_p * 105)):
                _log_small_deal(src, it.get("deal_id"), sale_p, "가격상승")
                _record_queue_reason(src, "queue_price_risen")
                logger.info(
                    f"📈 [슬롯 직전 가격상승 제외] {it.get('clean_title', '')} "
                    f"(큐={sale_p:,}원 -> 현재={live_p:,}원)"
                )
                continue
            it["observed_at"] = int(time.time())
            if live_p != sale_p:
                it["sale_price"] = live_p
                metrics = compute_effective_unit_metrics(str(it.get("clean_title") or ""), live_p + int(it.get("shipping_fee") or 0))
                it["unit_info"] = str(metrics.get("display_unit") or "")
                if live_p > sale_p:
                    it["is_30d_low"] = False
                    it["observed_low_label"] = ""
                if orig_p > live_p >= 1000:
                    it["discount_rate"] = max(0, (orig_p - live_p) * 100 // orig_p)
                else:
                    it["discount_rate"] = 0
                it["chip"] = build_card_chip(
                    str(it.get("clean_title") or ""),
                    orig_p,
                    live_p,
                    str(it.get("unit_info") or ""),
                    shipping_label=str(it.get("shipping_label") or ""),
                    shipping_fee=int(it.get("shipping_fee") or 0),
                )
        elif int(probe.get("quoted_price") or 0) > 0 and sale_p > 0:
            quote = int(probe["quoted_price"])
            if (orig_p > sale_p and quote >= orig_p) or quote * 100 >= sale_p * 105:
                _log_small_deal(src, it.get("deal_id"), sale_p, "가격상승")
                continue
        if src == "direct_tracker" and not _is_it_item(it):
            # 대기 중 가격이 바뀌어도 검증 당시의 할인율과 최저가 표기를 재사용하지 않는다.
            if int(it.get("sale_price") or 0) != sale_p:
                it["evidence_badge"] = it["observed_low_label"] = ""
                it["is_30d_low"] = False
                if not it.get("unit_info") and int(it.get("discount_rate") or 0) >= 50 and not it.get("direct_chart_checked"):
                    _record_queue_reason(src, "dt_unverified_half_off")
                    continue
        if _is_it_item(it) and not it.get("is_goldbox_curated"):
            if not it_market.eligible(it, now_dt):
                logger.info("IT 발송 제외 (현재가 기준 미달)")
                continue
            # 다음 회차까지 대기한 커뮤니티 상품은 원글의 조건부 가격이 여전히 일치해야 한다.
            if (src not in _COUPANG_API_PRICE_REFRESH_SOURCES and src != "dealbago"
                    and now_dt.timestamp() - int(it.get("queued_at") or 0) >= 180):
                db_failed = False
                history, quote = [], 0
                try:
                    history, quote = it_market.external_snapshot(
                        opt_key, it.get("item_id"), it["it_market"]["shipping"], _fetch_discovery_page)
                except Exception:
                    db_failed = True
                db_fresh = bool(history) and 0 <= (now_dt.date() - history[-1][0]).days <= 1
                if not db_failed and db_fresh and quote > 0:
                    pass
                else:
                    quote = 0
                    try:
                        lc_stats, lc_live = it_market.lowchart_snapshot(
                            opt_key, it.get("item_id"), it["it_market"]["shipping"], now_dt, _fetch_discovery_page)
                        if lc_stats and lc_stats.get("fresh_quote") and lc_live > 0:
                            quote = lc_live
                    except Exception:
                        quote = 0
                if quote != sale_p:
                    if not quote and retry_items is not None:
                        retry_items.add(id(it))
                    continue
            it["price_history_points"] = _collect_item_price_history_points(
                None, opt_key, it["it_market"]["shipping"], it["sale_price"],
                chart_points=it["it_market"]["points"], now_dt=now_dt)
            it.update(_it_evidence(it["it_market"], it["sale_price"]))
        if _prepare_quality(it, get_price_db() if PUBLIC_GUIDE else None, now_dt):
            continue
        survivors.append(it)
        bucket_counts[bucket] += 1
    return survivors


def _refresh_expired_arca_image(item: Dict[str, Any], now_ts: float) -> None:
    """대기 중 만료된 아카라이브 사진은 같은 원글의 동일 파일로만 갱신한다."""
    if item.get("source") != "arca":
        return
    previous = urlsplit(str(item.get("img_url") or ""))
    article = urlsplit(str(item.get("source_url") or ""))
    if (previous.scheme, previous.netloc) != ("https", "ac.arca.live"):
        return
    if (article.scheme, article.netloc) != ("https", "arca.live") or not re.fullmatch(r"/b/hotdeal/\d+/?", article.path):
        return
    expires = parse_qs(previous.query).get("expires", [""])[0]
    if not expires.isdigit() or int(expires) > now_ts + 60:
        return
    detail = parse_arcalive_detail(article.geturl()) or {}
    candidates = [detail.get("img_url"), *(detail.get("ocr_img_urls") or [])]
    for candidate in candidates:
        if not candidate or not isinstance(candidate, str):
            continue
        refreshed = urlsplit(candidate)
        if (refreshed.scheme, refreshed.netloc, refreshed.path) != (previous.scheme, previous.netloc, previous.path):
            continue
        valid_until = parse_qs(refreshed.query).get("expires", [""])[0]
        if valid_until.isdigit() and int(valid_until) > now_ts:
            item["img_url"] = candidate
            return


def _send_and_record_flyer_batch(
    batch: List[Dict[str, Any]],
    quota: Dict[str, Any],
    *,
    cur_ts: float,
    batch_mode: str = "",
    flush_reason: str = "",
    seen: Optional[Set[str]] = None,
    gate_rejected_out: Optional[Set[int]] = None,
) -> Tuple[int, bool]:
    """전단지 1건(1~4칸)을 렌더링·송출·D1등록·할당량 반영하고 (송출 상품 수, 전송오류 여부) 반환."""
    if not batch:
        return 0, False
    comm_cnt = int(quota.get("community_sent", 0) or 0)
    gb_cnt = int(quota.get("goldbox_sent", 0) or 0)
    budget = min(DAILY_MAX_COMMUNITY_DEALS - comm_cnt, DAILY_MAX_TOTAL_DEALS - comm_cnt - gb_cnt)
    if budget <= 0:
        logger.info("⏸️ [송출 제한] 일일 상한 도달로 전단지 송출 중단")
        return 0, False
    dt_room = max(0, DAILY_MAX_DIRECT_TRACKER_DEALS - int(quota.get("direct_tracker_sent", 0) or 0))
    dt_in_batch = 0
    capped_batch: List[Dict[str, Any]] = []
    for it in batch:
        if str(it.get("source") or "").strip().lower() == "direct_tracker":
            if dt_in_batch >= dt_room:
                _log_small_deal(it.get("source"), it.get("deal_id"), int(it.get("sale_price") or 0), "상한제외")
                continue
            dt_in_batch += 1
        capped_batch.append(it)
    if not capped_batch:
        logger.info("⏸️ [직접추적 상한] 일일 상한(%d건) 도달로 전단지 송출 중단", DAILY_MAX_DIRECT_TRACKER_DEALS)
        return 0, False
    send_batch = capped_batch[:budget]
    if PUBLIC_GUIDE:
        for item in send_batch:
            item["guide_v2"] = True
        if len(send_batch) > 1:
            send_batch[0]["batch_at"] = int(time.time())
    try:
        for item in send_batch:
            _refresh_expired_arca_image(item, time.time())
        _ensure_batch_price_history_points(send_batch, price_db=get_price_db())
        png_bytes = render_hotdeal_flyer(send_batch, coupang_api=coupang_api, batch_mode=batch_mode)
        caption, inline_kb = format_flyer_caption_and_buttons(
            send_batch,
            include_bot_footer=True,
            batch_mode=batch_mode,
        )
    except Exception as e:
        logger.error(f"전단지 렌더링 오류: {e}")
        return 0, True

    gate_ok, caption, gate_notes = validate_and_sanitize_caption_before_publish(caption, send_batch)
    if gate_notes and gate_ok:
        logger.info("🧹 [게시 전 검사 보정] %s", ",".join(gate_notes))
    if not gate_ok:
        logger.warning(
            "🚫 [게시 전 검사 차단] 사유=%s | 상품=%s",
            ",".join(gate_notes),
            str(send_batch[0].get("clean_title") or "")[:40],
        )
        if gate_rejected_out is not None:
            gate_rejected_out.update(id(it) for it in send_batch)
        if seen is not None:
            for it in send_batch:
                if it.get("deal_id"):
                    seen.add(str(it["deal_id"]))
            try:
                save_seen(seen)
            except Exception as exc:
                logger.warning("게시 전 검사 차단 중복 방지 기록 실패 (%s)", type(exc).__name__)
        return 0, False

    silent = {"disable_notification": True} if PUBLIC_GUIDE and len(send_batch) > 1 else {}
    ok = send_telegram_photo_bytes(CHANNEL_ID, png_bytes, caption, inline_kb, **silent)
    if not ok:
        logger.warning("전단지 텔레그램 전송 실패 — 큐 유지 후 다음 회차 재시도")
        return 0, True
    _remember_packs(send_batch)
    try:
        _register_posted_batch(_LAST_SENT_MESSAGE_ID, caption, send_batch, inline_kb, batch_mode=batch_mode)
    except Exception as exc:
        logger.warning("전송 완료 후 게시물 등록 실패 (%s)", type(exc).__name__)
    # 전송 성공 뒤에만 3일 중복 차단과 가격 재진입 기준을 확정한다.
    # 로컬 기록 오류가 이미 송출한 전단지의 재발송으로 이어지지 않도록 한다.
    if seen is not None:
        for item in send_batch:
            pid = str(item.get("product_id") or "")
            mark_product_seen(pid, seen)
            if item.get("deal_id"):
                seen.add(str(item["deal_id"]))
            try:
                price = int(item.get("sale_price") or 0)
                _log_small_deal(item.get("source"), item.get("deal_id"), price, "발송완료")
                if pid and item.get("option_key") and price > 0:
                    get_price_db().record_published(
                        item["option_key"], pid, price + int(item.get("shipping_fee") or 0), price,
                        track=str(item.get("track") or ""),
                    )
            except Exception as exc:
                logger.warning("송출 가격 이력 기록 실패 (%s)", type(exc).__name__)
        try:
            save_seen(seen)
        except Exception as exc:
            logger.warning("송출 중복 방지 기록 실패 (%s)", type(exc).__name__)

    lc_cnt = sum(1 for it in send_batch if str(it.get("source") or "").strip().lower() == "lowchart")
    db_cnt = sum(1 for it in send_batch if str(it.get("source") or "").strip().lower() == "dealbago")
    ds_cnt = sum(1 for it in send_batch if str(it.get("source") or "").strip().lower() == "dealspot")
    dt_cnt = sum(1 for it in send_batch if str(it.get("source") or "").strip().lower() == "direct_tracker")
    gb_auto_cnt = sum(1 for it in send_batch if str(it.get("source") or "").strip().lower() == "goldbox_auto")
    quota["community_sent"] = comm_cnt + (len(send_batch) - gb_auto_cnt)
    if lc_cnt > 0:
        quota["lowchart_sent"] = int(quota.get("lowchart_sent", 0) or 0) + lc_cnt
    if db_cnt > 0:
        quota["dealbago_sent"] = int(quota.get("dealbago_sent", 0) or 0) + db_cnt
    if ds_cnt > 0:
        quota["dealspot_sent"] = int(quota.get("dealspot_sent", 0) or 0) + ds_cnt
    if dt_cnt > 0:
        quota["direct_tracker_sent"] = int(quota.get("direct_tracker_sent", 0) or 0) + dt_cnt
    if gb_auto_cnt > 0:
        quota["goldbox_sent"] = int(quota.get("goldbox_sent", 0) or 0) + gb_auto_cnt
    quota["last_community_ts"] = int(cur_ts)
    save_post_quota(quota)

    logger.info(
        f"🖼️ [전단지({len(send_batch)}건/{batch_mode or 'mixed'}) 송출 완료] "
        f"(사유={flush_reason}, 금일={quota['community_sent']}/{DAILY_MAX_COMMUNITY_DEALS})"
    )
    time.sleep(2)
    return len(send_batch), False


def flush_flyer_queue(
    queue: List[Dict[str, Any]],
    quota: Dict[str, Any],
    now_dt: Optional[datetime] = None,
    now_ts: Optional[float] = None,
    seen: Optional[Set[str]] = None,
    funnel_stats: Optional[Dict[str, Dict[str, Any]]] = None,
) -> int:
    """전단지 큐를 확인해 정기 1·2·3차 슬롯(식품/생활·잡화 묶음 + IT 단독) 또는 레거시 조건으로 송출하고 송출 상품 수 반환"""
    cur_dt = _to_kst_dt(now_dt)
    cur_ts = time.time() if now_ts is None else now_ts

    if _prune_flyer_queue(queue, cur_ts):
        save_flyer_queue(queue)

    if not queue:
        return 0
    if is_quiet_hours(cur_dt):
        logger.info(f"🌙 [야간 대기] 전단지 큐 {len(queue)}건 오전 {QUIET_HOURS_END}시 송출 예정")
        return 0

    should_flush, flush_reason = should_flush_partial_queue(queue, now_dt=cur_dt, now_ts=cur_ts, quota=quota)
    if not should_flush:
        logger.info(f"📦 [전단지 대기] 현재 {len(queue)}건 대기 중 (사유={flush_reason})")
        return 0

    sent_deals = 0
    if ENABLE_SCHEDULED_FLYER_SLOTS and flush_reason.startswith("scheduled_slot_"):
        slot_info = _get_active_scheduled_slot(now_dt=cur_dt, quota=quota)
        if slot_info is None:
            return 0
        slot_idx, slot_label, slot_key, slot_start = slot_info
        slot_counts = _count_d1_slot_posts_sent(slot_start)
        if isinstance(slot_counts, tuple) and len(slot_counts) >= 3:
            d1_batch_sent, d1_it_sent, d1_sent_buckets = int(slot_counts[0]), int(slot_counts[1]), set(slot_counts[2] or ())
        else:
            d1_batch_sent, d1_it_sent = int(slot_counts[0]), int(slot_counts[1])
            d1_sent_buckets = set()
        rem_batches = max(0, SCHEDULED_SLOT_MAX_BATCH_FLYERS - d1_batch_sent)
        rem_it = max(0, SCHEDULED_SLOT_MAX_IT_SOLO - d1_it_sent)

        skip_b = (
            d1_sent_buckets
            if (rem_batches < SCHEDULED_SLOT_MAX_BATCH_FLYERS and d1_sent_buckets)
            else None
        )
        retry_items: Set[int] = set()
        retry_meta_before = {
            id(it): (it.get("recheck_fail_count"), it.get("recheck_error_count"), it.get("recheck_next_at"))
            for it in queue
        }
        survivors = _filter_surviving_queue_items(
            queue,
            cur_dt,
            seen=seen,
            funnel_stats=funnel_stats,
            skip_buckets=skip_b,
            retry_items=retry_items,
        )
        slot_meta_changed = any(
            retry_meta_before.get(id(it)) != (it.get("recheck_fail_count"), it.get("recheck_error_count"), it.get("recheck_next_at"))
            for it in queue
        )
        if slot_meta_changed:
            save_flyer_queue(queue)
        goldbox_items = [
            it for it in survivors if str(it.get("source") or "").strip().lower() in ("goldbox_auto", "goldbox")
        ]
        regular_survivors = [
            it for it in survivors if str(it.get("source") or "").strip().lower() not in ("goldbox_auto", "goldbox")
        ]
        food_items = [it for it in regular_survivors if _resolve_channel_slot_bucket(it) == "food"]
        living_items = [it for it in regular_survivors if _resolve_channel_slot_bucket(it) == "living"]
        it_items = sorted(
            [it for it in regular_survivors if _resolve_channel_slot_bucket(it) == "it"],
            key=_flyer_priority_score,
        )[:rem_it]

        planned_batches: List[Tuple[str, List[Dict[str, Any]]]] = []
        if food_items:
            planned_batches.append((
                f"slot_{slot_idx}_food",
                _select_diverse_flyer_batch(
                    food_items, min(FLYER_BATCH_SIZE, len(food_items)), score_fn=_flyer_priority_score
                ),
            ))
        if living_items:
            planned_batches.append((
                f"slot_{slot_idx}_living",
                _select_diverse_flyer_batch(
                    living_items, min(FLYER_BATCH_SIZE, len(living_items)), score_fn=_flyer_priority_score
                ),
            ))
        if len(planned_batches) > rem_batches:
            planned_batches.sort(
                key=lambda pair: (
                    1 if pair[0].rsplit("_", 1)[-1] in d1_sent_buckets else 0,
                    _flyer_priority_score(pair[1][0]),
                )
            )
            planned_batches = planned_batches[:rem_batches]

        had_send_error = False
        sent_ptrs: Set[int] = set()
        capped_ptrs: Set[int] = set()
        gate_rejected_ptrs: Set[int] = set()
        for mode, batch in planned_batches:
            dt_room = max(0, DAILY_MAX_DIRECT_TRACKER_DEALS - int(quota.get("direct_tracker_sent", 0) or 0))
            dt_used = 0
            allowed_batch: List[Dict[str, Any]] = []
            for it in batch:
                if str(it.get("source") or "").strip().lower() == "direct_tracker":
                    if dt_used >= dt_room:
                        _log_small_deal(it.get("source"), it.get("deal_id"), int(it.get("sale_price") or 0), "상한제외")
                        capped_ptrs.add(id(it))
                        continue
                    dt_used += 1
                allowed_batch.append(it)
            if not allowed_batch:
                continue
            n_sent, err = _send_and_record_flyer_batch(
                allowed_batch,
                quota,
                cur_ts=cur_ts,
                batch_mode=mode,
                seen=seen,
                flush_reason=f"scheduled_{slot_idx}_{slot_label}",
                gate_rejected_out=gate_rejected_ptrs,
            )
            if n_sent > 0:
                sent_deals += n_sent
                sent_ptrs.update(id(it) for it in allowed_batch[:n_sent])
            if err:
                had_send_error = True
                break

        if not had_send_error and goldbox_items:
            ordered_gb = sorted(goldbox_items, key=_flyer_priority_score)
            for idx_gb in range(0, len(ordered_gb), FLYER_BATCH_SIZE):
                gb_chunk = ordered_gb[idx_gb : idx_gb + FLYER_BATCH_SIZE]
                n_sent, err = _send_and_record_flyer_batch(
                    gb_chunk,
                    quota,
                    cur_ts=cur_ts,
                    batch_mode="goldbox_daily",
                    seen=seen,
                    flush_reason="goldbox_daily",
                    gate_rejected_out=gate_rejected_ptrs,
                )
                if n_sent > 0:
                    sent_deals += n_sent
                    sent_ptrs.update(id(it) for it in gb_chunk[:n_sent])
                if err:
                    had_send_error = True
                    break

        if not had_send_error:
            for it in it_items:
                n_sent, err = _send_and_record_flyer_batch(
                    [it],
                    quota,
                    cur_ts=cur_ts,
                    batch_mode="it_solo",
                    seen=seen,
                    flush_reason=f"scheduled_{slot_idx}_{slot_label}_it",
                    gate_rejected_out=gate_rejected_ptrs,
                )
                if n_sent > 0:
                    sent_deals += n_sent
                    sent_ptrs.add(id(it))
                if err:
                    had_send_error = True
                    break

        if sent_ptrs or capped_ptrs or gate_rejected_ptrs:
            drop_ptrs = sent_ptrs | capped_ptrs | gate_rejected_ptrs
            queue[:] = [it for it in queue if id(it) not in drop_ptrs]
            save_flyer_queue(queue)

        if not had_send_error:
            if sent_deals > 0 or (rem_batches == 0 and rem_it == 0):
                flushed = quota.setdefault("flushed_slots", [])
                if slot_key not in flushed:
                    flushed.append(slot_key)
                    save_post_quota(quota)
            # 발송 자리가 없었던 후보는 다음 검증까지 보존한다.
            retry_items.update(id(it) for it in survivors if id(it) not in gate_rejected_ptrs)
            remaining = [it for it in queue if id(it) in retry_items]
            dropped_cnt = len(queue) - len(remaining)
            if dropped_cnt > 0:
                queue[:] = remaining
                save_flyer_queue(queue)
                logger.info(f"🧹 [{slot_label} 마감] 중복·종료·가격검증 탈락 {dropped_cnt}건 제외")
        return sent_deals

    # 회차를 모르는 기존 큐는 잘못 묶지 않도록 각각 한 건으로 처리하고, 골드박스는 전용 전단지로 분리한다.
    cohorts: Dict[Tuple[str, bool], List[Dict[str, Any]]] = {}
    for item in queue:
        run_id = item.get("collection_run") or f"legacy-{id(item)}"
        is_gb = str(item.get("source") or "").strip().lower() in ("goldbox_auto", "goldbox")
        cohorts.setdefault((run_id, is_gb), []).append(item)

    for (_run_id, is_gb), candidates in cohorts.items():
        while candidates:
            comm_cnt = int(quota.get("community_sent", 0) or 0)
            gb_cnt = int(quota.get("goldbox_sent", 0) or 0)
            budget = min(DAILY_MAX_COMMUNITY_DEALS - comm_cnt, DAILY_MAX_TOTAL_DEALS - comm_cnt - gb_cnt)
            if budget <= 0:
                return sent_deals
            capacity = min(FLYER_BATCH_SIZE, budget)
            ready: List[Dict[str, Any]] = []
            completed: Set[int] = set()
            while candidates and len(ready) < capacity:
                batch = _select_diverse_flyer_batch(
                    candidates, capacity - len(ready), score_fn=_flyer_priority_score
                )
                attempted = {id(it) for it in batch}
                candidates[:] = [it for it in candidates if id(it) not in attempted]
                retry: Set[int] = set()
                retry_meta_before = {
                    id(it): (it.get("recheck_fail_count"), it.get("recheck_error_count"), it.get("recheck_next_at"))
                    for it in batch
                }
                verified = _filter_surviving_queue_items(
                    batch, cur_dt, seen=seen, funnel_stats=funnel_stats, retry_items=retry
                )
                batch_meta_changed = any(
                    retry_meta_before.get(id(it)) != (it.get("recheck_fail_count"), it.get("recheck_error_count"), it.get("recheck_next_at"))
                    for it in batch
                )
                completed.update(attempted - retry - {id(it) for it in verified})
                ready.extend(verified)
                if batch_meta_changed and not completed:
                    save_flyer_queue(queue)
            n_sent, err = 0, False
            winners = deal_quality.best_packs(ready)
            losers = {id(it) for it in ready} - {id(it) for it in winners}
            dt_room = max(0, DAILY_MAX_DIRECT_TRACKER_DEALS - int(quota.get("direct_tracker_sent", 0) or 0))
            dt_used = 0
            allowed_ready: List[Dict[str, Any]] = []
            for it in winners:
                if str(it.get("source") or "").strip().lower() == "direct_tracker":
                    if dt_used >= dt_room:
                        _log_small_deal(it.get("source"), it.get("deal_id"), int(it.get("sale_price") or 0), "상한제외")
                        completed.add(id(it))
                        continue
                    dt_used += 1
                allowed_ready.append(it)
            ready = allowed_ready
            gate_rejected: Set[int] = set()
            if ready:
                n_sent, err = _send_and_record_flyer_batch(
                    ready,
                    quota,
                    cur_ts=cur_ts,
                    batch_mode="goldbox_daily" if is_gb else "",
                    flush_reason="goldbox_daily" if is_gb else "collection_run",
                    seen=seen,
                    gate_rejected_out=gate_rejected,
                )
            if n_sent == len(ready) and not gate_rejected:
                completed.update(losers)
            completed.update(id(it) for it in ready[:n_sent])
            completed.update(gate_rejected)
            if completed:
                queue[:] = [it for it in queue if id(it) not in completed]
                save_flyer_queue(queue)
            sent_deals += n_sent
            if err:
                return sent_deals
            if n_sent < len(ready) and not gate_rejected:
                return sent_deals
    return sent_deals


def _send_digest_flyer_photo(
    chat_id: str,
    png_bytes: bytes,
    caption: str,
    inline_kb: List[List[Dict[str, Any]]],
    *,
    file_id: str = "",
    disable_notification: bool = False,
) -> Tuple[str, int, str]:
    """식료품 모음 전단지 PNG를 사용자 DM으로 발송하고 (state, retry_after_sec, file_id)를 반환."""
    if not BOT_TOKEN or not chat_id:
        return "ready", 120, ""
    data: Dict[str, Any] = {
        "chat_id": str(chat_id),
        "caption": caption,
        "parse_mode": "HTML",
    }
    if disable_notification:
        data["disable_notification"] = "true"
    if inline_kb:
        data["reply_markup"] = json.dumps({"inline_keyboard": inline_kb}, ensure_ascii=False)
    try:
        if file_id:
            data["photo"] = file_id
            resp = requests.post(
                f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto",
                data=data,
                timeout=15,
            )
        else:
            resp = requests.post(
                f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto",
                data=data,
                files={"photo": ("food_digest.png", png_bytes, "image/png")},
                timeout=15,
            )
        payload = resp.json() if resp.content else {}
        if payload.get("ok"):
            photos = (payload.get("result") or {}).get("photo") or []
            fid = str(photos[-1].get("file_id") or "") if isinstance(photos, list) and photos else ""
            return "sent", 0, fid or file_id
        err_code = int(payload.get("error_code") or resp.status_code or 0)
        if err_code == 429:
            retry_after = int((payload.get("parameters") or {}).get("retry_after", 60) or 60)
            return "ready", max(1, retry_after), ""
        if err_code == 403:
            return "blocked", 0, ""
        logger.warning("식료품 모음 전단지 DM 전송 실패 (코드=%d)", err_code)
        return "failed", 0, ""
    except requests.RequestException as e:
        logger.warning("식료품 모음 전단지 DM 일시 오류 (%s)", type(e).__name__)
        return "ready", 120, ""
    except Exception as e:
        logger.warning("식료품 모음 전단지 DM 예외 (%s)", type(e).__name__)
        return "failed", 0, ""


def dispatch_pending_food_digest_flyers(coupang_api_client: Any = None) -> int:
    """D1에서 '식료품 전체' 다건 모음 배치를 가져와 전단지 PNG로 렌더링 후 사용자별 DM 발송."""
    batches = claim_ready_food_digests()
    if not batches:
        return 0
    api_client = coupang_api_client if coupang_api_client is not None else coupang_api
    render_cache: Dict[Any, Dict[str, Any]] = {}
    sent_users = 0

    for batch in batches:
        chat_id = str(batch.get("chat_id") or "").strip()
        row_ids = [int(x) for x in (batch.get("row_ids") or []) if str(x).isdigit()]
        raw_items = [
            it for it in (batch.get("items") or [])
            if str(it.get("mall") or "").strip().lower() != "toss"
            and not str(it.get("source") or "").strip().lower().startswith("toss_")
        ][:4]
        overflow_count = int(batch.get("overflow_count", 0) or 0)
        is_quiet = bool(batch.get("is_quiet_night", False))
        if not chat_id or not row_ids or len(raw_items) < 2:
            if row_ids:
                ack_food_digest_delivery(chat_id, row_ids, "ready", retry_after_sec=60)
            continue

        flyer_deals: List[Dict[str, Any]] = []
        for it in raw_items:
            clean_t = str(it.get("title") or "식료품 핫딜").strip()
            short_t = str(it.get("short_title") or shorten_card_title(clean_t, 13)).strip()
            flyer_deals.append({
                "clean_title": clean_t,
                "short_title": short_t,
                "product_id": str(it.get("product_id") or "").strip(),
                "option_key": str(it.get("option_key") or "").strip(),
                "source": str(it.get("source") or "").strip(),
                "orig_price": int(it.get("orig_price", 0) or 0),
                "sale_price": int(it.get("sale_price", 0) or 0),
                "discount_rate": int(it.get("discount_rate", 0) or 0),
                "comparison_label": str(it.get("comparison_label") or "").strip(),
                "shipping_label": str(it.get("shipping_label") or "").strip(),
                "unit_info": _verified_unit_info(it),
                "img_url": str(it.get("img_url") or "").strip(),
                "deeplink": str(it.get("deeplink") or "").strip(),
                "category": "food",
            })

        cache_key = (
            tuple(
                (d["deeplink"], d["sale_price"], d["orig_price"], d["unit_info"])
                for d in flyer_deals
            ),
            overflow_count,
        )
        cached = render_cache.get(cache_key)
        if cached is None:
            try:
                _ensure_batch_price_history_points(flyer_deals, price_db=get_price_db())
                png_bytes = render_hotdeal_flyer(flyer_deals, coupang_api=api_client)
                caption, inline_kb = format_flyer_caption_and_buttons(
                    flyer_deals,
                    batch_mode="food_digest",
                    overflow_count=overflow_count,
                )
                cached = {
                    "png": png_bytes,
                    "caption": caption,
                    "kb": inline_kb,
                    "file_id": "",
                }
                render_cache[cache_key] = cached
            except Exception as e:
                logger.warning(f"식료품 모음 전단지 렌더링 실패 (유예 복귀): {e}")
                ack_food_digest_delivery(chat_id, row_ids, "ready", retry_after_sec=120)
                continue

        state, retry_after, new_fid = _send_digest_flyer_photo(
            chat_id,
            cached["png"],
            cached["caption"],
            cached["kb"],
            file_id=cached["file_id"],
            disable_notification=is_quiet,
        )
        if cached["file_id"] and state == "failed":
            cached["file_id"] = ""
            state, retry_after, new_fid = _send_digest_flyer_photo(
                chat_id,
                cached["png"],
                cached["caption"],
                cached["kb"],
                file_id="",
                disable_notification=is_quiet,
            )
        if state == "sent":
            if new_fid:
                cached["file_id"] = new_fid
            sent_users += 1
        ack_food_digest_delivery(chat_id, row_ids, state, retry_after_sec=retry_after)
        time.sleep(0.1)

    if sent_users > 0:
        logger.info(f"🍽️ [식료품 모음 전단지] {sent_users}명에게 전단지 PNG DM 발송 완료")
    return sent_users


# ==========================================
# 5. 쿠팡 카테고리 베스트 관측 & 가격 직접 추적 & D+1~D+2 지연 대응 쿠파스 결산
# ==========================================
def run_category_best_shadow_observe(
    seen: Set[str],
    price_db: Optional[PriceHistoryDB],
    funnel_by_source: Optional[Dict[str, Dict[str, Any]]] = None,
    now_dt: Optional[datetime] = None,
    observed_rows: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, int]:
    """
    쿠팡 파트너스 카테고리 베스트 1주일 무발행 관측(Shadow) 실행:
    - 채널 송출·대기큐 적재 없이 price_history.db에 가격 이력만 축적
    - 기존 5곳과 겹치지 않으면서 30일 중앙값 대비 20%+ 하락 기준 통과 건수를 퍼널에 집계
    """
    summary = {"found": 0, "new": 0, "price_ok": 0, "passed": 0}
    if not ENABLE_CATEGORY_BEST_SHADOW or price_db is None:
        return summary

    cur_dt = now_dt or datetime.now(KST)
    if is_quiet_hours(cur_dt) and "--force-shadow-best" not in sys.argv:
        return summary

    slot_key = f"shadow_cb_{cur_dt.strftime('%Y%m%d')}_h{cur_dt.hour:02d}"
    if "--force-shadow-best" not in sys.argv and slot_key in seen:
        return summary

    seen_opt_keys: Set[str] = set()
    no_baseline_cnt = 0
    no_drop_cnt = 0
    failed_categories = 0
    field_checks = {field: {"이력부족": 0, "하락기준미달": 0, "하락후보": 0} for field in FIELD_OBSERVATION_TARGETS}

    cat_ids = (
        CATEGORY_BEST_SHADOW_IDS[cur_dt.hour % 2 :: 2]
        if len(CATEGORY_BEST_SHADOW_IDS) > 4
        else CATEGORY_BEST_SHADOW_IDS
    )
    for cid in cat_ids:
        try:
            res = coupang_api.get_best_category_products(
                cid, limit=CATEGORY_BEST_SHADOW_LIMIT, sub_id=_resolve_sub_id("direct_tracker") or None
            )
        except Exception as e:
            failed_categories += 1
            logger.warning(f"⏳ [카테고리베스트 관측] cat={cid} API 조회 실패: {e}")
            continue
        if not isinstance(res, dict) or str(res.get("rCode", "0")) != "0" or not isinstance(res.get("data"), list):
            failed_categories += 1
            logger.warning(f"카테고리베스트 cat={cid} 응답에서 상품 목록을 확인할 수 없음")
            continue
        rows = res["data"]
        for rank_idx, it in enumerate(rows, start=1):
            if not isinstance(it, dict):
                continue
            prod_id = str(it.get("productId") or "").strip()
            p_url = str(it.get("productUrl") or "").strip()
            p_price = int(round(float(it.get("productPrice", 0) or 0)))
            is_rocket = it.get("isRocket") is True
            is_free_ship = it.get("isFreeShipping") is True
            if not prod_id or p_price < 1000 or not (is_rocket or is_free_ship):
                continue

            raw_name = str(it.get("productName") or "").strip()
            clean_title = clean_display_title(raw_name) or raw_name
            if not clean_title:
                continue

            opt_key = build_option_key(product_id=prod_id, url=p_url, title=clean_title)
            if not opt_key or opt_key in seen_opt_keys:
                continue
            seen_opt_keys.add(opt_key)

            summary["found"] += 1
            if not is_product_recently_seen(prod_id, seen):
                summary["new"] += 1

            obs_ship_type, _, _ = _resolve_api_row_shipping(it, p_price, clean_title)
            category = classify_deal_category(clean_title, "")
            coupang_cat = str(it.get("categoryName") or it.get("keyword") or "").strip()
            broad_field = classify_broad_field(clean_title, coupang_cat)
            it["_broad_field"] = broad_field
            unit_metrics = compute_effective_unit_metrics(clean_title, p_price)
            metric_type = str(unit_metrics.get("metric_type") or "")
            unit_bucket = classify_unit_bucket(clean_title, metric_type)

            if is_comparable_option_key(opt_key):
                price_db.record_observation(
                    option_key=opt_key,
                    product_id=prod_id,
                    total_price=p_price,
                    sale_price=p_price,
                    shipping_fee=0,
                    orig_price=0,
                    shipping_type=obs_ship_type,
                    category=category,
                    source="catbest_shadow",
                    metric_type=metric_type,
                    metric_value=unit_metrics.get("metric_value"),
                    unit_bucket=unit_bucket,
                    now=cur_dt,
                )
                price_db.record_and_detect_rank_surge(
                    cid,
                    opt_key,
                    prod_id,
                    int(it.get("rank") or rank_idx),
                    p_price,
                    now=cur_dt,
                )
                summary["price_ok"] += 1
                if observed_rows is not None:
                    observed_rows.append(it)
                if ENABLE_DIRECT_PRICE_TRACKER:
                    q_best = _build_watchlist_search_query(clean_title)
                    prio_best = 3 if category != "it" else (2 if p_price >= 150_000 else 1)
                    if ENABLE_COUPANG_PB_SCANNER and is_coupang_pb_product(clean_title):
                        prio_best = max(prio_best, 5)
                    price_db.upsert_tracked_item(
                        opt_key,
                        prod_id,
                        clean_title,
                        q_best,
                        category=category,
                        shipping_type=obs_ship_type,
                        source="catbest_shadow",
                        priority=prio_best,
                        last_price=p_price,
                        max_items=DIRECT_TRACKER_WATCHLIST_MAX,
                        now=cur_dt,
                    )

                baseline = price_db.get_observed_baseline(
                    opt_key,
                    shipping_type=obs_ship_type,
                    days=30,
                    min_days=5,
                    now=cur_dt,
                )
                if baseline and int(baseline.get("median_price", 0) or 0) > p_price:
                    med_p = int(baseline["median_price"])
                    obs_disc = (med_p - p_price) * 100 // med_p
                    req_disc, req_save = _non_it_discount_minimums(p_price, category)
                    if obs_disc >= req_disc and (med_p - p_price) >= req_save:
                        summary["passed"] += 1
                        outcome = "하락후보"
                    else:
                        no_drop_cnt += 1
                        outcome = "하락기준미달"
                elif baseline:
                    no_drop_cnt += 1
                    outcome = "하락기준미달"
                else:
                    no_baseline_cnt += 1
                    outcome = "이력부족"
                if broad_field in field_checks:
                    field_checks[broad_field][outcome] += 1

    seen.add(slot_key)
    save_seen(seen)

    if funnel_by_source is not None and (summary["found"] > 0 or failed_categories):
        reasons: Dict[str, int] = {}
        if failed_categories:
            reasons["category_api_error"] = failed_categories
        if no_baseline_cnt > 0:
            reasons["no_baseline_yet"] = no_baseline_cnt
        if no_drop_cnt > 0:
            reasons["no_drop"] = no_drop_cnt
        funnel_by_source["catbest_shadow"] = {
            "found": summary["found"],
            "new": summary["new"],
            "price_ok": summary["price_ok"],
            "passed": summary["passed"],
            "blocked": 0,
            "reasons": reasons,
        }

    logger.info(
        f"👀 [카테고리베스트 관측(무발행)] 슬롯={slot_key} · 발견={summary['found']} · 신규(미중복)={summary['new']} · 이력저장={summary['price_ok']} · 하락후보={summary['passed']} · 분야별={field_checks}"
    )
    return summary


def run_coupang_pl_shadow_observe(
    seen: Set[str],
    price_db: Optional[PriceHistoryDB],
    *,
    now_dt: Optional[datetime] = None,
    funnel_by_source: Optional[Dict[str, Dict[str, Any]]] = None,
    observed_rows: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, int]:
    """쿠팡 PB(coupangPL) 로켓 상품 가격을 검색 API 예산 차감 없이 순환 관측·추적한다."""
    summary = {"found": 0, "new": 0, "price_ok": 0, "passed": 0}
    if not ENABLE_COUPANG_PL_OBSERVE or price_db is None:
        return summary

    cur_dt = now_dt or datetime.now(KST)
    if is_quiet_hours(cur_dt) and "--force-shadow-pl" not in sys.argv:
        return summary

    slot_key = f"shadow_pl_{cur_dt.strftime('%Y%m%d')}_h{cur_dt.hour:02d}"
    if "--force-shadow-pl" not in sys.argv and slot_key in seen:
        return summary

    brand_ids = COUPANG_PL_CLEAN_BRAND_IDS[cur_dt.hour % 2 :: 2]
    seen_opt_keys: Set[str] = set()
    failed_feeds = 0
    for bid in brand_ids:
        try:
            res = coupang_api.get_coupang_pl_products(
                limit=100,
                brand_id=bid,
                sub_id=_resolve_sub_id("direct_tracker") or None,
            )
        except Exception as e:
            failed_feeds += 1
            logger.warning(f"⏳ [쿠팡PB 관측] brand={bid or 'all'} API 조회 실패: {e}")
            continue
        if not isinstance(res, dict) or str(res.get("rCode", "0")) != "0" or not isinstance(res.get("data"), list):
            failed_feeds += 1
            continue
        for it in res["data"]:
            if not isinstance(it, dict) or it.get("isRocket") is not True:
                continue
            prod_id = str(it.get("productId") or "").strip()
            p_url = str(it.get("productUrl") or "").strip()
            p_price = int(round(float(it.get("productPrice", 0) or 0)))
            if not prod_id or p_price < 1000:
                continue
            raw_name = str(it.get("productName") or "").strip()
            clean_title = clean_display_title(raw_name) or raw_name
            if not clean_title or _is_excluded_autonomous_title(clean_title):
                continue
            opt_key = build_option_key(product_id=prod_id, url=p_url, title=clean_title)
            if not opt_key or opt_key in seen_opt_keys or not is_comparable_option_key(opt_key):
                continue
            seen_opt_keys.add(opt_key)

            summary["found"] += 1
            if not is_product_recently_seen(prod_id, seen):
                summary["new"] += 1
            obs_ship_type, _, _ = _resolve_api_row_shipping(it, p_price, clean_title)
            category = classify_deal_category(clean_title, "")
            coupang_cat = str(it.get("categoryName") or "").strip()
            it["_broad_field"] = classify_broad_field(clean_title, coupang_cat)
            unit_metrics = compute_effective_unit_metrics(clean_title, p_price)
            metric_type = str(unit_metrics.get("metric_type") or "")
            unit_bucket = classify_unit_bucket(clean_title, metric_type)

            price_db.record_observation(
                option_key=opt_key,
                product_id=prod_id,
                total_price=p_price,
                sale_price=p_price,
                shipping_fee=0,
                orig_price=0,
                shipping_type=obs_ship_type,
                category=category,
                source="coupang_pl",
                metric_type=metric_type,
                metric_value=unit_metrics.get("metric_value"),
                unit_bucket=unit_bucket,
                now=cur_dt,
            )
            summary["price_ok"] += 1
            if observed_rows is not None:
                observed_rows.append(it)
            if ENABLE_DIRECT_PRICE_TRACKER:
                price_db.upsert_tracked_item(
                    opt_key,
                    prod_id,
                    clean_title,
                    _build_watchlist_search_query(clean_title),
                    category=category,
                    shipping_type=obs_ship_type,
                    source="coupang_pl",
                    priority=5,
                    last_price=p_price,
                    max_items=DIRECT_TRACKER_WATCHLIST_MAX,
                    now=cur_dt,
                )

    seen.add(slot_key)
    save_seen(seen)
    if funnel_by_source is not None and (summary["found"] > 0 or failed_feeds):
        reasons: Dict[str, int] = {}
        if failed_feeds:
            reasons["category_api_error"] = failed_feeds
        funnel_by_source["coupang_pl"] = {
            "found": summary["found"],
            "new": summary["new"],
            "price_ok": summary["price_ok"],
            "passed": summary["passed"],
            "blocked": 0,
            "reasons": reasons,
        }
    logger.info(
        f"🏷️ [쿠팡PB 관측] 슬롯={slot_key} · 발견={summary['found']} · 신규={summary['new']} · 이력저장={summary['price_ok']}"
    )
    return summary


COUPANG_RECO_DAY0_VERIFY_CAP = 4


def _canonicalize_coupang_reco_url(prod_id: str, raw_url: str) -> str:
    """products/reco 응답에서 공식 쿠팡 파트너스 링크를 보존한다(단축 /a/ 발급은 실제 발행 시점에만 지연 수행)."""
    _ = prod_id
    u = str(raw_url or "").strip()
    return u if u.startswith("https://link.coupang.com/") else ""


def run_coupang_reco_observe(
    seen: Set[str],
    price_db: Optional[PriceHistoryDB],
    *,
    now_dt: Optional[datetime] = None,
    funnel_by_source: Optional[Dict[str, Dict[str, Any]]] = None,
    observed_rows: Optional[List[Dict[str, Any]]] = None,
    flyer_queue: Optional[List[Dict[str, Any]]] = None,
    alerts_cache: Optional[List[Dict[str, Any]]] = None,
    notified_deal_ids: Optional[Set[str]] = None,
    quota: Optional[Dict[str, Any]] = None,
    baseline_lookup=None,
    device_id: str = "00000000-0000-0000-0000-000000000000",
) -> Dict[str, int]:
    """공식 쿠팡 파트너스 products/reco 무료 엔드포인트를 검색 예산 차감 없이 순환 관측한다(발행 시점에만 /a/ 발급)."""
    summary = {"found": 0, "new": 0, "price_ok": 0, "passed": 0, "queued": 0}
    if not ENABLE_COUPANG_RECO_OBSERVE or price_db is None:
        return summary

    cur_dt = now_dt or datetime.now(KST)
    if is_quiet_hours(cur_dt) and "--force-shadow-reco" not in sys.argv:
        return summary

    slot_key = f"shadow_reco_{cur_dt.strftime('%Y%m%d')}_h{cur_dt.hour:02d}"
    if "--force-shadow-reco" not in sys.argv and slot_key in seen:
        return summary

    api_error = False
    try:
        res = coupang_api._request(
            "GET",
            "/v2/providers/affiliate_open_api/apis/openapi/v1/products/reco",
            params={"deviceId": str(device_id), "imageSize": "512x512"},
        )
    except Exception as e:
        api_error = True
        logger.warning("⏳ [쿠팡 추천상품 관측] API 조회 실패: %s", type(e).__name__)
        res = None

    rows = res.get("data") if isinstance(res, dict) and str(res.get("rCode", "0")) == "0" else None
    if not isinstance(rows, list):
        if not api_error:
            api_error = True
        if funnel_by_source is not None:
            funnel_by_source["coupang_reco"] = {
                "found": 0, "new": 0, "price_ok": 0, "passed": 0, "blocked": 0,
                "reasons": {"api_error": 1},
            }
        return summary

    seen_opt_keys: Set[str] = set()
    day0_checks = 0
    lookup_fn = baseline_lookup or deal_discovery.lookup_api_verified_chart_baseline
    oracle_flags = _oracle_skip_flags(price_db) if baseline_lookup is None else {}
    for it in rows:
        if not isinstance(it, dict):
            continue
        is_rocket = it.get("isRocket") is True
        is_free_ship = it.get("isFreeShipping") is True
        if not (is_rocket or is_free_ship):
            continue
        prod_id = str(it.get("productId") or "").strip()
        raw_url = str(it.get("productUrl") or "").strip()
        try:
            p_price = int(round(float(it.get("productPrice", 0) or 0)))
        except (TypeError, ValueError):
            continue
        if not prod_id.isdigit() or p_price < 1000:
            continue
        raw_name = str(it.get("productName") or "").strip()
        clean_title = clean_display_title(raw_name) or raw_name
        if not clean_title or _is_excluded_autonomous_title(clean_title):
            continue
        official_url = _canonicalize_coupang_reco_url(prod_id, raw_url)
        if not official_url:
            continue
        opt_key = build_option_key(product_id=prod_id, url=raw_url or official_url, title=clean_title)
        if not opt_key or opt_key in seen_opt_keys or not is_comparable_option_key(opt_key):
            continue
        seen_opt_keys.add(opt_key)

        summary["found"] += 1
        is_new_item = not is_product_recently_seen(prod_id, seen)
        if is_new_item:
            summary["new"] += 1
        row_out = dict(it)
        pid_r, iid_r, vid_r = _extract_affsdp_ids(raw_url)
        # 관측 단계에서는 원문 공식 URL만 보존하고 단축 /a/ 링크는 실제 발행 직전에만 발급한다.
        row_out["productUrl"] = official_url
        obs_ship_type, ship_lbl, ship_cond = _resolve_api_row_shipping(row_out, p_price, clean_title)
        category = classify_deal_category(clean_title, "", str(row_out.get("categoryName") or ""))
        broad_field = classify_broad_field(clean_title, str(row_out.get("categoryName") or ""))
        row_out["_broad_field"] = broad_field
        unit_metrics = compute_effective_unit_metrics(clean_title, p_price)
        unit_info = str(unit_metrics.get("display_unit") or "")
        metric_type = str(unit_metrics.get("metric_type") or "")
        unit_bucket = classify_unit_bucket(clean_title, metric_type)

        price_db.record_observation(
            option_key=opt_key,
            product_id=prod_id,
            total_price=p_price,
            sale_price=p_price,
            shipping_fee=0,
            orig_price=0,
            shipping_type=obs_ship_type,
            category=category,
            source="coupang_reco",
            metric_type=metric_type,
            metric_value=unit_metrics.get("metric_value"),
            unit_bucket=unit_bucket,
            now=cur_dt,
        )
        summary["price_ok"] += 1
        if observed_rows is not None:
            observed_rows.append(row_out)
        if ENABLE_DIRECT_PRICE_TRACKER:
            price_db.upsert_tracked_item(
                opt_key,
                prod_id,
                clean_title,
                _build_watchlist_search_query(clean_title),
                category=category,
                shipping_type=obs_ship_type,
                source="coupang_reco",
                priority=4,
                last_price=p_price,
                max_items=DIRECT_TRACKER_WATCHLIST_MAX,
                now=cur_dt,
            )

        # 신규 추천상품은 회차당 최대 4건까지 day-0 외부/로컬 시세 기준을 확인하고, 통과 시에만 /a/ 단축 링크를 발급한다.
        if (
            flyer_queue is not None
            and is_new_item
            and day0_checks < COUPANG_RECO_DAY0_VERIFY_CAP
            and pid_r
            and iid_r
            and not any(str(q.get("product_id") or "") == prod_id for q in flyer_queue)
        ):
            day0_checks += 1
            try:
                if baseline_lookup is None:
                    chart = lookup_fn(pid_r, iid_r, vid_r, p_price, _fetch_discovery_page, now=cur_dt, **oracle_flags)
                else:
                    chart = lookup_fn(pid_r, iid_r, vid_r, p_price, _fetch_discovery_page, now=cur_dt)
            except Exception:
                chart = {}
            if isinstance(chart, dict) and chart.get("coupang_url"):
                avg_p = int(chart.get("comparison_price") or 0)
                min_p = int(chart.get("observed_min") or 0)
                rev_cnt = int(chart.get("review_count") or 0)
                rating_v = float(chart.get("rating_value") or 0.0)
                baseline_src = str(chart.get("baseline_source") or "").strip().lower()
                obs_days = int(chart.get("observed_days") or (21 if baseline_src == "lowchart" else 0))
                save_w = avg_p - p_price
                disc_p = (save_w * 100 // avg_p) if avg_p > p_price else 0
                is_it = category == "it" or broad_field == "it"
                if is_it:
                    it_r, it_s = it_market.minimums(avg_p)
                    tier_ok = save_w >= it_s and disc_p >= it_r
                else:
                    tier_rate, tier_save = _non_it_discount_minimums(p_price, category)
                    tier_ok = (disc_p >= tier_rate and save_w >= tier_save) or _is_high_ticket_discount(avg_p, save_w, disc_p)
                near_low = min_p < 1000 or p_price * 100 <= min_p * 105
                trust_ok = (
                    (baseline_src == "dealbago" and obs_days >= 10 and rev_cnt == 0 and rating_v == 0.0)
                    or (rev_cnt >= 50 and rating_v >= 4.3)
                )
                if tier_ok and near_low and trust_ok:
                    comp_label = _resolve_ext_avg_label(str(chart.get("comparison_label") or ""), baseline_src, obs_days)
                    drop_info = {
                        "tier": "verified_5d",
                        "source_override": "coupang_reco",
                        "comparison_label": comp_label,
                        "base_price": avg_p,
                        "min_price": min_p or p_price,
                        "is_new_low": bool(min_p >= 1000 and p_price <= min_p),
                        "save_won": save_w,
                        "drop_pct": disc_p,
                        "distinct_days": obs_days,
                        "obs_count": obs_days,
                        "evidence_badge": f"추천 {comp_label.replace(' ', '')} {disc_p}%↓" if comp_label else "",
                        "evidence_note": f"{comp_label} {avg_p:,}원 대비 {disc_p}%↓" if comp_label else "",
                        "observed_low_label": f"쿠팡 추천 · {comp_label} {avg_p:,}원보다 {disc_p}% 저렴" if comp_label else "",
                        "price_history_points": list(chart.get("price_history_points") or []),
                        "price_range_summary": dict(chart.get("price_range_summary") or {}),
                        "review_count": rev_cnt,
                        "rating_value": rating_v,
                    }
                    if is_it:
                        drop_info = _verify_it_drop(price_db, opt_key, iid_r, obs_ship_type, p_price, cur_dt, drop_info)
                        if not drop_info or drop_info.get("tier") != "verified_5d":
                            continue
                    final_url = _shorten_official_coupang_link(official_url, pid_r, iid_r, vid_r)
                    item_meta = {
                        "deal_id": f"reco_{cur_dt.strftime('%Y%m%d')}_{opt_key}",
                        "product_id": prod_id,
                        "option_key": opt_key,
                        "source": "coupang_reco",
                        "item_id": iid_r,
                        "category": category,
                        "broad_field": broad_field,
                        "coupang_category": str(row_out.get("categoryName") or ""),
                        "clean_title": clean_title,
                        "orig_price": int(drop_info.get("base_price") or avg_p),
                        "sale_price": p_price,
                        "discount_rate": int(drop_info.get("drop_pct") or disc_p),
                        "unit_info": unit_info,
                        "shipping_fee": 0,
                        "shipping_type": obs_ship_type,
                        "shipping_condition": ship_cond,
                        "shipping_label": ship_lbl,
                        "deeplink": final_url,
                        "img_url": row_out.get("productImage"),
                    }
                    if alerts_cache:
                        notify_keyword_subscribers(
                            item_meta, alerts=alerts_cache, notified_deal_ids=notified_deal_ids, price_db=price_db
                        )
                    if _enqueue_verified_direct_drop(
                        item_meta, drop_info, seen, flyer_queue, now_dt=cur_dt, source_override="coupang_reco", price_db=price_db, quota=quota
                    ):
                        summary["passed"] += 1
                        summary["queued"] += 1

    seen.add(slot_key)
    save_seen(seen)
    if funnel_by_source is not None and summary["found"] > 0:
        funnel_by_source["coupang_reco"] = {
            "found": summary["found"],
            "new": summary["new"],
            "price_ok": summary["price_ok"],
            "passed": summary["passed"],
            "blocked": 0,
            "reasons": {},
        }
    logger.info(
        "✨ [쿠팡 추천상품 관측] 슬롯=%s · 발견=%d · 신규=%d · 이력저장=%d · day0조회=%d · 통과=%d",
        slot_key, summary["found"], summary["new"], summary["price_ok"], day0_checks, summary["passed"],
    )
    return summary


def _select_demand_weighted_seed(
    seed_list: Tuple[Tuple[str, int], ...],
    slot_idx: int,
    demand_by_field: Dict[str, Any],
    supply_48h_by_field: Dict[str, Any],
    categories: Optional[List[Dict[str, Any]]] = None,
) -> Optional[Tuple[str, int]]:
    """구독자가 있는 미공급 분야의 순환 탐색과 수요 가중 탐색을 번갈아 수행한다."""
    if not seed_list or not isinstance(demand_by_field, dict) or not demand_by_field:
        return None
    sup_map = supply_48h_by_field if isinstance(supply_48h_by_field, dict) else {}
    by_field: Dict[str, List[Tuple[str, int]]] = {}
    for kw, min_p in seed_list:
        bf = classify_broad_field(kw)
        by_field.setdefault(bf, []).append((kw, min_p))

    ranked: List[Tuple[float, int, str, List[Tuple[str, int]]]] = []
    for bf, cands in by_field.items():
        subs = int(demand_by_field.get(bf, 0) or 0)
        if subs <= 0 or not cands:
            continue
        sup = max(0, int(sup_map.get(bf, 0) or 0))
        score = subs / (sup + 1.0)
        ranked.append((score, subs, bf, cands))
    if not ranked:
        return None
    if slot_idx % 2 == 0:
        delivered = {
            str(row.get("category") or "").split(".")[0]
            for row in (categories or []) if int(row.get("sent_7d") or 0) > 0
        }
        missing = sorted((field, candidates) for _, _, field, candidates in ranked
                         if field not in delivered and not sup_map.get(field))
        if missing:
            turn = slot_idx // 2
            _, candidates = missing[turn % len(missing)]
            return candidates[(turn // len(missing)) % len(candidates)]

    ranked.sort(key=lambda x: (-x[0], -x[1], x[2]))
    top_score = ranked[0][0]
    underserved = [r for r in ranked[:3] if r[0] >= top_score * 0.6] or [ranked[0]]
    _, _, _, chosen_cands = underserved[slot_idx % len(underserved)]
    return chosen_cands[(slot_idx // max(1, len(underserved))) % len(chosen_cands)]


def _everyday_query(turn: int, stats: Dict[str, Any], profile: Dict[str, Any]) -> str:
    """구독 수요와 다수 주문이 겹치는 분야를 번갈아 탐색한다. 공급 부족 분야부터 시작한다."""
    demand = stats.get("demand_by_field") or {}
    supply = stats.get("supply_48h_by_field") or {}
    fields = [f for f in EVERYDAY_QUERIES if f in profile.get("top_fields", ()) and demand.get(f)]
    if not fields:
        return ""
    fields.sort(key=lambda f: -int(demand[f]) / (1 + max(0, int(supply.get(f) or 0))))
    options = EVERYDAY_QUERIES[fields[turn % len(fields)]]
    return options[(turn // len(fields)) % len(options)]


def run_high_ticket_seed_observe(
    seen: Set[str],
    price_db: Optional[PriceHistoryDB],
    *,
    funnel_by_source: Optional[Dict[str, Dict[str, Any]]] = None,
    now_dt: Optional[datetime] = None,
    observed_rows: Optional[List[Dict[str, Any]]] = None,
    seeds: Optional[Tuple[Tuple[str, int], ...]] = None,
    alerts_cache: Optional[List[Dict[str, Any]]] = None,
    user_stats: Optional[Dict[str, Any]] = None,
) -> Dict[str, int]:
    """전 분야·쿠팡PB·유저수요 시드를 주기적으로 탐색·관측하고 추적 목록에 등록."""
    summary = {"found": 0, "new": 0, "price_ok": 0, "seeded": 0, "api_errors": 0}
    if not ENABLE_HIGH_TICKET_SEED_OBSERVE or price_db is None:
        return summary

    cur_dt = now_dt or datetime.now(KST)
    if is_quiet_hours(cur_dt) and "--force-it-seeds" not in sys.argv:
        return summary

    slot_num = cur_dt.hour * 2 + (cur_dt.minute // 30)
    slot_key = f"seed_it_{cur_dt.strftime('%Y%m%d')}_s{slot_num}"
    if "--force-it-seeds" not in sys.argv and slot_key in seen:
        return summary

    seed_list = tuple(seeds) if seeds is not None else HIGH_TICKET_IT_SEEDS
    if not seed_list:
        return summary

    per_slot = min(max(1, HIGH_TICKET_SEED_QUERIES_PER_SLOT), len(seed_list))
    slot_idx = cur_dt.toordinal() * 48 + slot_num
    cycle_idx = slot_idx // 3
    mod3 = slot_idx % 3
    n_seeds = len(seed_list)
    selected_seeds = [seed_list[(cycle_idx + i) % n_seeds] for i in range(per_slot)]

    pb_query_set: Set[str] = set()
    tool_query = ""
    everyday_query = ""
    if seeds is None and per_slot >= 2:
        _stats_sentinel = object()
        _stats_cache: Any = _stats_sentinel

        def _get_stats_obj() -> Any:
            nonlocal _stats_cache
            if _stats_cache is _stats_sentinel:
                if ENABLE_DEMAND_WEIGHTED_SEEDS:
                    _stats_cache = user_stats if user_stats is not None else (
                        _RUN_DEMAND.user_stats() if _RUN_DEMAND else (fetch_admin_user_stats() or {})
                    )
                else:
                    _stats_cache = None
            return _stats_cache

        if ENABLE_COUPANG_PB_SCANNER and COUPANG_PB_SEEDS and mod3 == 0:
            pb_seed = COUPANG_PB_SEEDS[cycle_idx % len(COUPANG_PB_SEEDS)]
            selected_seeds[0] = pb_seed
            pb_query_set.add(pb_seed[0])
        elif ENABLE_DEMAND_WEIGHTED_SEEDS and mod3 == 1:
            cur_stats = _get_stats_obj()
            if isinstance(cur_stats, dict):
                dw_seed = _select_demand_weighted_seed(
                    seed_list,
                    cycle_idx,
                    cur_stats.get("demand_by_field") or {},
                    cur_stats.get("supply_48h_by_field") or {},
                    cur_stats.get("categories") or [],
                )
                if dw_seed is not None:
                    selected_seeds[0] = dw_seed
        else:
            selected_seeds[0] = seed_list[cycle_idx % n_seeds]

        # 일반 순환 자리만 2회 중 1회 배정한다. 공구·구독 키워드·미공급 분야 자리는 보존한다.
        if mod3 == 2 and ENABLE_DEMAND_WEIGHTED_SEEDS and _RUN_DEMAND:
            idx = cycle_idx // 2
            if cycle_idx % 2 == 0:
                everyday_query = _everyday_query(idx, _get_stats_obj() or {}, _RUN_DEMAND.purchases())
            if everyday_query:
                selected_seeds[0] = (everyday_query, 1_000)
            elif cycle_idx % 2:
                selected_seeds[0] = seed_list[idx % n_seeds]

        if alerts_cache is not None:
            raw_alerts = alerts_cache
        else:
            try:
                raw_alerts = list_keyword_alerts() or []
            except Exception:
                raw_alerts = []
        user_kws: List[str] = []
        seen_uk: Set[str] = set()
        for al in raw_alerts:
            if not isinstance(al, dict) or int(al.get("paused", 0) or 0) == 1:
                continue
            kw_raw = str(al.get("keyword") or "").strip()
            kw_low = kw_raw.lower()
            if not kw_raw or len(kw_raw) < 2 or kw_low.startswith(("pid:", "opt:")):
                continue
            norm = re.sub(r"\s+", "", kw_low)
            if norm and norm not in seen_uk:
                seen_uk.add(norm)
                user_kws.append(kw_raw)
        if user_kws and (mod3 == 0 or (len(user_kws) >= 6 and mod3 == 2)):
            u_idx = (cycle_idx * 2 + (1 if mod3 == 2 else 0)) if len(user_kws) >= 6 else cycle_idx
            selected_seeds[-1] = (user_kws[u_idx % len(user_kws)], 10_000)
        elif mod3 == 1:
            tool_seed = TOOL_SEARCH_SEEDS[cycle_idx % len(TOOL_SEARCH_SEEDS)]
            tool_query = tool_seed[0]
            selected_seeds[-1] = tool_seed
        elif ENABLE_DEMAND_WEIGHTED_SEEDS and mod3 == 2:
            cur_stats = _get_stats_obj()
            dw_seed2 = (
                _select_demand_weighted_seed(
                    seed_list,
                    cycle_idx + 1,
                    cur_stats.get("demand_by_field") or {},
                    cur_stats.get("supply_48h_by_field") or {},
                    cur_stats.get("categories") or [],
                )
                if isinstance(cur_stats, dict)
                else None
            )
            if dw_seed2 is not None and dw_seed2[0] != selected_seeds[0][0]:
                selected_seeds[-1] = dw_seed2
            else:
                selected_seeds[-1] = seed_list[(slot_idx + n_seeds // 2) % n_seeds]
        else:
            selected_seeds[-1] = seed_list[(slot_idx + n_seeds // 2) % n_seeds]

        if selected_seeds[-1][0] == selected_seeds[0][0] and n_seeds > 1:
            selected_seeds[-1] = seed_list[(slot_idx + n_seeds // 2 + 1) % n_seeds]
            if selected_seeds[-1][0] == selected_seeds[0][0]:
                selected_seeds[-1] = seed_list[(slot_idx + n_seeds // 2 + 2) % n_seeds]

    seen_opt_keys: Set[str] = set()
    tool_stats = {"조회": 0, "응답": 0, "관측": 0, "오류": 0}
    everyday_attempted = False
    everyday_observed = 0
    for q_idx, (kw, min_price) in enumerate(selected_seeds):
        is_tool_scan = kw == tool_query
        is_everyday = kw == everyday_query
        if not _consume_search_api_budget(f"seed:{kw}"):
            break
        if is_everyday:
            everyday_attempted = True
        if q_idx > 0 and HIGH_TICKET_SEED_DELAY_SEC > 0:
            time.sleep(HIGH_TICKET_SEED_DELAY_SEC)
        try:
            if is_tool_scan:
                tool_stats["조회"] += 1
            res = _call_search_products(
                kw,
                limit=TOOL_SEARCH_RESULT_LIMIT if is_tool_scan or is_everyday else 5,
                sub_id=_resolve_sub_id("direct_tracker") or None,
                caller=f"seed:{kw}",
                purpose="direct_tracker",
            )
            if not isinstance(res, dict):
                raise ValueError("시드 검색 API 응답 오류")
            if str(res.get("rMessage") or "") == "search_budget_blocked":
                summary["budget_skipped"] = int(summary.get("budget_skipped", 0) or 0) + 1
                break
            if str(res.get("rCode", "0")) != "0":
                raise ValueError("시드 검색 API 응답 오류")
            rows = res.get("data")
            if isinstance(rows, dict):
                rows = rows.get("productData")
            if not isinstance(rows, list):
                raise ValueError("시드 검색 상품 목록 형식 오류")
            if is_tool_scan:
                tool_stats["응답"] += len(rows)
        except Exception as e:
            summary["api_errors"] += 1
            if is_tool_scan:
                tool_stats["오류"] += 1
            logger.warning("⏳ [상품 관측] 검색 실패 (%s)", type(e).__name__)
            continue

        is_pb_query = kw in pb_query_set
        seed_field = classify_broad_field(kw)
        target_field = seed_field in FIELD_OBSERVATION_TARGETS or is_everyday
        query_terms = kw.casefold().split()
        if target_field and query_terms:
            # 브랜드를 제목 앞에 명시한 본품을 '보쉬 모터 사용' 같은 유사 결과보다 먼저 관측한다.
            def query_rank(row):
                name = str(row.get("productName") or "").casefold().replace(" ", "").lstrip("[(")
                return name.startswith(query_terms[0]), sum(term in name for term in query_terms)

            rows = sorted((r for r in rows if isinstance(r, dict)), key=query_rank, reverse=True)
        max_per_q = TOOL_SEARCH_MAX_OBSERVATIONS if is_tool_scan else (4 if is_pb_query or is_everyday else HIGH_TICKET_SEED_MAX_PER_QUERY)
        picked_for_query = 0
        for it in rows:
            if picked_for_query >= max_per_q:
                break
            if not isinstance(it, dict):
                continue
            prod_id = str(it.get("productId") or "").strip()
            p_url = str(it.get("productUrl") or "").strip()
            p_price = int(round(float(it.get("productPrice", 0) or 0)))
            raw_name = str(it.get("productName") or "").strip()
            clean_title = clean_display_title(raw_name) or raw_name
            if not prod_id or p_price < 1000 or not clean_title:
                continue
            if _is_excluded_autonomous_title(raw_name if is_tool_scan else clean_title, kw, allow_tool_bundle=is_tool_scan):
                continue
            broad_field = classify_broad_field(clean_title, str(it.get("categoryName") or ""))
            field_match = target_field and broad_field == seed_field
            if target_field and not field_match:
                continue
            compact_title = re.sub(r"\s+", "", raw_name.casefold())
            matches_terms = len(query_terms) >= 2 and all(term in compact_title for term in query_terms)
            if is_everyday and not matches_terms:
                continue
            if it.get("isRocket") is not True and not ((is_pb_query or field_match) and it.get("isFreeShipping") is True):
                continue

            opt_key = build_option_key(product_id=prod_id, url=p_url, title=clean_title)
            if not is_comparable_option_key(opt_key) or opt_key in seen_opt_keys:
                continue
            if is_tool_scan or is_everyday:
                link = urlsplit(p_url)
                link_pid, iid, vid = _extract_affsdp_ids(p_url)
                if ((link.scheme, link.hostname, link.path) != ("https", "link.coupang.com", "/re/AFFSDP")
                        or link_pid != prod_id or not (iid.isdigit() and vid.isdigit())):
                    continue
            elif field_match and not is_pb_query and it.get("isRocket") is not True and ":vid:" not in opt_key:
                continue
            if p_price < min_price:
                # 검색용 하한보다 싼 본품도 동일 판매 옵션으로 관측한다. 발행 가격 판정은 별도다.
                staple = seed_field in EVERYDAY_QUERIES and broad_field == seed_field
                if not ((field_match or staple) and ":vid:" in opt_key and matches_terms):
                    continue
            seen_opt_keys.add(opt_key)

            summary["found"] += 1
            if not is_product_recently_seen(prod_id, seen):
                summary["new"] += 1

            obs_ship_type, _, _ = _resolve_api_row_shipping(it, p_price, clean_title)
            category = classify_deal_category(clean_title, "")
            it["_broad_field"] = broad_field
            unit_metrics = compute_effective_unit_metrics(clean_title, p_price)
            metric_type = str(unit_metrics.get("metric_type") or "")
            unit_bucket = classify_unit_bucket(clean_title, metric_type)
            is_pb_item = ENABLE_COUPANG_PB_SCANNER and is_coupang_pb_product(clean_title)
            row_src = "pb_seed_shadow" if (is_pb_query and is_pb_item) else "it_seed_shadow"
            row_prio = 6 if is_pb_item else (4 if category == "it" else 6)
            price_db.record_observation(
                option_key=opt_key,
                product_id=prod_id,
                total_price=p_price,
                sale_price=p_price,
                shipping_fee=0,
                orig_price=0,
                shipping_type=obs_ship_type,
                category=category,
                source=row_src,
                metric_type=metric_type,
                metric_value=unit_metrics.get("metric_value"),
                unit_bucket=unit_bucket,
                now=cur_dt,
            )
            summary["price_ok"] += 1
            if is_tool_scan:
                tool_stats["관측"] += 1
            if is_everyday:
                everyday_observed += 1
            if price_db.upsert_tracked_item(
                opt_key,
                prod_id,
                clean_title,
                _build_watchlist_search_query(clean_title) if is_tool_scan else kw,
                category=category,
                shipping_type=obs_ship_type,
                source=row_src,
                priority=row_prio,
                last_price=p_price,
                ttl_days=30,
                max_items=DIRECT_TRACKER_WATCHLIST_MAX,
                now=cur_dt,
            ):
                summary["seeded"] += 1
            if observed_rows is not None:
                observed_rows.append(it)
            picked_for_query += 1

    if everyday_attempted:
        logger.info("🛒 [생활·식품 탐색] 수요 기반 순환 검색 · 관측=%d", everyday_observed)
    if everyday_query and not everyday_attempted:
        return summary
    seen.add(slot_key)
    save_seen(seen)

    if funnel_by_source is not None and (summary["found"] > 0 or summary["api_errors"] > 0 or summary.get("budget_skipped", 0) > 0):
        reasons: Dict[str, int] = {}
        if summary["api_errors"]:
            reasons["seed_api_error"] = summary["api_errors"]
        if summary.get("budget_skipped", 0):
            reasons["budget_skipped"] = int(summary["budget_skipped"])
        funnel_by_source["it_seed_shadow"] = {
            "found": summary["found"],
            "new": summary["new"],
            "price_ok": summary["price_ok"],
            "passed": summary["seeded"],
            "blocked": 0,
            "reasons": reasons,
        }

    logger.info(
        f"💻 [고가IT·가전시드 관측] 슬롯={slot_key} · 발견={summary['found']} · 이력저장={summary['price_ok']} · 시드등록={summary['seeded']} · 오류={summary['api_errors']}"
    )
    if tool_query:
        logger.info("🔧 [공구 전용 검색] 슬롯=%s · %s", slot_key, tool_stats)
    return summary


def sync_purchased_products_to_watchlist(
    seen: Set[str],
    price_db: Optional[PriceHistoryDB],
    *,
    now_dt: Optional[datetime] = None,
    observed_rows: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, int]:
    """실주문 발생한 효자 상품을 direct_tracker 최우선 관측 목록(priority=9)에 자동 편입."""
    summary = {"orders_read": 0, "candidates": 0, "searched": 0, "seeded": 0, "api_errors": 0}
    if not ENABLE_ORDER_WINNER_SEED or price_db is None:
        return summary

    cur_dt = now_dt or datetime.now(KST)
    if is_quiet_hours(cur_dt) and "--force-order-seeds" not in sys.argv:
        return summary

    slot_key = f"order_seed_{cur_dt.strftime('%Y%m%d')}_s{cur_dt.hour // 6}"
    if "--force-order-seeds" not in sys.argv and slot_key in seen:
        return summary

    demand = _RUN_DEMAND or _RunDemand(cur_dt)
    profile = demand.purchases()
    if not profile:
        summary["api_errors"] += 1
        return summary

    summary["orders_read"] = len(demand.orders or [])
    products = profile["products"]
    candidates = sorted(
        (c for c in products.values()
         if not price_db.has_priority_tracked_product(c["product_id"], min_priority=8, now=cur_dt)),
        key=lambda c: (c["count"], c["max_rate"] >= 2.5, c["direct_hit"], c["latest_date"]),
        reverse=True,
    )
    # 2개 이상의 서로 다른 주문에 연관된 클릭 상품 중 기존 링크로 확인되는 것만 추가한다.
    repeat = profile["repeat_triggers"]
    missing_tags = [pid for pid in sorted(repeat, key=repeat.get, reverse=True)
                    if pid not in products and not price_db.has_priority_tracked_product(pid, min_priority=8, now=cur_dt)]
    links = (lookup_link_sources_by_product_ids(missing_tags) or {}) if missing_tags else {}
    triggers = []
    for pid in missing_tags:
        link = links.get(pid) or {}
        title = str(link.get("title") or "").strip()
        if title:
            triggers.append({"product_id": pid, "product_name": title, "trigger": True,
                             "option_key": str(link.get("option_key") or "")})

    summary["candidates"] = len(candidates) + len(triggers)
    if not summary["candidates"]:
        seen.add(slot_key)
        save_seen(seen)
        return summary

    # 우선순위 검색과 순환 검색을 번갈아 사용해 앞 순위 검색 실패가 뒤 상품을 계속 막지 않게 한다.
    turn = cur_dt.toordinal() * 4 + cur_dt.hour // 6
    for pool in (candidates, triggers):
        if pool and turn % 2:
            offset = ((turn // 2) + 1) % len(pool)
            pool[:] = pool[offset:] + pool[:offset]
    selected = candidates[:1] + triggers[:1] + candidates[1:] + triggers[1:]
    for cand in selected[:max(1, ORDER_WINNER_SEEDS_PER_SLOT)]:
        pid = cand["product_id"]
        query = _build_watchlist_search_query(cand["product_name"]) or " ".join(cand["product_name"].split()[:4])
        if not query or not _consume_search_api_budget("order_seed"):
            break
        try:
            res = _call_search_products(
                query,
                limit=10,
                sub_id=_resolve_sub_id("direct_tracker") or None,
                caller="order_seed",
                purpose="direct_tracker",
            )
            summary["searched"] += 1
            if isinstance(res, dict) and (
                str(res.get("rMessage") or "") == "search_budget_blocked"
                or res.get("_blocked_reason")
            ):
                break
            if not isinstance(res, dict) or str(res.get("rCode", "0")) != "0":
                raise ValueError("검색 API 응답 오류")
            payload = res.get("data")
            rows = payload.get("productData") if isinstance(payload, dict) else payload
            if not isinstance(rows, list):
                raise ValueError("검색 상품 목록 형식 오류")
        except Exception as e:
            summary["api_errors"] += 1
            logger.warning("⏳ [구매 수요] 상품 검색 실패 (%s)", type(e).__name__)
            continue

        for it in rows:
            if not isinstance(it, dict) or str(it.get("productId") or "").strip() != pid:
                continue
            if it.get("isRocket") is not True and it.get("isFreeShipping") is not True:
                continue
            p_price = int(round(float(it.get("productPrice", 0) or 0)))
            if p_price < 1000:
                continue
            raw_name = str(it.get("productName") or "").strip()
            clean_title = clean_display_title(raw_name) or raw_name
            p_url = str(it.get("productUrl") or "").strip()
            link_pid, iid, vid = _extract_affsdp_ids(p_url)
            if (not p_url.startswith("https://link.coupang.com/re/AFFSDP?")
                    or link_pid != pid or not iid or not vid):
                continue
            opt_key = build_option_key(product_id=pid, url=p_url, title=clean_title)
            if not clean_title or not is_comparable_option_key(opt_key):
                continue
            if ":vid:" in cand.get("option_key", "") and opt_key != cand["option_key"]:
                continue

            obs_ship_type, _, _ = _resolve_api_row_shipping(it, p_price, clean_title)
            category = classify_deal_category(clean_title, "")
            broad_field = classify_broad_field(clean_title, str(it.get("categoryName") or ""))
            it["_broad_field"] = broad_field
            unit_metrics = compute_effective_unit_metrics(clean_title, p_price)
            metric_type = str(unit_metrics.get("metric_type") or "")
            unit_bucket = classify_unit_bucket(clean_title, metric_type)
            price_db.record_observation(
                option_key=opt_key,
                product_id=pid,
                total_price=p_price,
                sale_price=p_price,
                shipping_fee=0,
                orig_price=0,
                shipping_type=obs_ship_type,
                category=category,
                source="order_trigger" if cand.get("trigger") else "order_winner",
                metric_type=metric_type,
                metric_value=unit_metrics.get("metric_value"),
                unit_bucket=unit_bucket,
                now=cur_dt,
            )
            if price_db.upsert_tracked_item(
                opt_key,
                pid,
                clean_title,
                query,
                category=category,
                shipping_type=obs_ship_type,
                source="order_trigger" if cand.get("trigger") else "order_winner",
                priority=8 if cand.get("trigger") else 9,
                last_price=p_price,
                ttl_days=45,
                max_items=DIRECT_TRACKER_WATCHLIST_MAX,
                now=cur_dt,
            ):
                summary["seeded"] += 1
            if observed_rows is not None:
                observed_rows.append(it)
            break

    if summary["api_errors"] == 0 and summary["searched"]:
        seen.add(slot_key)
        save_seen(seen)
    logger.info(
        f"🏅 [구매 수요] 슬롯={slot_key} · 검색={summary['searched']} · 등록={summary['seeded']} · 오류={summary['api_errors']}"
    )
    return summary


def _build_watchlist_search_query(title: str, *, alternate: bool = False) -> str:
    """상품명에서 괄호·수량/용량 단위를 걷어내거나 모델명을 우선한 2~4단어 검색 키워드 생성."""
    raw_title = str(title or "")
    m_model = re.search(r"\b([A-Za-z]{2,}[A-Za-z-]*\d{3,}[A-Za-z0-9]*)", raw_title)
    cleaned = re.sub(r"\[[^\]]*\]|\([^)]*\)", " ", raw_title)
    cleaned = re.sub(
        r"\d+(?:[.,]\d+)?\s*(?:ml|mL|L|g|kg|구|개입|개|봉|팩|캔|병|포|박스|롤|매|정|캡슐|원|%)\b",
        " ",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"[,/|+·]+", " ", cleaned)
    tokens = [t for t in cleaned.split() if len(t) >= 2 and not re.fullmatch(r"\d+", t)]
    if m_model and tokens:
        model_tok = m_model.group(1)
        brand_tok = next((t for t in tokens if model_tok.lower() not in t.lower()), tokens[0])
        out = f"{brand_tok} {model_tok}" if brand_tok != model_tok else model_tok
        return out[:32].strip()
    if not tokens:
        return " ".join(raw_title.split())[:32].strip()
    if alternate and len(tokens) > 4:
        meaningful = [t for t in tokens if t not in {"대용량", "소용량", "기획", "세트", "묶음", "특가", "정품"}]
        if len(meaningful) > 4:
            meaningful = meaningful[:2] + meaningful[-2:]
        if len(meaningful) >= 2 and meaningful != tokens[:4]:
            return " ".join(meaningful)[:32].strip()
    out = " ".join(tokens[:4])
    return out[:32].strip()


def _verify_it_drop(db, key, iid, shipping, price, now, drop, reasons=None):
    proof, reason = it_market.verify(
        db, key, iid, shipping, price, now, _fetch_discovery_page, require_quote=False,
        skip_lowchart=_is_http_block_cooldown(_is_source_blocked_this_run("lowchart", db)),
    )
    if reason:
        if reasons is not None:
            reasons[reason] = reasons.get(reason, 0) + 1
        return None
    base = proof["base"]
    pct = (base - price) * 100 // base
    ev = _it_evidence(proof, price)
    ev_lbl = str(ev.get("comparison_label") or "").strip()
    return {
        **drop, **ev,
        "tier": "early_drop" if pct >= 70 else "verified_5d",
        "base_price": base, "min_price": proof["low"], "drop_pct": pct,
        "save_won": base - price, "is_new_low": price < proof["low"],
        "distinct_days": proof["days"], "obs_count": proof["days"] + 1,
        "price_history_points": proof["points"], "price_range_summary": {},
        "label": f"{ev_lbl} {base:,}원 대비 {pct}%↓" if ev_lbl else f"관측가 {base:,}원 대비 {pct}%↓",
    }


def _evaluate_direct_price_drop(
    price_db: PriceHistoryDB,
    option_key: str,
    shipping_type: str,
    current_price: int,
    category: str,
    now_dt: Optional[datetime] = None,
    *,
    item_id: str = "",
    reasons: Optional[Dict[str, int]] = None,
) -> Optional[Dict[str, Any]]:
    """당일 관측 기록 전에 직전 관측가(1~4일)·중앙값(5일+) 대비 급락 여부 판정."""
    if not option_key or current_price < 1000:
        return None
    ship_filter: Any = ("free", "wow_free") if shipping_type in ("free", "wow_free") else shipping_type
    if category == "it":
        ship_filter = shipping_type
    prior = price_db.get_prior_price_stats(
        option_key,
        shipping_type=ship_filter,
        days=30,
        now=now_dt,
    )
    if not prior:
        return None
    distinct_days = int(prior.get("distinct_days", 0) or 0)
    if category == "it":
        # 랭킹 전체에 외부 조회·it_rate 로그를 남기지 않고 it_market.minimums() 바닥을 넘은 후보만 검증한다.
        max_p = int(prior.get("max_price") or 0)
        med_p = int(prior.get("median_price") or 0)
        min_p = int(prior.get("min_price") or 0)
        if current_price >= max_p:
            return None
        anchor_p = (med_p or min_p or max_p) if distinct_days >= 7 else max_p
        if anchor_p < 1000:
            return None
        req_rate, req_won = it_market.minimums(anchor_p)
        save_est = anchor_p - current_price
        if save_est < req_won or save_est * 100 < anchor_p * req_rate:
            return None
        return _verify_it_drop(price_db, option_key, item_id, shipping_type,
                               current_price, _to_kst_dt(now_dt), {}, reasons)
    if distinct_days >= DIRECT_TRACKER_VERIFY_MIN_DAYS:
        base_price = int(prior.get("median_price", 0) or 0)
        min_price = int(prior.get("min_price", 0) or 0)
        max_price = int(prior.get("max_price", 0) or 0)
        if base_price <= current_price:
            return None
        if min_price >= 1000 and (max_price >= min_price * 3 or base_price * 10 >= min_price * 27):
            return None
        save_won = base_price - current_price
        drop_pct = save_won * 100 // base_price
        high_ticket = _is_high_ticket_discount(base_price, save_won, drop_pct)
        req_rate, req_save = _non_it_discount_minimums(current_price, category)
        is_new_low = bool(min_price > 0 and current_price < min_price)
        if not high_ticket and not (drop_pct >= req_rate and save_won >= req_save):
            return None
        if not high_ticket and drop_pct < 25 and min_price >= 1000 and current_price * 100 > min_price * 105:
            return None
        prior_s_cnt = int(prior.get("sample_count", 0) or 0)
        med_lbl = format_observed_median_label(distinct_days, prior_s_cnt)
        label = (
            (
                ("30일 관측 최저가" if distinct_days >= 30 else f"{distinct_days}일 관측 최저가")
                + f" · {med_lbl} {base_price:,}원 대비 {drop_pct}%↓ (-{save_won:,}원)"
            )
            if (is_new_low and med_lbl)
            else (
                f"{med_lbl} {base_price:,}원보다 {drop_pct}% 저렴 (-{save_won:,}원)"
                if med_lbl
                else f"직전 관측 {base_price:,}원 대비 {drop_pct}%↓ (-{save_won:,}원)"
            )
        )
        return {
            "tier": "early_drop" if drop_pct >= 70 else "verified_5d",
            "base_price": base_price,
            "min_price": min_price,
            "is_new_low": is_new_low,
            "save_won": save_won,
            "drop_pct": drop_pct,
            "distinct_days": distinct_days,
            "sample_count": prior_s_cnt,
            "obs_count": prior_s_cnt or (distinct_days + 1),
            "label": label,
        }

    prev_price = int(prior.get("prev_price", 0) or 0)
    min_price = int(prior.get("min_price", 0) or 0)
    max_price = int(prior.get("max_price", 0) or 0)
    if prev_price <= current_price:
        return None
    if min_price >= 1000 and max_price >= min_price * 3 and current_price > min_price:
        return None
    save_won = prev_price - current_price
    drop_pct = save_won * 100 // prev_price
    high_ticket = _is_high_ticket_discount(prev_price, save_won, drop_pct)
    if not high_ticket and not (drop_pct >= 20 and save_won >= 1500):
        return None
    return {
        "tier": "early_drop",
        "base_price": prev_price,
        "save_won": save_won,
        "drop_pct": drop_pct,
        "distinct_days": distinct_days,
        "obs_count": distinct_days + 1,
        "label": f"직전 관측가 대비 {drop_pct}%↓ · {distinct_days + 1}회 관측 (-{save_won:,}원)",
    }


def _notify_direct_drop_review(
    item_meta: Dict[str, Any],
    drop_info: Dict[str, Any],
    seen: Set[str],
    now_dt: Optional[datetime] = None,
) -> bool:
    """쿠팡 직접 추적 급락 후보를 운영자 검수 DM/채널로 발송(동일 일자·옵션 중복 차단)."""
    cur_dt = now_dt or datetime.now(KST)
    opt_key = str(item_meta.get("option_key") or "").strip()
    if not opt_key:
        return False
    drop_key = f"direct_drop_{cur_dt.strftime('%Y%m%d')}_{opt_key}"
    if drop_key in seen:
        return False

    target_chat = str(REPORT_CHANNEL_ID or ADMIN_CHAT_ID or "").strip()
    if not target_chat:
        return False

    tier_badge = "📉 [쿠팡 직접추적 · 검증 급락 후보]" if drop_info.get("tier") == "verified_5d" else "🧪 [쿠팡 직접추적 · 초기 급락 검수]"
    title = str(item_meta.get("clean_title") or "쿠팡 상품")
    cur_p = int(item_meta.get("sale_price", 0) or 0)
    base_p = int(drop_info.get("base_price", 0) or 0)
    unit_info = str(item_meta.get("unit_info") or "").strip()
    ship_lbl = str(item_meta.get("shipping_label") or "").strip()
    url = str(item_meta.get("deeplink") or "").strip()

    extra_parts = [p for p in (unit_info, ship_lbl) if p]
    extra_str = f"\n• 조건: {esc(' · '.join(extra_parts))}" if extra_parts else ""
    link_line = f'\n• 링크: <a href="{html.escape(url, quote=True)}">쿠팡 상품 확인 ↗</a>' if url else ""
    msg = (
        f"<b>{esc(tier_badge)}</b>\n"
        f"📌 <b>{esc(title)}</b>\n"
        f"• 가격: <s>{base_p:,}원</s> → <b>{cur_p:,}원</b>\n"
        f"• 근거: <b>{esc(str(drop_info.get('label') or ''))}</b>"
        f"{extra_str}\n"
        f"• 옵션키: <code>{esc(opt_key)}</code>"
        f"{link_line}"
    )
    if send_telegram(chat_id=target_chat, text=msg):
        seen.add(drop_key)
        save_seen(seen)
        return True
    return False


_UNIT_ANOMALY_NOISE_RE = re.compile(r"샘플|증정|미니|체험|여행용|일회용|휴대용|소용량|맛보기")
UNIT_ANOMALY_MAX_PLAUSIBLE_DROP_PCT = 65
UNIT_ANOMALY_MIN_SAMPLES = 8


def _evaluate_unit_price_anomaly(
    price_db: Optional[PriceHistoryDB],
    title: str,
    current_price: int,
    unit_metrics: Dict[str, Any],
    option_key: str,
    now_dt: Optional[datetime] = None,
    *,
    reasons: Optional[Dict[str, int]] = None,
) -> Optional[Dict[str, Any]]:
    """패턴 C: 동종 표준 생필품 30일 중앙단가 대비 35%+ 저렴 & 하위 10%(P10) 이하 초저가 발굴."""
    def _skip(rk: str) -> None:
        if reasons is not None:
            reasons[rk] = int(reasons.get(rk, 0) or 0) + 1

    if not ENABLE_UNIT_ANOMALY_DETECTOR or price_db is None:
        _skip("ua_disabled")
        return None
    if current_price < 6000 or not isinstance(unit_metrics, dict):
        _skip("ua_low_price")
        return None
    low_t = str(title or "").lower()
    if _is_excluded_autonomous_title(title) or _UNIT_ANOMALY_NOISE_RE.search(low_t):
        _skip("ua_excluded_title")
        return None
    metric_type = str(unit_metrics.get("metric_type") or "").strip()
    metric_val = unit_metrics.get("metric_value")
    if not metric_type or metric_val is None:
        _skip("ua_no_metric")
        return None
    try:
        cur_u = float(metric_val)
    except (TypeError, ValueError):
        _skip("ua_bad_value")
        return None
    if cur_u <= 0:
        _skip("ua_bad_value")
        return None
    bucket = classify_unit_bucket(title, metric_type)
    if not bucket or not is_valid_unit_bucket_value(bucket, metric_type, cur_u):
        _skip("ua_no_bucket")
        return None
    own_prior = (
        price_db.get_prior_price_stats(
            option_key,
            shipping_type=("free", "wow_free"),
            days=30,
            now=now_dt,
        )
        if is_comparable_option_key(option_key)
        else None
    )
    if own_prior:
        own_days = int(own_prior.get("distinct_days", 0) or 0)
        own_med = int(own_prior.get("median_price", 0) or 0)
        if own_days >= 5:
            _skip("ua_own_history_5d")
            return None
        if own_med >= 1000 and current_price > int(own_med * 0.85):
            _skip("ua_own_not_drop")
            return None
    stats = price_db.get_unit_bucket_stats(
        bucket,
        metric_type,
        days=30,
        min_samples=UNIT_ANOMALY_MIN_SAMPLES,
        exclude_option_key=option_key,
        now=now_dt,
    )
    if not stats:
        _skip("ua_low_samples")
        return None
    p50 = float(stats["p50"])
    p10 = float(stats["p10"])
    if cur_u > p50 * 0.65 or cur_u > p10:
        _skip("ua_above_threshold")
        return None
    est_base = int(round(current_price * (p50 / cur_u)))
    if est_base <= current_price:
        _skip("ua_pct_out_of_range")
        return None
    if own_prior and int(own_prior.get("distinct_days", 0) or 0) >= 2:
        own_med = int(own_prior.get("median_price", 0) or 0)
        if own_med >= 1000 and est_base > int(own_med * 1.5):
            _skip("ua_base_outlier")
            return None
    raw_pct = (est_base - current_price) * 100 // est_base
    if raw_pct < 35 or raw_pct > UNIT_ANOMALY_MAX_PLAUSIBLE_DROP_PCT:
        _skip("ua_pct_out_of_range")
        return None
    drop_pct = raw_pct
    save_won = est_base - current_price
    sample_cnt = int(stats["sample_count"])
    return {
        "tier": "verified_5d",
        "pattern": "unit_anomaly",
        "source_override": "unit_anomaly",
        "bucket": bucket,
        "sample_count": sample_cnt,
        "base_price": est_base,
        "min_price": current_price,
        "is_new_low": False,
        "save_won": save_won,
        "drop_pct": drop_pct,
        "distinct_days": sample_cnt,
        "obs_count": sample_cnt,
        "comparison_label": "동종 평균단가",
        "evidence_badge": f"동종 단가 초저가 {drop_pct}%↓",
        "evidence_note": f"동종 {sample_cnt}종 평균단가 대비 {drop_pct}%↓",
        "observed_low_label": f"동종 생필품 {sample_cnt}종 중 하위 10% · 평균단가보다 {drop_pct}% 저렴",
        "label": f"동종 표준단가 대비 {drop_pct}%↓ (표본 {sample_cnt}종)",
    }


def _extract_affsdp_ids(url: str) -> Tuple[str, str, str]:
    """link.coupang.com/re/AFFSDP URL 또는 일반 쿠팡 URL에서 (pid, iid, vid) 추출."""
    u = str(url or "").strip()
    if not u:
        return "", "", ""
    sp = urlsplit(u)
    qs = parse_qs(sp.query)
    pid = str((qs.get("pageKey") or [""])[0]).strip()
    if not pid:
        m_p = re.search(r"/products/(\d+)", sp.path)
        if m_p:
            pid = m_p.group(1)
    iid = str((qs.get("itemId") or [""])[0]).strip()
    vid = str((qs.get("vendorItemId") or [""])[0]).strip()
    return (pid if pid.isdigit() else "", iid if iid.isdigit() else "", vid if vid.isdigit() else "")


def _shorten_official_coupang_link(raw_url: str, pid: str, iid: str, vid: str) -> str:
    """공식 link.coupang.com/re/AFFSDP URL을 subId='' 짧은 /a/ 공식 링크로 변환(실패 시 원본 공식 URL 유지)."""
    u = str(raw_url or "").strip()
    if not u.startswith("https://link.coupang.com/"):
        return u
    if u.startswith("https://link.coupang.com/a/"):
        return u
    if not (pid.isdigit() and iid.isdigit()):
        return u
    product_url = f"https://www.coupang.com/vp/products/{pid}?itemId={iid}" + (f"&vendorItemId={vid}" if vid else "")
    try:
        short = coupang_api.create_verified_product_link(product_url, sub_id=None)
        if short.startswith("https://link.coupang.com/"):
            return short
    except Exception:
        pass
    return u


def _enqueue_verified_direct_drop(
    item_meta: Dict[str, Any],
    drop_info: Dict[str, Any],
    seen: Set[str],
    flyer_queue: List[Dict[str, Any]],
    now_dt: Optional[datetime] = None,
    *,
    source_override: str = "",
    price_db: Optional[PriceHistoryDB] = None,
    quota: Optional[Dict[str, Any]] = None,
    reject_reasons: Optional[Dict[str, int]] = None,
    external_chart_lookup: Optional[Callable[..., Dict[str, Any]]] = None,
    verified_out: Optional[Dict[str, Any]] = None,
) -> bool:
    """검증된 자체 발굴(시계열/저항선/골드박스/랭킹급등/단가이상치) 상품을 공개 전단지 큐에 적재."""
    def _reject(key: str) -> bool:
        if reject_reasons is not None and key:
            reject_reasons[key] = int(reject_reasons.get(key, 0) or 0) + 1
        return False

    src_name = str(source_override or drop_info.get("source_override") or item_meta.get("source") or "direct_tracker").strip() or "direct_tracker"
    is_gb_curated = src_name == "goldbox_auto" and drop_info.get("tier") == "goldbox_curated"
    if not is_gb_curated and drop_info.get("tier") != "verified_5d":
        return _reject("dt_not_verified_tier")
    cur_dt = now_dt or datetime.now(KST)
    opt_key = str(item_meta.get("option_key") or "").strip()
    prod_id = str(item_meta.get("product_id") or "").strip()
    if not opt_key or not prod_id:
        return _reject("dt_missing_id")
    drop_key = f"direct_drop_{cur_dt.strftime('%Y%m%d')}_{opt_key}"
    if drop_key in seen or is_product_recently_seen(prod_id, seen):
        return _reject("dt_recently_seen")
    if any(
        str(q.get("product_id") or "") == prod_id or str(q.get("option_key") or "") == opt_key
        for q in flyer_queue
    ):
        return _reject("dt_already_queued")

    title = str(item_meta.get("clean_title") or "쿠팡 상품")
    cur_p = int(item_meta.get("sale_price", 0) or 0)
    base_p = 0 if is_gb_curated else int(drop_info.get("base_price", 0) or 0)
    drop_pct = 0 if is_gb_curated else int(drop_info.get("drop_pct", 0) or 0)
    distinct_days = 0 if is_gb_curated else int(drop_info.get("distinct_days", 0) or 0)
    unit_info = str(item_meta.get("unit_info") or "").strip()
    ship_lbl = str(item_meta.get("shipping_label") or "").strip()
    raw_url = str(item_meta.get("deeplink") or "").strip()
    if is_gb_curated:
        if cur_p < 2000 or not raw_url:
            return _reject("dt_invalid_price")
    elif cur_p < 1000 or base_p <= cur_p or not raw_url:
        return _reject("dt_invalid_price")
    if not is_gb_curated and _is_it_item(item_meta) and not it_market.eligible(
            {**item_meta, "it_market": drop_info.get("it_market"),
             "orig_price": base_p, "discount_rate": drop_pct}, cur_dt):
        return _reject("dt_it_ineligible")
    ext_rev_meta = 0
    ext_rating_meta = 0.0
    comp_label_eff = str(drop_info.get("comparison_label") or "").strip()
    used_ext_baseline = False
    ext_days_meta = 0
    _ext_chart_loaded = False
    _ext_chart_cache: Dict[str, Any] = {}

    def _lookup_ext_chart() -> Dict[str, Any]:
        nonlocal _ext_chart_loaded, _ext_chart_cache
        if _ext_chart_loaded:
            return _ext_chart_cache
        _ext_chart_loaded = True
        pre = drop_info.get("external_chart")
        if pre is not None:
            _ext_chart_cache = pre if isinstance(pre, dict) else {}
            return _ext_chart_cache
        item_id_dt = str(item_meta.get("item_id") or "").strip()
        if external_chart_lookup is not None and prod_id.isdigit() and item_id_dt.isdigit():
            m_vid = re.search(r":vid:(\d+)$", opt_key)
            vid_dt = m_vid.group(1) if m_vid else ""
            try:
                res_ext = external_chart_lookup(prod_id, item_id_dt, vid_dt, cur_p, cur_dt)
                _ext_chart_cache = res_ext if isinstance(res_ext, dict) else {}
            except Exception:
                _ext_chart_cache = {}
        return _ext_chart_cache

    if src_name == "direct_tracker" and quota is not None and (
        int(quota.get("direct_tracker_sent", 0) or 0) >= DAILY_MAX_DIRECT_TRACKER_DEALS
    ):
        return _reject("dt_daily_cap")
    if src_name == "direct_tracker" and not _is_it_item(item_meta):
        dt_cat = str(item_meta.get("category") or classify_deal_category(
            title, "", str(item_meta.get("coupang_category") or "")
        ))
        known = _is_recognized_retail_brand(title)
        # 와우 배송 문구는 로켓 상품의 증거가 아니다.
        rocket = item_meta.get("is_rocket") is True
        food = dt_cat == "food"
        tier_rate, tier_save = _non_it_discount_minimums(cur_p, dt_cat)
        if food:
            tier_rate = max(tier_rate, DIRECT_TRACKER_FOOD_MIN_DROP_PCT)
            tier_save = max(tier_save, DIRECT_TRACKER_SUB10K_FOOD_MIN_SAVINGS_WON
                            if cur_p < 10_000 else DIRECT_TRACKER_FOOD_MIN_SAVINGS_WON)
        elif known:
            tier_rate = max(tier_rate, DIRECT_TRACKER_BRAND_MIN_DROP_PCT)
            tier_save = max(tier_save, DIRECT_TRACKER_SUB10K_BRAND_MIN_SAVINGS_WON
                            if cur_p < 10_000 else DIRECT_TRACKER_BRAND_MIN_SAVINGS_WON)

        def _passes_floor(base: int, rate: int) -> bool:
            return (_is_high_ticket_discount(base, base - cur_p, rate)
                    or (rate >= tier_rate and base - cur_p >= tier_save))

        if not _passes_floor(base_p, drop_pct):
            return _reject("dt_food_below_min" if food else
                           "dt_brand_below_min" if known else "dt_unreg_below_min")

        short = distinct_days < 7
        no_unit_half = drop_pct >= 50 and not unit_info
        seller_check = not known and not rocket
        require_low = not known and (not food or seller_check)
        own_min = int(drop_info.get("min_price") or 0)
        if short or no_unit_half or seller_check:
            chart = _lookup_ext_chart()
            if not chart.get("coupang_url"):
                if no_unit_half and (known or food):
                    return _reject("dt_unverified_half_off")
                return _reject("dt_unrecognized_brand" if seller_check else "dt_short_history_unverified")
            ext_rev_meta = int(chart.get("review_count") or 0)
            ext_rating_meta = float(chart.get("rating_value") or 0)
            if seller_check and not (ext_rev_meta >= 100 and 4.4 <= ext_rating_meta <= 5):
                return _reject("dt_unrecognized_brand")
            ext_min = int(chart.get("observed_min") or 0)
            if require_low and (ext_min < 1000 or cur_p * 100 > ext_min * 103):
                return _reject("dt_not_recent_low")
            ext_avg = int(chart.get("comparison_price") or 0)
            if ext_avg <= cur_p:
                return _reject("dt_external_below_min")
            if ext_avg <= base_p:
                base_p = ext_avg
                drop_pct = (base_p - cur_p) * 100 // base_p
                if not _passes_floor(base_p, drop_pct):
                    return _reject("dt_external_below_min")
                used_ext_baseline = True
                ext_src = str(chart.get("baseline_source") or "").strip().lower()
                ext_days_meta = int(chart.get("observed_days") or (21 if ext_src == "lowchart" else 0))
                comp_label_eff = _resolve_ext_avg_label(str(chart.get("comparison_label") or ""), ext_src, ext_days_meta)
        if require_low and own_min >= 1000 and cur_p * 100 > own_min * 103:
            return _reject("dt_not_recent_low")
        if require_low and not short and rocket and own_min < 1000 and not drop_info.get("is_new_low"):
            return _reject("dt_not_recent_low")
        if short and not used_ext_baseline:
            comp_label_eff = ""

    tracked_url = register_tracked_link(
        raw_url,
        deal_id=str(item_meta.get("deal_id") or ""),
        product_id=prod_id,
        source=src_name,
        track="B",
        title=title,
        sale_price=cur_p,
        discount_rate=drop_pct,
        unit_info=unit_info,
        shipping_label=ship_lbl,
        option_key=opt_key,
    )
    final_url = tracked_url if _use_click_tracker_redirect() else raw_url
    is_new_low = bool(drop_info.get("is_new_low"))
    is_30d_low = bool(is_new_low and distinct_days >= 7)
    sample_arg = int(drop_info["sample_count"]) if drop_info.get("sample_count") is not None else None
    obs_count = int(sample_arg if sample_arg is not None else (drop_info.get("obs_count") or 0))
    if is_gb_curated:
        comp_label_eff = ""
        ev_badge = str(drop_info.get("evidence_badge") or "쿠팡 오늘의 골드박스")
        ev_note = str(drop_info.get("evidence_note") or "쿠팡 공식 골드박스 일일 특가")
        obs_lbl = ""
        is_30d_low = False
    elif used_ext_baseline:
        ev_badge = f"{comp_label_eff} 대비 {drop_pct}%↓" if comp_label_eff else ""
        ev_note = (f"{comp_label_eff} {base_p:,}원" + (f" ({ext_days_meta}일 관측)" if ext_days_meta >= 5 else "")) if comp_label_eff else ""
        obs_lbl = f"{comp_label_eff} {base_p:,}원보다 {drop_pct}% 저렴" if comp_label_eff else ""
    else:
        if distinct_days < 7:
            comp_label_eff = ""
            ev_badge = ""
            ev_note = ""
            obs_lbl = ""
        else:
            if comp_label_eff in ("30일 중앙값", "30일 관측 중앙값", "이전 관측 중앙값", ""):
                comp_label_eff = format_observed_median_label(distinct_days, sample_arg)
            if comp_label_eff:
                ev_badge = str(drop_info.get("evidence_badge") or f"{comp_label_eff} 대비 {drop_pct}%↓")
                ev_note = str(drop_info.get("evidence_note") or f"{comp_label_eff} {base_p:,}원 ({distinct_days}일 관측)")
                obs_lbl = str(drop_info.get("observed_low_label") or (
                    f"{comp_label_eff} {base_p:,}원보다 {drop_pct}% 저렴"
                ))
            else:
                ev_badge = ""
                ev_note = ""
                obs_lbl = ""
                is_30d_low = False
    broad_field = str(item_meta.get("broad_field") or classify_broad_field(title, str(item_meta.get("coupang_category") or "")))
    dt_rarity_label = ""
    if price_db is not None and is_comparable_option_key(opt_key) and not _is_it_item({"category": str(item_meta.get("category") or ""), "clean_title": title}):
        rarity_fn = getattr(price_db, "get_price_rarity", None)
        if callable(rarity_fn):
            r_info = rarity_fn(opt_key, str(item_meta.get("shipping_type") or "wow_free"), cur_p, now=cur_dt) or {}
            dt_rarity_label = str(r_info.get("rarity_label") or "")
    flyer_item = {
        "deal_id": str(item_meta.get("deal_id") or f"direct_{cur_dt.strftime('%Y%m%d')}_{opt_key}"),
        "product_id": prod_id,
        "item_id": str(item_meta.get("item_id") or "").strip(),
        "option_key": opt_key,
        "source": src_name,
        "track": "B",
        "category": str(item_meta.get("category") or classify_deal_category(title, "", str(item_meta.get("coupang_category") or ""))),
        "broad_field": broad_field,
        "coupang_category": str(item_meta.get("coupang_category") or ""),
        "comparison_label": comp_label_eff,
        "observed_days": ext_days_meta if used_ext_baseline else distinct_days,
        "sample_count": obs_count,
        "baseline_price": base_p,
        "observed_at": int(item_meta.get("observed_at") or cur_dt.timestamp()),
        "evidence_badge": ev_badge,
        "evidence_note": ev_note,
        "is_30d_low": is_30d_low,
        "observed_low_label": obs_lbl,
        "rarity_label": dt_rarity_label,
        "clean_title": title,
        "short_title": shorten_card_title(title),
        "orig_price": base_p,
        "sale_price": cur_p,
        "discount_rate": drop_pct,
        "unit_info": unit_info,
        "votes": 0,
        "comments": 0,
        "reaction_text": "",
        "shipping_fee": 0,
        "shipping_type": str(item_meta.get("shipping_type") or ""),
        "shipping_condition": str(item_meta.get("shipping_condition") or ""),
        "shipping_label": ship_lbl,
        "chip": build_card_chip(title, base_p, cur_p, unit_info, shipping_label=ship_lbl),
        "deeplink": final_url,
        "img_url": item_meta.get("img_url"),
        "queued_at": int(cur_dt.timestamp()),
        "collection_run": _COLLECTION_RUN_ID,
        "is_recognized_brand": _is_recognized_retail_brand(title),
        "review_count": int(drop_info.get("review_count", 0) or ext_rev_meta or 0),
        "rating_value": float(drop_info.get("rating_value", 0.0) or ext_rating_meta or 0.0),
    }
    if is_gb_curated:
        flyer_item["is_goldbox_curated"] = True
    if src_name == "goldbox_auto":
        flyer_item["ends_today"] = True
        flyer_item["deal_end_at"] = f"{cur_dt.strftime('%Y-%m-%d')}T23:59:59+09:00"
    if src_name == "direct_tracker" and _ext_chart_cache.get("coupang_url"):
        flyer_item["direct_chart_checked"] = True
    chart_pts = _collect_item_price_history_points(
        price_db,
        opt_key,
        item_meta.get("shipping_type"),
        cur_p,
        chart_points=drop_info.get("price_history_points") or item_meta.get("price_history_points"),
        now_dt=cur_dt,
    )
    if chart_pts:
        flyer_item["price_history_points"] = chart_pts
    range_sum = drop_info.get("price_range_summary") or item_meta.get("price_range_summary")
    if isinstance(range_sum, dict) and range_sum:
        flyer_item["price_range_summary"] = dict(range_sum)
    if drop_info.get("it_market"):
        flyer_item["it_market"] = drop_info["it_market"]
        flyer_item["is_30d_low"] = drop_info["is_30d_low"]
    q_reject = _prepare_quality(flyer_item, price_db, cur_dt)
    if q_reject:
        return _reject(f"dt_quality_{q_reject}")
    if verified_out is not None:
        verified_out.update(flyer_item)
    _score_flyer_item(flyer_item)
    breaking = bool(drop_info.get("it_market") and _is_breaking_solo_eligible(flyer_item))
    if quota is not None and not is_quiet_hours() and (breaking or _is_high_discount_solo_candidate_precheck(flyer_item, quota=quota)):
        _ensure_batch_price_history_points([flyer_item], price_db=price_db)
        if breaking or _is_high_discount_solo_eligible(flyer_item, quota=quota):
            solo_status = _send_verified_solo_flyer(
                flyer_item,
                solo_mode="breaking_solo" if breaking else "high_discount_solo",
                source_name=src_name,
                deal_id=str(flyer_item["deal_id"]),
                product_id=prod_id,
                option_key=opt_key,
                total_price=cur_p,
                sale_price=cur_p,
                track="B",
                seen=seen,
                price_db=price_db,
                quota=quota,
                drop_key=drop_key,
            )
            if solo_status == "cap_exceeded":
                return _reject("dt_daily_cap")
            if solo_status == "duplicate":
                return _reject("dt_solo_duplicate")
            if solo_status == "gate_blocked":
                return _reject("pre_publish_gate")
            if solo_status == "sent":
                return True
    flyer_queue.append(flyer_item)
    _log_small_deal(src_name, flyer_item["deal_id"], cur_p, "발송대기")
    _reserve_publication_lookups(flyer_queue)
    save_flyer_queue(flyer_queue)
    _enqueue_immediate_category_dm(flyer_item)
    seen.add(drop_key)
    save_seen(seen)
    logger.info(
        f"📥 [{src_name}/자체발굴] 전단지 큐 적재 ({len(flyer_queue)}/{FLYER_BATCH_SIZE}): "
        f"{title} ({base_p:,}원→{cur_p:,}원, {drop_pct}%↓, 분야={broad_field})"
    )
    return True


def _seed_chart_baseline_if_empty(
    price_db: Optional[PriceHistoryDB],
    opt_key: str,
    prod_id: str,
    obs_ship_type: str,
    category: str,
    unit_metrics: Dict[str, Any],
    unit_bucket: str,
    chart_detail: Dict[str, Any],
    cur_dt: datetime,
) -> None:
    """로우차트 3주 평균·최저가가 확인된 신규 상품을 로컬 DB에 기준선으로 함께 시딩(1~3일 전 기준)."""
    if price_db is None or not is_comparable_option_key(opt_key):
        return
    avg_p = int(chart_detail.get("comparison_price") or 0)
    min_p = int(chart_detail.get("observed_min") or 0)
    if avg_p < 1000:
        return
    prior = price_db.get_prior_price_stats(opt_key, obs_ship_type, days=30, now=cur_dt)
    if prior and int(prior.get("distinct_days", 0) or 0) >= 3:
        return
    metric_type = str(unit_metrics.get("metric_type") or "")
    min_val = min_p if min_p >= 1000 else avg_p
    for d_ago, p_val in ((1, avg_p), (2, avg_p), (3, min_val)):
        obs_d = (cur_dt - timedelta(days=d_ago)).strftime("%Y-%m-%d")
        price_db.record_observation(
            option_key=opt_key,
            product_id=prod_id,
            total_price=p_val,
            sale_price=p_val,
            shipping_fee=0,
            orig_price=0,
            shipping_type=obs_ship_type,
            category=category,
            source="chart_seed",
            metric_type=metric_type,
            metric_value=None,
            unit_bucket=unit_bucket,
            obs_date=obs_d,
            now=cur_dt,
        )


def sync_price_baselines_from_d1(
    seen: Set[str],
    price_db: Optional[PriceHistoryDB],
    now_dt: Optional[datetime] = None,
) -> Dict[str, int]:
    """실행 시작 시 D1에 축적된 타 러너(GHA↔한국PC) 3주 기준선·단가 표본을 로컬 SQLite로 가져온다."""
    out = {"baselines_imported": 0, "unit_samples_imported": 0}
    if not ENABLE_PRICE_BASELINE_SYNC or price_db is None:
        return out
    cur_dt = now_dt or datetime.now(KST)
    slot_num = cur_dt.hour * 2 + (cur_dt.minute // 30)
    slot_key = f"d1_psync_pull_{cur_dt.strftime('%Y%m%d')}_s{slot_num}"
    if "--force-price-sync" not in sys.argv and slot_key in seen:
        return out
    payload = fetch_price_sync_state()
    if not isinstance(payload, dict):
        return out
    out = price_db.import_sync_payload(payload, now=cur_dt)
    seen.add(slot_key)
    save_seen(seen)
    if out["baselines_imported"] or out["unit_samples_imported"]:
        logger.info(
            "🔄 [D1 시세동기화 수신] 기준선=%d건 · 단가표본=%d건",
            out["baselines_imported"],
            out["unit_samples_imported"],
        )
    return out


def sync_price_baselines_to_d1(
    seen: Set[str],
    price_db: Optional[PriceHistoryDB],
    now_dt: Optional[datetime] = None,
) -> Dict[str, int]:
    """실행 마무리 시 로컬 DB의 3주 기준선·단가 표본을 D1에 공유한다."""
    out = {"baselines": 0, "unit_samples": 0, "pushed": 0}
    if not ENABLE_PRICE_BASELINE_SYNC or price_db is None:
        return out
    cur_dt = now_dt or datetime.now(KST)
    slot_num = cur_dt.hour * 2 + (cur_dt.minute // 30)
    slot_key = f"d1_psync_push_{cur_dt.strftime('%Y%m%d')}_s{slot_num}"
    if "--force-price-sync" not in sys.argv and slot_key in seen:
        return out
    exported = price_db.export_sync_payload(now=cur_dt)
    baselines = exported.get("baselines") or {}
    unit_samples = exported.get("unit_samples") or {}
    out["baselines"] = len(baselines)
    out["unit_samples"] = len(unit_samples)
    if not baselines and not unit_samples:
        return out
    if push_price_sync_state(baselines, unit_samples):
        out["pushed"] = 1
        seen.add(slot_key)
        save_seen(seen)
        logger.info(
            "☁️ [D1 시세동기화 송신] 기준선=%d건 · 단가표본=%d건",
            out["baselines"],
            out["unit_samples"],
        )
    return out


def sync_user_watch_alerts_to_watchlist(
    price_db: Optional[PriceHistoryDB],
    alerts_cache: Optional[List[Dict[str, Any]]],
    now_dt: Optional[datetime] = None,
) -> Dict[str, int]:
    """유저가 직접 알림 등록한 opt:/pid: 상품을 priority=10으로 최우선 추적 편입한다(검색 API 추가 소모 0)."""
    out = {"promoted": 0, "enrolled": 0}
    if not ENABLE_USER_WATCH_PRIORITY_SYNC or price_db is None or not alerts_cache:
        return out
    cur_dt = now_dt or datetime.now(KST)
    missing: List[Tuple[str, str]] = []
    seen_targets: Set[Tuple[str, str]] = set()
    for al in alerts_cache:
        if not isinstance(al, dict) or int(al.get("paused", 0) or 0) == 1:
            continue
        kw_norm = str(al.get("keyword_norm") or "").strip().lower()
        opt_target = ""
        pid_target = ""
        if kw_norm.startswith("opt:"):
            opt_target = kw_norm[4:].strip()
            m_p = re.match(r"^pid:(\d+)", opt_target)
            if m_p:
                pid_target = m_p.group(1)
        elif kw_norm.startswith("pid:"):
            m_p = re.match(r"^pid:(\d+)", kw_norm)
            if m_p:
                pid_target = m_p.group(1)
        else:
            continue

        promoted = price_db.promote_tracked_priority(
            option_key=opt_target,
            product_id=pid_target,
            priority=10,
            ttl_days=30,
            now=cur_dt,
        )
        if promoted > 0:
            out["promoted"] += promoted
            continue
        if pid_target:
            key_pair = (opt_target, pid_target)
            if key_pair not in seen_targets:
                seen_targets.add(key_pair)
                missing.append(key_pair)

    if missing:
        links_map = lookup_link_sources_by_product_ids([p for _, p in missing]) or {}
        if isinstance(links_map, dict):
            for opt_t, pid_t in missing:
                info = links_map.get(pid_t)
                if not isinstance(info, dict):
                    continue
                title = str(info.get("title") or "").strip()
                if not title:
                    continue
                target_opt = opt_t or str(info.get("option_key") or "").strip()
                if not is_comparable_option_key(target_opt):
                    target_opt = build_option_key(product_id=pid_t, title=title)
                if not is_comparable_option_key(target_opt):
                    continue
                q = _build_watchlist_search_query(title)
                if not q:
                    continue
                sale_p = int(info.get("sale_price", 0) or 0)
                if price_db.upsert_tracked_item(
                    target_opt,
                    pid_t,
                    title,
                    q,
                    category=classify_deal_category(title, ""),
                    shipping_type="wow_free",
                    source="user_watch",
                    priority=10,
                    last_price=sale_p,
                    ttl_days=30,
                    max_items=DIRECT_TRACKER_WATCHLIST_MAX,
                    now=cur_dt,
                ):
                    out["enrolled"] += 1
    return out


def _should_run_kr_goldbox_early(now_dt: Optional[datetime] = None) -> bool:
    """한국 PC 스케줄러가 매일 07:00~07:39 KST에 골드박스를 선점 수집해야 하는지 판정한다."""
    if not ENABLE_GOLDBOX_AUTONOMOUS:
        return False
    if "--force-goldbox-auto" in sys.argv:
        return True
    cur_dt = now_dt or datetime.now(KST)
    if cur_dt.tzinfo is None:
        cur_dt = cur_dt.replace(tzinfo=KST)
    else:
        cur_dt = cur_dt.astimezone(KST)
    return cur_dt.hour == 7 and cur_dt.minute < 40


_GOLDBOX_TRAVEL_TICKET_RE = re.compile(
    r"투어패스|입장권|이용권|숙박권|더블룸|트윈룸|스위트\s*룸|콘도형|리조트|워터파크|조식\s*\d+인|스테이\s*\("
)


def _is_goldbox_travel_or_ticket(row: Dict[str, Any], clean_title: str) -> bool:
    """골드박스에 섞이는 여행·숙박·티켓 상품을 차트 조회 전에 제외한다."""
    prod_id = str((row or {}).get("productId") or "").strip()
    if prod_id.isdigit() and len(prod_id) >= 13 and prod_id.startswith("100000"):
        return True
    cat_name = str((row or {}).get("categoryName") or "")
    if any(tok in cat_name for tok in ("여행", "티켓", "숙박", "쿠폰")):
        return True
    return bool(_GOLDBOX_TRAVEL_TICKET_RE.search(str(clean_title or "")))


def run_goldbox_autonomous_scan(
    seen: Set[str],
    price_db: Optional[PriceHistoryDB],
    flyer_queue: Optional[List[Dict[str, Any]]],
    *,
    alerts_cache: Optional[List[Dict[str, Any]]] = None,
    notified_deal_ids: Optional[Set[str]] = None,
    funnel_by_source: Optional[Dict[str, Dict[str, Any]]] = None,
    now_dt: Optional[datetime] = None,
    baseline_lookup=None,
    quota: Optional[Dict[str, Any]] = None,
) -> Dict[str, int]:
    """클라우드 24시간(GitHub Actions) 자체 골드박스 스캐너: 07시 갱신 골드박스를 로컬 시세 + 3주/30일 평균으로 선제 검증·발행."""
    summary = {"found": 0, "new": 0, "price_ok": 0, "passed": 0, "queued": 0, "alerts_sent": 0}
    if not ENABLE_GOLDBOX_AUTONOMOUS or price_db is None or flyer_queue is None:
        return summary

    cur_dt = now_dt or datetime.now(KST)
    if is_quiet_hours(cur_dt) and "--force-goldbox-auto" not in sys.argv:
        return summary
    if cur_dt.hour < 7 and "--force-goldbox-auto" not in sys.argv:
        return summary

    slot_key = f"goldbox_auto_{cur_dt.strftime('%Y%m%d')}_s{cur_dt.hour // 2}"
    if "--force-goldbox-auto" not in sys.argv and slot_key in seen:
        return summary

    try:
        res = coupang_api.get_goldbox_products(sub_id=None)
        if not isinstance(res, dict) or str(res.get("rCode", "0")) != "0":
            raise ValueError(f"골드박스 API 응답 오류: {res}")
        rows = res.get("data") or []
        if not isinstance(rows, list):
            raise ValueError("골드박스 목록 형식 오류")
    except Exception as e:
        logger.warning(f"⏳ [골드박스 자체스캔] 조회 실패: {e}")
        if funnel_by_source is not None:
            funnel_by_source["goldbox_auto"] = {
                "found": 0, "new": 0, "price_ok": 0, "passed": 0, "blocked": 0,
                "reasons": {"list_error": 1},
            }
        return summary

    lookup_fn = baseline_lookup or deal_discovery.lookup_api_verified_chart_baseline
    reasons: Dict[str, int] = {}
    verified_candidates = 0
    curated_queued_this_run = 0

    if len(rows) > 10:
        gb_offset = ((cur_dt.hour // 2) * 10) % len(rows)
        rows = list(rows[gb_offset:]) + list(rows[:gb_offset])

    for row in rows:
        if not isinstance(row, dict):
            continue
        prod_id = str(row.get("productId") or "").strip()
        p_url = str(row.get("productUrl") or "").strip()
        p_price = int(round(float(row.get("productPrice", 0) or 0)))
        is_rocket = row.get("isRocket") is True
        is_free_ship = row.get("isFreeShipping") is True
        if not prod_id or p_price < 1000 or not (is_rocket or is_free_ship):
            continue
        raw_name = str(row.get("productName") or "").strip()
        clean_title = clean_display_title(raw_name) or raw_name
        if not clean_title:
            continue
        if _is_goldbox_travel_or_ticket(row, clean_title):
            reasons["travel_ticket_excluded"] = reasons.get("travel_ticket_excluded", 0) + 1
            continue
        if _is_excluded_autonomous_title(clean_title):
            continue

        opt_key = build_option_key(product_id=prod_id, url=p_url, title=clean_title)
        if not is_comparable_option_key(opt_key):
            continue

        summary["found"] += 1
        obs_ship_type, ship_lbl, ship_cond = _resolve_api_row_shipping(row, p_price, clean_title)
        coupang_cat = str(row.get("categoryName") or "").strip()
        category = classify_deal_category(clean_title, "", coupang_cat)
        broad_field = classify_broad_field(clean_title, coupang_cat)
        unit_metrics = compute_effective_unit_metrics(clean_title, p_price)
        unit_info = str(unit_metrics.get("display_unit") or "")
        metric_type = str(unit_metrics.get("metric_type") or "")
        unit_bucket = classify_unit_bucket(clean_title, metric_type)

        is_it = category == "it" or broad_field == "it"
        if is_it and _extract_affsdp_ids(p_url)[0] != prod_id:
            reasons["it_option"] = reasons.get("it_option", 0) + 1
            continue
        drop_info = _evaluate_direct_price_drop(
            price_db, opt_key, obs_ship_type, p_price, "it" if is_it else category,
            now_dt=cur_dt, item_id=_extract_affsdp_ids(p_url)[1], reasons=reasons,
        )
        if drop_info and drop_info.get("tier") != "verified_5d":
            drop_info = None

        price_db.record_observation(
            option_key=opt_key,
            product_id=prod_id,
            total_price=p_price,
            sale_price=p_price,
            shipping_fee=0,
            orig_price=0,
            shipping_type=obs_ship_type,
            category=category,
            source="goldbox_auto",
            metric_type=metric_type,
            metric_value=unit_metrics.get("metric_value"),
            unit_bucket=unit_bucket,
            now=cur_dt,
        )

        if is_product_recently_seen(prod_id, seen):
            continue
        summary["new"] += 1
        if any(str(q.get("product_id") or "") == prod_id for q in flyer_queue):
            continue

        chart_avg_seen = 0
        chart_rev_seen = 0
        chart_rating_seen = 0.0
        chart_skip_curated = False
        if drop_info is None and verified_candidates < 30:
            pid_q, iid_q, vid_q = _extract_affsdp_ids(p_url)
            if pid_q and iid_q:
                verified_candidates += 1
                try:
                    if baseline_lookup is None:
                        chart = lookup_fn(
                            pid_q, iid_q, vid_q, p_price, _fetch_discovery_page,
                            now=cur_dt, near_low_pct=GOLDBOX_NEAR_LOW_PCT,
                            **_oracle_skip_flags(price_db),
                        )
                    else:
                        chart = lookup_fn(pid_q, iid_q, vid_q, p_price, _fetch_discovery_page, now=cur_dt)
                except Exception:
                    chart = {"skip_reason": "chart_error"}
                if baseline_lookup is None and not chart.get("coupang_url"):
                    local_fn = _local_comparison_baseline_lookup(price_db)
                    local_hit = local_fn(pid_q, iid_q, vid_q, p_price, cur_dt) if local_fn else None
                    if isinstance(local_hit, dict) and int(local_hit.get("comparison_price") or 0) > p_price:
                        chart = {
                            **local_hit,
                            "coupang_url": f"https://www.coupang.com/vp/products/{pid_q}?itemId={iid_q}" + (f"&vendorItemId={vid_q}" if vid_q else ""),
                        }
                if chart.get("coupang_url"):
                    enriched_raw = str(chart.get("extracted_title") or "").strip()
                    enriched_title = clean_display_title(enriched_raw) if enriched_raw else ""
                    if enriched_title and _is_excluded_autonomous_title(enriched_title):
                        continue
                    if enriched_title:
                        clean_title = enriched_title
                        category = classify_deal_category(clean_title, "")
                        broad_field = classify_broad_field(clean_title, coupang_cat)
                        unit_metrics = compute_effective_unit_metrics(clean_title, p_price)
                        unit_info = str(unit_metrics.get("display_unit") or "")
                        metric_type = str(unit_metrics.get("metric_type") or "")
                        unit_bucket = classify_unit_bucket(clean_title, metric_type)
                        price_db.record_observation(
                            option_key=opt_key,
                            product_id=prod_id,
                            total_price=p_price,
                            sale_price=p_price,
                            shipping_fee=0,
                            orig_price=0,
                            shipping_type=obs_ship_type,
                            category=category,
                            source="goldbox_auto",
                            metric_type=metric_type,
                            metric_value=unit_metrics.get("metric_value"),
                            unit_bucket=unit_bucket,
                            now=cur_dt,
                        )
                    avg_p = int(chart.get("comparison_price") or 0)
                    min_p = int(chart.get("observed_min") or 0)
                    rev_cnt = int(chart.get("review_count") or 0)
                    rating_v = float(chart.get("rating_value") or 0.0)
                    chart_avg_seen = avg_p
                    chart_rev_seen = rev_cnt
                    chart_rating_seen = rating_v
                    baseline_src = str(chart.get("baseline_source") or "").strip().lower()
                    obs_days = int(chart.get("observed_days") or (21 if baseline_src == "lowchart" else 0))
                    comp_label = (
                        format_observed_median_label(obs_days, chart.get("sample_count"))
                        if baseline_src == "local_db"
                        else _resolve_ext_avg_label(str(chart.get("comparison_label") or ""), baseline_src, obs_days)
                    )
                    save_w = avg_p - p_price
                    disc_p = (save_w * 100 // avg_p) if avg_p > p_price else 0
                    if is_it:
                        it_r, it_s = it_market.minimums(avg_p)
                        tier_ok = save_w >= it_s and disc_p >= it_r
                    else:
                        tier_rate, tier_save = _non_it_discount_minimums(p_price, category)
                        tier_ok = (disc_p >= tier_rate and save_w >= tier_save) or _is_high_ticket_discount(avg_p, save_w, disc_p)
                    near_low_cap = max(GOLDBOX_NEAR_LOW_PCT, 112) if (category in ("food", "living") and disc_p >= 30) else GOLDBOX_NEAR_LOW_PCT
                    near_low = min_p < 1000 or p_price * 100 <= min_p * near_low_cap
                    if avg_p >= 1000 and baseline_src != "local_db":
                        _seed_chart_baseline_if_empty(
                            price_db, opt_key, prod_id, obs_ship_type, category,
                            unit_metrics, unit_bucket, chart, cur_dt,
                        )
                    local_db_sanity_ok = False
                    if baseline_src == "local_db" and obs_days >= 3:
                        if ENABLE_ENURI_MARKET:
                            try:
                                em = enuri_market.query_enuri_market(clean_title, p_price)
                            except Exception:
                                em = {}
                            if em.get("is_fake_discount"):
                                reasons["enuri_fake_discount"] = reasons.get("enuri_fake_discount", 0) + 1
                                continue
                            en_min = int(em.get("enuri_min_price") or 0)
                            if int(em.get("matched_count") or 0) >= 2 and en_min > 0 and p_price >= en_min:
                                reasons["enuri_not_cheapest"] = reasons.get("enuri_not_cheapest", 0) + 1
                                continue
                        local_db_sanity_ok = True
                    dealbago_fallback_trust = (
                        baseline_src == "dealbago" and obs_days >= 10 and rev_cnt == 0 and rating_v == 0.0
                    )
                    if not (local_db_sanity_ok or dealbago_fallback_trust or (rev_cnt >= 50 and rating_v >= 4.3)):
                        reasons["low_review_trust"] = reasons.get("low_review_trust", 0) + 1
                        chart_skip_curated = True
                    elif tier_ok and near_low:
                        is_nl = bool(min_p >= 1000 and p_price <= min_p)
                        drop_info = {
                            "tier": "verified_5d",
                            "source_override": "goldbox_auto",
                            "comparison_label": comp_label,
                            "base_price": avg_p,
                            "min_price": min_p or p_price,
                            "is_new_low": is_nl,
                            "save_won": save_w,
                            "drop_pct": disc_p,
                            "distinct_days": obs_days,
                            "obs_count": obs_days,
                            "evidence_badge": f"골드박스 {comp_label.replace(' ', '')} {disc_p}%↓" if comp_label else "",
                            "evidence_note": f"{comp_label} {avg_p:,}원 대비 {disc_p}%↓" if comp_label else "",
                            "observed_low_label": f"쿠팡 골드박스 · {comp_label} {avg_p:,}원보다 {disc_p}% 저렴" if comp_label else "",
                            "price_history_points": list(chart.get("price_history_points") or []),
                            "price_range_summary": dict(chart.get("price_range_summary") or {}),
                            "review_count": rev_cnt,
                            "rating_value": rating_v,
                        }
                    else:
                        reasons["low_discount"] = reasons.get("low_discount", 0) + 1
                else:
                    sk = str(chart.get("skip_reason") or "no_baseline_yet")
                    reasons[sk] = reasons.get(sk, 0) + 1
                    if sk in ("low_review_trust", "price_manipulation_spike", "enuri_fake_discount", "enuri_not_cheapest", "stale_quote"):
                        chart_skip_curated = True

        if not drop_info and not chart_skip_curated:
            # 쿠팡 공식 골드박스 큐레이션 개방: 가짜/바가지 방지 가드 통과 시 무할인율 정직 표기로 송출
            gb_used_today = int((quota or {}).get("goldbox_sent", 0) or 0) + curated_queued_this_run
            if (
                gb_used_today < DAILY_MAX_GOLDBOX_CURATED_DEALS
                and p_price >= 2000
                and (is_rocket or (is_free_ship and _is_recognized_retail_brand(clean_title)))
            ):
                curated_ok = True
                if chart_avg_seen >= 1000 and p_price >= int(chart_avg_seen * 0.98):
                    curated_ok = False
                    reasons["goldbox_not_cheaper_than_chart"] = reasons.get("goldbox_not_cheaper_than_chart", 0) + 1
                if curated_ok:
                    own_prior_gb = price_db.get_prior_price_stats(
                        opt_key,
                        shipping_type=("free", "wow_free"),
                        days=30,
                        now=cur_dt,
                    )
                    if (
                        own_prior_gb
                        and int(own_prior_gb.get("distinct_days") or 0) >= 3
                        and int(own_prior_gb.get("median_price") or 0) >= 1000
                        and p_price > int(int(own_prior_gb["median_price"]) * 1.02)
                    ):
                        curated_ok = False
                        reasons["goldbox_above_local_median"] = reasons.get("goldbox_above_local_median", 0) + 1
                is_known_gb = _is_recognized_retail_brand(clean_title)
                if curated_ok:
                    if is_it:
                        trust_ok = is_known_gb
                    else:
                        trust_ok = (category in ("food", "living")) or is_known_gb or (chart_rev_seen >= 50 and chart_rating_seen >= 4.3)
                    if not trust_ok:
                        curated_ok = False
                        reasons["goldbox_curated_low_trust"] = reasons.get("goldbox_curated_low_trust", 0) + 1
                if curated_ok and (ENABLE_ENURI_MARKET or is_it):
                    try:
                        em_gb = enuri_market.query_enuri_market(clean_title, p_price)
                    except Exception:
                        em_gb = {}
                    if em_gb.get("is_fake_discount"):
                        curated_ok = False
                        reasons["enuri_fake_discount"] = reasons.get("enuri_fake_discount", 0) + 1
                    else:
                        en_min_gb = int(em_gb.get("enuri_min_price") or 0)
                        en_cnt_gb = int(em_gb.get("matched_count") or 0)
                        if en_cnt_gb >= 2 and en_min_gb > 0 and p_price > int(en_min_gb * 1.05):
                            curated_ok = False
                            reasons["enuri_not_cheapest"] = reasons.get("enuri_not_cheapest", 0) + 1
                        elif is_it and en_cnt_gb == 0:
                            curated_ok = False
                            reasons["goldbox_it_unverified"] = reasons.get("goldbox_it_unverified", 0) + 1
                if curated_ok:
                    drop_info = {
                        "tier": "goldbox_curated",
                        "source_override": "goldbox_auto",
                        "comparison_label": "",
                        "base_price": 0,
                        "min_price": p_price,
                        "is_new_low": False,
                        "save_won": 0,
                        "drop_pct": 0,
                        "distinct_days": 0,
                        "obs_count": 0,
                        "evidence_badge": "쿠팡 오늘의 골드박스",
                        "evidence_note": "쿠팡 공식 골드박스 일일 특가",
                        "observed_low_label": "",
                        "review_count": chart_rev_seen,
                        "rating_value": chart_rating_seen,
                    }
        if not drop_info:
            continue

        summary["price_ok"] += 1
        pid_q, iid_q, vid_q = _extract_affsdp_ids(p_url)
        is_curated_gb = drop_info.get("tier") == "goldbox_curated"
        if is_it and not is_curated_gb and not drop_info.get("it_market"):
            drop_info = _verify_it_drop(price_db, opt_key, iid_q, obs_ship_type, p_price,
                                        cur_dt, drop_info, reasons)
            if not drop_info or drop_info["tier"] != "verified_5d":
                continue
        summary["passed"] += 1
        final_url = _shorten_official_coupang_link(p_url, pid_q, iid_q, vid_q)
        item_meta = {
            "deal_id": f"gbauto_{cur_dt.strftime('%Y%m%d')}_{opt_key}",
            "product_id": prod_id,
            "option_key": opt_key,
            "source": "goldbox_auto",
            "item_id": iid_q,
            "category": category,
            "broad_field": broad_field,
            "coupang_category": coupang_cat,
            "clean_title": clean_title,
            "orig_price": int(drop_info.get("base_price") or 0),
            "sale_price": p_price,
            "discount_rate": int(drop_info.get("drop_pct") or 0),
            "unit_info": unit_info,
            "shipping_fee": 0,
            "shipping_type": obs_ship_type,
            "shipping_condition": ship_cond,
            "shipping_label": ship_lbl,
            "deeplink": final_url,
            "img_url": row.get("productImage"),
        }
        if alerts_cache:
            summary["alerts_sent"] += notify_keyword_subscribers(
                item_meta, alerts=alerts_cache, notified_deal_ids=notified_deal_ids,
                price_db=price_db,
            )
        if _enqueue_verified_direct_drop(
            item_meta, drop_info, seen, flyer_queue, now_dt=cur_dt, source_override="goldbox_auto", price_db=price_db, quota=quota,
        ):
            summary["queued"] += 1
            if is_curated_gb:
                curated_queued_this_run += 1

    seen.add(slot_key)
    save_seen(seen)
    if funnel_by_source is not None:
        funnel_by_source["goldbox_auto"] = {
            "found": summary["found"],
            "new": summary["new"],
            "price_ok": summary["price_ok"],
            "passed": summary["passed"],
            "blocked": 0,
            "reasons": reasons,
        }
    logger.info(
        f"🌟 [골드박스 자체스캔] 슬롯={slot_key} · 발견={summary['found']} · 신규={summary['new']} · 통과={summary['passed']} · 큐적재={summary['queued']}"
    )
    return summary


def run_rank_surge_cold_start_verify(
    seen: Set[str],
    price_db: Optional[PriceHistoryDB],
    flyer_queue: Optional[List[Dict[str, Any]]],
    *,
    alerts_cache: Optional[List[Dict[str, Any]]] = None,
    notified_deal_ids: Optional[Set[str]] = None,
    funnel_by_source: Optional[Dict[str, Dict[str, Any]]] = None,
    now_dt: Optional[datetime] = None,
    baseline_lookup=None,
    quota: Optional[Dict[str, Any]] = None,
) -> Dict[str, int]:
    """패턴 B (클라우드 24시간·GitHub Actions): 카테고리 베스트 신규 진입·순위 급상승(+25계단) 상품을 0일차 즉시 역검증·발행."""
    summary = {"found": 0, "new": 0, "price_ok": 0, "passed": 0, "queued": 0, "alerts_sent": 0}
    if not ENABLE_RANK_SURGE_VERIFY or price_db is None or flyer_queue is None:
        return summary

    cur_dt = now_dt or datetime.now(KST)
    if is_quiet_hours(cur_dt) and "--force-rank-surge" not in sys.argv:
        return summary

    slot_num = cur_dt.hour * 2 + (cur_dt.minute // 30)
    slot_key = f"rank_surge_{cur_dt.strftime('%Y%m%d')}_s{slot_num}"
    if "--force-rank-surge" not in sys.argv and slot_key in seen:
        return summary

    cids_all = CATEGORY_BEST_SHADOW_IDS
    if not cids_all:
        return summary
    if len(cids_all) <= 2:
        chosen_cids = list(cids_all)
    else:
        start_i = (slot_num * 2) % len(cids_all)
        chosen_cids = [cids_all[start_i], cids_all[(start_i + 1) % len(cids_all)]]

    lookup_fn = baseline_lookup or deal_discovery.lookup_api_verified_chart_baseline
    surge_cands: List[Dict[str, Any]] = []
    reasons: Dict[str, int] = {}

    for cid in chosen_cids:
        try:
            res = coupang_api.get_best_category_products(cid, limit=60, sub_id=None)
            if not isinstance(res, dict) or str(res.get("rCode", "0")) != "0" or not isinstance(res.get("data"), list):
                continue
        except Exception:
            reasons["category_api_error"] = reasons.get("category_api_error", 0) + 1
            continue

        for rank_idx, row in enumerate(res["data"], start=1):
            if not isinstance(row, dict):
                continue
            prod_id = str(row.get("productId") or "").strip()
            p_url = str(row.get("productUrl") or "").strip()
            p_price = int(round(float(row.get("productPrice", 0) or 0)))
            is_rocket = row.get("isRocket") is True
            is_free_ship = row.get("isFreeShipping") is True
            if not prod_id or p_price < 1000 or not (is_rocket or is_free_ship):
                continue
            raw_name = str(row.get("productName") or "").strip()
            clean_title = clean_display_title(raw_name) or raw_name
            if not clean_title:
                continue
            if _is_excluded_autonomous_title(clean_title):
                continue
            opt_key = build_option_key(product_id=prod_id, url=p_url, title=clean_title)
            if not is_comparable_option_key(opt_key):
                continue

            cur_rank = int(row.get("rank") or rank_idx)
            rank_info = price_db.record_and_detect_rank_surge(cid, opt_key, prod_id, cur_rank, p_price, now=cur_dt)
            if cur_rank > 45:
                continue
            is_surge = bool(rank_info["has_category_history"]) and (rank_info["is_new_entry"] or rank_info["rank_delta"] >= 25)
            if not is_surge:
                continue
            if is_product_recently_seen(prod_id, seen):
                continue
            if any(str(q.get("product_id") or "") == prod_id for q in flyer_queue):
                continue
            obs_ship_type, ship_lbl, ship_cond = _resolve_api_row_shipping(row, p_price, clean_title)
            prior = price_db.get_prior_price_stats(opt_key, obs_ship_type, days=30, now=cur_dt)
            if prior and int(prior.get("distinct_days", 0) or 0) >= DIRECT_TRACKER_VERIFY_MIN_DAYS:
                # 3일 이상 이력이 있으면 GHA 패턴 A가 이미 처리
                continue
            surge_cands.append({
                "row": row,
                "prod_id": prod_id,
                "opt_key": opt_key,
                "p_url": p_url,
                "p_price": p_price,
                "ship_type": obs_ship_type,
                "ship_cond": ship_cond,
                "ship_lbl": ship_lbl,
                "clean_title": clean_title,
                "coupang_cat": str(row.get("categoryName") or row.get("keyword") or "").strip(),
                "rank": cur_rank,
                "rank_delta": int(rank_info["rank_delta"]),
            })

    summary["found"] = len(surge_cands)
    surge_cands.sort(key=lambda c: (-c["rank_delta"], c["rank"]))

    verified_attempts = 0
    for c in surge_cands:
        if verified_attempts >= 6:
            break
        pid_q, iid_q, vid_q = _extract_affsdp_ids(c["p_url"])
        if not (pid_q and iid_q):
            continue
        summary["new"] += 1
        verified_attempts += 1
        try:
            if baseline_lookup is None:
                chart = lookup_fn(
                    pid_q, iid_q, vid_q, c["p_price"], _fetch_discovery_page,
                    now=cur_dt, **_oracle_skip_flags(price_db),
                )
            else:
                chart = lookup_fn(pid_q, iid_q, vid_q, c["p_price"], _fetch_discovery_page, now=cur_dt)
        except Exception:
            chart = {"skip_reason": "chart_error"}
        if not chart.get("coupang_url"):
            sk = str(chart.get("skip_reason") or "no_baseline_yet")
            reasons[sk] = reasons.get(sk, 0) + 1
            continue

        enriched_raw = str(chart.get("extracted_title") or "").strip()
        enriched_title = clean_display_title(enriched_raw) if enriched_raw else ""
        if enriched_title and _is_excluded_autonomous_title(enriched_title):
            continue
        if enriched_title:
            c["clean_title"] = enriched_title

        summary["price_ok"] += 1
        avg_p = int(chart.get("comparison_price") or 0)
        min_p = int(chart.get("observed_min") or 0)
        rev_cnt = int(chart.get("review_count") or 0)
        rating_v = float(chart.get("rating_value") or 0.0)
        baseline_src = str(chart.get("baseline_source") or "").strip().lower()
        obs_days = int(chart.get("observed_days") or (21 if baseline_src == "lowchart" else 0))
        comp_label = _resolve_ext_avg_label(str(chart.get("comparison_label") or ""), baseline_src, obs_days)
        p_price = c["p_price"]
        save_w = avg_p - p_price
        disc_p = (save_w * 100 // avg_p) if avg_p > p_price else 0
        category = classify_deal_category(c["clean_title"], "")
        broad_field = classify_broad_field(c["clean_title"], c["coupang_cat"])
        if category == "it" or broad_field == "it":
            it_r, it_s = it_market.minimums(avg_p)
            tier_ok = save_w >= it_s and disc_p >= it_r
        else:
            tier_rate, tier_save = _non_it_discount_minimums(p_price, category)
            tier_ok = (disc_p >= tier_rate and save_w >= tier_save) or _is_high_ticket_discount(avg_p, save_w, disc_p)
        near_low = min_p < 1000 or p_price * 100 <= min_p * 103
        dealbago_fallback_trust = (
            baseline_src == "dealbago" and obs_days >= 10 and rev_cnt == 0 and rating_v == 0.0
        )
        trust_ok = dealbago_fallback_trust or (rev_cnt >= 100 and rating_v >= 4.4)
        unit_metrics = compute_effective_unit_metrics(c["clean_title"], p_price)
        unit_info = str(unit_metrics.get("display_unit") or "")
        metric_type = str(unit_metrics.get("metric_type") or "")
        unit_bucket = classify_unit_bucket(c["clean_title"], metric_type)
        if avg_p >= 1000:
            _seed_chart_baseline_if_empty(
                price_db, c["opt_key"], c["prod_id"], c["ship_type"], category,
                unit_metrics, unit_bucket, chart, cur_dt,
            )

        if not trust_ok:
            reasons["low_review_trust"] = reasons.get("low_review_trust", 0) + 1
            continue
        if not tier_ok or not near_low:
            reasons["low_discount"] = reasons.get("low_discount", 0) + 1
            continue

        price_db.record_observation(
            option_key=c["opt_key"],
            product_id=c["prod_id"],
            total_price=p_price,
            sale_price=p_price,
            shipping_fee=0,
            orig_price=0,
            shipping_type=c["ship_type"],
            category=category,
            source="rank_surge",
            metric_type=metric_type,
            metric_value=unit_metrics.get("metric_value"),
            unit_bucket=unit_bucket,
            now=cur_dt,
        )
        drop_info = {
            "tier": "verified_5d",
            "source_override": "rank_surge",
            "comparison_label": comp_label,
            "base_price": avg_p,
            "min_price": min_p or p_price,
            "is_new_low": bool(min_p >= 1000 and p_price <= min_p),
            "save_won": save_w,
            "drop_pct": disc_p,
            "distinct_days": obs_days,
            "obs_count": obs_days,
            "evidence_badge": f"베스트 급등 {comp_label.replace(' ', '')} {disc_p}%↓" if comp_label else "",
            "evidence_note": f"베스트 {c['rank']}위 급등 · {comp_label} {avg_p:,}원" if comp_label else f"베스트 {c['rank']}위 급등",
            "observed_low_label": f"카테고리 베스트 {c['rank']}위 · {comp_label} {avg_p:,}원보다 {disc_p}% 저렴" if comp_label else "",
            "price_history_points": list(chart.get("price_history_points") or []),
            "price_range_summary": dict(chart.get("price_range_summary") or {}),
            "review_count": rev_cnt,
            "rating_value": rating_v,
        }
        if category == "it" or broad_field == "it":
            if pid_q != c["prod_id"]:
                reasons["it_option"] = reasons.get("it_option", 0) + 1
                continue
            drop_info = _verify_it_drop(price_db, c["opt_key"], iid_q, c["ship_type"], p_price,
                                        cur_dt, drop_info, reasons)
            if not drop_info or drop_info["tier"] != "verified_5d":
                continue
            avg_p, disc_p = drop_info["base_price"], drop_info["drop_pct"]
        summary["passed"] += 1
        final_url = _shorten_official_coupang_link(c["p_url"], pid_q, iid_q, vid_q)
        item_meta = {
            "deal_id": f"rsurge_{cur_dt.strftime('%Y%m%d')}_{c['opt_key']}",
            "product_id": c["prod_id"],
            "option_key": c["opt_key"],
            "source": "rank_surge",
            "item_id": iid_q,
            "category": category,
            "broad_field": broad_field,
            "coupang_category": c["coupang_cat"],
            "clean_title": c["clean_title"],
            "orig_price": avg_p,
            "sale_price": p_price,
            "discount_rate": disc_p,
            "unit_info": unit_info,
            "shipping_fee": 0,
            "shipping_type": c["ship_type"],
            "shipping_condition": c["ship_cond"],
            "shipping_label": c["ship_lbl"],
            "deeplink": final_url,
            "img_url": c["row"].get("productImage"),
        }
        if alerts_cache:
            summary["alerts_sent"] += notify_keyword_subscribers(
                item_meta, alerts=alerts_cache, notified_deal_ids=notified_deal_ids,
                price_db=price_db,
            )
        if _enqueue_verified_direct_drop(
            item_meta, drop_info, seen, flyer_queue, now_dt=cur_dt, source_override="rank_surge", price_db=price_db, quota=quota,
        ):
            summary["queued"] += 1

    seen.add(slot_key)
    save_seen(seen)
    if funnel_by_source is not None:
        funnel_by_source["rank_surge"] = {
            "found": summary["found"],
            "new": summary["new"],
            "price_ok": summary["price_ok"],
            "passed": summary["passed"],
            "blocked": 0,
            "reasons": reasons,
        }
    logger.info(
        f"🚀 [랭킹급등 역검증] 슬롯={slot_key} · 급등후보={summary['found']} · 조회={summary['new']} · 통과={summary['passed']} · 큐적재={summary['queued']}"
    )
    return summary


def run_direct_coupang_price_tracker(
    seen: Set[str],
    price_db: Optional[PriceHistoryDB],
    *,
    alerts_cache: Optional[List[Dict[str, Any]]] = None,
    notified_deal_ids: Optional[Set[str]] = None,
    funnel_by_source: Optional[Dict[str, Dict[str, Any]]] = None,
    now_dt: Optional[datetime] = None,
    category_rows: Optional[List[Dict[str, Any]]] = None,
    flyer_queue: Optional[List[Dict[str, Any]]] = None,
    quota: Optional[Dict[str, Any]] = None,
) -> Dict[str, int]:
    """
    커뮤니티 미경유 쿠팡 가격 급락 직접 추적:
    1) 카테고리 베스트(category_rows) 동일 옵션 가격 기록 + 급락 검사
    2) 추적 목록(tracked_watchlist) 랭킹 밖 항목 회차당 소량 재조회 + 옵션 일치 급락 검사
    """
    summary = {
        "found": 0,
        "new": 0,
        "price_ok": 0,
        "passed": 0,
        "queued": 0,
        "alerts_sent": 0,
        "category_observed": 0,
        "recheck_attempts": 0,
        "recheck_matched": 0,
        "recheck_extra": 0,
        "recheck_missed": 0,
        "recheck_ineligible": 0,
        "recheck_errors": 0,
        "recheck_budget_skipped": 0,
    }
    if not ENABLE_DIRECT_PRICE_TRACKER or price_db is None:
        return summary

    cur_dt = now_dt or datetime.now(KST)
    if is_quiet_hours(cur_dt) and "--force-direct-tracker" not in sys.argv:
        return summary

    slot_key = f"direct_trk_{cur_dt.strftime('%Y%m%d')}_s{cur_dt.hour * 2 + cur_dt.minute // 30}"
    if "--force-direct-tracker" not in sys.argv and slot_key in seen:
        return summary

    # 구독자 opt:/pid: 알림 대상 상품은 priority=10 최우선 추적 편입
    sync_user_watch_alerts_to_watchlist(price_db, alerts_cache, now_dt=cur_dt)
    option_alerts = [
        a
        for a in (alerts_cache or [])
        if str(a.get("keyword_norm") or "").strip().lower().startswith("opt:") and int(a.get("paused", 0) or 0) != 1
    ]
    alert_opt_norms = {str(a["keyword_norm"]).strip().lower()[4:] for a in option_alerts}
    pid_watch_alerts = [
        a
        for a in (alerts_cache or [])
        if str(a.get("keyword_norm") or "").strip().lower().startswith("pid:")
        and int(a.get("paused", 0) or 0) != 1
        and int(a.get("max_price", 0) or 0) > 0
    ]
    alert_pid_set: Set[str] = set()
    for a in pid_watch_alerts:
        m_pid_w = re.match(r"^pid:(\d+)", str(a.get("keyword_norm") or "").strip().lower())
        if m_pid_w:
            alert_pid_set.add(m_pid_w.group(1))
    scoped_alerts = option_alerts + pid_watch_alerts

    seen_opt_keys: Set[str] = set()
    no_baseline_cnt = 0
    no_drop_cnt = 0
    direct_passed = 0
    unit_anom_found = 0
    unit_anom_passed = 0
    ext_verify_used = 0

    it_reasons: Dict[str, int] = {}
    unit_anom_reasons: Dict[str, int] = {}

    def _external_direct_chart_lookup(pid_e: str, iid_e: str, vid_e: str, price_e: int, dt_e: datetime) -> Dict[str, Any]:
        nonlocal ext_verify_used
        if ext_verify_used >= DIRECT_TRACKER_EXTERNAL_VERIFY_CAP_PER_RUN:
            return {}
        ext_verify_used += 1
        return deal_discovery.lookup_api_verified_chart_baseline(
            pid_e, iid_e, vid_e, price_e, _fetch_discovery_page, now=dt_e,
            **_oracle_skip_flags(price_db),
        )

    def _process_direct_row(row: Dict[str, Any], origin_tag: str, expected_opt_key: str = "") -> bool:
        nonlocal no_baseline_cnt, no_drop_cnt, direct_passed, unit_anom_found, unit_anom_passed
        prod_id = str(row.get("productId") or "").strip()
        p_url = str(row.get("productUrl") or "").strip()
        p_price = int(round(float(row.get("productPrice", 0) or 0)))
        is_rocket = row.get("isRocket") is True
        is_free_ship = row.get("isFreeShipping") is True
        if not prod_id or p_price < 1000 or not (is_rocket or is_free_ship):
            return False

        raw_name = str(row.get("productName") or "").strip()
        clean_title = clean_display_title(raw_name) or raw_name
        if not clean_title:
            return False
        opt_key = build_option_key(product_id=prod_id, url=p_url, title=clean_title)
        if not is_comparable_option_key(opt_key):
            return False
        if expected_opt_key and opt_key != expected_opt_key:
            return False
        if opt_key in seen_opt_keys:
            return False
        seen_opt_keys.add(opt_key)

        is_catbest = origin_tag == "catbest_shadow"
        summary["found"] += 1
        if not is_product_recently_seen(prod_id, seen):
            summary["new"] += 1

        obs_ship_type, ship_lbl, ship_cond = _resolve_api_row_shipping(row, p_price, clean_title)
        coupang_cat = str(row.get("categoryName") or "").strip()
        category = classify_deal_category(clean_title, "", coupang_cat)
        broad_field = str(row.get("_broad_field") or classify_broad_field(clean_title, coupang_cat))
        unit_metrics = compute_effective_unit_metrics(clean_title, p_price)
        unit_info = str(unit_metrics.get("display_unit") or "")
        metric_type = str(unit_metrics.get("metric_type") or "")
        unit_bucket = classify_unit_bucket(clean_title, metric_type)
        if unit_bucket:
            unit_anom_found += 1

        # 1) 오늘 기록 전 과거 대비 급락 판정 (패턴 A 시계열 + 패턴 D 안정 정가 돌파 -> 없으면 패턴 C 단가 이상치)
        is_it = category == "it" or broad_field == "it"
        if is_it and _extract_affsdp_ids(p_url)[0] != prod_id:
            it_reasons["it_option"] = it_reasons.get("it_option", 0) + 1
            return False
        drop_info = _evaluate_direct_price_drop(
            price_db,
            opt_key,
            obs_ship_type,
            p_price,
            "it" if is_it else category,
            now_dt=cur_dt,
            item_id=_extract_affsdp_ids(p_url)[1],
            reasons=it_reasons,
        )
        if drop_info is None and not is_it:
            drop_info = _evaluate_unit_price_anomaly(
                price_db,
                clean_title,
                p_price,
                unit_metrics,
                opt_key,
                now_dt=cur_dt,
                reasons=unit_anom_reasons,
            )

        # 2) 오늘 가격 관측 DB 저장 및 추적 목록 등록
        if not is_catbest:
            price_db.record_observation(
                option_key=opt_key,
                product_id=prod_id,
                total_price=p_price,
                sale_price=p_price,
                shipping_fee=0,
                orig_price=0,
                shipping_type=obs_ship_type,
                category=category,
                source="direct_tracker",
                metric_type=metric_type,
                metric_value=unit_metrics.get("metric_value"),
                unit_bucket=unit_bucket,
                now=cur_dt,
            )
        summary["price_ok"] += 1

        prio = (
            10
            if (opt_key.lower() in alert_opt_norms or prod_id in alert_pid_set)
            else (
                6
                if (1000 <= p_price < 10_000 and _is_recognized_retail_brand(clean_title))
                else (
                    5
                    if (ENABLE_COUPANG_PB_SCANNER and is_coupang_pb_product(clean_title))
                    else (4 if p_price >= 50_000 else (2 if category in ("food", "living") else 1))
                )
            )
        )
        if not is_catbest or opt_key.lower() in alert_opt_norms or prod_id in alert_pid_set:
            price_db.upsert_tracked_item(
                opt_key,
                prod_id,
                clean_title,
                _build_watchlist_search_query(clean_title),
                category=category,
                shipping_type=obs_ship_type,
                source=origin_tag,
                priority=prio,
                last_price=p_price,
                max_items=DIRECT_TRACKER_WATCHLIST_MAX,
                now=cur_dt,
            )

        # 3) 구독자 맞춤 알림 매칭 (급락 시 전체 알림, 평시는 정확 옵션 opt: 및 목표가 pid: 알림)
        price_db.touch_tracked_item(opt_key, now=cur_dt)
        drop_src = str((drop_info or {}).get("source_override") or "direct_tracker")
        pid_q, iid_q, vid_q = _extract_affsdp_ids(p_url)
        final_p_url = _shorten_official_coupang_link(p_url, pid_q, iid_q, vid_q) if drop_info else p_url
        item_meta = {
            "deal_id": f"direct_{cur_dt.strftime('%Y%m%d')}_{opt_key}",
            "product_id": prod_id,
            "option_key": opt_key,
            "source": drop_src,
            "item_id": iid_q,
            "category": category,
            "broad_field": broad_field,
            "coupang_category": coupang_cat,
            "clean_title": clean_title,
            "orig_price": int((drop_info or {}).get("base_price") or 0),
            "sale_price": p_price,
            "discount_rate": int((drop_info or {}).get("drop_pct") or 0),
            "unit_info": unit_info,
            "shipping_fee": 0,
            "shipping_type": obs_ship_type,
            "shipping_condition": ship_cond,
            "shipping_label": ship_lbl,
            "is_rocket": bool(is_rocket),
            "deeplink": final_p_url,
            "img_url": row.get("productImage"),
        }
        verified_item: Dict[str, Any] = {}
        if drop_info:
            summary["passed"] += 1
            if drop_src == "unit_anomaly":
                unit_anom_passed += 1
            else:
                direct_passed += 1
            if DIRECT_TRACKER_PUBLISH_MODE == "verified_public" and drop_info.get("tier") == "verified_5d" and flyer_queue is not None:
                if _enqueue_verified_direct_drop(
                    item_meta,
                    drop_info,
                    seen,
                    flyer_queue,
                    now_dt=cur_dt,
                    source_override=drop_src,
                    price_db=price_db,
                    quota=quota,
                    reject_reasons=it_reasons,
                    external_chart_lookup=_external_direct_chart_lookup,
                    verified_out=verified_item,
                ):
                    summary["queued"] += 1
            elif DIRECT_TRACKER_PUBLISH_MODE == "admin_review":
                _notify_direct_drop_review(item_meta, drop_info, seen, now_dt=cur_dt)
        else:
            if not is_catbest:
                prior = price_db.get_prior_price_stats(opt_key, obs_ship_type, days=30, now=cur_dt)
                if prior and int(prior.get("distinct_days", 0) or 0) >= 1:
                    no_drop_cnt += 1
                else:
                    no_baseline_cnt += 1
        # 일반 키워드도 공개 검증을 통과한 동일 기준가로만 알린다.
        # 개별 옵션·상품 알림은 검증 전에도 요청한 현재가만 제공한다.
        eligible_alerts = alerts_cache if verified_item else scoped_alerts
        if is_it and (not drop_info or drop_info["tier"] != "verified_5d"):
            eligible_alerts = []
        if eligible_alerts:
            summary["alerts_sent"] += notify_keyword_subscribers(
                verified_item or {**item_meta, "orig_price": 0, "discount_rate": 0},
                alerts=eligible_alerts,
                notified_deal_ids=notified_deal_ids,
                price_db=price_db,
            )
        return True

    # 같은 회차에 이미 관측한 카테고리 베스트도 동일한 급락 기준으로 판정한다.
    for row in category_rows or []:
        if _process_direct_row(row, "catbest_shadow"):
            summary["category_observed"] += 1

    # B) 추적 목록(tracked_watchlist) 랭킹 밖 재조회
    due_items = price_db.list_due_tracked_items(limit=DIRECT_TRACKER_WATCHLIST_MAX, min_recheck_hours=2, now=cur_dt)
    due_keys = {wl["option_key"] for wl in due_items}
    # 회차당 한 자리는 구독·주문 상품에 우선 배정하고 나머지는 오래 기다린 순으로 돌린다.
    # 검색 여력이 한 번뿐인 회차도 고려해 먼저 조회할 순서를 교대한다.
    priority_pick = next((wl for wl in due_items if int(wl.get("priority") or 0) >= 8), None)
    if priority_pick is not None and cur_dt.minute < 30:
        due_items = [priority_pick] + due_items
    elif priority_pick is not None:
        due_items.insert(1, priority_pick)
    searched_queries: Set[str] = set()
    for wl in due_items:
        if summary["recheck_attempts"] >= DIRECT_TRACKER_RECHECK_PER_SLOT:
            break
        q = str(wl.get("search_query") or "").strip()
        exp_opt = str(wl.get("option_key") or "").strip()
        if not q or not exp_opt or q in searched_queries or exp_opt in seen_opt_keys:
            continue
        if not _consume_search_api_budget("recheck"):
            summary["recheck_budget_skipped"] += 1
            break
        searched_queries.add(q)
        summary["recheck_attempts"] += 1
        try:
            s_res = _call_search_products(
                q,
                limit=10,
                sub_id=_resolve_sub_id("direct_tracker") or None,
                caller="recheck",
                purpose="direct_tracker",
            )
            if isinstance(s_res, dict) and (
                s_res.get("rMessage") == "search_budget_blocked"
                or s_res.get("_blocked_reason")
                or s_res.get("message") == "search_budget_exceeded"
            ):
                summary["recheck_attempts"] = max(0, summary["recheck_attempts"] - 1)
                summary["recheck_budget_skipped"] += 1
                break
            if not isinstance(s_res, dict) or str(s_res.get("rCode")) != "0":
                raise ValueError("검색 API 응답 오류")
            rows = s_res.get("data")
            if isinstance(rows, dict):
                rows = rows.get("productData")
            if not isinstance(rows, list):
                raise ValueError("검색 상품 목록 형식 오류")
            matched_row = None
            matched_expected_opt = exp_opt
            wl_pid = str(wl.get("product_id") or "").strip()
            wl_cfg = build_option_key(product_id=wl_pid, url="", title=str(wl.get("title") or "")) if wl_pid else ""
            fallback_row = None
            fallback_opt = ""
            extra_matches = {}
            for cand in rows:
                if not isinstance(cand, dict):
                    continue
                c_pid = str(cand.get("productId") or "").strip()
                c_url = str(cand.get("productUrl") or "").strip()
                c_name = clean_display_title(str(cand.get("productName") or "")) or str(cand.get("productName") or "")
                c_opt = build_option_key(product_id=c_pid, url=c_url, title=c_name)
                if c_opt == exp_opt:
                    matched_row = cand
                    matched_expected_opt = exp_opt
                    continue
                # 같은 검색 결과에 있던 다른 추적 상품도 정확한 판매 옵션일 때만 함께 관측한다.
                if c_opt in due_keys and c_opt not in seen_opt_keys and ":vid:" in c_opt:
                    link_pid, iid, vid = _extract_affsdp_ids(c_url)
                    if (c_url.startswith("https://link.coupang.com/re/AFFSDP?")
                            and link_pid == c_pid and iid and vid):
                        extra_matches.setdefault(c_opt, cand)
                if fallback_row is None and wl_pid and c_pid == wl_pid and ":cfg:" in wl_cfg:
                    c_cfg = build_option_key(product_id=c_pid, url="", title=c_name)
                    if c_cfg == wl_cfg and is_comparable_option_key(c_opt):
                        fallback_row = cand
                        fallback_opt = c_opt
            if matched_row is None and fallback_row is not None:
                matched_row = fallback_row
                matched_expected_opt = fallback_opt
            if matched_row is None:
                summary["recheck_missed"] += 1
                price_db.touch_tracked_item(exp_opt, now=cur_dt)
            elif _process_direct_row(matched_row, "watchlist_recheck", expected_opt_key=matched_expected_opt):
                summary["recheck_matched"] += 1
                if matched_expected_opt != exp_opt:
                    price_db.touch_tracked_item(exp_opt, now=cur_dt)
            else:
                summary["recheck_ineligible"] += 1
                price_db.touch_tracked_item(exp_opt, now=cur_dt)
            for extra_key, extra in extra_matches.items():
                if extra_key != matched_expected_opt and _process_direct_row(
                        extra, "watchlist_recheck", expected_opt_key=extra_key):
                    summary["recheck_extra"] += 1
        except Exception as e:
            summary["recheck_errors"] += 1
            logger.warning("⏳ [쿠팡직접추적] 재조회 실패 (%s)", type(e).__name__)
            price_db.touch_tracked_item(exp_opt, now=cur_dt)

    seen.add(slot_key)
    save_seen(seen)
    _reserve_recheck_lookups(0)

    if funnel_by_source is not None and (summary["found"] or summary["recheck_attempts"] or summary["recheck_budget_skipped"]):
        reasons = {
            **it_reasons,
            "no_baseline_yet": no_baseline_cnt,
            "no_drop": no_drop_cnt,
            "recheck_missed": summary["recheck_missed"],
            "recheck_ineligible": summary["recheck_ineligible"],
            "recheck_errors": summary["recheck_errors"],
            "recheck_budget_skipped": summary["recheck_budget_skipped"],
        }
        funnel_by_source["direct_tracker"] = {
            # 분모에 카테고리·검색 상품의 비교도 포함해야 하락 후보 수와 같은 범위가 된다.
            "found": summary["found"],
            "new": summary["new"],
            "price_ok": summary["price_ok"],
            "passed": direct_passed,
            "blocked": 0,
            "reasons": {k: v for k, v in reasons.items() if v},
        }
    if funnel_by_source is not None and unit_anom_found > 0:
        funnel_by_source["unit_anomaly"] = {
            "found": unit_anom_found,
            "new": unit_anom_found,
            "price_ok": unit_anom_found,
            "passed": unit_anom_passed,
            "blocked": 0,
            "reasons": {k: v for k, v in unit_anom_reasons.items() if v},
        }

    summary["enqueue_reasons"] = {k: v for k, v in it_reasons.items() if k.startswith("dt_") and v}
    enq_r_str = f" · 탈락사유={summary['enqueue_reasons']}" if summary["enqueue_reasons"] else ""
    bud_r_str = f" · 예산대기={summary['recheck_budget_skipped']}" if summary["recheck_budget_skipped"] else ""
    logger.info(
        f"🛰️ [쿠팡직접추적] 슬롯={slot_key} · 관측={summary['price_ok']} · 카테고리 베스트 추가 관측={summary['category_observed']} · 재조회 시도={summary['recheck_attempts']} "
        f"· 동일 옵션 관측={summary['recheck_matched']} · 추가 관측={summary['recheck_extra']} · 검색 미일치={summary['recheck_missed']} "
        f"· 관측 조건 미달={summary['recheck_ineligible']} · 조회 오류={summary['recheck_errors']}{bud_r_str} "
        f"· 급락후보={summary['passed']} · 큐적재={summary['queued']} · 알림DM={summary['alerts_sent']}{enq_r_str}"
    )
    return summary


def check_coupang_newsroom_promos(seen: Set[str], now_dt: Optional[datetime] = None) -> int:
    """공식 행사와 쿠폰 제보를 소스별로 조회해 운영자에게 검수용으로 보낸다."""
    cur_dt = now_dt or datetime.now(KST)
    force = "--force-newsroom" in sys.argv
    target_chat = str(REPORT_CHANNEL_ID or ADMIN_CHAT_ID or "").strip()
    if not ENABLE_NEWSROOM_PROMO_ALERT or not target_chat or (is_quiet_hours(cur_dt) and not force):
        return 0

    sent = 0
    for source, feed_url in PROMOTION_FEEDS.items():
        slot = f"promo_{source}_{cur_dt:%Y%m%d}_s{cur_dt.hour // 3}"
        if slot in seen and not force:
            continue
        try:
            response = _http_get(feed_url, headers=HEADERS, timeout=8)
            response.raise_for_status()
            offers = read_promotions(source, response.content, cur_dt)
        except Exception as exc:
            exc_code = getattr(getattr(exc, "response", None), "status_code", "")
            logger.warning("행사 피드 조회 실패 · %s · %s (%s)", source, type(exc).__name__, exc_code or "-")
            continue
        delivered = 0
        for offer in offers:
            digest = hashlib.sha1(offer.url.encode("utf-8")).hexdigest()[:16]
            old_key = f"newsroom_item_{digest}"
            key = f"coupon_item_{digest}" if offer.benefits else old_key
            if key in seen or (not offer.benefits and f"coupon_item_{digest}" in seen):
                continue
            label = "쿠팡 공식 행사" if offer.official else "뽐뿌 쿠폰 제보 · 검수 필요"
            lines = [f"<b>[{label}]</b>", esc(offer.title[:180])]
            for benefit in offer.benefits:
                # 조건 중간에서 문장을 잘라 할인액만 전달하지 않는다.
                if len(benefit) <= 360:
                    lines.append("• " + esc(benefit))
                else:
                    lines.append("• 할인 조건이 길어 원문에서 확인 필요")
            if offer.ends_on:
                lines.append(f"행사 종료일 · {offer.ends_on:%Y-%m-%d}")
            elif offer.benefits:
                lines.append("사용 기한 · 원문 확인 필요")
            link_label = "공식 행사 안내" if offer.official else "커뮤니티 제보 원문"
            lines.append(f'<a href="{html.escape(offer.url, quote=True)}">{link_label} ↗</a>')
            if not send_telegram(chat_id=target_chat, text="\n".join(lines)):
                break
            seen.add(key)
            save_seen(seen)
            delivered += 1
            sent += 1
            if delivered >= 3:
                # 남은 후보는 다음 슬롯에서 이어서 검수한다.
                seen.add(slot)
                break
        else:
            seen.add(slot)
        if slot in seen:
            save_seen(seen)
        logger.info("행사 피드 · %s · 후보 %d건 · 검수 발송 %d건", source, len(offers), delivered)
    return sent


def load_sales_tracker() -> Dict[str, Any]:
    if is_click_tracker_enabled():
        d1_state = fetch_sales_tracker_state()
        if isinstance(d1_state, dict):
            return d1_state
    if os.path.exists(TRACKER_FILE):
        try:
            with open(TRACKER_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
    return {}


def save_sales_tracker(data: Dict[str, Any]):
    clean = dict(data or {})
    legacy = clean.pop("notified_order_keys", None)
    if legacy and "notified_order_hashes" not in clean:
        clean["notified_order_hashes"] = [hash_order_key(str(k)) for k in legacy if k][-500:]
    elif "notified_order_hashes" in clean:
        clean["notified_order_hashes"] = list(clean.get("notified_order_hashes") or [])[-500:]

    if is_click_tracker_enabled():
        if save_sales_tracker_state(clean):
            return
        logger.warning("⚠️ D1 판매 상태 저장 실패 — 평문 노출 방지를 위해 로컬 sales_tracker.json 저장 건너뜀")
        return

    try:
        with open(TRACKER_FILE, "w", encoding="utf-8") as f:
            json.dump(clean, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.error(f"sales_tracker 저장 오류: {e}")


def _resolve_order_source_badge(item: Dict[str, Any], ctag_sources: Optional[Dict[str, Any]] = None) -> str:
    """subId가 없을 때 주문의 ctag(클릭 상품ID)를 D1 links와 대조해 텔레그램 출처를 표기한다."""
    sub_id = str(item.get("subId") or "").strip()
    if sub_id:
        return format_order_source_badge(sub_id)
    ctag = str(item.get("ctag") or "").strip()
    pid = str(item.get("productId") or "").strip()
    if ctag and isinstance(ctag_sources, dict):
        hit = ctag_sources.get(ctag)
        if isinstance(hit, dict):
            src_code = str(hit.get("source") or "").strip().lower()
            src_kr = SOURCE_LABEL_MAP.get(src_code, src_code or "채널")
            suffix = "" if (pid and ctag == pid) else "·연관"
            return f"✈️텔레그램·{src_kr}{suffix}"
        if ctag_sources is not None:
            return "🔖외부 일반링크"
    return format_order_source_badge(sub_id)


def _format_order_trigger_hint(
    item: Dict[str, Any],
    ctag_sources: Optional[Dict[str, Any]] = None,
) -> str:
    """주문의 ctag를 D1 links와 대조해 직접구매 또는 어떤 채널 핫딜을 경유했는지 짧은 힌트를 반환한다."""
    ctag = str(item.get("ctag") or "").strip()
    pid = str(item.get("productId") or "").strip()
    hit = ctag_sources.get(ctag) if (ctag and isinstance(ctag_sources, dict)) else None
    if not isinstance(hit, dict):
        return ""
    trig_title = str(hit.get("title") or "").strip()
    if pid and ctag == pid:
        return " · 직"
    if trig_title:
        short_t = shorten_card_title(trig_title, 14) or trig_title[:14]
        return f" · 간({esc(short_t)})"
    return ""


def _clean_short_order_name(raw_name: str, max_len: int = 26) -> str:
    """주문 상품명을 지정 길이로 자르되 깨진 괄호 조각을 정리한다."""
    s = re.sub(r"\s+", " ", str(raw_name or "상품")).strip()
    if len(s) <= max_len:
        return s
    cut = s[: max_len - 1].rstrip(" ,·/|-([{")
    if cut.count("(") > cut.count(")"):
        cut = re.sub(r"\s*\([^)]*$", "", cut).rstrip(" ,·/|-")
    if cut.count("[") > cut.count("]"):
        cut = re.sub(r"\s*\[[^\]]*$", "", cut).rstrip(" ,·/|-")
    return (cut or s[: max_len - 1].rstrip()) + "…"


_ORDER_SHORT_SOURCE_MAP = {
    "direct_tracker": "직접추적",
    "goldbox_auto": "골드박스",
    "catbest_shadow": "베스트",
    "dealbago_comm": "딜바고",
    "ohmyget_rss": "오마이겟",
    "coupang_reco": "추천상품",
    "coupang_pl": "쿠팡PB",
    "rank_surge": "랭킹급등",
    "unit_anomaly": "단가초저가",
}


def _short_source_label_for_order(src_code: str) -> str:
    key = str(src_code or "").strip().lower()
    if key in _ORDER_SHORT_SOURCE_MAP:
        return _ORDER_SHORT_SOURCE_MAP[key]
    return SOURCE_LABEL_MAP.get(key, key or "채널")


def _format_grouped_order_lines(
    items: List[Dict[str, Any]],
    ctag_sources: Optional[Dict[str, Any]] = None,
    *,
    max_items: int = 20,
    max_chars: int = 2400,
) -> List[str]:
    """실시간 새 주문 품목을 날짜·직/간·유입 핫딜 기준으로 묶어 깔끔하게 포맷한다."""
    groups: Dict[Tuple[str, str, str, str], List[Dict[str, Any]]] = {}
    for it in items or []:
        d_raw = str(it.get("date") or "")
        sub_id = str(it.get("subId") or "").strip()
        ctag = str(it.get("ctag") or "").strip()
        pid = str(it.get("productId") or "").strip()
        hit = ctag_sources.get(ctag) if (ctag and isinstance(ctag_sources, dict)) else None
        if isinstance(hit, dict):
            src_short = _short_source_label_for_order(str(hit.get("source") or ""))
            if pid and ctag == pid:
                gkey = (d_raw, "direct", src_short, "")
            else:
                trig_title = str(hit.get("title") or "").strip()
                trig_short = shorten_card_title(trig_title, 16) or trig_title[:16] if trig_title else ""
                gkey = (d_raw, "indirect", src_short, trig_short)
        elif sub_id:
            gkey = (d_raw, "sub", format_order_source_badge(sub_id), "")
        else:
            gkey = (d_raw, "external", "외부링크", "")
        groups.setdefault(gkey, []).append(it)

    ordered_groups = sorted(
        groups.items(),
        key=lambda kv: (
            kv[0][0],
            sum(int(round(float(x.get("gmv", 0) or 0))) for x in kv[1]),
        ),
        reverse=True,
    )

    lines: List[str] = []
    used_chars = 0
    shown = 0
    total_items = sum(len(v) for _, v in ordered_groups)
    for (d_raw, gkind, src_short, trig_short), g_items in ordered_groups:
        if shown >= max_items:
            break
        d_fmt = f"{d_raw[4:6]}/{d_raw[6:8]}" if len(d_raw) == 8 else (d_raw or "최근")
        if gkind == "indirect" and trig_short:
            hdr = f"📅 <b>{d_fmt} · 간접</b> <i>(유입: {esc(trig_short)} · {esc(src_short)})</i>"
        elif gkind == "indirect":
            hdr = f"📅 <b>{d_fmt} · 간접</b> <i>({esc(src_short)})</i>"
        elif gkind == "direct":
            hdr = f"📅 <b>{d_fmt} · 직접</b> <i>({esc(src_short)})</i>"
        elif gkind == "sub":
            hdr = f"📅 <b>{d_fmt} · {esc(src_short)}</b>"
        else:
            hdr = f"📅 <b>{d_fmt} · 외부링크</b>"

        sorted_items = sorted(
            g_items,
            key=lambda x: int(round(float(x.get("gmv", 0) or 0))),
            reverse=True,
        )
        block_lines: List[str] = []
        if shown > 0 and lines:
            block_lines.append("")
        block_lines.append(hdr)
        hdr_added = False
        for local_idx, it in enumerate(sorted_items, 1):
            if shown >= max_items:
                break
            pname = _clean_short_order_name(str(it.get("productName") or "상품"), 26)
            qty = int(it.get("quantity", 1) or 1)
            qty_part = f" ×{qty}" if qty >= 2 else ""
            g = int(round(float(it.get("gmv", 0) or 0)))
            c = int(round(float(it.get("commission", 0) or 0)))
            price_part = "<b>0원</b> (취소/0원)" if (g == 0 and c == 0) else f"<b>{g:,}원</b> (+{c:,}원)"
            row_line = f"  {local_idx}. {esc(pname)}{qty_part} · {price_part}"
            cand_lines = (block_lines + [row_line]) if not hdr_added else [row_line]
            cand_len = sum(len(x) + 1 for x in cand_lines)
            reserve = 18 if shown + 1 < total_items else 0
            if shown > 0 and (used_chars + cand_len + reserve) > max_chars:
                break
            if not hdr_added:
                lines.extend(block_lines)
                used_chars += sum(len(x) + 1 for x in block_lines)
                hdr_added = True
            lines.append(row_line)
            used_chars += len(row_line) + 1
            shown += 1

    remaining = total_items - shown
    if remaining > 0:
        lines.append(f"  외 {remaining}품목 추가")
    return lines


def _format_detailed_order_lines(
    items: List[Dict[str, Any]],
    ctag_sources: Optional[Dict[str, Any]] = None,
    *,
    max_items: int = 20,
    max_chars: int = 1900,
    include_date: bool = True,
    include_badge: bool = True,
) -> List[str]:
    """주문 품목 목록을 날짜·금액 내림차순으로 정렬해 경유 핫딜 힌트와 함께 줄 목록으로 포맷한다."""
    ordered = sorted(
        items or [],
        key=lambda it: (str(it.get("date") or ""), int(round(float(it.get("gmv", 0) or 0)))),
        reverse=True,
    )
    lines: List[str] = []
    used_chars = 0
    shown = 0
    for it in ordered:
        if shown >= max_items:
            break
        d_raw = str(it.get("date") or "")
        d_fmt = f"{d_raw[4:6]}/{d_raw[6:8]}" if len(d_raw) == 8 else d_raw
        pname = _clean_short_order_name(str(it.get("productName") or "상품"), 24)
        qty = int(it.get("quantity", 1) or 1)
        g = int(round(float(it.get("gmv", 0) or 0)))
        c = int(round(float(it.get("commission", 0) or 0)))
        prefix_parts: List[str] = []
        if include_date and d_fmt:
            prefix_parts.append(d_fmt)
        if include_badge:
            prefix_parts.append(esc(_resolve_order_source_badge(it, ctag_sources)))
        prefix = f"[{'·'.join(prefix_parts)}] " if prefix_parts else ""
        price_part = "<b>0원</b> (취소/0원)" if (g == 0 and c == 0) else f"<b>{g:,}원</b> / 수익 {c:,}원"
        trig_hint = _format_order_trigger_hint(it, ctag_sources)
        line = f"• {prefix}{esc(pname)} x{qty} ({price_part}{trig_hint})"
        reserve = 18 if shown + 1 < len(ordered) else 0
        if shown > 0 and (used_chars + len(line) + 1 + reserve) > max_chars:
            break
        lines.append(line)
        used_chars += len(line) + (1 if shown > 0 else 0)
        shown += 1

    remaining = len(ordered) - shown
    if remaining > 0:
        lines.append(f"• 외 {remaining}건 추가")
    return lines


SALES_BATCH_QUIET_SECONDS = 540
SALES_BATCH_MAX_WAIT_SECONDS = 2100


def _parse_iso_kst(raw: Any, fallback: datetime) -> datetime:
    if not isinstance(raw, str) or not raw.strip():
        return fallback
    try:
        dt = datetime.fromisoformat(raw.strip())
    except ValueError:
        return fallback
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=KST)
    return dt.astimezone(KST)


def _fetch_recent_order_rows(start_date: str, end_date: str) -> List[Dict[str, Any]]:
    res = coupang_api.get_order_report(start_date=start_date, end_date=end_date)
    rows = list((res or {}).get("data", []) or [])
    page_rows = rows
    for page in range(1, 20):
        if len(page_rows) < 100:
            break
        more_res = coupang_api.get_order_report(start_date=start_date, end_date=end_date, page=page)
        more = list((more_res or {}).get("data", []) or [])
        if not more or more == page_rows:
            break
        rows.extend(more)
        page_rows = more
    return rows


def _collect_unnotified_orders(
    order_rows: List[Dict[str, Any]],
    already_notified: Set[str],
) -> Tuple[List[Dict[str, Any]], List[str]]:
    seen_now = set(already_notified)
    found_items: List[Dict[str, Any]] = []
    found_hashes: List[str] = []
    for it in order_rows:
        k = f"{it.get('date')}_{it.get('orderId')}_{it.get('productId')}"
        kh = hash_order_key(k)
        if kh and kh not in seen_now:
            found_items.append(it)
            found_hashes.append(kh)
            seen_now.add(kh)
    return found_items, found_hashes


def _is_sales_batch_incomplete(
    items: List[Dict[str, Any]],
    new_items: List[Dict[str, Any]],
    comm_rows: List[Dict[str, Any]],
    comm_ok: bool,
    month_str: str,
) -> Tuple[bool, str]:
    if not comm_ok:
        return False, ""
    new_days = sorted({str(it.get("date") or "") for it in new_items if len(str(it.get("date") or "")) == 8})
    for d in new_days:
        d_comm = [r for r in comm_rows if str(r.get("date") or "") == d]
        if d_comm:
            c_ord = sum(int(r.get("order", 0) or 0) for r in d_comm)
            c_gmv = sum(int(round(float(r.get("gmv", 0) or 0))) for r in d_comm)
            d_ord_rows = [it for it in items if str(it.get("date") or "") == d]
            o_uniq = len({str(it.get("orderId") or idx) for idx, it in enumerate(d_ord_rows)})
            o_gmv = sum(int(round(float(it.get("gmv", 0) or 0))) for it in d_ord_rows)
            if o_uniq < c_ord or o_gmv < c_gmv:
                return True, "incomplete_vs_comm"
        elif d.startswith(month_str):
            return True, "waiting_comm_sync"
    return False, ""


def _build_sales_batch_signature(
    new_hashes: List[str],
    new_items: List[Dict[str, Any]],
    comm_rows: List[Dict[str, Any]],
    comm_ok: bool,
) -> str:
    parts = sorted(str(h) for h in new_hashes if h)
    if comm_ok:
        new_days = sorted({str(it.get("date") or "") for it in new_items if len(str(it.get("date") or "")) == 8})
        for d in new_days:
            d_comm = [r for r in comm_rows if str(r.get("date") or "") == d]
            c_ord = sum(int(r.get("order", 0) or 0) for r in d_comm)
            c_gmv = sum(int(round(float(r.get("gmv", 0) or 0))) for r in d_comm)
            parts.append(f"{d}:{c_ord}:{c_gmv}")
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:32]


def check_and_notify_sales():
    """최근 4일(D-3~D) 주문 집계 감지로 쿠팡 D+1~D+2 지연 주문까지 묶음 안정화 후 누락 없이 알림"""
    now = datetime.now(KST)
    today_str = now.strftime("%Y%m%d")
    start_4d = (now - timedelta(days=3)).strftime("%Y%m%d")
    month_start = now.strftime("%Y%m01")
    month_str = now.strftime("%Y%m")
    target_channel = REPORT_CHANNEL_ID or ADMIN_CHAT_ID

    try:
        used_cached_orders = False
        if (_RUN_DEMAND and _RUN_DEMAND.orders is not None
                and _RUN_DEMAND.now.strftime("%Y%m%d") == today_str):
            # 주문 알림에는 원래의 4일 창과 취소·0원 행을 그대로 유지한다.
            items = [r for r in _RUN_DEMAND.orders if start_4d <= str(r.get("date") or "") <= today_str]
            used_cached_orders = True
        else:
            items = _fetch_recent_order_rows(start_4d, today_str)

        tracker = load_sales_tracker()
        tracker_changed = False
        if "notified_order_keys" in tracker:
            legacy_keys = tracker.pop("notified_order_keys", []) or []
            migrated_hashes = list(tracker.get("notified_order_hashes") or [])
            for lk in legacy_keys:
                kh = hash_order_key(str(lk))
                if kh and kh not in migrated_hashes:
                    migrated_hashes.append(kh)
            tracker["notified_order_hashes"] = migrated_hashes[-500:]
            tracker_changed = True

        is_first_migration = "notified_order_hashes" not in tracker or (
            not tracker.get("notified_order_hashes") and not tracker.get("month")
        )

        if tracker.get("month") != month_str:
            tracker["month"] = month_str
            tracker["month_milestone_step"] = 0
            tracker.pop("milestone_retry_pending", None)
            tracker_changed = True

        if is_first_migration:
            seeded_hashes: List[str] = []
            for it in items:
                k = f"{it.get('date')}_{it.get('orderId')}_{it.get('productId')}"
                kh = hash_order_key(k)
                if kh and kh not in seeded_hashes:
                    seeded_hashes.append(kh)
            try:
                comm_res = coupang_api.get_commission_report(start_date=month_start, end_date=today_str)
                comm_rows = comm_res.get("data", []) or []
                m_gmv = sum(int(round(float(r.get("gmv", 0) or 0))) for r in comm_rows)
                tracker["month_milestone_step"] = m_gmv // 100000
            except Exception:
                pass
            tracker["notified_order_hashes"] = seeded_hashes[-500:]
            save_sales_tracker(tracker)
            logger.info("📦 판매 추적 초기화 완료")
            return

        notified_list: List[str] = list(tracker.get("notified_order_hashes", []))
        notified_set = set(notified_list)

        new_items, new_hashes = _collect_unnotified_orders(items, notified_set)
        if not new_items and tracker.pop("pending_batch", None) is not None:
            tracker_changed = True

        need_milestone_check = bool(new_items) or bool(tracker.get("milestone_retry_pending"))
        if not need_milestone_check:
            if tracker_changed:
                save_sales_tracker(tracker)
            return

        # 이번 달 누적 확정 실적 조회
        m_orders, m_gmv, m_comm, m_clicks = 0, 0, 0, 0
        comm_rows: List[Dict[str, Any]] = []
        comm_ok = False
        try:
            comm_res = coupang_api.get_commission_report(start_date=month_start, end_date=today_str)
            if (
                not isinstance(comm_res, dict)
                or str(comm_res.get("rCode")) != "0"
                or not isinstance(comm_res.get("data"), list)
                or not all(isinstance(r, dict) for r in comm_res["data"])
            ):
                raise RuntimeError(f"커미션 리포트 비정상 응답: {comm_res}")
            comm_rows = comm_res["data"]
            m_clicks = sum(int(r.get("click", 0) or 0) for r in comm_rows)
            m_orders = sum(int(r.get("order", 0) or 0) for r in comm_rows)
            m_gmv = sum(int(round(float(r.get("gmv", 0) or 0))) for r in comm_rows)
            m_comm = sum(int(round(float(r.get("commission", 0) or 0))) for r in comm_rows)
            comm_ok = True
        except Exception as e:
            logger.warning("월 누적 커미션 조회 실패 (%s)", type(e).__name__)

        # 1) 새 주문 묶음 완료·안정화 대기 및 알림 발송
        if new_items:
            if used_cached_orders and comm_ok:
                cached_incomplete, cached_reason = _is_sales_batch_incomplete(
                    items, new_items, comm_rows, comm_ok, month_str
                )
                if cached_incomplete and cached_reason == "incomplete_vs_comm":
                    try:
                        refreshed_items = _fetch_recent_order_rows(start_4d, today_str)
                        items = refreshed_items
                        new_items, new_hashes = _collect_unnotified_orders(items, notified_set)
                    except Exception as refresh_err:
                        logger.warning("주문 목록 재조회 생략 (%s)", type(refresh_err).__name__)

            incomplete, incomplete_reason = _is_sales_batch_incomplete(
                items, new_items, comm_rows, comm_ok, month_str
            )
            batch_sig = _build_sales_batch_signature(new_hashes, new_items, comm_rows, comm_ok)
            quiet_sec = max(0, int(SALES_BATCH_QUIET_SECONDS))
            max_wait_sec = max(quiet_sec, int(SALES_BATCH_MAX_WAIT_SECONDS))
            prev_pb = tracker.get("pending_batch") if isinstance(tracker.get("pending_batch"), dict) else None
            first_seen_dt = _parse_iso_kst(prev_pb.get("first_seen_at"), now) if prev_pb else now
            if first_seen_dt > now:
                first_seen_dt = now
            sig_changed = (not prev_pb) or (str(prev_pb.get("sig") or "") != batch_sig)
            last_changed_dt = now if sig_changed else _parse_iso_kst(prev_pb.get("last_changed_at"), now)
            if last_changed_dt > now:
                last_changed_dt = now
            total_wait = (now - first_seen_dt).total_seconds()
            quiet_elapsed = (now - last_changed_dt).total_seconds()
            should_defer = False
            wait_reason = ""
            if total_wait < max_wait_sec:
                if incomplete:
                    should_defer = True
                    wait_reason = incomplete_reason
                elif quiet_sec > 0 and (sig_changed or quiet_elapsed < quiet_sec):
                    should_defer = True
                    wait_reason = "stabilizing"
            if should_defer:
                tracker["pending_batch"] = {
                    "sig": batch_sig,
                    "first_seen_at": first_seen_dt.isoformat(timespec="seconds"),
                    "last_changed_at": last_changed_dt.isoformat(timespec="seconds"),
                    "reason": wait_reason,
                }
                save_sales_tracker(tracker)
                logger.info("⏳ 판매 집계 묶음 대기 중 (사유=%s)", wait_reason)
                return

            new_gmv = sum(int(round(float(it.get("gmv", 0) or 0))) for it in new_items)
            new_comm = sum(int(round(float(it.get("commission", 0) or 0))) for it in new_items)
            uniq_ctags = list(dict.fromkeys(str(it.get("ctag") or "") for it in new_items if it.get("ctag")))
            ctag_map = lookup_link_sources_by_product_ids(uniq_ctags)
            item_lines = _format_grouped_order_lines(
                new_items,
                ctag_map,
                max_items=20,
                max_chars=2400,
            )
            items_block = "\n".join(item_lines)
            new_days = sorted({str(it.get("date") or "") for it in new_items if len(str(it.get("date") or "")) == 8})
            target_day = new_days[-1] if new_days else ""
            day_total_line = ""
            day_in_comm = False
            day_gmv = 0
            day_comm = 0
            if target_day:
                day_comm_rows = [r for r in comm_rows if str(r.get("date") or "") == target_day]
                day_in_comm = bool(day_comm_rows)
                if day_in_comm:
                    day_gmv = sum(int(round(float(r.get("gmv", 0) or 0))) for r in day_comm_rows)
                    day_comm = sum(int(round(float(r.get("commission", 0) or 0))) for r in day_comm_rows)
                    day_orders = sum(int(r.get("order", 0) or 0) for r in day_comm_rows)
                    day_clicks = sum(int(r.get("click", 0) or 0) for r in day_comm_rows)
                else:
                    day_ord_rows = [it for it in items if str(it.get("date") or "") == target_day]
                    day_gmv = sum(int(round(float(it.get("gmv", 0) or 0))) for it in day_ord_rows)
                    day_comm = sum(int(round(float(it.get("commission", 0) or 0))) for it in day_ord_rows)
                    day_orders = len({str(it.get("orderId") or idx) for idx, it in enumerate(day_ord_rows)})
                    day_clicks = 0
                t_md = f"{target_day[4:6]}/{target_day[6:8]}"
                clk_part = f" · 클릭 {day_clicks:,}" if day_clicks > 0 else ""
                day_total_line = (
                    f"📊 <b>{t_md} 하루 합계</b>: {day_orders:,}건 · <b>{day_gmv:,}원</b> "
                    f"(수익 <b>{day_comm:,}원</b>{clk_part})\n"
                )
            month_line = (
                f"🗓️ <b>{now.month}월 누적</b>: {m_orders:,}건 · <b>{m_gmv:,}원</b> "
                f"(수익 <b>{m_comm:,}원</b> · 클릭 {m_clicks:,})\n"
            )
            if comm_ok and day_in_comm and target_day.startswith(month_str) and (day_gmv != 0 or day_comm != 0):
                prev_m_gmv = m_gmv - day_gmv
                prev_m_comm = m_comm - day_comm
                if prev_m_gmv >= 0 and prev_m_comm >= 0:
                    g_sign = f"+{day_gmv:,}원" if day_gmv >= 0 else f"{day_gmv:,}원"
                    c_sign = f"+{day_comm:,}원" if day_comm >= 0 else f"{day_comm:,}원"
                    month_line = (
                        f"🗓️ <b>{now.month}월 누적</b>: {m_orders:,}건 · <b>{m_gmv:,}원</b> "
                        f"(수익 <b>{m_comm:,}원</b> · 직전 대비 <b>{g_sign} / {c_sign}</b>)\n"
                    )

            is_single_full_day = bool(
                len(new_days) == 1 and day_total_line and new_gmv == day_gmv and new_comm == day_comm
            )
            batch_delta_line = "" if is_single_full_day else f"• 이번 집계: <b>{new_gmv:,}원</b> (수익 <b>+{new_comm:,}원</b>)\n"

            msg = (
                f"🔔 <b>쿠팡 새 주문 집계</b> (+{len(new_items)}품목 · <b>{new_gmv:,}원</b> / 수익 <b>+{new_comm:,}원</b>)\n\n"
                f"{items_block}\n\n"
                f"{batch_delta_line}"
                f"{day_total_line}"
                f"{month_line}"
                f"<i>※ 쿠팡 API D+1~D+2 지연 집계</i>"
            )
            order_ok = bool(target_channel) and bool(send_telegram(chat_id=target_channel, text=msg))
            if order_ok:
                notified_list.extend(new_hashes)
                tracker["notified_order_hashes"] = notified_list[-500:]
                tracker.pop("pending_batch", None)
                tracker_changed = True
                logger.info("📢 판매 알림 발송 완료")
            else:
                logger.warning("⚠️ 판매 알림 전송 실패 — 다음 회차 재시도")

        # 2) 매출 마일스톤 알림: 자기 전송 결과에 따라 독립적으로 단계/재시도 플래그 갱신
        if comm_ok:
            cur_step = m_gmv // 100000
            last_step = int(tracker.get("month_milestone_step", 0) or 0)
            if cur_step > last_step and cur_step > 0:
                target_amount = cur_step * 100000
                milestone_msg = (
                    f"🏆 <b>[월 누적 판매액 마일스톤 달성!]</b>\n\n"
                    f"💰 {now.month}월 누적 결제액 <b>{target_amount:,}원</b>을 돌파했습니다!\n"
                    f"• {now.month}월 누적 결제액: <b>{m_gmv:,}원</b>\n"
                    f"• {now.month}월 확정 수익: <b>{m_comm:,}원</b>\n"
                    f"• 총 주문 건수: <b>{m_orders:,}건</b>\n\n"
                    f"📈 다음 목표({(cur_step+1)*10:,}만원)를 향해 순항 중! 🔥"
                )
                milestone_ok = bool(target_channel) and bool(send_telegram(chat_id=target_channel, text=milestone_msg))
                if milestone_ok:
                    logger.info("🏆 월 누적 마일스톤 알림 발송 완료")
                    tracker["month_milestone_step"] = cur_step
                    tracker.pop("milestone_retry_pending", None)
                    tracker_changed = True
                else:
                    logger.warning("⚠️ 월 누적 마일스톤 알림 전송 실패 — 다음 회차 재시도")
                    if not tracker.get("milestone_retry_pending"):
                        tracker["milestone_retry_pending"] = True
                        tracker_changed = True
            elif tracker.pop("milestone_retry_pending", None) is not None:
                tracker_changed = True
        else:
            if not tracker.get("milestone_retry_pending"):
                tracker["milestone_retry_pending"] = True
                tracker_changed = True
            logger.warning("⚠️ 월 누적 실적 조회 실패로 마일스톤 확인을 다음 회차에 재시도합니다.")

        if tracker_changed:
            save_sales_tracker(tracker)

    except Exception as e:
        logger.error("판매 모니터링 오류 (%s)", type(e).__name__)


_MEMBER_MILESTONE_HINTS = {
    50: "🎊 <b>50명 돌파!</b>",
    100: "💯 <b>100명 돌파!!</b>",
    150: "🔥 <b>150명 돌파!</b>",
    200: "🚀 <b>200명 돌파!</b>",
    300: "🏆 <b>300명 돌파!</b>",
    500: "👑 <b>500명 돌파!!</b>",
    1000: "🎉 <b>1,000명 대돌파!!</b>",
}


_PPOMPPU_CLOSED_TEXT_RE = re.compile(r"품절|종결|취소|종료|마감")


def _is_ppomppu_soup_closed(soup: BeautifulSoup) -> bool:
    """뽐뿌 PC(#header_box .top_cmt, #topTitle) 및 모바일(.ppomppu_done) 종료 마크업 판별."""
    if soup.select_one("#topTitle .topTitle-end, #topTitle img[src*='end_icon']"):
        return True
    for el in soup.select("#header_box .top_cmt, .ppomppu_done"):
        txt = el.get_text(" ", strip=True)
        if txt and _PPOMPPU_CLOSED_TEXT_RE.search(txt):
            return True
    return False


_CLOSED_LABEL = r"(?:판매\s*종료|행사\s*종료|판매\s*마감|종료|품절|마감|매진|sold out)"
_CLOSED_TAG = rf"(?:\[{_CLOSED_LABEL}\]|\({_CLOSED_LABEL}\))"
_CLOSED_TITLE = re.compile(rf"^{_CLOSED_TAG}|{_CLOSED_TAG}$|^{_CLOSED_LABEL}$", re.IGNORECASE)
_COMMUNITY_HEADINGS = {
    "arca": "div.title-row",
    "ruliweb": "span.subject_inner_text, h4.subject, span.subject_text",
    "ppomppu": "#topTitle .topTitle-title h1, div.sub-top-text-box, font.view_title2",
    "fmkorea": ".rd_hd h1",
    "etoland": "main h1, h1",
    "dogdrip": "h4.ed.title-link, .ed.article-head h4, h1",
    "coolenjoy": "#bo_v_title",
    "clien": ".post_subject",
    "city": ".rd_hd h1, .np_18px_span, h1",
    "eomisae": ".rd_hd h1, .rd_hd h2, h2, h1",
}


def _http_get_fresh(url: str, **kwargs):
    """마감·가격복귀 재확인처럼 반드시 서버 최신 응답이 필요한 GET 호출."""
    global _FRESH_HTTP_GET
    prev = _FRESH_HTTP_GET
    _FRESH_HTTP_GET = True
    try:
        return _http_get(url, **kwargs)
    finally:
        _FRESH_HTTP_GET = prev


def _is_source_post_closed(source: str, source_url: str, option_key: str = "") -> Optional[bool]:
    """게시된 할인은 원글의 명시적인 종료 상태나 동일 옵션 품절이 확인될 때만 닫는다(차단/일시오류 시 None)."""
    src = str(source or "").strip().lower()
    tracker = src in {"lowchart", "jirum", "dealbago", "dealbago_comm", "whatdeal", "ohmyget", "hotdealmoeum"}
    if not tracker and src != "dealbada" and src not in _COMMUNITY_HEADINGS:
        return False
    if not source_url or not source_url.startswith(("https://", "http://")):
        return False
    try:
        res = _http_get_fresh(source_url, headers=HEADERS, timeout=6, allow_redirects=False)
        if res.status_code != 200:
            if res.status_code in (403, 429, 430) or res.status_code >= 500:
                return None
            return False
        if src == "ppomppu":
            hdrs = getattr(res, "headers", None)
            ctype = str(hdrs.get("content-type") or "").lower() if hasattr(hdrs, "get") else ""
            res.encoding = "utf-8" if "utf-8" in ctype else "euc-kr"
        soup = BeautifulSoup(res.text, "html.parser")
        if src == "lowchart":
            # 상품 전체나 추천 상품의 재고를 이 옵션의 재고로 취급하지 않는다.
            sku = urlparse(source_url).path.strip("/")
            if not re.fullmatch(r"\d+-\d+", sku):
                return False
            for script in soup.select('script[type="application/ld+json"]'):
                try:
                    record = json.loads(script.get_text())
                except ValueError:
                    continue
                if not isinstance(record, dict) or record.get("@type") != "Product" or record.get("sku") != sku:
                    continue
                offer = record.get("offers")
                if isinstance(offer, dict):
                    if ":vid:" in option_key:
                        vendor = parse_qs(urlparse(str(offer.get("url") or "")).query).get("vendorItemId", [])
                        if vendor != [option_key.rsplit(":vid:", 1)[1]]:
                            return False
                    availability = str(offer.get("availability") or "").rsplit("/", 1)[-1]
                    return availability in {"OutOfStock", "SoldOut", "Discontinued"}
            return False

        if src == "dealbago" and option_key:
            offer = deal_discovery.dealbago_option_offer(soup, res.text, source_url, option_key)
            if offer is None:
                return None
            return str(offer.get("availability") or "").rsplit("/", 1)[-1] in {"OutOfStock", "SoldOut", "Discontinued"}

        if src == "dealbago_comm" and re.fullmatch(r"/deal/\d+", urlsplit(source_url).path):
            prod = deal_discovery._records(soup).get("Product")
            offers = prod.get("offers") if isinstance(prod, dict) else None
            if isinstance(offers, dict):
                availability = str(offers.get("availability") or "").rsplit("/", 1)[-1]
                if availability in {"OutOfStock", "SoldOut", "Discontinued"}:
                    return True

        if src == "whatdeal":
            return deal_discovery._is_whatdeal_share_ended(soup, res.text)

        if src == "hotdealmoeum":
            head_txt = " ".join(
                [
                    soup.title.get_text(" ", strip=True) if soup.title else "",
                    soup.select_one("h1").get_text(" ", strip=True) if soup.select_one("h1") else "",
                ]
            )
            return any(tok in head_txt for tok in ("종료", "품절", "마감"))

        if src == "jirum":
            # 추천 상품과 다른 판매 옵션의 재고로 현재 딜을 닫지 않는다.
            m_jid = re.fullmatch(r"/(?:products|hotdeal)/(\d+)/?", urlsplit(source_url).path)
            statuses = []
            products = []
            for script in soup.select('script[type="application/ld+json"]'):
                try:
                    record = json.loads(script.get_text())
                except ValueError:
                    continue
                recs = record if isinstance(record, list) else [record]
                products.extend(rec for rec in recs if isinstance(rec, dict) and rec.get("@type") == "Product")
            if m_jid:
                for rec in products:
                    offers = rec.get("offers")
                    offer_list = offers if isinstance(offers, list) else [offers]
                    for offer in offer_list:
                        if not isinstance(offer, dict):
                            continue
                        ids = set()
                        for ref in (rec.get("url"), rec.get("@id"), offer.get("url")):
                            sp = urlsplit(str(ref or ""))
                            if sp.netloc and sp.hostname != urlsplit(source_url).hostname:
                                continue
                            path_id = re.fullmatch(r"/(?:products|hotdeal)/(\d+)/?", sp.path)
                            if path_id:
                                ids.add(path_id.group(1))
                        # 단일 상품·단일 판매 정보만 제공한 구형 페이지도 지원한다.
                        anonymous = (len(products) == 1 and len(offer_list) == 1
                                     and not any(rec.get(k) or offer.get(k) for k in ("url", "@id", "sku", "productID")))
                        if ids == {m_jid.group(1)} or anonymous:
                            statuses.append(str(offer.get("availability") or "").rsplit("/", 1)[-1])
            if statuses and all(status in {"OutOfStock", "SoldOut", "Discontinued"} for status in statuses):
                return True
            if m_jid:
                jid = re.escape(m_jid.group(1))
                flat_gap = r'(?:(?![{}]|\\?"id\\?"\s*:).){0,600}?'
                id_tok = rf'\\?"id\\?"\s*:\s*(?:\\?")?{jid}(?:\\?")?(?!\d)'
                end_tok = r'\\?"isEnd\\?"\s*:\s*true'
                if re.search(rf'(?:{id_tok}{flat_gap}{end_tok}|{end_tok}{flat_gap}{id_tok})', res.text):
                    return True

        if src == "ppomppu" and _is_ppomppu_soup_closed(soup):
            return True
        if src == "dealbada":
            heading = _dealbada_heading(soup)
        elif src == "city":
            heading, city_title = _extract_city_heading(soup)
            if heading is not None and heading.select_one(".ended, .soldout, .deal_end, del, s, strike"):
                return True
            if not city_title:
                return False
            if re.search(r"재입고|재오픈|판매\s*재개|다시\s*진행", city_title):
                return False
            return bool(_CLOSED_TITLE.search(city_title))
        elif src == "eomisae":
            heading, eo_title = _extract_eomisae_heading(soup)
            if heading is not None and heading.select_one(".ended, .soldout, .deal_end, del, s, strike"):
                return True
            if not eo_title:
                return False
            if re.search(r"재입고|재오픈|판매\s*재개|다시\s*진행", eo_title):
                return False
            return bool(_CLOSED_TITLE.search(eo_title))
        elif tracker:
            heading = soup.select_one("main h1") or soup.select_one("h1") or soup.title
        else:
            heading = soup.select_one(_COMMUNITY_HEADINGS[src])
        if heading is None:
            return False
        if tracker:
            badge = heading.find_next_sibling()
            if (
                badge
                and {"badge", "status"}.intersection(badge.get("class", []))
                and re.fullmatch(_CLOSED_LABEL, badge.get_text(" ", strip=True), re.I)
            ):
                return True
        elif heading.select_one(".deal-close, .close-deal, .deal_end, .soldout, .post_soldout") is not None:
            return True
        title = heading.get_text(" ", strip=True).removesuffix(" > 국내핫딜")
        if re.search(r"재입고|재오픈|판매\s*재개|다시\s*진행", title):
            return False
        return bool(_CLOSED_TITLE.search(title))
    except requests.RequestException:
        return None
    except ValueError:
        return False


def _fetch_dealbago_live_price(item: Dict[str, Any], *, allow_canonical_url: bool = False) -> int:
    """양수는 동일 조건의 현재가, -1은 확인된 품절, 0은 재확인 대상이다."""
    url = str(item.get("source_url") or "")
    key = _price_lookup_key(item)
    if not key:
        return 0
    if not url.startswith("https://dealbago.com/coupang/"):
        if not allow_canonical_url:
            return 0
        _, pid_u, kind_u, opt_u = key.split(":")
        url = f"https://dealbago.com/coupang/{pid_u}" + (f"?opt={opt_u}" if kind_u == "vid" else "")
    try:
        res = _http_get_fresh(url, headers=HEADERS, timeout=6, allow_redirects=False)
        if res.status_code != 200:
            return 0
        soup = BeautifulSoup(res.text, "html.parser")
        offer = deal_discovery.dealbago_option_offer(soup, res.text, url, key)
        if not offer:
            return 0
        availability = str(offer.get("availability") or "").rsplit("/", 1)[-1]
        if availability in {"OutOfStock", "SoldOut", "Discontinued"}:
            return -1
        if availability != "InStock" or offer.get("priceCurrency") != "KRW":
            return 0
        # 배송 배지는 선택된 옵션의 헤더에만 속한다. 페이지 기본 옵션이 바뀌면 보류한다.
        pid, kind, option = key.split(":")[1:]
        page_pid, iid, vid, conflict = deal_discovery._extract_dealbago_option_ids(
            soup, deal_discovery._decode_next_flight_text(res.text), pid
        )
        if conflict or page_pid != pid or (vid if kind == "vid" else iid) != option:
            return 0
        if kind == "iid" and parse_qs(urlparse(url).query).get("opt") != [vid]:
            return 0
        h1 = soup.select_one("h1")
        if not h1:
            return 0
        h1_scope = h1.parent.get_text(" ", strip=True) if h1.parent is not None else ""
        if re.search(r"조건부|유료\s*배송|착불", h1_scope):
            return 0
        shipping = deal_discovery._detect_dealbago_shipping(soup, "")
        expected = str(item.get("shipping_label") or "")
        labels = {"로켓배송": {"로켓배송", "로켓와우 무료배송", "와우 무료배송", "와우회원 무료배송"},
                  "무료배송": {"무료배송"}}
        if shipping and expected and expected not in labels.get(shipping, set()):
            return 0
        if item.get("price_condition") or item.get("shipping_fee"):
            return 0
        price = str(offer.get("price") or "")
        return int(price) if price.isascii() and price.isdigit() and int(price) >= 1000 else 0
    except (requests.RequestException, ValueError):
        return 0


# 쿠팡 파트너스 검색 API(일반판매가) 기준과 동일한 출처만 게시물 버튼 가격 자동 갱신 허용.
# 커뮤니티 딜(와우할인가/쿠폰가/카드가)은 본문 가격과 API 일반판매가 충돌 방지를 위해 제외.
_COUPANG_API_PRICE_REFRESH_SOURCES = {"direct_tracker", "goldbox_auto", "rank_surge", "unit_anomaly"}
# 새 마감 버튼 노출은 기존 게시물 캡션·미디어 변경과 별개로 운영 승인 후 켠다.
_ENABLE_CHANNEL_STATUS_BUTTONS = os.getenv("ENABLE_CHANNEL_STATUS_BUTTONS", "0") == "1"


def _price_lookup_key(item: Dict[str, Any]) -> str:
    pid = str(item.get("product_id") or "")
    if not pid.isdigit():
        return ""
    stored = str(item.get("option_key") or "")
    if re.fullmatch(rf"pid:{pid}:(?:vid|iid):\d+", stored):
        return stored
    return ""


def _update_price_mismatch(item: dict, price: int) -> bool:
    """동일 조건 가격이 15% 이상 오르면 숨기고, 상승폭이 10% 미만일 때 다시 노출한다."""
    sale = int(item.get("sale_price") or 0)
    if min(sale, price) < 1000:
        return False
    old = bool(item.get("price_mismatch"))
    mismatch = price * 100 >= sale * (110 if old else 115)
    item["price_mismatch"] = mismatch
    item["price_check_status"] = "mismatch" if mismatch else "verified"
    if mismatch:
        item["mismatch_observed_price"] = price
    else:
        item.pop("mismatch_observed_price", None)
    return old != mismatch


def _refresh_posted_price(item: Dict[str, Any], checked_at: datetime) -> None:
    """게시 가격을 보존하고 동일 옵션의 쿠팡 조회가만 별도 기록한다."""
    item.pop("_price_refresh_status", None)
    if str(item.get("source") or "").strip().lower() not in _COUPANG_API_PRICE_REFRESH_SOURCES:
        return
    # 검색 API의 일반판매가는 쿠폰/카드/와우 전용가나 유료배송 딜을 갱신할 근거가 아니다.
    if item.get("price_condition") or item.get("shipping_fee"):
        return
    query = _build_watchlist_search_query(
        str(item.get("clean_title") or ""), alternate=bool(item.get("_alternate_query"))
    )
    if not query:
        return
    try:
        key = _price_lookup_key(item)
        if not key:
            return
        pid, kind, option = key.split(":")[1:]
        if not _consume_search_api_budget(f"quote:{pid}"):
            item["_price_refresh_status"] = "budget_limited"
            return
        item["price_checked_at"] = int(checked_at.timestamp())
        data = _call_search_products(query, limit=10, caller=f"quote:{pid}", purpose="verify")
    except (requests.RequestException, RuntimeError, ValueError) as e:
        item["_price_refresh_status"] = "transient_error"
        logger.info("게시물 현재가 조회 보류 (%s)", type(e).__name__)
        return
    if isinstance(data, dict) and (
        data.get("rMessage") == "search_budget_blocked"
        or data.get("_blocked_reason")
        or data.get("message") == "search_budget_exceeded"
    ):
        item["_price_refresh_status"] = "budget_limited"
        return
    if not isinstance(data, dict) or str(data.get("rCode")) != "0":
        item["_price_refresh_status"] = "transient_error"
        return
    payload = data.get("data")
    rows = payload.get("productData") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        item["_price_refresh_status"] = "transient_error"
        return
    quotes = set()
    for row in rows:
        if not isinstance(row, dict) or str(row.get("productId")) != pid:
            continue
        params = parse_qs(urlparse(str(row.get("productUrl") or "")).query)
        if params.get("pageKey") and params["pageKey"] != [pid]:
            continue
        if item.get("item_id") and params.get("itemId") != [str(item["item_id"])]:
            continue
        if params.get("vendorItemId" if kind == "vid" else "itemId") != [option]:
            continue
        if str(item.get("source") or "").strip().lower() in _COUPANG_API_PRICE_REFRESH_SOURCES:
            row_price = int(round(float(row.get("productPrice") or 0)))
            _, shipping, _ = _resolve_api_row_shipping(row, row_price, str(item.get("clean_title") or ""))
            item_ship = str(item.get("shipping_label") or "")
            same_ship = bool(shipping) and (
                item_ship == shipping or ("로켓프레시" in item_ship and "로켓프레시" in shipping)
            )
            if not same_ship:
                item["_price_refresh_status"] = "option_not_found"
                return
        vendor = params.get("vendorItemId", [""])[0]
        raw_price = row.get("productPrice")
        # 쿠팡이 같은 원 단위 가격을 4890 또는 4890.0으로 반환한다.
        if isinstance(raw_price, float) and raw_price.is_integer():
            raw_price = int(raw_price)
        price = str(raw_price or "")
        if not vendor.isdigit() or not re.fullmatch(r"[1-9][0-9]*", price):
            item["_price_refresh_status"] = "option_not_found"
            return
        quotes.add((vendor, int(price)))
    if len(quotes) != 1:
        item["_price_refresh_status"] = "option_not_found"
        return
    vendor, price = quotes.pop()
    if kind == "iid" and item.get("quoted_vendor") not in (None, vendor):
        item["_price_refresh_status"] = "option_not_found"
        return
    item["_price_refresh_status"] = "verified"
    item["quoted_vendor"] = vendor
    item["option_key"] = key
    item["verified_live_price"] = price
    _update_price_mismatch(item, price)
    basis = int(item.get("orig_price") or 0)
    if basis > int(item.get("sale_price") or 0) > 0 and price >= basis:
        item["price_check_status"] = "closed_restored"
        item["price_mismatch"] = True
    if price != item.get("quoted_price", item.get("sale_price")):
        item["quoted_price"] = price
        item["quote_time"] = checked_at.astimezone(KST).strftime("%m/%d %H:%M")


def _posted_reply_markup(
    items: List[Dict[str, Any]],
    inline_kb: List[List[Dict[str, Any]]],
    *,
    freshly_quoted: Optional[Set[int]] = None,
    freshly_closed: Optional[Set[int]] = None,
) -> List[List[Dict[str, Any]]]:
    """조회 실패·다른 옵션은 기존 버튼 유지. 정확히 매칭된 링크만 바꾼다."""
    by_link: Dict[str, List[Dict[str, Any]]] = {}
    for item in items:
        link = str(item.get("deeplink") or "").strip()
        if _is_official_coupang_affiliate_url(link) or toss_sharelink.is_official_toss_sharelink(link):
            by_link.setdefault(link, []).append(item)

    new_kb: List[List[Dict[str, Any]]] = []
    for row in inline_kb or []:
        new_row = []
        for btn in row:
            b = dict(btn)
            matched = by_link.get(str(b.get("url") or "").strip(), [])
            if len(matched) == 1:
                it = matched[0]
                text = str(b.get("text") or "")
                number = re.search(r"^(?:\[마감\] )?([1-4]\ufe0f?\u20e3)\s*", text)
                prefix = f"{number[1]} " if number else ""
                title = str(it.get("short_title") or shorten_card_title(str(it.get("clean_title") or ""), 13))
                fresh = freshly_quoted is None or id(it) in freshly_quoted
                price = int(it.get("quoted_price") or 0)
                basis = int(it.get("orig_price") or 0)
                sale = int(it.get("sale_price") or 0)
                comparable = (
                    str(it.get("source") or "").strip().lower() in _COUPANG_API_PRICE_REFRESH_SOURCES
                    and not it.get("price_condition") and not it.get("shipping_fee")
                )
                restored = comparable and fresh and basis > sale > 0 and price >= basis
                closed = it.get("closed") and id(it) in (freshly_closed or set())
                # 신규 마감 표시에는 원래 판매자까지 고정된 조회 결과만 사용한다.
                vendor_locked = ":vid:" in _price_lookup_key(it)
                if _ENABLE_CHANNEL_STATUS_BUTTONS and (closed or (restored and vendor_locked)):
                    suffix = f" · 조회 {price:,}원" if restored else ""
                    b["text"] = f"[마감] {prefix}{title}{suffix}"
                    b.pop("style", None)
                elif comparable and fresh and price and not it.get("closed") and it.get("quote_time"):
                    discount = " (가격 원복)" if 0 < basis <= price else ""
                    if basis > price:
                        rate = (basis - price) * 100 // basis
                        if has_verified_market_baseline(it) or rate < 50:
                            discount = f" ({rate}%↓)"
                    b["text"] = f"{prefix}{title} · 쿠팡 조회 {price:,}원{discount} · {it['quote_time']}"
                    if text.startswith("[마감] "):
                        b["style"] = "success"
            new_row.append(b)
        new_kb.append(new_row)
    return new_kb


# An adapter must prove exact equality with the live caption (text + formatting)
# and conditionally write it as one operation. Telegram Bot API has no such
# primitive; production supplies no adapter and stays on reply-markup only.
ConditionalCaptionEdit = Callable[[str, int, str, str, List[List[Dict[str, Any]]]], bool]


def _build_posted_caption_patch(
    caption: str, items: List[Dict[str, Any]], freshly_quoted: Set[int], freshly_closed: Set[int],
) -> str:
    """안전한 어댑터에 전달할 새 자동 단건 글만 만들고, 실제 전송은 하지 않는다."""
    if not caption or len(items) != 1:
        return ""
    item = items[0]
    if item.get("caption_template") != "auto-single-v1":
        return ""
    if id(item) not in freshly_closed and id(item) not in freshly_quoted:
        return ""
    sale = int(item.get("sale_price") or 0)
    basis = int(item.get("orig_price") or 0)
    live = int(item.get("verified_live_price") or 0) if id(item) in freshly_quoted else 0
    if live and ":vid:" not in _price_lookup_key(item):
        return ""
    restored = basis > sale > 0 and live >= basis
    if item.get("closed") or restored:
        title = html.escape(str(item.get("clean_title") or "")[:120], quote=False)
        amount = f" · 현재 조회 {live:,}원" if live else ""
        return f"<b>[마감] {title}</b>\n{TOP_DISCLOSURE_HTML}\n특가 종료{amount}"
    # 이미 갱신된 캡션이 발송가로 되돌아올 때에도 재계산한다.
    if live < 1000 or (live == sale and not item.get("caption_refreshed")):
        return ""
    display = dict(
        item, sale_price=live, is_30d_low=False, observed_low_label="", evidence_badge="",
        discount_rate=(basis - live) * 100 // basis if basis > live else 0,
    )
    return format_flyer_caption_and_buttons([display])[0]


_TOSS_CLOSURE_SOURCE_MAP = {
    "toss_jirum": "jirum",
    "toss_whatdeal": "whatdeal",
    "toss_dealbago": "dealbago_comm",
    "toss_ohmyget": "ohmyget",
    "toss_hotdealmoeum": "hotdealmoeum",
    "toss_arca": "arca",
    "toss_ppomppu": "ppomppu",
    "toss_eomisae": "eomisae",
    "toss_ruliweb": "ruliweb",
    "toss_clien": "clien",
    "toss_dealbada": "dealbada",
    "toss_etoland": "etoland",
    "toss_dogdrip": "dogdrip",
}


def _is_toss_posted_item(it: Dict[str, Any]) -> bool:
    item_src = str(it.get("source") or "").strip().lower()
    return (
        str(it.get("mall") or "").strip().lower() == "toss"
        or item_src.startswith("toss_")
        or toss_sharelink.is_official_toss_sharelink(str(it.get("deeplink") or ""))
    )


def _prepend_closed_caption_tag(caption: str) -> str:
    """원문을 보존한 채 제목 줄 맨 앞에 <b>[마감]</b> 만 추가한다(상단 제휴 고지 위치 유지·중복·길이초과 방지)."""
    raw = str(caption or "").strip()
    if not raw:
        return ""
    lines = raw.splitlines()
    if lines[0].startswith("<blockquote>") and "쿠팡 파트너스" in lines[0]:
        target = next((i for i in range(1, len(lines)) if lines[i].strip()), None)
        if target is None or lines[target].lstrip().startswith(("<b>[마감]", "[마감]")):
            return ""
        lines[target] = f"<b>[마감]</b> {lines[target]}"
        updated = "\n".join(lines)
    else:
        if raw.startswith(("<b>[마감]", "[마감]")):
            return ""
        updated = f"<b>[마감]</b> {raw}"
    return updated if len(updated) <= 1024 else ""


def check_and_mark_closed_posts(
    hours: int = 26,
    min_recheck_min: int = 30,
    limit: int = 8,
    *,
    edit_caption_if_unchanged: Optional[ConditionalCaptionEdit] = None,
    failover_active: bool = False,
) -> int:
    """종료 및 현재가를 동기화한다. 기본 동작은 운영자 캡션을 건드리지 않는다."""
    is_gha = bool(os.getenv("GITHUB_ACTIONS"))
    scope = "remote" if is_gha else "local"
    fetch_limit = max(limit, 15) if (is_gha and limit == 8) else limit
    posts = fetch_active_posted_messages(
        hours=hours, min_recheck_min=min_recheck_min, limit=fetch_limit,
        closure_order=scope,
        **({"allow_quote": False} if _SEARCH_API_CALLS_THIS_RUN >= COUPANG_SEARCH_BUDGET_PER_RUN else {}),
    )
    if not posts:
        return 0
    edited_cnt = 0
    cross_db_checks = 0
    cross_db_enabled = os.getenv("ENABLE_CROSS_SOURCE_LIVE_PRICE_CHECK", "1" if is_gha else "0") == "1"
    for selected in posts:
        mid = int(selected.get("message_id", 0) or 0)
        if not mid:
            continue
        started = time.monotonic()
        # The client returns no closure rows if the Worker lacks protocol v2.
        # Unversioned rows exist only for local injected/offline fixtures.
        leased = selected.get("_check_protocol") == 2
        post = claim_post_check(mid, scope, min_recheck_min) if leased else selected
        if not post:
            continue
        lease = str(post.get("_lease_token") or "")
        if leased and not lease:
            continue
        attempted = False
        persisted = False
        pending_write = False
        try:
            chat_id = str(post.get("chat_id") or CHANNEL_ID)
            items = [dict(it) for it in post.get("items") or []]
            newly_closed = False
            freshly_closed: Set[int] = set()
            freshly_quoted: Set[int] = set()
            previous_mismatch = [bool(it.get("price_mismatch")) for it in items]
            if not items:
                continue
            for it in items:
                if it.get("closed"):
                    continue
                item_src = str(it.get("source") or "").strip().lower()
                source_url = str(it.get("source_url") or "")
                if _is_toss_posted_item(it):
                    raw_end_at = str(it.get("deal_end_at") or "").strip()
                    has_valid_end_at = False
                    if raw_end_at:
                        try:
                            end_dt_kst = _to_kst_dt(datetime.fromisoformat(raw_end_at.replace("Z", "+00:00")))
                            has_valid_end_at = True
                            if datetime.now(KST) >= end_dt_kst:
                                attempted = True
                                it["closed"] = True
                                freshly_closed.add(id(it))
                                newly_closed = True
                                pending_write = True
                                continue
                        except Exception:
                            pass
                    if not has_valid_end_at and it.get("ends_today"):
                        posted_raw = str(post.get("posted_at") or "").strip()
                        if posted_raw:
                            try:
                                posted_dt_kst = _to_kst_dt(datetime.fromisoformat(posted_raw.replace("Z", "+00:00")))
                                if posted_dt_kst.date() < datetime.now(KST).date():
                                    attempted = True
                                    it["closed"] = True
                                    freshly_closed.add(id(it))
                                    newly_closed = True
                                    pending_write = True
                                    continue
                            except Exception:
                                pass
                    mapped_src = _TOSS_CLOSURE_SOURCE_MAP.get(item_src)
                    if not mapped_src or not source_url.startswith(("https://", "http://")):
                        continue
                    if is_gha and mapped_src in ({"arca", "jirum", "eomisae", "dogdrip"} if failover_active else {"arca", "jirum", "eomisae", "etoland", "dogdrip", "hotdealmoeum"}):
                        continue
                    attempted = True
                    closed_res = _is_source_post_closed(mapped_src, source_url, "")
                    if closed_res is True:
                        it["closed"] = True
                        freshly_closed.add(id(it))
                        newly_closed = True
                        pending_write = True
                    continue
                _gha_skip_srcs = (
                    {"arca", "fmkorea", "dogdrip", "jirum", "coolenjoy", "city", "eomisae", "toss_dogdrip"}
                    if failover_active
                    else {"arca", "fmkorea", "etoland", "dogdrip", "jirum", "coolenjoy", "city", "eomisae", "toss_etoland", "toss_dogdrip", "toss_hotdealmoeum"}
                )
                skip_native_closure = is_gha and item_src in _gha_skip_srcs
                can_cross_db = (
                    cross_db_enabled
                    and item_src != "dealbago"
                    and cross_db_checks < 4
                    and not it.get("price_condition")
                    and not it.get("shipping_fee")
                    and bool(_price_lookup_key(it))
                    and not _is_http_block_cooldown(_is_source_blocked_this_run("dealbago", get_price_db()))
                )
                if skip_native_closure and not can_cross_db:
                    # The KR runner is responsible for these original sources.
                    continue
                if not skip_native_closure:
                    if item_src not in {"lowchart", "jirum", "dealbago", "dealbago_comm", "whatdeal", "ohmyget", "dealbada", *_COMMUNITY_HEADINGS}:
                        continue
                    if not source_url.startswith(("https://", "http://")):
                        continue
                    attempted = True
                    closed_res = _is_source_post_closed(item_src, source_url, str(it.get("option_key") or ""))
                else:
                    closed_res = None
                if closed_res is True:
                    it["closed"] = True
                    freshly_closed.add(id(it))
                    newly_closed = True
                    pending_write = True
                elif item_src == "dealbago" and closed_res is False:
                    live_db_price = _fetch_dealbago_live_price(it)
                    if _update_price_mismatch(it, live_db_price):
                        it["quoted_price"] = live_db_price
                        freshly_quoted.add(id(it))
                        pending_write = True
                elif can_cross_db and closed_res is not True:
                    attempted = True
                    cross_db_checks += 1
                    live_db_price = _fetch_dealbago_live_price(it, allow_canonical_url=True)
                    if live_db_price >= 1000:
                        if _update_price_mismatch(it, live_db_price):
                            it["quoted_price"] = live_db_price
                            freshly_quoted.add(id(it))
                            pending_write = True
                    elif live_db_price == -1:
                        if item_src == "ohmyget":
                            it["closed"] = True
                            freshly_closed.add(id(it))
                            newly_closed = True
                            pending_write = True
                        elif not it.get("price_mismatch"):
                            it["price_mismatch"] = True
                            it["price_check_status"] = "mismatch"
                            pending_write = True
            current_kb = list(post.get("inline_kb") or [])
            urls = {b.get("url") for row in current_kb for b in row if b.get("url")}
            # 최신(2시간 이내) 게시물은 최대 2개 상품, 기존 게시물은 1개씩 오래 조회하지 않은 순서로 확인한다.
            candidates = [
                it for it in items
                if not it.get("closed")
                and str(it.get("source") or "").strip().lower() in _COUPANG_API_PRICE_REFRESH_SOURCES
                and it.get("deeplink") in urls
                and it.get("product_id")
                and (":vid:" in str(it.get("option_key") or "") or ":iid:" in str(it.get("option_key") or ""))
            ]
            if candidates:
                now_check = datetime.now(KST)
                max_checks = 1
                posted_raw = str(post.get("posted_at") or "").strip()
                if posted_raw:
                    try:
                        posted_dt = _to_kst_dt(datetime.fromisoformat(posted_raw.replace("Z", "+00:00")))
                        if (now_check - posted_dt).total_seconds() <= 7200:
                            max_checks = 2
                    except Exception:
                        pass
                ordered_cands = sorted(candidates, key=lambda it: it.get("price_checked_at") or 0)
                for target in ordered_cands[:max_checks]:
                    if _SEARCH_API_CALLS_THIS_RUN >= COUPANG_SEARCH_BUDGET_PER_RUN:
                        break
                    # 이전 회차의 가격은 이번 회차의 조회 성공으로 쓰지 않는다.
                    target.pop("verified_live_price", None)
                    before_calls = _SEARCH_API_CALLS_THIS_RUN
                    _refresh_posted_price(target, now_check)
                    if _SEARCH_API_CALLS_THIS_RUN > before_calls:
                        attempted = True
                    if target.get("verified_live_price"):
                        attempted = True
                        freshly_quoted.add(id(target))
                        pending_write = True
            if not newly_closed and not freshly_quoted and not pending_write:
                continue
            # Leave a one minute margin before the Worker's four minute lease expires.
            if lease and time.monotonic() - started > 180:
                continue

            next_kb = _posted_reply_markup(items, current_kb, freshly_quoted=freshly_quoted, freshly_closed=freshly_closed)
            kb_changed = next_kb != current_kb
            all_closed = all(bool(it.get("closed")) for it in items)
            caption_update: Dict[str, Any] = {}
            if edit_caption_if_unchanged is not None:
                expected = str(post.get("caption") or "")
                replacement = _build_posted_caption_patch(expected, items, freshly_quoted, freshly_closed)
                if replacement and replacement != expected:
                    try:
                        if edit_caption_if_unchanged(chat_id, mid, expected, replacement, next_kb):
                            items[0]["caption_refreshed"] = True
                            caption_update["caption"] = replacement
                    except Exception as exc:
                        logger.warning("안전한 캡션 갱신 보류 (%s)", type(exc).__name__)
            if (
                not caption_update
                and edit_caption_if_unchanged is None
                and _ENABLE_CHANNEL_STATUS_BUTTONS
                and newly_closed
                and all_closed
                and items
                and all(it.get("caption_template") in {"auto-single-v1", "auto-batch-v1", "auto-toss-v1"} for it in items)
            ):
                next_caption = _prepend_closed_caption_tag(str(post.get("caption") or ""))
                if next_caption:
                    if edited_cnt > 0:
                        time.sleep(0.5)
                    if all(_is_toss_posted_item(it) for it in items):
                        toss_url = str(items[0].get("deeplink") or "").strip()
                        preview_opts = (
                            toss_sharelink.build_toss_link_preview_options(toss_url)
                            if toss_sharelink.is_official_toss_sharelink(toss_url)
                            else None
                        )
                        if edit_telegram_text(chat_id, mid, next_caption, next_kb, link_preview_options=preview_opts):
                            caption_update["caption"] = next_caption
                    elif edit_telegram_caption(chat_id, mid, next_caption, next_kb):
                        caption_update["caption"] = next_caption
            if kb_changed and not caption_update:
                if edited_cnt > 0:
                    time.sleep(0.5)
                if not edit_telegram_reply_markup(chat_id, mid, next_kb):
                    logger.warning("상품 버튼 수정 실패, 다음 점검에서 재시도 (msg=%s)", mid)
                    continue
            mismatch_changed = previous_mismatch != [bool(it.get("price_mismatch")) for it in items]
            lease_fields = (
                {"lease_token": lease, "sync_board": bool(mismatch_changed or newly_closed or kb_changed or caption_update)} if lease else {}
            )
            if update_posted_message(mid, items=items, inline_kb=next_kb, all_closed=all_closed, **caption_update, **lease_fields):
                persisted = True
                edited_cnt += int(newly_closed or kb_changed or bool(caption_update))
            else:
                logger.warning("상품 상태 D1 동기화 실패, 다음 점검에서 재시도 (msg=%s)", mid)
        finally:
            if lease:
                # An observation that could not be saved should stay due on
                # the very next ordinary run, without bypassing Search caps.
                record_post_check_attempt(
                    mid, scope=scope, lease_token=lease,
                    attempted=attempted and (not pending_write or persisted),
                )
            elif attempted and not newly_closed and not freshly_quoted:
                record_post_check_attempt(mid)
    return edited_cnt


def _is_official_coupang_affiliate_url(url: str) -> bool:
    u = str(url or "").strip()
    return bool(re.match(r"^https://link\.coupang\.com/(?:a/[A-Za-z0-9_-]+|re/AFFSDP\?)", u))


def _extract_caption_item_fallback(caption: str, idx: int, item_count: int) -> Dict[str, str]:
    """D1 items_json에 누락된 배송조건·비교기준·단가를 기존 전단지 HTML 캡션에서 복원한다."""
    text = str(caption or "")
    out = {"comparison_label": "", "shipping_label": "", "unit_info": ""}
    if not text:
        return out
    block = text
    if item_count > 1:
        m_blk = re.search(rf"<b>\s*{idx + 1}[\uFE0F\u20E3]*([\s\S]*?)(?=<b>\s*{idx + 2}[\uFE0F\u20E3]*|<i>※|$)", text)
        if m_blk:
            block = m_blk.group(0)

    m_comp = re.search(r"(3주 평균|30일 평균|최근 \d{1,3}일 관측 평균|최근 \d{1,2}일 관측 중앙값|\d{1,3}일 평균|관측 평균|30일 관측 중앙값|이전 관측 중앙값|30일 중앙값|동종 평균단가)\s*(?:<s>|대비|보다|\d[\d,]*원)", block)
    if m_comp:
        out["comparison_label"] = m_comp.group(1)
    elif item_count == 1:
        m_hdr = re.search(r"\[(3주 평균|30일 평균|최근 \d{1,3}일 관측 평균|최근 \d{1,2}일 관측 중앙값|\d{1,3}일 평균|관측 평균|30일 관측 중앙값|이전 관측 중앙값|30일 중앙값|동종 평균단가)(?:보다| 대비|\s*\d)", text)
        if m_hdr:
            out["comparison_label"] = m_hdr.group(1)

    m_paid = re.search(r"배송비\s*[\d,]+원", block)
    if ROCKET_FRESH_MIN_ORDER_LABEL in block:
        out["shipping_label"] = ROCKET_FRESH_MIN_ORDER_LABEL
    elif ROCKET_FRESH_FREE_LABEL in block:
        out["shipping_label"] = ROCKET_FRESH_FREE_LABEL
    elif "로켓프레시" in block:
        out["shipping_label"] = ROCKET_FRESH_MIN_ORDER_LABEL
    elif "로켓와우 무료배송" in block:
        out["shipping_label"] = "로켓와우 무료배송"
    elif "로켓 무료배송" in block:
        out["shipping_label"] = "로켓 무료배송"
    elif "와우 무료배송" in block:
        out["shipping_label"] = "와우 무료배송"
    elif m_paid:
        out["shipping_label"] = m_paid.group(0)
    elif "조건부 무료배송" in block:
        out["shipping_label"] = "조건부 무료배송"
    elif "조건부 무료" in block:
        out["shipping_label"] = "조건부 무료"
    elif "무료배송" in block:
        out["shipping_label"] = "무료배송"
    elif "로켓배송" in block:
        out["shipping_label"] = "로켓배송"

    m_unit = re.search(
        r"·\s*((?:100g|100ml|100매|100장|1kg|1L|1?(?:개|매|장|봉|병|캔|롤|포|팩|캡슐|마리|정|알|구|입|통|박스))당\s*[\d,]+원)",
        block,
    )
    if m_unit:
        out["unit_info"] = m_unit.group(1).strip()
    return out


def build_evening_best_candidates(
    now_dt: Optional[datetime] = None,
    hours: int = 18,
    max_items: int = 4,
) -> List[Dict[str, Any]]:
    """D1 미종료 활성 게시물 중 공식 쿠팡 링크를 유지한 저녁 마감 전 베스트 후보를 선정한다."""
    posts = fetch_active_posted_messages(hours=hours, min_recheck_min=0, limit=15) or []
    scored: List[Tuple[int, Dict[str, Any]]] = []
    seen_pids: Set[str] = set()
    for post in posts:
        if not isinstance(post, dict) or post.get("all_closed"):
            continue
        post_items = post.get("items") or []
        post_cap = str(post.get("caption") or "")
        for idx, it in enumerate(post_items):
            if not isinstance(it, dict) or it.get("closed"):
                continue
            src = str(it.get("source") or "").strip().lower()
            if src == "goldbox":
                continue
            deeplink = str(it.get("deeplink") or "").strip()
            if not _is_official_coupang_affiliate_url(deeplink):
                continue
            pid = str(it.get("product_id") or "").strip()
            dedup_k = pid or deeplink
            if dedup_k in seen_pids:
                continue
            seen_pids.add(dedup_k)

            sale_p = int(it.get("sale_price", 0) or 0)
            orig_p = int(it.get("orig_price", 0) or 0)
            disc_r = int(it.get("discount_rate", 0) or 0)
            quoted_p = int(it.get("quoted_price", 0) or 0)
            if quoted_p >= 1000 and orig_p > 0 and quoted_p >= orig_p:
                continue
            if sale_p < 1000:
                continue

            clean_t = clean_display_title(str(it.get("clean_title") or it.get("short_title") or "쿠팡 핫딜"))
            cap_fb = _extract_caption_item_fallback(post_cap, idx, len(post_items))
            comp_label = str(it.get("comparison_label") or "").strip() or cap_fb["comparison_label"]
            if not comp_label and orig_p > sale_p >= 1000 and disc_r > 0:
                if src in ("jirum", "dealbago", "lowchart", "goldbox_auto", "rank_surge"):
                    comp_label = "관측 평균"
                elif src == "unit_anomaly":
                    comp_label = "동종 평균단가"
                elif src == "direct_tracker":
                    comp_label = ""
            ship_label = str(it.get("shipping_label") or "").strip() or cap_fb["shipping_label"]
            unit_info = str(it.get("unit_info") or "").strip() or cap_fb["unit_info"]
            raw_cat = str(it.get("category") or "").strip().lower()
            raw_bf = str(it.get("broad_field") or "").strip().lower()
            category = raw_cat if raw_cat and raw_cat != "general" else classify_deal_category(clean_t, "")
            broad_field = raw_bf if raw_bf and raw_bf != "general" else classify_broad_field(clean_t, "")

            score = disc_r
            if src == "jirum":
                score += 25
            elif src == "arca":
                score += 12
            if disc_r >= 35:
                score += 20
            if sale_p >= 100_000:
                score += 15
            if unit_info:
                score += 5

            scored.append((
                score,
                {
                    "deal_id": str(it.get("deal_id") or ""),
                    "product_id": pid,
                    "option_key": str(it.get("option_key") or ""),
                    "source": src or "arca",
                    "source_url": str(it.get("source_url") or ""),
                    "item_id": str(it.get("item_id") or ""),
                    "shipping_type": str(it.get("shipping_type") or ""),
                    "track": "A",
                    "comparison_label": comp_label,
                    "observed_days": int(it.get("observed_days") or 0),
                    "category": category,
                    "broad_field": broad_field,
                    "clean_title": clean_t,
                    "short_title": str(it.get("short_title") or shorten_card_title(clean_t)),
                    "orig_price": orig_p,
                    "sale_price": sale_p,
                    "discount_rate": disc_r,
                    "unit_info": unit_info,
                    "shipping_label": ship_label,
                    "price_condition": str(it.get("price_condition") or "").strip(),
                    "reaction_text": "",
                    "deeplink": deeplink,
                    "img_url": str(it.get("img_url") or "").strip() or None,
                    "votes": 0,
                    "comments": 0,
                },
            ))
    scored.sort(key=lambda pair: (pair[0], int(pair[1].get("sale_price", 0) or 0)), reverse=True)
    return [row for _, row in scored[:max(1, int(max_items or 4))]]


def run_top_clicks_recap_if_evening(
    seen: Set[str],
    quota: Dict[str, Any],
    now_dt: Optional[datetime] = None,
) -> int:
    """매일 저녁 20시 당일 미종료 활성 핫딜 중 공식 쿠팡 링크 베스트 TOP 4 앵콜 전단지 1회 송출."""
    if not ENABLE_TOP_CLICKS_RECAP and "--force-top-clicks" not in sys.argv:
        return 0
    now = now_dt or datetime.now(KST)
    today_str = now.strftime("%Y%m%d")
    recap_key = f"evening_best_{today_str}"
    if "--force-top-clicks" not in sys.argv:
        if now.hour != 20 or now.minute < 25 or recap_key in seen:
            return 0

    selected = build_evening_best_candidates(now_dt=now, hours=18, max_items=4)
    if len(selected) < 2:
        return 0

    try:
        for it in selected:
            _refresh_expired_arca_image(it, time.time())
        _ensure_batch_price_history_points(selected, price_db=get_price_db(), now_dt=now)
        png_bytes = render_hotdeal_flyer(selected, coupang_api=coupang_api)
        caption, inline_kb = format_flyer_caption_and_buttons(
            selected,
            include_bot_footer=True,
            batch_mode="evening_best",
        )
    except Exception as e:
        logger.warning(f"저녁 베스트 TOP4 전단지 렌더링 실패: {e}")
        return 0

    gate_ok, caption, gate_notes = validate_and_sanitize_caption_before_publish(caption, selected)
    if gate_notes and gate_ok:
        logger.info("🧹 [저녁 베스트 게시 전 검사 보정] %s", ",".join(gate_notes))
    if not gate_ok:
        logger.warning("🚫 [저녁 베스트 게시 전 검사 차단] 사유=%s", ",".join(gate_notes))
        return 0
    if not send_telegram_photo_bytes(CHANNEL_ID, png_bytes, caption, inline_kb):
        return 0

    seen.add(recap_key)
    save_seen(seen)
    logger.info(f"🌙 [저녁 베스트 TOP {len(selected)} 앵콜 송출 완료]")
    time.sleep(2)
    return 1


def fetch_telegram_channel_member_count(chat_id: str = CHANNEL_ID) -> Optional[int]:
    """Telegram getChatMemberCount로 현재 채널 구독자 수 조회."""
    if not BOT_TOKEN or not chat_id:
        return None
    try:
        res = requests.get(
            f"https://api.telegram.org/bot{BOT_TOKEN}/getChatMemberCount",
            params={"chat_id": str(chat_id)},
            timeout=6,
        ).json()
        if res.get("ok") and isinstance(res.get("result"), int):
            return int(res["result"])
    except Exception as e:
        logger.warning("채널 구독자 수 조회 실패 (%s)", type(e).__name__)
    return None


def format_member_growth_dm(res: Dict[str, Any], channel_label: str = "오늘의 핫딜") -> str:
    """구독자 증가/마일스톤 돌파 관리자 알림 DM HTML 생성."""
    cnt = int(res.get("count", 0) or 0)
    delta = int(res.get("delta", 0) or 0)
    today_net = int(res.get("today_net", 0) or 0)
    milestone = int(res.get("milestone", 0) or 0)
    ms_line = _MEMBER_MILESTONE_HINTS.get(milestone) or (f"🎉 <b>{milestone:,}명 돌파!!</b>" if milestone > 0 else "")
    net_str = f"+{today_net:,}명" if today_net >= 0 else f"{today_net:,}명"
    header = f"🎉 <b>[{esc(channel_label)} 구독자 +{delta:,}]</b> 현재 <b>{cnt:,}명</b>!"
    lines = [header]
    if ms_line:
        lines.append(ms_line)
    lines.append(f"• 오늘 순증: <b>{net_str}</b>")
    return "\n".join(lines)


def check_and_notify_channel_members(now_dt: Optional[datetime] = None) -> bool:
    """로컬 봇 백업 겸 주기적 채널 인원 카운트 체크 — 증가 시 관리자 DM 발송."""
    target_admin = str(ADMIN_CHAT_ID or "").strip()
    if not target_admin:
        return False
    cnt = fetch_telegram_channel_member_count(CHANNEL_ID)
    if cnt is None:
        return False
    res = report_channel_member_count(cnt)
    if not res or int(res.get("delta", 0) or 0) <= 0:
        return False
    cur_dt = now_dt or datetime.now(KST)
    quiet = is_quiet_hours(cur_dt)
    dm_text = format_member_growth_dm(res, "오늘의 핫딜")
    ok = bool(send_telegram(chat_id=target_admin, text=dm_text, disable_notification=quiet))
    if ok:
        logger.info(f"🎉 [채널 구독자 증가 DM] +{res['delta']} -> 현재 {res['count']}명")
    return ok


def run_daily_report_if_night(seen: Set[str]) -> int:
    now = datetime.now(KST)
    today_str = now.strftime("%Y%m%d")
    report_key = f"report_{today_str}"

    if "--force-report" not in sys.argv:
        if now.hour != 23:
            return 0
        if report_key in seen:
            return 0

    logger.info("📊 일일·월간 파트너스 매출 결산 리포트 생성 중...")
    month_start = now.strftime("%Y%m01")
    week_start = (now - timedelta(days=6)).strftime("%Y%m%d")

    try:
        comm_month_res = coupang_api.get_commission_report(start_date=month_start, end_date=today_str)
        comm_month_rows = (comm_month_res or {}).get("data", []) or []

        if week_start < month_start:
            comm_week_res = coupang_api.get_commission_report(start_date=week_start, end_date=today_str)
            comm_week_rows = (comm_week_res or {}).get("data", []) or []
        else:
            comm_week_rows = []

        prev_comm_rows: List[Dict[str, Any]] = []
        prev_month_num = 0
        if now.day <= 3:
            prev_end_dt = now.replace(day=1) - timedelta(days=1)
            prev_month_num = prev_end_dt.month
            try:
                prev_res = coupang_api.get_commission_report(
                    start_date=prev_end_dt.strftime("%Y%m01"),
                    end_date=prev_end_dt.strftime("%Y%m%d"),
                )
                prev_comm_rows = (prev_res or {}).get("data", []) or []
            except Exception as prev_err:
                logger.warning("전월 확정 마감 조회 생략 (%s)", type(prev_err).__name__)

        order_res = coupang_api.get_order_report(start_date=week_start, end_date=today_str)
        order_items = (order_res or {}).get("data", []) or []

        m_stats = summarize_partner_stats(comm_month_rows, order_items)
        w_stats = summarize_partner_stats(comm_week_rows, order_items) if comm_week_rows else m_stats
        prev_stats = summarize_partner_stats(prev_comm_rows) if prev_comm_rows else None

        def _has_activity(b: Dict[str, int]) -> bool:
            return any(b.get(k, 0) != 0 for k in ("clicks", "orders", "cancels", "gmv", "commission"))

        def _fmt_period_line(label: str, b: Dict[str, int]) -> str:
            cancels = int(b.get("cancels", 0) or 0)
            cancel_part = f"·취소 {cancels:,}" if cancels > 0 else ""
            return (
                f"• <b>{label}</b>: 판매액 <b>{b['gmv']:,}원</b> / 수익 <b>{b['commission']:,}원</b> "
                f"(주문 {b['orders']:,}건{cancel_part} · 클릭 {b['clicks']:,}회)"
            )

        def _fmt_month_growth_line(stats: Dict[str, Any]) -> str:
            latest_d = str(stats.get("latest_date") or "")
            if not latest_d:
                return ""
            lt = stats.get("latest_total") or {}
            tot = stats.get("total") or {}
            l_md = f"{latest_d[4:6]}/{latest_d[6:8]}" if len(latest_d) == 8 else latest_d
            l_gmv = int(lt.get("gmv", 0) or 0)
            l_comm = int(lt.get("commission", 0) or 0)
            l_ord = int(lt.get("orders", 0) or 0)
            l_clk = int(lt.get("clicks", 0) or 0)
            prev_gmv = int(tot.get("gmv", 0) or 0) - l_gmv
            prev_comm = int(tot.get("commission", 0) or 0) - l_comm
            if l_gmv != 0 or l_comm != 0 or l_ord != 0:
                g_s = f"+{l_gmv:,}원" if l_gmv >= 0 else f"{l_gmv:,}원"
                c_s = f"+{l_comm:,}원" if l_comm >= 0 else f"{l_comm:,}원"
                o_s = f" · 주문 +{l_ord:,}건" if l_ord > 0 else ""
                return f"  ↳ 직전 {prev_gmv:,}원 → <b>{g_s}</b> (수익 {prev_comm:,}원 → <b>{c_s}</b>{o_s} · {l_md} 반영)"
            if l_clk > 0:
                return f"  ↳ 직전 대비 변동 없음 (클릭 +{l_clk:,}회 · {l_md} 반영)"
            return ""

        latest_src = m_stats if m_stats["latest_date"] else w_stats
        latest_date = latest_src["latest_date"]
        summary_lines: List[str] = []
        if latest_date:
            l_md_top = f"{latest_date[4:6]}/{latest_date[6:8]}" if len(latest_date) == 8 else latest_date
            summary_lines.append(_fmt_period_line(f"📅 {l_md_top} 하루 실적", latest_src["latest_total"]))
        summary_lines.append(
            _fmt_period_line(f"{now.month}월 누적 ({now.month}/1~{now.month}/{now.day})", m_stats["total"])
        )
        m_growth_line = _fmt_month_growth_line(m_stats)
        if m_growth_line:
            summary_lines.append(m_growth_line)
        if prev_stats and _has_activity(prev_stats["total"]):
            summary_lines.append(_fmt_period_line(f"{prev_month_num}월 확정 마감", prev_stats["total"]))
        summary_block = "💰 <b>판매액·수익 요약</b>\n" + "\n".join(summary_lines)

        if _has_activity(m_stats["total"]):
            channel_split_block = format_channel_split_block(m_stats, f"채널별 분리 집계 ({now.month}월 누적)")
        elif prev_stats and _has_activity(prev_stats["total"]):
            channel_split_block = format_channel_split_block(prev_stats, f"채널별 분리 집계 ({prev_month_num}월 확정 마감)")
        else:
            channel_split_block = ""

        tagged_orders = sorted(
            m_stats["tagged_orders"],
            key=lambda it: (str(it.get("date") or ""), int(round(float(it.get("gmv", 0) or 0)))),
            reverse=True,
        )
        latest_order_date = latest_date or max(
            (str(it.get("date") or "") for it in tagged_orders if len(str(it.get("date") or "")) == 8),
            default="",
        )
        latest_day_orders = (
            [it for it in tagged_orders if str(it.get("date") or "") == latest_order_date]
            if latest_order_date
            else []
        )
        order_ctags_rep: List[str] = []
        seen_ctag_rep: Set[str] = set()
        for it in latest_day_orders:
            ct = str(it.get("ctag") or "").strip()
            if ct.isdigit() and 4 <= len(ct) <= 20 and ct not in seen_ctag_rep:
                seen_ctag_rep.add(ct)
                order_ctags_rep.append(ct)
        ctag_map_rep = lookup_link_sources_by_product_ids(order_ctags_rep[:40]) if order_ctags_rep else {}

        def _build_latest_day_block(cap_chars: int) -> str:
            if not latest_order_date:
                return ""
            l_md = f"{latest_order_date[4:6]}/{latest_order_date[6:8]}" if len(latest_order_date) == 8 else latest_order_date
            if not latest_day_orders:
                return f"🧾 <b>[{l_md} 판매 품목 전체]</b>\n• 해당 일자 확정 주문 품목 없음"
            ld_gmv = sum(int(round(float(it.get("gmv", 0) or 0))) for it in latest_day_orders)
            ld_comm = sum(int(round(float(it.get("commission", 0) or 0))) for it in latest_day_orders)
            ld_lines = _format_detailed_order_lines(
                latest_day_orders,
                ctag_map_rep,
                max_items=30,
                max_chars=cap_chars,
                include_date=False,
                include_badge=False,
            )
            return (
                f"🧾 <b>[{l_md} 판매 품목 전체]</b> ({len(latest_day_orders):,}건 · <b>{ld_gmv:,}원</b> / 수익 {ld_comm:,}원)\n"
                + "\n".join(ld_lines)
            )

        latest_day_orders_block = _build_latest_day_block(2400)

        # 최근 확정일 집계 (월초에는 직전 달 말일 fallback 사용 -> 리포트 최하단 배치)
        daily_lines: List[str] = []
        if latest_date:
            l_tot = latest_src["latest_total"]
            l_tg = latest_src["latest_telegram"]
            l_pw = latest_src["latest_poliwiki"]
            l_fmt = f"{latest_date[:4]}.{latest_date[4:6]}.{latest_date[6:8]}" if len(latest_date) == 8 else latest_date
            daily_lines.extend([
                f"📌 <b>최근 확정일 실적 ({l_fmt})</b>",
                f"• 판매액 / 확정 수익: <b>{l_tot['gmv']:,}원</b> / <b>{l_tot['commission']:,}원</b>",
                f"• 주문/취소/클릭: <b>{l_tot['orders']:,}건</b> / {l_tot['cancels']:,}건 / {l_tot['clicks']:,}회",
            ])
            if (l_tg["clicks"] + l_tg["orders"] + l_pw["clicks"] + l_pw["orders"]) > 0:
                daily_lines.append(
                    f"• ✈️ 텔레그램: <b>{l_tg['gmv']:,}원</b> ({l_tg['orders']:,}건·수익 {l_tg['commission']:,}원) · "
                    f"🔖 출처 미확인: <b>{l_pw['gmv']:,}원</b> ({l_pw['orders']:,}건·수익 {l_pw['commission']:,}원)"
                )
        else:
            daily_lines.append("📌 <b>최근 확정일 실적</b>: 집계된 내역 없음")

        live_parts: List[str] = []
        try:
            m_info = fetch_channel_member_stats()
            m_cnt = int((m_info or {}).get("count", 0) or 0)
            if m_cnt > 0:
                m_net = int((m_info or {}).get("today_net", 0) or 0)
                m_net_str = f"+{m_net:,}명" if m_net > 0 else (f"{m_net:,}명" if m_net < 0 else "변동 없음")
                live_parts.append(f"👥 구독자 <b>{m_cnt:,}명</b> (오늘 {m_net_str})")
        except Exception:
            pass
        try:
            d1_sent = fetch_today_published_count(today_str)
            if isinstance(d1_sent, int):
                live_parts.append(f"📣 오늘 채널 발행 <b>{d1_sent:,}건</b>")
            else:
                q_info = load_post_quota()
                if isinstance(q_info, dict) and q_info.get("date") == today_str:
                    raw_sent = q_info.get("community_sent")
                    if isinstance(raw_sent, int):
                        live_parts.append(f"📣 오늘 채널 발행 <b>{raw_sent:,}건</b>")
        except Exception:
            pass
        if live_parts:
            daily_lines.append(f"• {' · '.join(live_parts)}")
        daily_bottom_block = "━━━━━━━━━━━━━━━━━━\n" + "\n".join(daily_lines)

        def _compose_report_msg(latest_block: str) -> str:
            sections = [
                f"📊 <b>[쿠팡 파트너스 일일·월간 매출 결산]</b>\n📅 리포트 일자: {now.strftime('%Y년 %m월 %d일')}",
                summary_block,
            ]
            if latest_block:
                sections.append(latest_block)
            if channel_split_block:
                sections.append(channel_split_block)
            sections.append(
                "※ <i>쿠팡 파트너스 API는 D+1~D+2 지연 집계 기준입니다.</i>"
            )
            sections.append(daily_bottom_block)
            return "\n\n".join(sections)

        detail_msg = _compose_report_msg(latest_day_orders_block)
        if len(detail_msg) > 3950 and latest_day_orders_block:
            detail_msg = _compose_report_msg(_build_latest_day_block(1600))

        compact_lines: List[str] = []
        if latest_date:
            lt = latest_src["latest_total"]
            l_md_top = f"{latest_date[4:6]}/{latest_date[6:8]}" if len(latest_date) == 8 else latest_date
            l_cancel = f"·취소 {int(lt.get('cancels', 0) or 0):,}" if int(lt.get("cancels", 0) or 0) > 0 else ""
            compact_lines.append(
                f"• <b>최근 확정({l_md_top})</b>: 주문 <b>{lt['orders']:,}건</b>{l_cancel} · "
                f"판매 <b>{lt['gmv']:,}원</b> / 수익 <b>{lt['commission']:,}원</b> (클릭 {lt['clicks']:,}회)"
            )
        m_tot = m_stats["total"]
        m_cancel = f"·취소 {int(m_tot.get('cancels', 0) or 0):,}" if int(m_tot.get("cancels", 0) or 0) > 0 else ""
        compact_lines.append(
            f"• <b>{now.month}월 누적</b>: 주문 <b>{m_tot['orders']:,}건</b>{m_cancel} · "
            f"판매 <b>{m_tot['gmv']:,}원</b> / 수익 <b>{m_tot['commission']:,}원</b> (클릭 {m_tot['clicks']:,}회)"
        )
        if prev_stats and _has_activity(prev_stats["total"]):
            p_tot = prev_stats["total"]
            compact_lines.append(
                f"• <b>{prev_month_num}월 확정 마감</b>: 주문 {p_tot['orders']:,}건 · "
                f"판매 <b>{p_tot['gmv']:,}원</b> / 수익 <b>{p_tot['commission']:,}원</b>"
            )
        if live_parts:
            compact_lines.append(f"• {' · '.join(live_parts)}")
        summary_msg = (
            f"📊 <b>[쿠팡 파트너스 일일·월간 매출 결산]</b> ({now:%m/%d})\n\n"
            + "\n".join(compact_lines)
            + "\n\n<i>※ 쿠팡 API D+1~D+2 지연 집계 · 품목·채널 상세는 아래 버튼에서 확인</i>"
        )

        target_channel = REPORT_CHANNEL_ID or ADMIN_CHAT_ID
        saved_snap = bool(save_settlement_report_snapshot("coupang", today_str, summary_msg, detail_msg))
        send_text = summary_msg if saved_snap else detail_msg
        send_kb = (
            [[{"text": "📋 상세 내역 보기", "callback_data": f"settle:detail:coupang:{today_str}"}]]
            if saved_snap
            else None
        )
        if send_telegram(chat_id=target_channel, text=send_text, inline_keyboard=send_kb):
            seen.add(report_key)
            save_seen(seen)
            logger.info("✅ 일일·월간 결산 리포트 전송 완료 (최근확정=%s, 요약=%s)", latest_date, saved_snap)
            return 1
    except Exception as e:
        logger.error("결산 리포트 조회 오류 (%s)", type(e).__name__)
    return 0


def _resolve_toss_report_channel() -> str:
    return TOSS_REPORT_CHANNEL_ID or REPORT_CHANNEL_ID or ADMIN_CHAT_ID


def load_toss_sales_tracker() -> Dict[str, Any]:
    if TOSS_TRACKER_FILE and os.path.exists(TOSS_TRACKER_FILE):
        try:
            with open(TOSS_TRACKER_FILE, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def save_toss_sales_tracker(data: Dict[str, Any]) -> None:
    clean = dict(data or {})
    if "notified_order_product_ids" in clean:
        ids = [str(x).strip() for x in (clean.get("notified_order_product_ids") or []) if str(x).strip()]
        clean["notified_order_product_ids"] = ids[-500:]
    try:
        parent = os.path.dirname(TOSS_TRACKER_FILE)
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp_path = TOSS_TRACKER_FILE + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(clean, fh, ensure_ascii=False, indent=2)
        os.replace(tmp_path, TOSS_TRACKER_FILE)
    except Exception as exc:
        logger.warning("토스 판매 추적 상태 저장 실패 (%s)", type(exc).__name__)


def _hash_toss_order_id(order_product_id: str) -> str:
    """토스 orderProductId를 D1 저장용 HMAC-SHA256 해시로 변환한다(평문 주문번호 저장 금지)."""
    raw = str(order_product_id or "").strip()
    return hash_order_key(f"toss:{raw}") if raw else ""


def _build_d1_toss_sales_payload(tracker: Dict[str, Any]) -> Dict[str, Any]:
    """D1 전송 페이로드에서 평문 notified_order_product_ids를 완전히 제거한다."""
    raw_hashes = [str(x).strip().lower() for x in (tracker.get("notified_order_hashes") or []) if str(x).strip()]
    hex_hashes = [h for h in dict.fromkeys(raw_hashes) if re.fullmatch(r"[0-9a-f]{16,128}", h)]
    payload: Dict[str, Any] = {
        "notified_order_hashes": hex_hashes[-500:],
        "last_daily_report_date": str(tracker.get("last_daily_report_date") or "").strip(),
        "month": str(tracker.get("month") or "").strip(),
        "month_milestone_step": max(0, int(tracker.get("month_milestone_step", 0) or 0)),
        "milestone_retry_pending": bool(tracker.get("milestone_retry_pending")),
    }
    return payload


def _load_merged_toss_sales_tracker() -> Dict[str, Any]:
    """로컬 JSON과 D1 토스 판매 상태를 병합한다(로컬 레거시 평문 ID는 해시로 승격)."""
    local = load_toss_sales_tracker()
    remote = fetch_toss_sales_state() or {}
    if not isinstance(remote, dict):
        remote = {}

    hashes: List[str] = []
    for src_obj in (remote, local):
        for h in (src_obj.get("notified_order_hashes") or []):
            hs = str(h or "").strip().lower()
            if re.fullmatch(r"[0-9a-f]{16,128}", hs) and hs not in hashes:
                hashes.append(hs)
    legacy_plain = [str(x).strip() for x in (local.get("notified_order_product_ids") or []) if str(x).strip()]
    for opid in legacy_plain:
        hs = _hash_toss_order_id(opid)
        if hs and hs not in hashes:
            hashes.append(hs)

    l_month = str(local.get("month") or "").strip()
    r_month = str(remote.get("month") or "").strip()
    if l_month and r_month and l_month == r_month:
        eff_month = l_month
        eff_step = max(
            int(local.get("month_milestone_step", 0) or 0),
            int(remote.get("month_milestone_step", 0) or 0),
        )
        eff_retry = bool(local.get("milestone_retry_pending") or remote.get("milestone_retry_pending"))
    elif r_month > l_month:
        eff_month = r_month
        eff_step = int(remote.get("month_milestone_step", 0) or 0)
        eff_retry = bool(remote.get("milestone_retry_pending"))
    else:
        eff_month = l_month
        eff_step = int(local.get("month_milestone_step", 0) or 0)
        eff_retry = bool(local.get("milestone_retry_pending"))

    l_date = str(local.get("last_daily_report_date") or "").strip()
    r_date = str(remote.get("last_daily_report_date") or "").strip()
    merged: Dict[str, Any] = {
        "notified_order_hashes": hashes[-500:],
        "last_daily_report_date": max(l_date, r_date),
        "month": eff_month,
        "month_milestone_step": eff_step,
    }
    if eff_retry:
        merged["milestone_retry_pending"] = True
    if legacy_plain:
        merged["notified_order_product_ids"] = legacy_plain[-500:]
    for k in ("daily_summary_sent", "month_milestone_sent"):
        lv = local.get(k)
        rv = remote.get(k)
        val = max(
            lv.strip() if isinstance(lv, str) else "",
            rv.strip() if isinstance(rv, str) else "",
        )
        if val:
            merged[k] = val
    l_perf_ts = local.get("perf_synced_at")
    if isinstance(l_perf_ts, str) and l_perf_ts.strip():
        merged["perf_synced_at"] = l_perf_ts.strip()
    return merged


def _save_merged_toss_sales_tracker(tracker: Dict[str, Any]) -> None:
    """로컬 JSON 저장 후 해시 전용 페이로드를 D1에 동기화한다."""
    save_toss_sales_tracker(tracker)
    try:
        save_toss_sales_state(_build_d1_toss_sales_payload(tracker))
    except Exception as exc:
        logger.warning("토스 판매 상태 D1 동기화 생략 (%s)", type(exc).__name__)


def sync_toss_perf_summary_to_d1(
    cur_dt: Optional[datetime] = None,
    *,
    force: bool = False,
    tracker: Optional[Dict[str, Any]] = None,
) -> bool:
    """한국 PC에서 토스 7일/당월 집계 요약(개인정보 없음)을 D1에 주기적으로(기본 60분) 동기화한다."""
    if not ENABLE_TOSS_DEALS or not toss_sharelink.is_configured():
        return False
    dt = (cur_dt or datetime.now(KST)).astimezone(KST) if (cur_dt and cur_dt.tzinfo) else (cur_dt or datetime.now(KST)).replace(tzinfo=KST)
    local_tr = tracker if isinstance(tracker, dict) else load_toss_sales_tracker()
    if not force:
        last_sync_raw = str(local_tr.get("perf_synced_at") or "").strip()
        if last_sync_raw:
            try:
                last_sync_dt = _parse_iso_kst(last_sync_raw, dt - timedelta(hours=2))
                if (dt - last_sync_dt).total_seconds() < 3600:
                    return False
            except Exception:
                pass
    today_iso = dt.strftime("%Y-%m-%d")
    d7_start_iso = (dt - timedelta(days=6)).strftime("%Y-%m-%d")
    month_start_iso = dt.strftime("%Y-%m-01")
    d7_perf = toss_sharelink.fetch_toss_performance(d7_start_iso, today_iso)
    m_perf = toss_sharelink.fetch_toss_performance(month_start_iso, today_iso)
    if not isinstance(d7_perf, dict) or not isinstance(m_perf, dict):
        return False
    d7_s = d7_perf.get("summary") if isinstance(d7_perf.get("summary"), dict) else {}
    m_s = m_perf.get("summary") if isinstance(m_perf.get("summary"), dict) else {}
    payload = {
        "date_kst": today_iso,
        "updated_at": dt.isoformat(timespec="seconds"),
        "d7": {
            "clicks": int(d7_s.get("click_count") or 0),
            "orders": max(0, int(d7_s.get("sold_quantity") or 0) - int(d7_s.get("refunded_quantity") or 0)),
            "gmv": int(d7_s.get("net_payment_amount") or 0),
            "expected_commission": int(d7_s.get("expected_commission") or 0),
        },
        "mtd": {
            "clicks": int(m_s.get("click_count") or 0),
            "orders": max(0, int(m_s.get("sold_quantity") or 0) - int(m_s.get("refunded_quantity") or 0)),
            "gmv": int(m_s.get("net_payment_amount") or 0),
            "expected_commission": int(m_s.get("expected_commission") or 0),
            "confirmed_commission": int(m_s.get("confirmed_commission") or 0),
        },
    }
    ok = bool(save_toss_perf_summary(payload))
    if ok:
        local_tr["perf_synced_at"] = payload["updated_at"]
        save_toss_sales_tracker(local_tr)
    return ok


def check_and_notify_toss_sales(
    *,
    local_kr_only: bool = False,
    now: Optional[datetime] = None,
) -> int:
    """토스쇼핑 새 주문·마일스톤 감지 후 별도 메시지로 결산방에 발송(한국 PC·고정 IP 대기 러너 전용)."""
    if not ENABLE_TOSS_DEALS or not local_kr_only or not toss_sharelink.is_configured():
        return 0
    cur_dt = (now or datetime.now(KST)).astimezone(KST) if (now and now.tzinfo) else (now or datetime.now(KST)).replace(tzinfo=KST)
    ordered_from = (cur_dt - timedelta(days=2)).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    ordered_to = cur_dt.isoformat(timespec="seconds")
    today_iso = cur_dt.strftime("%Y-%m-%d")
    month_start_iso = cur_dt.strftime("%Y-%m-01")
    month_key = cur_dt.strftime("%Y-%m")

    orders = toss_sharelink.fetch_toss_order_products(ordered_from, ordered_to)
    if orders is None:
        try:
            sync_toss_perf_summary_to_d1(cur_dt, tracker=_load_merged_toss_sales_tracker())
        except Exception as exc:
            logger.debug("토스 요약 D1 동기화 생략 (%s)", type(exc).__name__)
        return 0

    tracker = _load_merged_toss_sales_tracker()
    tracker_changed = False
    if tracker.get("month") != month_key:
        tracker["month"] = month_key
        tracker["month_milestone_step"] = 0
        tracker.pop("milestone_retry_pending", None)
        tracker_changed = True

    hash_list = [str(x).strip().lower() for x in (tracker.get("notified_order_hashes") or []) if str(x).strip()]
    hash_set = set(hash_list)
    legacy_plain_set = {str(x).strip() for x in (tracker.get("notified_order_product_ids") or []) if str(x).strip()}
    new_orders: List[Dict[str, Any]] = []
    new_hashes: List[str] = []
    for it in orders:
        opid = str(it.get("orderProductId") or "").strip()
        if not opid:
            continue
        opid_hash = _hash_toss_order_id(opid)
        if not opid_hash or opid_hash in hash_set or opid in legacy_plain_set:
            continue
        if str(it.get("refundStatus") or "").strip().upper() == "FULL":
            hash_set.add(opid_hash)
            hash_list.append(opid_hash)
            tracker["notified_order_hashes"] = hash_list[-500:]
            tracker_changed = True
            continue
        hash_set.add(opid_hash)
        new_orders.append(it)
        new_hashes.append(opid_hash)

    sent_cnt = 0
    need_milestone = bool(new_orders) or bool(tracker.get("milestone_retry_pending"))
    if not need_milestone:
        try:
            sync_toss_perf_summary_to_d1(cur_dt, tracker=tracker)
        except Exception as exc:
            logger.debug("토스 요약 D1 동기화 생략 (%s)", type(exc).__name__)
        if tracker_changed:
            _save_merged_toss_sales_tracker(tracker)
        return 0

    target_channel = _resolve_toss_report_channel()
    today_perf = toss_sharelink.fetch_toss_performance(today_iso, today_iso) if new_orders else None
    month_perf = toss_sharelink.fetch_toss_performance(month_start_iso, today_iso)

    if new_orders:
        msg = toss_sharelink.format_toss_new_orders_message(
            new_orders,
            today_perf=today_perf,
            month_perf=month_perf,
            now_dt=cur_dt,
        )
        if target_channel and send_telegram(chat_id=target_channel, text=msg):
            hash_list.extend(new_hashes)
            tracker["notified_order_hashes"] = hash_list[-500:]
            tracker_changed = True
            sent_cnt += 1
            logger.info("💙 [토스쇼핑] 새 주문 알림 발송 완료 (%d건)", len(new_orders))
        else:
            logger.warning("⚠️ 토스쇼핑 새 주문 알림 전송 실패 — 다음 회차 재시도")

    if isinstance(month_perf, dict) and isinstance(month_perf.get("summary"), dict):
        ms = month_perf["summary"]
        m_net = int(ms.get("net_payment_amount") or 0)
        cur_step = m_net // 100000
        last_step = int(tracker.get("month_milestone_step", 0) or 0)
        if cur_step > last_step and cur_step > 0:
            target_amount = cur_step * 100000
            milestone_msg = (
                f"🏆 <b>[토스쇼핑 월 누적 결제액 마일스톤 달성!]</b>\n\n"
                f"💰 {cur_dt.month}월 누적 결제액 <b>{target_amount:,}원</b>을 돌파했습니다!\n"
                f"• {cur_dt.month}월 누적 결제액: <b>{m_net:,}원</b>\n"
                f"• {cur_dt.month}월 예상 수익: <b>{int(ms.get('expected_commission') or 0):,}원</b> "
                f"(확정 <b>{int(ms.get('confirmed_commission') or 0):,}원</b>)\n"
                f"• 누적 클릭: <b>{int(ms.get('click_count') or 0):,}회</b>"
            )
            if target_channel and send_telegram(chat_id=target_channel, text=milestone_msg):
                tracker["month_milestone_step"] = cur_step
                tracker.pop("milestone_retry_pending", None)
                tracker_changed = True
                sent_cnt += 1
            else:
                tracker["milestone_retry_pending"] = True
                tracker_changed = True

    if tracker_changed:
        _save_merged_toss_sales_tracker(tracker)
    try:
        sync_toss_perf_summary_to_d1(cur_dt, tracker=tracker)
    except Exception as exc:
        logger.debug("토스 요약 D1 동기화 생략 (%s)", type(exc).__name__)
    return sent_cnt


def run_toss_daily_report_if_night(
    *,
    local_kr_only: bool = False,
    force: bool = False,
    now: Optional[datetime] = None,
) -> int:
    """매일 밤 23시 토스쇼핑 일일·월간 매출 결산 리포트 별도 발송(한국 PC·고정 IP 대기 러너 전용)."""
    if not ENABLE_TOSS_DEALS or not local_kr_only or not toss_sharelink.is_configured():
        return 0
    cur_dt = (now or datetime.now(KST)).astimezone(KST) if (now and now.tzinfo) else (now or datetime.now(KST)).replace(tzinfo=KST)
    today_iso = cur_dt.strftime("%Y-%m-%d")
    tracker = _load_merged_toss_sales_tracker()
    if not force:
        if cur_dt.hour != 23:
            return 0
        if tracker.get("last_daily_report_date") == today_iso:
            return 0

    month_start_iso = cur_dt.strftime("%Y-%m-01")
    month_key = cur_dt.strftime("%Y-%m")
    today_perf = toss_sharelink.fetch_toss_performance(today_iso, today_iso)
    month_perf = toss_sharelink.fetch_toss_performance(month_start_iso, today_iso)
    if today_perf is None and month_perf is None:
        logger.warning("토스쇼핑 일일 결산 실적 조회 실패 — 다음 회차 재시도")
        return 0

    month_settlement = toss_sharelink.fetch_toss_settlement(month_key)
    prev_settlement = None
    prev_month_num = 0
    if cur_dt.day <= 3:
        prev_end_dt = cur_dt.replace(day=1) - timedelta(days=1)
        prev_month_num = prev_end_dt.month
        prev_settlement = toss_sharelink.fetch_toss_settlement(prev_end_dt.strftime("%Y-%m"))

    today_start_iso = cur_dt.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    today_orders = toss_sharelink.fetch_toss_order_products(today_start_iso, cur_dt.isoformat(timespec="seconds")) or []

    detail_msg = toss_sharelink.format_toss_daily_report_message(
        today_perf=today_perf,
        month_perf=month_perf,
        month_settlement=month_settlement,
        prev_settlement=prev_settlement,
        prev_month_num=prev_month_num,
        today_orders=today_orders,
        now_dt=cur_dt,
    )
    summary_msg = toss_sharelink.format_toss_daily_summary_message(
        today_perf=today_perf,
        month_perf=month_perf,
        month_settlement=month_settlement,
        prev_settlement=prev_settlement,
        prev_month_num=prev_month_num,
        today_orders=today_orders,
        now_dt=cur_dt,
    )
    date_key = cur_dt.strftime("%Y%m%d")
    saved_snap = bool(save_settlement_report_snapshot("toss", date_key, summary_msg, detail_msg))
    send_text = summary_msg if saved_snap else detail_msg
    send_kb = (
        [[{"text": "📋 상세 내역 보기", "callback_data": f"settle:detail:toss:{date_key}"}]]
        if saved_snap
        else None
    )
    target_channel = _resolve_toss_report_channel()
    if target_channel and send_telegram(chat_id=target_channel, text=send_text, inline_keyboard=send_kb):
        tracker["last_daily_report_date"] = today_iso
        _save_merged_toss_sales_tracker(tracker)
        logger.info("💙 [토스쇼핑] 일일·월간 결산 리포트 전송 완료 (%s, 요약=%s)", today_iso, saved_snap)
        return 1
    logger.warning("⚠️ 토스쇼핑 일일 결산 전송 실패 — 다음 회차 재시도")
    return 0



def _hidden_subp_kwargs():
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        sinfo = subprocess.STARTUPINFO()
        sinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        sinfo.wShowWindow = 0
        kwargs["startupinfo"] = sinfo
    return kwargs

SOURCE_STALE_AGE_MINUTES = 48 * 60


def _is_row_explicitly_stale_or_expired(row: Dict[str, Any]) -> bool:
    """목록 행이 명시적 만료·종료·장기 지연(48시간+) 상태인지 판정한다(seen 여부는 제외)."""
    if not isinstance(row, dict):
        return False
    if bool(row.get("expired")) or str(row.get("skip_reason") or "").strip().lower() == "expired":
        return True
    if is_closed_deal(str(row.get("title") or "")):
        return True
    age_raw = row.get("age_minutes")
    if age_raw is not None and not isinstance(age_raw, bool):
        try:
            if float(age_raw) >= SOURCE_STALE_AGE_MINUTES:
                return True
        except (TypeError, ValueError):
            pass
    return False


def _build_source_health_summary(price_db: Optional[PriceHistoryDB]) -> Dict[str, Dict[str, Any]]:
    if price_db is None:
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    try:
        for row in price_db.list_source_poll_states():
            src = str(row.get("source") or "").strip().lower()
            if not src:
                continue
            out[src] = {
                "empty_streak": int(row.get("empty_streak") or 0),
                "stale_streak": int(row.get("stale_streak") or 0),
                "blocked_minutes": int(row.get("blocked_minutes") or 0),
                "fail_runs": int(row.get("fail_runs") or 0),
            }
    except Exception:
        return {}
    return out


def _report_source_funnel_with_health(
    sources: Dict[str, Any],
    *,
    date_str: str = "",
    runner: str = "",
    enuri_health: Optional[Dict[str, Any]] = None,
    source_health: Optional[Dict[str, Any]] = None,
) -> bool:
    """출처별 수집 퍼널과 enuri_health/source_health를 Worker /api/channel/funnel로 보고한다."""
    if not sources or not is_click_tracker_enabled():
        return False
    try:
        import click_tracker as _ct
        base_url, api_key = _ct._get_tracker_config()
    except Exception:
        return False
    payload: Dict[str, Any] = {"runs": 1, "sources": sources}
    if date_str:
        payload["date"] = str(date_str).strip()
    r_norm = str(runner or "").strip().lower()
    if r_norm in ("gha", "kr"):
        payload["runner"] = r_norm
    if isinstance(enuri_health, dict) and enuri_health:
        payload["enuri_health"] = enuri_health
    if isinstance(source_health, dict) and source_health:
        payload["source_health"] = source_health
    try:
        res = requests.post(
            f"{base_url}/api/channel/funnel",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=4.0,
        )
        return res.status_code == 200
    except Exception as exc:
        logger.warning("출처별 수집 퍼널/건강 보고 실패 (무시): %s", type(exc).__name__)
        return False


def _send_runner_heartbeat_safe(runner: str, hb_state: Optional[Dict[str, Any]] = None) -> bool:
    st = hb_state or {}
    payload = {
        "runner": str(runner or "gha"),
        "ok": bool(st.get("ok", True)),
        "exit_stage": str(st.get("exit_stage") or ""),
        "queue_waiting": int(st.get("queue_waiting", 0) or 0),
        "sources": dict(st.get("sources") or {}),
        "toss_sent_today": int(st.get("toss_sent_today", 0) or 0),
        "toss_night_sent": int(st.get("toss_night_sent", 0) or 0),
        "toss_api_error": str(toss_sharelink.get_last_api_error() or ""),
        "enuri_health": dict(enuri_market.get_run_health() or {}),
    }
    try:
        return bool(send_runner_heartbeat(payload))
    except Exception as exc:
        logger.warning("러너 하트비트 전송 예외 무시 (%s)", type(exc).__name__)
        return False


def sync_git_state():
    """로컬 실행 시 깃허브 액션이 올렸을 수 있는 최신 seen_deals를 fetch/merge 동기화."""
    if os.getenv("GITHUB_ACTIONS"):
        return
    try:
        f_res = subprocess.run(["git", "fetch", "origin"], cwd=BASE_DIR, capture_output=True, timeout=10, **_hidden_subp_kwargs())
        if f_res.returncode != 0:
            return
        m_res = subprocess.run(["git", "merge", "origin/main", "--no-edit"], cwd=BASE_DIR, capture_output=True, timeout=10, **_hidden_subp_kwargs())
        if m_res.returncode != 0:
            subprocess.run(["git", "merge", "--abort"], cwd=BASE_DIR, capture_output=True, timeout=5, **_hidden_subp_kwargs())
    except Exception:
        pass


def sync_git_push():
    """로컬에서 신규 딜 적재·송출 완료 시 깃허브로 즉시 push 동기화"""
    if os.getenv("GITHUB_ACTIONS"):
        return
    try:
        files = [f for f in ("seen_deals.json", "post_quota.json", "flyer_queue.json") if os.path.exists(os.path.join(BASE_DIR, f))]
        if not files:
            return
        subprocess.run(["git", "add"] + files, cwd=BASE_DIR, capture_output=True, timeout=5, **_hidden_subp_kwargs())
        subprocess.run(
            ["git", "commit", "-m", "chore: sync seen deals from local runner [skip ci]"],
            cwd=BASE_DIR,
            capture_output=True,
            timeout=5,
            **_hidden_subp_kwargs(),
        )
        subprocess.run(["git", "push"], cwd=BASE_DIR, capture_output=True, timeout=10, **_hidden_subp_kwargs())
    except Exception:
        pass


def _configure_local_kr_state_dir(state_dir: Optional[str] = None) -> str:
    """한국 PC 전용 로컬 실행 시 git 작업트리와 충돌하지 않는 전용 상태 폴더로 파일 경로 분리."""
    import tempfile

    global SEEN_FILE, QUOTA_FILE, QUEUE_FILE, OCR_CACHE_FILE, PRICE_DB_FILE, LOCK_FILE_PATH, TOSS_TRACKER_FILE
    global HTTP_CACHE_DB_PATH, _HTTP_SESSION
    base_dir = state_dir or os.path.join(
        os.getenv("LOCALAPPDATA") or tempfile.gettempdir(),
        "coupang_local_runner",
    )
    os.makedirs(base_dir, exist_ok=True)
    SEEN_FILE = os.path.join(base_dir, "seen_deals.json")
    QUOTA_FILE = os.path.join(base_dir, "post_quota.json")
    QUEUE_FILE = os.path.join(base_dir, "flyer_queue.json")
    OCR_CACHE_FILE = os.path.join(base_dir, "ocr_cache.json")
    PRICE_DB_FILE = os.path.join(base_dir, "price_history.db")
    LOCK_FILE_PATH = os.path.join(base_dir, "deal_pusher_local_kr.lock")
    TOSS_TRACKER_FILE = os.path.join(base_dir, "toss_sales_tracker.json")
    HTTP_CACHE_DB_PATH = os.path.join(base_dir, "http_cache.sqlite")
    if os.getenv("COUPANG_ACCESS_KEY", "") != "unit-test":
        try:
            _HTTP_SESSION = _create_http_session(cache_path=HTTP_CACHE_DB_PATH)
        except Exception as exc:
            logger.warning("로컬 HTTP 캐시 경로 전환 생략 (%s)", type(exc).__name__)
    _PRICE_DB_CACHE.clear()
    return base_dir


def _is_discovery_blocked(source_name: str, price_db: PriceHistoryDB) -> Optional[Dict[str, Any]]:
    cd = _is_source_blocked_this_run(source_name, price_db)
    if cd:
        return cd
    if source_name == "dealbago_comm":
        db_cd = _is_source_blocked_this_run("dealbago", price_db)
        return db_cd if _is_http_block_cooldown(db_cd) else None
    if source_name == "jirum":
        lc_cd = _is_source_blocked_this_run("lowchart", price_db)
        if (
            _is_http_block_cooldown(lc_cd)
            and _is_http_block_cooldown(_is_source_blocked_this_run("dealbago", price_db))
            and _is_http_block_cooldown(_is_source_blocked_this_run("geniealert", price_db))
        ):
            return lc_cd
    return None


def _sync_d1_published_into_price_db(
    price_db: Optional[PriceHistoryDB], recent_posts: Optional[List[Dict[str, Any]]] = None,
) -> int:
    """D1에 최근 송출된 상품 옵션·가격 이력을 로컬 SQLite published_prices에 동기화(러너 간 동일가 재송출 차단)."""
    if price_db is None:
        return 0
    try:
        posts = fetch_active_posted_messages(hours=24, min_recheck_min=0, limit=10)
    except Exception as e:
        logger.debug("D1 발송 옵션 가격 동기화 생략: %s", type(e).__name__)
        return 0
    if recent_posts is not None:
        recent_posts.extend(posts or [])
    synced = 0
    for post in posts or []:
        posted_at_raw = str(post.get("posted_at") or "").strip()
        pub_dt: Optional[datetime] = None
        if posted_at_raw:
            try:
                pub_dt = datetime.fromisoformat(posted_at_raw.replace("Z", "+00:00")).astimezone(KST)
            except Exception:
                pub_dt = None
        for it in post.get("items") or []:
            if not isinstance(it, dict) or it.get("closed"):
                continue
            pid = str(it.get("product_id") or "").strip()
            opt_key = str(it.get("option_key") or "").strip()
            sale_p = int(it.get("sale_price", 0) or 0)
            if not pid or not opt_key or sale_p < 1000:
                continue
            last_pub = price_db.get_last_published(opt_key)
            should_sync = last_pub is None or sale_p < int(last_pub.get("sale_price", 0) or 0)
            if not should_sync and last_pub is not None:
                try:
                    last_dt = datetime.fromisoformat(str(last_pub.get("published_at") or ""))
                    if last_dt.tzinfo is None:
                        last_dt = last_dt.replace(tzinfo=KST)
                    ref_dt = pub_dt or datetime.now(KST)
                    if (ref_dt - last_dt).total_seconds() > 3 * 86400:
                        should_sync = True
                except Exception:
                    pass
            if should_sync:
                price_db.record_published(opt_key, pid, sale_p, sale_p, track="D1", now=pub_dt)
                synced += 1
    return synced


def _remove_published_from_queue(
    queue: List[Dict[str, Any]],
    published_ids: Set[str],
    product_marks: Optional[Set[str]] = None,
) -> None:
    published_pids = {
        parts[2]
        for mark in (product_marks or ())
        if isinstance(mark, str) and mark.startswith("cp_prod_")
        for parts in [mark.split("_")]
        if len(parts) >= 3 and parts[2]
    }
    remaining = [
        item for item in queue
        if item.get("deal_id") not in published_ids
        and (bool(item.get("allow_pid_reentry")) or str(item.get("product_id") or "") not in published_pids)
    ]
    if len(remaining) != len(queue):
        for item in queue:
            if item not in remaining:
                _log_small_deal(item.get("source"), item.get("deal_id"), int(item.get("sale_price") or 0), "기발송중복")
        logger.info("이미 채널에 게시된 원글 %d건을 대기열에서 제외", len(queue) - len(remaining))
        queue[:] = remaining
        save_flyer_queue(queue)


def _filter_d1_already_published(
    batch: List[Dict[str, Any]],
    seen: Optional[Set[str]] = None,
    funnel_stats: Optional[Dict[str, Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """송출 직전 D1 최신 게시 이력과 교차 검증해 타 러너가 먼저 보낸 중복 딜 차단."""
    if not batch:
        return []
    try:
        latest_ids, latest_marks = fetch_published_deal_history(hours=PRODUCT_DEDUP_HOURS)
    except Exception:
        return list(batch)
    if not latest_ids and not latest_marks:
        return list(batch)
    if seen is not None:
        seen.update(latest_ids)
        seen.update(latest_marks)
    published_pids = {
        parts[2]
        for mark in latest_marks
        if isinstance(mark, str) and mark.startswith("cp_prod_")
        for parts in [mark.split("_")]
        if len(parts) >= 3 and parts[2]
    }
    kept: List[Dict[str, Any]] = []
    dropped_cnt = 0
    for it in batch:
        did = str(it.get("deal_id") or "")
        pid = str(it.get("product_id") or "")
        is_dup_id = bool(did and did in latest_ids)
        is_dup_pid = bool(pid and pid in published_pids and not it.get("allow_pid_reentry"))
        if is_dup_id or is_dup_pid:
            _log_small_deal(it.get("source"), did, int(it.get("sale_price") or 0), "발송직전중복")
            dropped_cnt += 1
            if seen is not None and did:
                seen.add(did)
            if funnel_stats is not None:
                src = str(it.get("source") or "").strip().lower()
                if src:
                    b = funnel_stats.setdefault(
                        src,
                        {"found": 0, "new": 0, "price_ok": 0, "passed": 0, "blocked": 0, "reasons": {}},
                    )
                    rs = b.setdefault("reasons", {})
                    rs["duplicate"] = int(rs.get("duplicate", 0) or 0) + 1
            continue
        kept.append(it)
    if dropped_cnt > 0:
        logger.info("⏭️ [D1 중복 차단] 이미 공개 채널에 송출된 상품 %d건 제외", dropped_cnt)
    return kept


def _compute_source_next_interval_seconds(source_name: str, *, local_kr_only: bool) -> int:
    """소스별 최소 조회 간격(분) + 0~3분 랜덤 지터(초)를 반환한다."""
    base_min = int(SOURCE_MIN_POLL_INTERVAL_MINUTES.get(source_name, 0) or 0)
    if local_kr_only and source_name == "lowchart":
        base_min = max(base_min, 30)
    if base_min <= 0:
        return 0
    jitter = random.randint(0, max(0, int(SOURCE_POLL_JITTER_MAX_SECONDS)))
    return max(60, base_min * 60 + jitter - 30)


def _build_runner_sources(
    local_kr_only: bool,
    parse_lowchart_drop,
    parse_dealspot_drop=None,
    parse_dealbago_comm_detail=None,
    parse_whatdeal_detail=None,
    parse_ohmyget_detail=None,
    parse_geniealert_detail=None,
    *,
    kr_failover_active: bool = False,
    parse_hotdealmoeum_detail=None,
    parse_ohmyget_rss_detail=None,
) -> Tuple[Tuple[Any, Any, str], ...]:
    """실행 환경(한국 PC 전용 vs 클라우드 24시간 및 KR 페일오버)별 수집 출처 목록을 반환한다."""
    oracle_flags = _oracle_skip_flags(get_price_db())
    ga_parser = parse_geniealert_detail or (
        lambda row: deal_discovery.parse_geniealert_candidate(row, _fetch_discovery_page)
    )
    hdm_skip_origins = None if local_kr_only else deal_discovery.HOTDEALMOEUM_KR_ONLY_ORIGIN_HOSTS
    hdm_parser = parse_hotdealmoeum_detail or (
        lambda row: deal_discovery.parse_hotdealmoeum_candidate(
            row, _fetch_discovery_page, clean_coupang_url, skip_origin_hosts=hdm_skip_origins, **oracle_flags
        )
    )
    om_rss_parser = parse_ohmyget_rss_detail or (
        lambda row: deal_discovery.parse_ohmyget_candidate(
            row, _fetch_discovery_page, clean_coupang_url, **oracle_flags
        )
    )
    if local_kr_only:
        kr_items = [
            (collect_ppomppu_deals, parse_ppomppu_detail, "ppomppu"),
            (collect_arcalive_deals, parse_arcalive_detail, "arca"),
            (collect_etoland_deals, parse_etoland_detail, "etoland"),
            (collect_dogdrip_deals, parse_dogdrip_detail, "dogdrip"),
            (collect_clien_deals, parse_clien_detail, "clien"),
            (collect_ruliweb_deals, parse_ruliweb_detail, "ruliweb"),
            (collect_coolenjoy_deals, parse_coolenjoy_detail, "coolenjoy"),
            (collect_city_deals, parse_city_detail, "city"),
            (collect_eomisae_deals, parse_eomisae_detail, "eomisae"),
            (lambda: deal_discovery.list_candidates("jirum", _fetch_discovery_page), parse_discovery_detail, "jirum"),
            (lambda: deal_discovery.list_geniealert_candidates(_fetch_discovery_page), ga_parser, "geniealert"),
            (lambda: deal_discovery.list_hotdealmoeum_candidates(_fetch_discovery_page), hdm_parser, "hotdealmoeum"),
            (lambda: deal_discovery.list_ohmyget_rss_candidates(_fetch_discovery_page), om_rss_parser, "ohmyget_rss"),
            (lambda: deal_discovery.list_price_drops(_fetch_discovery_page, extra_paths=deal_discovery.select_lowchart_rotation_paths()), parse_lowchart_drop, "lowchart"),
        ]
        # 에펨코리아 상세 페이지는 라이브 보안 인터스티셜(HTTP 430 / JS)을 반환하므로 기본 비활성화한다.
        if ENABLE_FMKOREA_SOURCE:
            kr_items.insert(2, (collect_fmkorea_deals, parse_fmkorea_detail, "fmkorea"))
        return tuple(kr_items)
    ds_parser = parse_dealspot_drop or (
        lambda row: deal_discovery.parse_dealspot_candidate(
            row, _fetch_discovery_page, **oracle_flags
        )
    )
    dbc_parser = parse_dealbago_comm_detail or (
        lambda url: deal_discovery.parse_dealbago_community_candidate(
            url, _fetch_discovery_page, clean_coupang_url, **oracle_flags
        )
    )
    wd_parser = parse_whatdeal_detail or (
        lambda row: deal_discovery.parse_whatdeal_candidate(
            row, _fetch_discovery_page, clean_coupang_url, **oracle_flags
        )
    )
    om_parser = parse_ohmyget_detail or (
        lambda row: deal_discovery.parse_ohmyget_candidate(
            row, _fetch_discovery_page, clean_coupang_url, **oracle_flags
        )
    )
    gha_items = [
        (collect_ruliweb_deals, parse_ruliweb_detail, "ruliweb"),
        (collect_dealbada_deals, parse_dealbada_detail, "dealbada"),
        (collect_clien_deals, parse_clien_detail, "clien"),
        (lambda: deal_discovery.list_candidates("dealbago", _fetch_discovery_page, extra_paths=deal_discovery.select_dealbago_rotation_paths()), parse_discovery_detail, "dealbago"),
        (lambda: deal_discovery.list_dealbago_community_candidates(_fetch_discovery_page), dbc_parser, "dealbago_comm"),
        (lambda: deal_discovery.list_whatdeal_candidates(_fetch_discovery_page), wd_parser, "whatdeal"),
        (lambda: deal_discovery.list_ohmyget_candidates(_fetch_discovery_page), om_parser, "ohmyget"),
        (lambda: deal_discovery.list_ohmyget_rss_candidates(_fetch_discovery_page), om_rss_parser, "ohmyget_rss"),
        (lambda: deal_discovery.list_hotdealmoeum_candidates(_fetch_discovery_page), hdm_parser, "hotdealmoeum"),
        (lambda: deal_discovery.list_dealspot_candidates(_fetch_discovery_page), ds_parser, "dealspot"),
        (lambda: deal_discovery.list_price_drops(_fetch_discovery_page, extra_paths=deal_discovery.select_lowchart_rotation_paths()), parse_lowchart_drop, "lowchart"),
    ]
    if kr_failover_active:
        # KR PC 장애 시에만 클라우드 안전 백업 커뮤니티(etoland)를 추가한다(geniealert·fmkorea는 계속 OFF).
        gha_items.append((collect_etoland_deals, parse_etoland_detail, "etoland"))
    return tuple(gha_items)


def main():
    if not BOT_TOKEN:
        logger.error("TELEGRAM_BOT_TOKEN이 없습니다.")
        sys.exit(1)

    standby_only = "--standby-only" in sys.argv
    local_kr_only = ("--local-kr-only" in sys.argv) or standby_only
    if local_kr_only:
        _configure_local_kr_state_dir()

    if not acquire_process_lock():
        logger.info("⏳ 이미 다른 deal_pusher 프로세스가 실행 중이므로 중복 실행을 건너뜁니다.")
        return

    failover_state: Optional[Dict[str, Any]] = None
    runner_tag = "kr_standby" if standby_only else ("kr" if local_kr_only else "gha")
    if standby_only:
        failover_state = fetch_failover_state() or {}
        if not bool(failover_state.get("kr_failover_active")):
            quota_idle = load_post_quota()
            _send_runner_heartbeat_safe(
                "kr_standby",
                {
                    "ok": True,
                    "exit_stage": "standby_idle",
                    "queue_waiting": len(load_flyer_queue()),
                    "sources": {},
                    "toss_sent_today": int(quota_idle.get("toss_sent", 0) or 0),
                    "toss_night_sent": int(quota_idle.get("toss_night_sent", 0) or 0),
                },
            )
            logger.info("💤 [대기 러너] 주 KR PC 정상 — 경량 생존신고 후 종료")
            return
        logger.info("🚨 [대기 러너] KR PC 페일오버 활성화 감지 — 전체 KR/토스 수집·발행 승계 시작")

    archive = None
    if local_kr_only:
        from history_archive import begin
        try:
            archive = begin(PRICE_DB_FILE, "pc")
        except Exception as exc:
            logger.error("PC 가격 이력 보호를 위해 수집 중단 (%s)", type(exc).__name__)
            _send_runner_heartbeat_safe(runner_tag, {"ok": False, "exit_stage": "archive_begin"})
            raise
        if archive is None:
            logger.warning("PC 백업 연결 지연, 검증된 로컬 이력으로 계속 수집")
    recent_posts = _run_deals(local_kr_only, runner_tag=runner_tag, failover_state=failover_state)
    if archive:
        try:
            archive.backup()
            logger.info("PC 가격·송출 이력 R2 백업 검증 완료")
        except Exception as exc:
            logger.error("PC 이력 백업 실패, 다음 회차 재시도 (%s)", type(exc).__name__)
    if local_kr_only:
        try:
            from click_tracker import fetch_channel_member_stats
            from growth_studio import update_progress
            update_progress(fetch_channel_member_stats, datetime.now(KST))
        except Exception as exc:
            logger.warning("채널 인원 기록 보류 (%s)", type(exc).__name__)
    if local_kr_only and recent_posts:
        try:
            logger.info("공유 자료 준비 결과 %s", _prepare_local_share(recent_posts))
        except Exception as exc:
            logger.warning("공유 자료 준비 보류 (%s)", type(exc).__name__)
    if local_kr_only and _POSTED_PRODUCTS:
        try:
            from channel_performance import update
            update(_POSTED_PRODUCTS, _read_purchase_reports, datetime.now(KST))
        except Exception as exc:
            logger.warning("게시물 성과 집계 보류 (%s)", type(exc).__name__)


def _prepare_local_share(posts):
    # 발송과 이력 백업이 끝난 뒤 여유 검색량만 사용한다. 외부 게시 및 DM 전송 없음.
    from growth_studio import prepare_next

    def search(**params):
        if not _consume_search_api_budget("studio"):
            return None
        return _call_search_products(
            str(params.get("keyword") or ""),
            limit=int(params.get("limit") or 10),
            **({"sub_id": params["sub_id"]} if "sub_id" in params else {}),
            caller="studio",
            purpose="studio",
        )

    return prepare_next(posts, CHANNEL_ID, datetime.now(KST), search=search)


def _run_deals(
    local_kr_only: bool,
    *,
    runner_tag: str = "",
    failover_state: Optional[Dict[str, Any]] = None,
):
    global _RUN_DEMAND
    _RUN_BLOCKED_SOURCES.clear()
    _RUN_HOST_REQUEST_COUNTS.clear()
    import coupang_api as _ca_mod
    _reset_search_api_budget()
    naver_market.reset_run_state()
    enuri_market.reset_run_state()
    _RUN_DEMAND = _RunDemand(datetime.now(KST))
    prev_search_guard = _ca_mod.get_search_guard()
    _ca_mod.set_search_guard(_UnifiedSearchGuard("pc" if local_kr_only else "cloud"))
    eff_runner = runner_tag or ("kr" if local_kr_only else "gha")
    hb_state: Dict[str, Any] = {
        "ok": True,
        "exit_stage": "start",
        "queue_waiting": 0,
        "sources": {},
        "toss_sent_today": 0,
        "toss_night_sent": 0,
    }
    try:
        return _run_deals_inner(local_kr_only, failover_state=failover_state, _hb_state=hb_state)
    except Exception:
        hb_state["ok"] = False
        raise
    finally:
        _ca_mod.set_search_guard(prev_search_guard)
        _send_runner_heartbeat_safe(eff_runner, hb_state)


def _run_deals_inner(
    local_kr_only: bool,
    *,
    failover_state: Optional[Dict[str, Any]] = None,
    _hb_state: Optional[Dict[str, Any]] = None,
):
    global _RUN_DEMAND
    if _hb_state is not None:
        _hb_state["exit_stage"] = "sync"
    eff_failover = failover_state if isinstance(failover_state, dict) else (fetch_failover_state() or {})
    kr_failover_active = bool(eff_failover.get("kr_failover_active"))
    if not local_kr_only:
        sync_git_state()
        if kr_failover_active:
            logger.info("🚨 [클라우드 페일오버] KR PC 오프라인 감지 — 안전 백업 소스(etoland·hotdealmoeum·ohmyget_rss) 자동 가동")

    logger.info(
        "🚀 핫딜 수집 및 전단지 송출 작업 시작 (%s)...",
        "한국 PC 전용(뽐뿌·아카·클리앙·루리웹·쿨엔·씨티·어미새·지름알림)"
        if local_kr_only
        else "클라우드 24시간(루리웹·딜바다·클리앙·딜바고·딜바고커뮤·왓딜·오마이겟·딜스팟·로우차트·쿠팡PB·골드박스·랭킹급등·직접추적)",
    )
    seen = load_seen()
    published_ids, product_marks = fetch_published_deal_history()
    _POSTED_PRODUCTS[:] = published_products()
    _PACK_HISTORY[:] = deal_quality.history_from_posts(_POSTED_PRODUCTS, time.time())
    seen.update(published_ids)
    seen.update(product_marks)
    quota = load_post_quota()
    flyer_queue = load_flyer_queue()
    _remove_published_from_queue(flyer_queue, published_ids, product_marks)
    _reserve_publication_lookups(flyer_queue)
    if not local_kr_only and ENABLE_DIRECT_PRICE_TRACKER:
        _reserve_recheck_lookups(DIRECT_TRACKER_RECHECK_PER_SLOT)
    ocr_cache = load_ocr_cache()
    price_db = get_price_db()
    recent_posts = []
    _sync_d1_published_into_price_db(price_db, recent_posts if local_kr_only else None)
    runner = "pc" if local_kr_only else "cloud"
    exchange = local_kr_only or os.getenv("GITHUB_ACTIONS") == "true"
    if exchange:
        try:
            import price_exchange
            logger.info("실측 가격 수신 결과 %s", price_exchange.pull(price_db, runner))
        except Exception as exc:
            logger.warning("실측 가격 수신 보류, 기존 자료 유지 (%s)", type(exc).__name__)
    try:
        sync_price_baselines_from_d1(seen, price_db)
    except Exception as ps_in_err:
        logger.debug(f"D1 시세동기화 수신 생략: {ps_in_err}")
    expired_waits = price_db.pop_expired_waits()
    if expired_waits:
        for ew in expired_waits:
            post_id = str(ew.get("post_id") or "")
            if post_id:
                seen.add(post_id)
                _drop_ocr_cache_entry(ocr_cache, post_id)
        save_seen(seen)
        logger.info(f"🧹 [대기열 정리] 만료된 대기 딜 {len(expired_waits)}건 seen 영구 제외 및 정리 완료")
    alerts_cache = list_keyword_alerts() or []
    notified_deal_ids: Set[str] = set()
    run_stats = {"queued": 0, "sent": 0}
    funnel_by_source: Dict[str, Dict[str, Any]] = {}

    def _remaining_daily_room() -> int:
        c = int(quota.get("community_sent", 0) or 0)
        g = int(quota.get("goldbox_sent", 0) or 0)
        return min(DAILY_MAX_COMMUNITY_DEALS - c, DAILY_MAX_TOTAL_DEALS - c - g)

    def _remaining_lowchart_room() -> int:
        sent_lc = int(quota.get("lowchart_sent", 0) or 0)
        queued_lc = sum(
            1 for it in flyer_queue if str(it.get("source") or "").strip().lower() == "lowchart"
        )
        return max(0, DAILY_MAX_LOWCHART_DEALS - sent_lc - queued_lc)

    def _remaining_dealbago_room() -> int:
        sent_db = int(quota.get("dealbago_sent", 0) or 0)
        queued_db = sum(
            1 for it in flyer_queue if str(it.get("source") or "").strip().lower() == "dealbago"
        )
        return max(0, DAILY_MAX_DEALBAGO_DEALS - sent_db - queued_db)

    def _remaining_dealspot_room() -> int:
        sent_ds = int(quota.get("dealspot_sent", 0) or 0)
        queued_ds = sum(
            1 for it in flyer_queue if str(it.get("source") or "").strip().lower() == "dealspot"
        )
        return max(0, DAILY_MAX_DEALSPOT_DEALS - sent_ds - queued_ds)

    try:
        _d_stats = _RUN_DEMAND.user_stats() if _RUN_DEMAND else {}
        _d_map = _d_stats.get("demand_by_field") or {}
        _s_map = _d_stats.get("supply_48h_by_field") or {}
        _gaps = [
            (f, int(c), int(_s_map.get(f, 0) or 0))
            for f, c in _d_map.items()
            if int(c or 0) >= 2 and int(_s_map.get(f, 0) or 0) <= 1
        ]
        if _gaps:
            _gaps.sort(key=lambda x: (-x[1], x[2]))
            logger.info(
                "📊 [공급 부족 감시] %s",
                " · ".join(f"{f}(구독 {sc}명/48h {sp}건)" for f, sc, sp in _gaps[:6]),
            )
    except Exception:
        pass

    jirum_search_used = 0
    dealbago_search_used = 0
    lowchart_search_used = 0
    dealspot_search_used = 0
    dealbago_comm_search_used = 0
    whatdeal_search_used = 0
    ohmyget_search_used = 0
    geniealert_search_used = 0

    if is_quiet_hours():
        logger.info("🌙 [야간 방해금지] 00:00~07:00 구간 — 커뮤니티 수집 및 송출 생략")
    elif _remaining_daily_room() <= len(flyer_queue):
        logger.info(
            f"⏸️ [송출 제한] 금일 커뮤니티 한도 도달 또는 대기큐 포화 "
            f"(송출={quota['community_sent']}/{DAILY_MAX_COMMUNITY_DEALS}, 큐={len(flyer_queue)})"
        )
    else:
        def _jirum_pre_search_filter(detail: Dict[str, Any]) -> bool:
            title_j = str(detail.get("extracted_title") or "")
            price_j = int(detail.get("extracted_price") or 0)
            comp_j = int(detail.get("comparison_price") or 0)
            if price_j < 1000 or comp_j <= price_j:
                return False
            drop_j = (comp_j - price_j) * 100 // comp_j
            save_j = comp_j - price_j
            cat_j = classify_deal_category(title_j, "")
            min_d = 10 if cat_j == "it" else 18
            if drop_j < min_d or save_j < 1500:
                return False
            rev_j = int(detail.get("review_count") or 0)
            return cat_j in ("food", "it") or _is_recognized_retail_brand(title_j) or rev_j >= 100

        def _parse_jirum_candidate(url: str):
            nonlocal jirum_search_used

            def _budgeted_jirum_search(keyword: str, limit: int = 10):
                nonlocal jirum_search_used
                if jirum_search_used >= JIRUM_SEARCH_CAP_PER_RUN or not _consume_search_api_budget(f"jirum:{keyword}"):
                    return {"rCode": "-1", "message": "search_budget_exceeded"}
                jirum_search_used += 1
                return coupang_api.search_products(keyword, limit=limit, caller=f"jirum:{keyword}", purpose="discovery")

            return parse_discovery_detail(
                url,
                live_price_search=_budgeted_jirum_search,
                pre_search_filter=_jirum_pre_search_filter,
            )

        def _lowchart_pre_search_filter(detail: Dict[str, Any]) -> bool:
            title_l = str(detail.get("extracted_title") or "")
            price_l = int(detail.get("extracted_price") or 0)
            comp_l = int(detail.get("comparison_price") or 0)
            if price_l < 1000 or comp_l <= price_l:
                return False
            cat_l = classify_deal_category(title_l, "")
            if not _lowchart_candidate_allowed(title_l, cat_l, detail):
                return False
            drop_l = (comp_l - price_l) * 100 // comp_l
            save_l = comp_l - price_l
            tier_r, tier_s = _non_it_discount_minimums(price_l, cat_l)
            return drop_l >= max(LOWCHART_MIN_DISCOUNT_RATE, tier_r) and save_l >= max(LOWCHART_MIN_SAVINGS_WON, tier_s)

        def _parse_lowchart_drop(row: Dict[str, Any]) -> Dict[str, Any]:
            nonlocal lowchart_search_used

            def _budgeted_search(keyword: str, limit: int = 10):
                nonlocal lowchart_search_used
                if lowchart_search_used >= LOWCHART_SEARCH_CAP_PER_RUN or not _consume_search_api_budget(f"lowchart:{keyword}"):
                    return {"rCode": "-1", "message": "search_budget_exceeded"}
                lowchart_search_used += 1
                return coupang_api.search_products(keyword, limit=limit, caller=f"lowchart:{keyword}", purpose="discovery")

            return deal_discovery.parse_price_drop(
                row,
                _fetch_discovery_page,
                _budgeted_search,
                pre_search_filter=_lowchart_pre_search_filter,
            )

        def _dealspot_pre_search_filter(detail: Dict[str, Any]) -> bool:
            title_s = str(detail.get("extracted_title") or "")
            price_s = int(detail.get("extracted_price") or 0)
            comp_s = int(detail.get("comparison_price") or 0)
            if price_s < 1000 or comp_s <= price_s:
                return False
            drop_s = (comp_s - price_s) * 100 // comp_s
            save_s = comp_s - price_s
            cat_s = classify_deal_category(title_s, "")
            tier_r, tier_s = _non_it_discount_minimums(price_s, cat_s)
            min_r = 10 if cat_s == "it" else tier_r
            return drop_s >= min_r and save_s >= max(1500, tier_s)

        def _parse_dealspot_drop(row: Dict[str, Any]) -> Dict[str, Any]:
            nonlocal dealspot_search_used

            def _budgeted_dealspot_search(keyword: str, limit: int = 10):
                nonlocal dealspot_search_used
                if dealspot_search_used >= DEALSPOT_SEARCH_CAP_PER_RUN or not _consume_search_api_budget(f"dealspot:{keyword}"):
                    return {"rCode": "-1", "message": "search_budget_exceeded"}
                dealspot_search_used += 1
                return coupang_api.search_products(keyword, limit=limit, caller=f"dealspot:{keyword}", purpose="discovery")

            return deal_discovery.parse_dealspot_candidate(
                row,
                _fetch_discovery_page,
                live_price_search=_budgeted_dealspot_search,
                pre_search_filter=_dealspot_pre_search_filter,
                **_oracle_skip_flags(price_db),
            )

        def _parse_dealbago_comm_candidate(url: str) -> Dict[str, Any]:
            nonlocal dealbago_comm_search_used

            def _budgeted_dbc_search(keyword: str, limit: int = 10):
                nonlocal dealbago_comm_search_used
                if dealbago_comm_search_used >= DEALBAGO_COMM_SEARCH_CAP_PER_RUN or not _consume_search_api_budget(f"dealbago_comm:{keyword}"):
                    return {"rCode": "-1", "message": "search_budget_exceeded"}
                dealbago_comm_search_used += 1
                return coupang_api.search_products(keyword, limit=limit, caller=f"dealbago_comm:{keyword}", purpose="discovery")

            return deal_discovery.parse_dealbago_community_candidate(
                url,
                _fetch_discovery_page,
                clean_coupang_url,
                live_price_search=_budgeted_dbc_search,
                pre_search_filter=_jirum_pre_search_filter,
                **_oracle_skip_flags(price_db),
            )

        def _parse_whatdeal_candidate(row: Dict[str, Any]) -> Dict[str, Any]:
            nonlocal whatdeal_search_used

            def _budgeted_wd_search(keyword: str, limit: int = 10):
                nonlocal whatdeal_search_used
                if whatdeal_search_used >= WHATDEAL_SEARCH_CAP_PER_RUN or not _consume_search_api_budget(f"whatdeal:{keyword}"):
                    return {"rCode": "-1", "message": "search_budget_exceeded"}
                whatdeal_search_used += 1
                return coupang_api.search_products(keyword, limit=limit, caller=f"whatdeal:{keyword}", purpose="discovery")

            return deal_discovery.parse_whatdeal_candidate(
                row,
                _fetch_discovery_page,
                clean_coupang_url,
                live_price_search=_budgeted_wd_search,
                pre_search_filter=_jirum_pre_search_filter,
                **_oracle_skip_flags(price_db),
            )

        def _ohmyget_market_baseline_lookup(pid: str, iid: str, vid: str, price: int, title: str) -> Optional[Dict[str, Any]]:
            # 1) 자체 DB 30일(최소 3일) 동일 옵션 실측 중앙값
            if price_db is not None and pid.isdigit():
                keys_to_try = []
                if vid.isdigit():
                    keys_to_try.append(f"pid:{pid}:vid:{vid}")
                if iid.isdigit():
                    keys_to_try.append(f"pid:{pid}:iid:{iid}")
                for opt_k in keys_to_try:
                    for ship_t in ("wow_free", "free"):
                        base = price_db.get_observed_baseline(opt_k, shipping_type=ship_t, days=30, min_days=7)
                        b_days = int(base.get("distinct_days", 0) or 0) if base else 0
                        b_samples = int(base.get("sample_count", 0) or 0) if base else 0
                        b_lbl = format_observed_median_label(b_days, b_samples) if base else ""
                        if base and b_lbl and int(base.get("median_price") or 0) > price:
                            return {
                                "comparison_price": int(base["median_price"]),
                                "comparison_label": b_lbl,
                                "observed_days": b_days,
                                "sample_count": b_samples,
                                "source": "price_db",
                            }
            # 2) 에누리 시중 최저가·중앙값(무료 SSR, 과장 할인 차단 포함)
            if ENABLE_ENURI_MARKET:
                try:
                    em = enuri_market.query_enuri_market(title, price)
                except Exception:
                    em = {}
                if em.get("is_fake_discount"):
                    return {"is_fake_discount": True}
                if int(em.get("matched_count") or 0) >= 2:
                    en_med = int(em.get("enuri_median_price") or 0)
                    en_min = int(em.get("enuri_min_price") or 0)
                    ref_p = min(en_med, en_min) if (en_med > 0 and en_min > 0) else (en_med or en_min)
                    if ref_p > price:
                        return {
                            "comparison_price": ref_p,
                            "comparison_label": "에누리 시세",
                            "source": "enuri",
                        }
            # 3) 네이버 쇼핑 검색 API(키 설정 시에만 작동, 미설정 시 fail-open)
            try:
                nm = naver_market.query_naver_market(title, price)
            except Exception:
                nm = {}
            if nm.get("is_fake_discount"):
                return {"is_fake_discount": True}
            if int(nm.get("matched_count") or 0) >= 2:
                nv_med = int(nm.get("naver_median_price") or 0)
                nv_min = int(nm.get("naver_non_coupang_min") or nm.get("naver_min_price") or 0)
                ref_p = min(nv_med, nv_min) if (nv_med > 0 and nv_min > 0) else (nv_med or nv_min)
                if ref_p > price:
                    return {
                        "comparison_price": ref_p,
                        "comparison_label": "네이버 시세",
                        "source": "naver",
                    }
            return None

        def _parse_ohmyget_candidate(row: Dict[str, Any]) -> Dict[str, Any]:
            nonlocal ohmyget_search_used

            def _budgeted_om_search(keyword: str, limit: int = 10):
                nonlocal ohmyget_search_used
                if ohmyget_search_used >= OHMYGET_SEARCH_CAP_PER_RUN or not _consume_search_api_budget(f"ohmyget:{keyword}"):
                    return {"rCode": "-1", "message": "search_budget_exceeded"}
                ohmyget_search_used += 1
                return coupang_api.search_products(keyword, limit=limit, caller=f"ohmyget:{keyword}", purpose="discovery")

            return deal_discovery.parse_ohmyget_candidate(
                row,
                _fetch_discovery_page,
                clean_coupang_url,
                live_price_search=_budgeted_om_search,
                pre_search_filter=_jirum_pre_search_filter,
                market_baseline_lookup=_ohmyget_market_baseline_lookup,
                **_oracle_skip_flags(price_db),
            )

        def _resolve_ohmyget_mass_pid(mass_pid: str, title: str, price: int) -> str:
            """ohmyget_rss PID 시드를 Dealbago 또는 예산 내 쿠팡 API로 옵션 URL 변환(ohmyget /go/ 절대 미호출)."""
            nonlocal ohmyget_search_used
            _ = price
            pid_s = str(mass_pid or "").strip()
            if not pid_s.isdigit():
                return ""
            if not _is_http_block_cooldown(_is_source_blocked_this_run("dealbago", price_db)):
                try:
                    raw_db = _fetch_discovery_page(f"https://dealbago.com/coupang/{pid_s}")
                    txt_db = raw_db.decode("utf-8", errors="ignore") if isinstance(raw_db, (bytes, bytearray)) else str(raw_db or "")
                    m_cp = re.search(
                        rf"https?://(?:www\.|m\.)?coupang\.com/vp/products/{pid_s}\?[^\"'<>\s]*itemId=\d+[^\"'<>\s]*vendorItemId=\d+[^\"'<>\s]*",
                        txt_db,
                        re.IGNORECASE,
                    )
                    if m_cp:
                        return m_cp.group(0)
                except Exception:
                    pass
            try:
                db_opt = price_db.lookup_recent_option_for_product(pid_s, days=30)
                if db_opt and db_opt.get("vendor_item_id"):
                    return f"https://www.coupang.com/vp/products/{pid_s}?vendorItemId={db_opt['vendor_item_id']}"
                if db_opt and db_opt.get("item_id"):
                    return f"https://www.coupang.com/vp/products/{pid_s}?itemId={db_opt['item_id']}"
            except Exception:
                pass
            q_kw = _build_watchlist_search_query(str(title or "")) or str(title or "").strip()[:30]
            if q_kw and ohmyget_search_used < OHMYGET_SEARCH_CAP_PER_RUN and _consume_search_api_budget(f"ohmyget_rss:{pid_s}"):
                ohmyget_search_used += 1
                try:
                    s_res = coupang_api.search_products(q_kw, limit=10, caller=f"ohmyget_rss:{pid_s}", purpose="discovery")
                    s_rows = (s_res.get("data") or {}).get("productData") if isinstance(s_res, dict) and isinstance(s_res.get("data"), dict) else (s_res.get("data") if isinstance(s_res, dict) else [])
                    for item in (s_rows or []):
                        if isinstance(item, dict) and str(item.get("productId") or "").strip() == pid_s:
                            u = str(item.get("productUrl") or "").strip()
                            u_pid, u_iid, u_vid = _extract_affsdp_ids(u)
                            if u_pid == pid_s and u_iid and u_vid:
                                return f"https://www.coupang.com/vp/products/{u_pid}?itemId={u_iid}&vendorItemId={u_vid}"
                except Exception:
                    pass
            return ""

        def _parse_ohmyget_rss_candidate(row: Dict[str, Any]) -> Dict[str, Any]:
            nonlocal ohmyget_search_used

            def _budgeted_omr_search(keyword: str, limit: int = 10):
                nonlocal ohmyget_search_used
                if ohmyget_search_used >= OHMYGET_SEARCH_CAP_PER_RUN or not _consume_search_api_budget(f"ohmyget_rss:{keyword}"):
                    return {"rCode": "-1", "message": "search_budget_exceeded"}
                ohmyget_search_used += 1
                return coupang_api.search_products(keyword, limit=limit, caller=f"ohmyget_rss:{keyword}", purpose="discovery")

            return deal_discovery.parse_ohmyget_candidate(
                row,
                _fetch_discovery_page,
                clean_coupang_url,
                live_price_search=_budgeted_omr_search,
                pre_search_filter=_jirum_pre_search_filter,
                market_baseline_lookup=_ohmyget_market_baseline_lookup,
                mass_resolver=_resolve_ohmyget_mass_pid,
                **_oracle_skip_flags(price_db),
            )

        hotdealmoeum_search_used = 0

        def _parse_hotdealmoeum_candidate(row: Dict[str, Any]) -> Dict[str, Any]:
            nonlocal hotdealmoeum_search_used

            def _budgeted_hdm_search(keyword: str, limit: int = 10):
                nonlocal hotdealmoeum_search_used
                if hotdealmoeum_search_used >= OHMYGET_SEARCH_CAP_PER_RUN or not _consume_search_api_budget(f"hotdealmoeum:{keyword}"):
                    return {"rCode": "-1", "message": "search_budget_exceeded"}
                hotdealmoeum_search_used += 1
                return coupang_api.search_products(keyword, limit=limit, caller=f"hotdealmoeum:{keyword}", purpose="discovery")

            return deal_discovery.parse_hotdealmoeum_candidate(
                row,
                _fetch_discovery_page,
                clean_coupang_url,
                live_price_search=_budgeted_hdm_search,
                pre_search_filter=_jirum_pre_search_filter,
                skip_origin_hosts=(None if local_kr_only else deal_discovery.HOTDEALMOEUM_KR_ONLY_ORIGIN_HOSTS),
                **_oracle_skip_flags(price_db),
            )

        def _parse_geniealert_candidate(row: Dict[str, Any]) -> Dict[str, Any]:
            nonlocal geniealert_search_used

            def _budgeted_ga_search(keyword: str, limit: int = 10):
                nonlocal geniealert_search_used
                if geniealert_search_used >= GENIEALERT_SEARCH_CAP_PER_RUN or not _consume_search_api_budget(f"geniealert:{keyword}"):
                    return {"rCode": "-1", "message": "search_budget_exceeded"}
                geniealert_search_used += 1
                return coupang_api.search_products(keyword, limit=limit, caller=f"geniealert:{keyword}", purpose="discovery")

            return deal_discovery.parse_geniealert_candidate(
                row,
                _fetch_discovery_page,
                live_price_search=_budgeted_ga_search,
                pre_search_filter=_jirum_pre_search_filter,
            )

        def _dealbago_pre_search_filter(detail: Dict[str, Any]) -> bool:
            title_db = str(detail.get("extracted_title") or "")
            price_db_v = int(detail.get("extracted_price") or 0)
            comp_db = int(detail.get("comparison_price") or 0)
            if price_db_v < 1000 or comp_db <= price_db_v:
                return False
            drop_db = (comp_db - price_db_v) * 100 // comp_db
            save_db = comp_db - price_db_v
            cat_db = classify_deal_category(title_db, "")
            tier_r, tier_s = _non_it_discount_minimums(price_db_v, cat_db)
            req_r = DEALBAGO_IT_MIN_DISCOUNT_RATE if cat_db == "it" else max(DEALBAGO_MIN_DISCOUNT_RATE, tier_r)
            req_s = max(DEALBAGO_MIN_SAVINGS_WON, tier_s)
            return drop_db >= req_r and save_db >= req_s

        def _parse_dealbago_candidate(url: str):
            nonlocal dealbago_search_used

            def _budgeted_dealbago_search(keyword: str, limit: int = 10):
                nonlocal dealbago_search_used
                if dealbago_search_used >= DEALBAGO_SEARCH_CAP_PER_RUN or not _consume_search_api_budget(f"dealbago:{keyword}"):
                    return {"rCode": "-1", "message": "search_budget_exceeded"}
                dealbago_search_used += 1
                return coupang_api.search_products(keyword, limit=limit, caller=f"dealbago:{keyword}", purpose="discovery")

            return parse_discovery_detail(
                url,
                live_price_search=_budgeted_dealbago_search,
                pre_search_filter=_dealbago_pre_search_filter,
            )

        raw_sources = _build_runner_sources(
            local_kr_only,
            _parse_lowchart_drop,
            _parse_dealspot_drop,
            _parse_dealbago_comm_candidate,
            _parse_whatdeal_candidate,
            _parse_ohmyget_candidate,
            _parse_geniealert_candidate,
            kr_failover_active=kr_failover_active,
            parse_hotdealmoeum_detail=_parse_hotdealmoeum_candidate,
            parse_ohmyget_rss_detail=_parse_ohmyget_rss_candidate,
        )
        sources = tuple(
            (
                c,
                _parse_jirum_candidate
                if s == "jirum"
                else (_parse_dealbago_candidate if s == "dealbago" else p),
                s,
            )
            for c, p, s in raw_sources
        )
        slot_flush_due = should_flush_slot_before_background_observe(flyer_queue, quota)
        collected_by_source: List[Tuple[str, Any, List[Dict[str, Any]]]] = []
        for collector, parser, source_name in sources:
            fb_src = funnel_by_source.setdefault(
                source_name,
                {"found": 0, "new": 0, "price_ok": 0, "passed": 0, "blocked": 0, "reasons": {}},
            )
            if source_name == "lowchart" and _remaining_lowchart_room() <= 0:
                logger.info(
                    f"⏸️ [lowchart] 일일 상한({DAILY_MAX_LOWCHART_DEALS}건) 도달 — 목록 수집 생략"
                )
                continue
            if source_name == "lowchart" and slot_flush_due:
                logger.info("⏸️ [lowchart] 정기 슬롯 우선 송출 회차 — 쿠팡 검색 한도 보호를 위해 다음 회차로 연기")
                continue
            if source_name == "dealbago" and _remaining_dealbago_room() <= 0:
                logger.info(
                    f"⏸️ [dealbago] 일일 상한({DAILY_MAX_DEALBAGO_DEALS}건) 도달 — 목록 수집 생략"
                )
                continue
            if source_name == "dealspot" and (not ENABLE_DEALSPOT_FEED or _remaining_dealspot_room() <= 0):
                if not ENABLE_DEALSPOT_FEED:
                    logger.info("⏸️ [dealspot] /deals/?view=drop 피드 지연(13~14일)으로 일시중지 — 목록 수집 생략")
                else:
                    logger.info(
                        f"⏸️ [dealspot] 일일 상한({DAILY_MAX_DEALSPOT_DEALS}건) 도달 — 목록 수집 생략"
                    )
                continue
            cd = _is_discovery_blocked(source_name, price_db)
            if cd:
                if _is_http_block_cooldown(cd):
                    fb_src["blocked"] = int(fb_src.get("blocked", 0) or 0) + 1
                    try:
                        st_map = {r["source"]: r for r in price_db.list_source_poll_states()}
                        b_mins = int((st_map.get(source_name) or {}).get("blocked_minutes") or 0)
                    except Exception:
                        b_mins = 0
                    dur_part = f", 지속 {b_mins}분" if b_mins > 0 else ""
                    logger.info(
                        f"⏸️ [{source_name}] 쿨다운 중 (HTTP {cd.get('status_code')}{dur_part}, ~{cd.get('cooldown_until')}) — 목록 수집 생략"
                    )
                else:
                    logger.info(
                        f"⏸️ [{source_name}] 빈결과 자동 일시정지 중 (~{cd.get('cooldown_until')}) — 목록 수집 생략"
                    )
                continue
            next_allowed = price_db.get_source_next_allowed(source_name)
            if next_allowed is not None:
                logger.info(
                    f"⏱️ [{source_name}] 조회 간격 대기 중 (~{next_allowed.strftime('%H:%M')} KST) — 목록 수집 생략"
                )
                continue
            next_sec = _compute_source_next_interval_seconds(source_name, local_kr_only=local_kr_only)
            poll_failed = False
            poll_err_status = 0
            _LAST_COLLECTOR_RAW_POSTS.pop(source_name, None)
            try:
                rows = collector()
            except Exception as e:
                poll_failed = True
                poll_err_status = int(getattr(getattr(e, "response", None), "status_code", 0) or 0)
                logger.error(f"[{source_name}] 목록 수집 오류: {e}")
                fb_src["reasons"][_list_failure_reason(e)] = 1
                rows = []
            blocked_now = _is_http_block_cooldown(_is_source_blocked_this_run(source_name, price_db))
            if not rows and blocked_now:
                fb_src["blocked"] = int(fb_src.get("blocked", 0) or 0) + 1
            if poll_failed and not blocked_now:
                price_db.record_source_poll_result(
                    source_name,
                    ok=False,
                    next_interval_seconds=next_sec,
                    blocked=False,
                    status_code=poll_err_status,
                )
            elif not poll_failed and not blocked_now:
                prev_ps = price_db.get_source_poll_state(source_name) or {}
                prev_empty_streak = int(prev_ps.get("empty_streak") or 0)
                prev_stale_streak = int(prev_ps.get("stale_streak") or 0)
                raw_posts_cnt = _LAST_COLLECTOR_RAW_POSTS.get(source_name)
                is_empty_rows = (len(rows) == 0) and (raw_posts_cnt is None or raw_posts_cnt == 0)
                all_items_expired_or_stale = bool(rows) and all(
                    _is_row_explicitly_stale_or_expired(row) for row in rows
                )
                poll_st = price_db.record_source_poll_result(
                    source_name,
                    ok=True,
                    next_interval_seconds=next_sec,
                    blocked=False,
                    status_code=200,
                    empty=is_empty_rows,
                    stale=all_items_expired_or_stale,
                )
                if int(poll_st.get("recovered_minutes") or 0) > 0:
                    logger.info(
                        f"✅ [{source_name}] 차단 복구 확인 (이전 차단 지속 약 {poll_st['recovered_minutes']}분)"
                    )
                cur_empty_streak = int(poll_st.get("empty_streak") or 0)
                cur_stale_streak = int(poll_st.get("stale_streak") or 0)
                if (prev_empty_streak >= 6 or prev_stale_streak >= 6) and not is_empty_rows and not all_items_expired_or_stale:
                    logger.info(f"✅ [{source_name}] 자동 일시정지 해제 — 정상 신선 행 복구 확인")
                elif not is_quiet_hours() and (cur_empty_streak >= 6 or cur_stale_streak >= 6):
                    price_db.set_source_cooldown(source_name, 0, 120, reason="auto_pause_empty_or_stale")
                    logger.warning(
                        f"⏸️ [{source_name}] 연속 빈결과({cur_empty_streak})/지연({cur_stale_streak}) 감지 — 2시간 자동 일시정지 후 1회 탐침 예정"
                    )
            if source_name == "ppomppu":
                fb_src["routes"] = {
                    rk: {
                        "found": len(r_ids),
                        "new": sum(1 for rid in r_ids if rid not in seen),
                    }
                    for rk, r_ids in _LAST_PPOMPPU_ROUTE_IDS.items()
                }
            if source_name == "jirum":
                fb_src["routes"] = {
                    origin: {"found": len(group), "new": sum(row["id"] not in seen for row in group)}
                    for origin in deal_discovery.ORIGINS
                    if (group := [row for row in rows if row["origin"] == origin])
                }
            if source_name == "dealbago_comm":
                origins_present = sorted({str(row.get("origin") or "") for row in rows if row.get("origin")})
                fb_src["routes"] = {
                    origin: {"found": len(group), "new": sum(row["id"] not in seen for row in group)}
                    for origin in origins_present
                    if (group := [row for row in rows if row.get("origin") == origin])
                }
            if source_name in ("whatdeal", "ohmyget", "ohmyget_rss", "hotdealmoeum"):
                origins_present = sorted({str(row.get("origin") or "") for row in rows if row.get("origin")})
                fb_src["routes"] = {
                    origin: {"found": len(group), "new": sum(row["id"] not in seen for row in group)}
                    for origin in origins_present
                    if (group := [row for row in rows if row.get("origin") == origin])
                }
            fb_src["found"] = len(rows)
            new_rows = [row for row in rows if row.get("id") not in seen]
            fb_src["new"] = len(new_rows)
            collected_by_source.append((source_name, parser, rows))

        try:
            runner_src_names = {s for _, _, s in sources}
            st_items = [r for r in price_db.list_source_poll_states() if r.get("source") in runner_src_names]
            if st_items:
                summary_parts = []
                for r in st_items:
                    b_m = int(r.get("blocked_minutes") or 0)
                    b_tag = f"·차단{b_m}분" if b_m > 0 else ""
                    summary_parts.append(f"{r['source']}({r['ok_runs']}/{r['fail_runs']}{b_tag})")
                logger.info("📊 [소스 상태] %s", " · ".join(summary_parts))
        except Exception:
            pass

        iterators = {
            src: [row for row in rows if row.get("id") not in seen]
            for src, _, rows in collected_by_source
        }
        parser_map = {src: parser for src, parser, _ in collected_by_source}
        attempts_by_source = {src: 0 for src, _, _ in collected_by_source}
        active_sources = [src for src, _, _ in collected_by_source if iterators.get(src)]

        while active_sources:
            if (run_stats["queued"] + run_stats["sent"]) >= MAX_COMMUNITY_PER_RUN or len(flyer_queue) >= _remaining_daily_room():
                break
            next_active: List[str] = []
            for src in active_sources:
                if (run_stats["queued"] + run_stats["sent"]) >= MAX_COMMUNITY_PER_RUN or len(flyer_queue) >= _remaining_daily_room():
                    break
                if _is_discovery_blocked(src, price_db):
                    logger.info(f"⏸️ [{src}] 회차 중 차단/쿨다운 진입 — 추가 후보 조회 중단")
                    continue
                if src == "lowchart" and _remaining_lowchart_room() <= 0:
                    continue
                if src == "dealbago" and _remaining_dealbago_room() <= 0:
                    continue
                if src == "dealspot" and _remaining_dealspot_room() <= 0:
                    continue
                attempt_limit = (
                    4 if src in ("lowchart", "jirum")
                    else (6 if src in ("dealbago", "dealbago_comm", "whatdeal", "ohmyget", "ohmyget_rss", "hotdealmoeum", "geniealert", "dealspot") else MAX_PER_SOURCE_PER_RUN)
                )
                if attempts_by_source[src] >= attempt_limit:
                    continue
                q_rows = iterators[src]
                processed_one = False
                while q_rows and not processed_one:
                    cand = q_rows.pop(0)
                    wait_key = f"{src}:{cand['id']}"
                    pending_wait = price_db.get_pending_wait(wait_key)
                    skip_wait, skip_reason = price_db.should_skip_wait_recheck(
                        wait_key, _wait_recheck_min_minutes(pending_wait)
                    )
                    if skip_wait:
                        if skip_reason == "expired":
                            seen.add(cand["id"])
                            save_seen(seen)
                            _drop_ocr_cache_entry(ocr_cache, cand["id"])
                            price_db.delete_pending_wait(wait_key)
                        continue
                    attempts_by_source[src] += 1
                    process_deal(
                        cand,
                        parser_map[src],
                        src,
                        seen,
                        flyer_queue=flyer_queue,
                        quota=quota,
                        run_stats=run_stats,
                        ocr_cache=ocr_cache,
                        alerts_cache=alerts_cache,
                        notified_deal_ids=notified_deal_ids,
                        funnel_stats=funnel_by_source,
                    )
                    processed_one = True
                if _is_discovery_blocked(src, price_db):
                    logger.info(f"⏸️ [{src}] 상세 조회 중 차단/429 감지 — 동일 회차 남은 후보 중단")
                    continue
                if q_rows and attempts_by_source[src] < attempt_limit:
                    next_active.append(src)
            active_sources = next_active

    queued_this_run = run_stats["queued"]
    total_sent = run_stats["sent"]

    # 정기 1·2·3차 슬롯이 열려 있으면 백그라운드 시드/추적 관측이 검색 한도(7회)를 소모하기 전에 대기 큐부터 실시간 검증 후 송출
    if should_flush_slot_before_background_observe(flyer_queue, quota):
        try:
            latest_ids, latest_marks = fetch_published_deal_history()
            _remove_published_from_queue(flyer_queue, latest_ids, latest_marks)
            total_sent += flush_flyer_queue(flyer_queue, quota, seen=seen, funnel_stats=funnel_by_source)
        except Exception as pre_fq_err:
            logger.warning(f"정기 슬롯 우선 전단지 플러시 생략: {pre_fq_err}")

    # 골드박스 · 랭킹급등 역검증 + 쿠팡 카테고리 베스트 · 고가 IT·가전 시드 관측(Shadow) + 직접 가격 추적 (Actions 24시간)
    category_rows = []
    if local_kr_only and _should_run_kr_goldbox_early():
        try:
            d_ids, d_marks = fetch_published_deal_history()
            seen.update(d_ids)
            seen.update(d_marks)
            gb_stat = run_goldbox_autonomous_scan(
                seen,
                price_db,
                flyer_queue,
                alerts_cache=alerts_cache,
                notified_deal_ids=notified_deal_ids,
                funnel_by_source=funnel_by_source,
                quota=quota,
            )
            queued_this_run += int((gb_stat or {}).get("queued", 0) or 0)
        except Exception as gb_err:
            logger.warning(f"한국 PC 골드박스 선점 스캔 생략: {gb_err}")
    if not local_kr_only:
        try:
            gb_stat = run_goldbox_autonomous_scan(
                seen,
                price_db,
                flyer_queue,
                alerts_cache=alerts_cache,
                notified_deal_ids=notified_deal_ids,
                funnel_by_source=funnel_by_source,
                quota=quota,
            )
            queued_this_run += int((gb_stat or {}).get("queued", 0) or 0)
        except Exception as gb_err:
            logger.warning(f"골드박스 자체스캔 생략: {gb_err}")

        # rank_surge는 category_best_shadow가 순위 이력을 갱신하기 전에 직전 순위 대비 급등을 먼저 판정해야 한다.
        try:
            rs_stat = run_rank_surge_cold_start_verify(
                seen,
                price_db,
                flyer_queue,
                alerts_cache=alerts_cache,
                notified_deal_ids=notified_deal_ids,
                funnel_by_source=funnel_by_source,
                quota=quota,
            )
            queued_this_run += int((rs_stat or {}).get("queued", 0) or 0)
        except Exception as rs_err:
            logger.warning(f"랭킹급등 역검증 생략: {rs_err}")

        try:
            run_category_best_shadow_observe(seen, price_db, funnel_by_source=funnel_by_source, observed_rows=category_rows)
        except Exception as cb_err:
            logger.warning(f"카테고리 베스트 관측 생략: {cb_err}")

        try:
            run_coupang_pl_shadow_observe(seen, price_db, funnel_by_source=funnel_by_source, observed_rows=category_rows)
        except Exception as pl_err:
            logger.warning(f"쿠팡PB 관측 생략: {pl_err}")

        try:
            rc_stat = run_coupang_reco_observe(
                seen,
                price_db,
                funnel_by_source=funnel_by_source,
                observed_rows=category_rows,
                flyer_queue=flyer_queue,
                alerts_cache=alerts_cache,
                notified_deal_ids=notified_deal_ids,
                quota=quota,
            )
            queued_this_run += int((rc_stat or {}).get("queued", 0) or 0)
        except Exception as reco_err:
            logger.warning(f"쿠팡 추천상품 관측 생략: {reco_err}")

        try:
            sync_purchased_products_to_watchlist(seen, price_db, observed_rows=category_rows)
        except Exception as ow_err:
            logger.warning("구매 수요 관측 생략 (%s)", type(ow_err).__name__)

        try:
            d_ids, d_marks = fetch_published_deal_history()
            seen.update(d_ids)
            seen.update(d_marks)
            dt_stat = run_direct_coupang_price_tracker(
                seen,
                price_db,
                alerts_cache=alerts_cache,
                notified_deal_ids=notified_deal_ids,
                funnel_by_source=funnel_by_source,
                category_rows=category_rows,
                flyer_queue=flyer_queue,
                quota=quota,
            )
            queued_this_run += int((dt_stat or {}).get("queued", 0) or 0)
        except Exception as dt_err:
            logger.warning(f"쿠팡 직접 가격 추적 생략: {dt_err}")
        finally:
            _reserve_recheck_lookups(0)

        try:
            run_high_ticket_seed_observe(
                seen,
                price_db,
                funnel_by_source=funnel_by_source,
                observed_rows=category_rows,
                alerts_cache=alerts_cache,
            )
        except Exception as seed_err:
            logger.warning(f"고가 IT·가전 시드 관측 생략: {seed_err}")

    # 토스쇼핑 쉐어링크 파이프라인 (기본 OFF: ENABLE_TOSS_DEALS=1 + 관리자 목업 승인 후 가동)
    if ENABLE_TOSS_DEALS:
        try:
            total_sent += run_toss_deal_pipeline(
                seen,
                quota,
                alerts_cache=alerts_cache,
                notified_deal_ids=notified_deal_ids,
                price_db=price_db,
                local_kr_only=local_kr_only,
                funnel_by_source=funnel_by_source,
                failover_state=eff_failover,
            )
        except Exception as toss_err:
            logger.warning(f"토스쇼핑 파이프라인 생략: {toss_err}")

    # 모든 수집처를 처리한 뒤 같은 회차의 검증된 상품만 묶어 한 건부터 송출
    try:
        if flyer_queue and should_flush_partial_queue(flyer_queue, quota=quota)[0]:
            latest_ids, latest_marks = fetch_published_deal_history()
            _remove_published_from_queue(flyer_queue, latest_ids, latest_marks)
        total_sent += flush_flyer_queue(flyer_queue, quota, seen=seen, funnel_stats=funnel_by_source)
    except Exception as fq_err:
        logger.warning(f"전단지 큐 플러시 생략: {fq_err}")

    _reserve_publication_lookups([])

    # '식료품 전체' 다건 모음 대기열이 슬롯 시각을 넘겼으면 전단지 PNG DM으로 발송
    try:
        dispatch_pending_food_digest_flyers(coupang_api)
    except Exception as fd_err:
        logger.warning(f"식료품 모음 전단지 발송 생략: {fd_err}")

    # 최근 24시간 내 채널 게시물 종료(D1 동기화)·direct_tracker 가격 변동 감시 (GHA + 한국PC 공용)
    if not is_quiet_hours():
        try:
            check_and_mark_closed_posts(limit=15, failover_active=kr_failover_active)
        except Exception as cm_err:
            logger.warning(f"품절 감시 생략: {cm_err}")

    # 가격·송출 이력은 보존하고 임시 데이터만 만료 처리한다.
    now_kst = datetime.now(KST)
    if now_kst.hour == 4 and now_kst.minute < 25:
        try:
            pruned = price_db.prune_old_records(now=now_kst)
            if any(pruned.values()):
                logger.info(f"🧹 [DB 자동 정리] {pruned}")
            _prune_http_cache(max_age_hours=1)
        except Exception as pr_err:
            logger.warning(f"DB 자동 정리 생략: {pr_err}")

    if not local_kr_only:
        # 매일 20:30 로켓배송 마감 전 오늘의 베스트 TOP 4 앵콜 전단지 송출
        if ENABLE_TOP_CLICKS_RECAP or "--force-top-clicks" in sys.argv:
            try:
                total_sent += run_top_clicks_recap_if_evening(seen, quota)
            except Exception as tc_err:
                logger.warning(f"20시 클릭 TOP 앵콜 생략: {tc_err}")

        # 채널 구독자 증가 체크 (로컬 봇 백업)
        try:
            check_and_notify_channel_members()
        except Exception as mem_err:
            logger.warning(f"채널 인원 체크 생략: {mem_err}")

        # 클라우드 봇 /status 조회용 전단지·대기큐 현황 동기화 (워커 워치독 하트비트 겸용)
        try:
            report_flyer_status(
                str(quota.get("date") or ""),
                int(quota.get("community_sent", 0) or 0),
                0,
                len(flyer_queue),
                waiting_items=_serialize_waiting_flyer_items(flyer_queue),
            )
        except Exception as st_err:
            logger.warning(f"전단지 현황 D1 기록 생략: {st_err}")

        if ENABLE_NEWSROOM_PROMO_ALERT or "--force-newsroom" in sys.argv:
            try:
                check_coupang_newsroom_promos(seen)
            except Exception as nr_err:
                logger.debug(f"쿠팡 뉴스룸 기획전 감지 생략: {nr_err}")

    if _HTTP_CACHE_STATS["hits"] or _HTTP_CACHE_STATS["misses"]:
        logger.info(
            "⚡ [HTTP 캐시] 재사용=%d건 · 신규조회=%d건",
            _HTTP_CACHE_STATS["hits"],
            _HTTP_CACHE_STATS["misses"],
        )
    if funnel_by_source:
        it_counts: Dict[str, int] = {}
        for bucket in funnel_by_source.values():
            for reason, count in (bucket.get("reasons") or {}).items():
                if reason.startswith("it_"):
                    it_counts[reason] = it_counts.get(reason, 0) + int(count)
        logger.info("[IT·가전 시세] 30일 중앙값·최저가 검증 적용 · 사유별 제외 %s", it_counts)
        try:
            _report_source_funnel_with_health(
                funnel_by_source,
                date_str=datetime.now(KST).strftime("%Y-%m-%d"),
                runner="kr" if local_kr_only else "gha",
                enuri_health=enuri_market.get_run_health(),
                source_health=_build_source_health_summary(price_db),
            )
        except Exception as fn_err:
            logger.warning(f"출처별 수집 퍼널 D1 보고 생략: {fn_err}")

    if exchange:
        try:
            import price_exchange
            logger.info("실측 가격 공유 결과 %s", price_exchange.publish(price_db, runner))
        except Exception as exc:
            logger.warning("실측 가격 공유 보류, 다음 회차 재시도 (%s)", type(exc).__name__)
    try:
        sync_price_baselines_to_d1(seen, price_db)
    except Exception as ps_out_err:
        logger.debug(f"D1 시세동기화 송신 생략: {ps_out_err}")

    if local_kr_only and ENABLE_TOSS_DEALS:
        # 토스쇼핑 주문·마일스톤 알림 및 밤 23시 일일·월간 결산 (쿠팡 결산과 별개 메시지, 허용된 한국 PC IP 전용)
        try:
            check_and_notify_toss_sales(local_kr_only=local_kr_only)
        except Exception as ts_err:
            logger.warning("토스쇼핑 주문 알림 생략 (%s)", type(ts_err).__name__)

        try:
            run_toss_daily_report_if_night(
                local_kr_only=local_kr_only,
                force=("--force-toss-report" in sys.argv),
            )
        except Exception as tr_err:
            logger.warning("토스쇼핑 일일 결산 생략 (%s)", type(tr_err).__name__)
        try:
            import ops_snapshot as _ops_snap
            _ops_snap.record_daily_snapshot_if_due()
        except Exception as snap_err:
            logger.warning("운영 지표 일일 스냅샷 생략 (%s)", type(snap_err).__name__)

    if not local_kr_only:
        # 최근 4일 주문 집계 감지 및 마일스톤 알림
        try:
            check_and_notify_sales()
        except Exception as sl_err:
            logger.warning("판매 집계 알림 생략 (%s)", type(sl_err).__name__)

        # 밤 23시 일일·월간 결산 리포트 (하루 1회만 발송)
        try:
            total_sent += run_daily_report_if_night(seen)
        except Exception as dr_err:
            logger.warning("일일 결산 리포트 생략 (%s)", type(dr_err).__name__)

        if total_sent > 0 or queued_this_run > 0:
            sync_git_push()

    if _hb_state is not None:
        _hb_state["exit_stage"] = "complete"
        _hb_state["queue_waiting"] = len(flyer_queue)
        _hb_state["sources"] = {
            str(s): {
                "found": int((v or {}).get("found", 0) or 0),
                "passed": int((v or {}).get("passed", 0) or 0),
                "blocked": int((v or {}).get("blocked", 0) or 0),
            }
            for s, v in funnel_by_source.items()
        }
        _hb_state["toss_sent_today"] = int(quota.get("toss_sent", 0) or 0)
        _hb_state["toss_night_sent"] = int(quota.get("toss_night_sent", 0) or 0)
    logger.info(f"🎉 모든 작업 완료! (금회 전단지 큐 적재 {queued_this_run}건 / 채널 송출 {total_sent}건)")
    return recent_posts


if __name__ == "__main__":
    main()
