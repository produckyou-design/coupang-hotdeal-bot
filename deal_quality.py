"""채널·알림 공통 표시와 동일 구성의 단가 비교."""
import math
import re
import unicodedata
from datetime import datetime

from price_history import KST, compute_effective_unit_metrics

_SIZE = re.compile(r"(?<![\d.])\d+(?:\.\d+)?(?:kg|ml|g|l|개|매|팩|입|봉|병|캔|롤|포|장|마리)(?![가-힣a-z])", re.I)
_COUNT = re.compile(r"\d+(?:개|매|팩|입|봉|병|캔|롤|포|장|마리)$")
_HL_SIZE = re.compile(
    r"(?<![\d.])\d+(?:\.\d+)?(?:개입|매입|팩입|봉입|포입|캔입|병입|롤입|장입|봉지|박스|상자|묶음|세트|캡슐|kg|ml|g|l|개|매|팩|입|봉|병|캔|롤|포|장|마리)(?![가-힣a-z])",
    re.I,
)
_HL_COUNT = re.compile(r"\d+(?:개입|매입|팩입|봉입|포입|캔입|병입|롤입|장입|봉지|박스|상자|묶음|세트|캡슐|개|매|팩|입|봉|병|캔|롤|포|장|마리)$")
_BUNDLE_FILLER = frozenset({"듬뿍", "프리미엄", "국내산", "오리지널", "인기", "추천", "신상", "한정", "특가", "더", "강력한", "무첨가", "전용"})
_CITY_SITE_PREFIX_RE = re.compile(r"^(?:함께해서\s*즐거워지는\s*곳\s*[-–—|:]\s*)?(?:시티|CITY)\s*[-–—|:]\s*", re.I)
_LEAD_SHOP_TAG_RE = re.compile(r"^\[(?:쿠팡|쿠팡와우|와우|로켓|특가)\]\s*", re.I)
_PREFIX = re.compile(r"^\(?(?:지역별\s*상이|로켓프레시|로켓와우|로켓배송|쿠팡|와우전용|무료배송|쿠폰적용)\)\s*")
_UNMATCHED_PREFIX = re.compile(r"^[^()\[\]\d][^()\[\]]{0,9}\)\s*")
_TAGS = {
    "반려": r"강아지|고양이|반려동물|반려견|반려묘|고양이모래|애견|애묘|사료|츄르|배변패드",
    "유아": r"기저귀|분유|아기용|유아용|젖병|유모차|카시트|아기물티슈|이유식|아기턱받이|유아턱받이",
    "뷰티": r"립스틱|선크림|토너패드|마스카라|클렌징폼|클렌징오일|클렌징\s*밀크|폼클렌징|세럼|헤어왁스|헤어오일|수분크림|아이크림|핸드크림|바디로션|로션|앰플|마스크팩|틴트|향수",
    "생필품": r"세제|휴지|락스|지퍼백|세정제|화장지|물티슈|쓰레기봉투|위생봉투|손잡이\s*봉투|키친타올|섬유유연제|섬유탈취제|탈취제|냉장고\s*탈취제|페브리즈|스타일러시트|빨래|건조대|걸레|청소포|샴푸|린스|트리트먼트|바디워시|비누|치약|칫솔|가글|핸드워시|수세미|제습제|방향제|마스크|냄비|프라이팬|후라이팬|텀블러|밀폐용기|찜기|계란\s*찜기|조리기|라면기|밥용기|보관용기|도시락통|조리도구|저울|주방\s*저울|계량|클리너|건전지|샤워기",
    "가전": r"드라이기|시계|이어폰|청소기|냉장고(?!\s*(?:용(?:\s|$)|용기|탈취|정리|수납|바구니|트레이|매트|선반|커버|덮개))|노트북|커피머신|헤어드라이어|충전기|보조배터리|키보드|마우스|모니터|스피커|헤드폰|안마의자|에어프라이어|전자레인지(?!\s*(?:용(?:\s|$)|용기|밥용기|냉동밥|보관|찜기|계란\s*찜기|라면기|조리기|그릇|도시락|덮개|커버|탈취|매트|정리|수납|선반|바구니|트레이))|밥솥|가습기|제습기|공기청정기|선풍기|히터|전기장판|면도기|전동칫솔|태블릿|아이패드|리전|지포스|그래픽카드|SSD|공유기",
    "식품": r"라면|우유|커피|과자|딸기|참치|쿠키|야끼소바|야키소바|볶음면|포카칩|빈츠|신짱|치즈|초콜릿|아이스크림|요거트|요구르트|탄산음료|보리차|마테차|아메리카노|비빔면|짬뽕|우동|파스타|국수|냉면|만두|소시지|스팸|살코기햄|베이컨|닭가슴살|한돈|등뼈|훈제\s*오리|오리고기|토종닭|새우|명태|고등어|연어|돈까스|김치|현미밥|햇반|즉석밥|두부|미역|유부|계란|특란|사과|감귤|샤인머스켓|바나나|복숭아|블루베리|찰떡파이|다이제|초코바|쵸코하임|초코하임|마가렛트|몰티져스|킨더|빼빼로|약과|김부각|꼬북칩|카스테라|고구마칩|두유|생수|탄산수|주스|콜라|사이다|애사비|스파클링|젤리|견과|아몬드|시리얼|오트밀|간장|고추장|된장|참기름|올리브유|식용유|식빵|프로틴|몽쉘|케이크|케익|생크림|휘핑크림|슈크림|카스타드|오예스|초코파이|티라미수|마카롱|와플|도넛|까르보나라|푸딩",
}


def strip_prefix(raw):
    name = unicodedata.normalize("NFKC", str(raw or "")).strip()
    for _ in range(2):
        stripped = _CITY_SITE_PREFIX_RE.sub("", name).strip()
        stripped = _LEAD_SHOP_TAG_RE.sub("", stripped).strip()
        if stripped == name:
            break
        name = stripped
    name = _PREFIX.sub("", name)
    return _UNMATCHED_PREFIX.sub("", name).strip()


def display_title(raw):
    name = strip_prefix(raw)
    name = re.sub(r"유한락스[\s,]+유한양행\b", "유한락스", name)
    name = re.sub(r"(탁상용 디지털 시계 무소음) 탁상시계\b", r"\1", name)
    return " ".join(name.split())


def _name(raw):
    name = display_title(raw)
    return " ".join(re.sub(r"(?<!\d),|,(?!\d)", " ", name).split())


def _format_quantified_plus_headline(raw_name, limit=28):
    norm = re.sub(r"\s*\+\s*", " + ", raw_name)
    tokens = norm.split()
    segs = [[]]
    for tok in tokens:
        if tok == "+":
            if segs[-1]:
                segs.append([])
        else:
            segs[-1].append(tok)
    segs = [s for s in segs if s]
    quantified = sum(1 for s in segs if any(_HL_SIZE.fullmatch(t) for t in s))
    if len(segs) < 2 or quantified < 2:
        return None
    last = segs[-1]
    while len(last) >= 2 and last[-1] in {"1세트", "1박스", "1묶음"} and any(_HL_SIZE.fullmatch(t) for t in last[:-1]):
        last.pop()
    full_spaced = " + ".join(" ".join(s) for s in segs)
    if len(full_spaced) <= limit:
        return full_spaced
    for s in segs:
        non_spec_cnt = sum(1 for t in s if not _HL_SIZE.fullmatch(t))
        if non_spec_cnt >= 2:
            kept = []
            rem = non_spec_cnt
            for t in s:
                if t in _BUNDLE_FILLER and rem >= 2:
                    rem -= 1
                    continue
                kept.append(t)
            s[:] = kept
    full_compact = "+".join(" ".join(s) for s in segs)
    if len(full_compact) <= limit:
        return full_compact
    if all(any(re.search(r"(?:kg|ml|g|l)$", t, re.I) for t in s) and len([t for t in s if _HL_SIZE.fullmatch(t)]) >= 2 for s in segs):
        for s in segs:
            s[:] = [t for t in s if t not in {"1팩", "1개", "1개입"}]
        full_compact = "+".join(" ".join(s) for s in segs)
        if len(full_compact) <= limit:
            return full_compact
    for idx, s in enumerate(segs):
        specs = [t for t in s if _HL_SIZE.fullmatch(t)]
        names = [t for t in s if not _HL_SIZE.fullmatch(t)]
        if len(names) >= 3:
            names = [names[0], names[-1]] if idx == 0 else [names[-1]]
        elif idx == 0 and len(names) == 2 and len(full_compact) > limit:
            names = [names[0], names[-1]]
        s[:] = names + specs
    full_compact = "+".join(" ".join(s) for s in segs)
    if len(full_compact) <= max(limit, 32):
        return full_compact
    return full_compact[: max(limit, 32) - 1].rstrip() + "…"


def is_quantified_plus_bundle(raw):
    raw_name = _name(raw)
    if "+" not in raw_name:
        return False
    norm = re.sub(r"\s*\+\s*", " + ", raw_name)
    segs = [[]]
    for tok in norm.split():
        if tok == "+":
            if segs[-1]:
                segs.append([])
        else:
            segs[-1].append(tok)
    segs = [s for s in segs if s]
    return len(segs) >= 2 and sum(1 for s in segs if any(_HL_SIZE.fullmatch(t) for t in s)) >= 2


def headline(raw, limit=28):
    raw_name = _name(raw)
    plus_hl = _format_quantified_plus_headline(raw_name, limit=limit)
    if plus_hl is not None:
        return plus_hl
    words = raw_name.split()
    tail = []
    while words and _HL_SIZE.fullmatch(words[-1]):
        tail.insert(0, words.pop())
    if len(tail) > 1:
        tail = [t for t in tail if t not in {"1개", "1개입"}] or tail[-1:]
    word_lows = {w.lower() for w in words}
    dedup_tail = []
    seen_tail = set()
    for t in tail:
        tl = t.lower()
        if tl in word_lows or tl in seen_tail:
            continue
        seen_tail.add(tl)
        dedup_tail.append(t)
    tail = dedup_tail
    tail.sort(key=lambda t: bool(_HL_COUNT.fullmatch(t)))
    if words and words[-1] == "(XL)" and "딸기" in words:
        words.pop()
    if "+" in words and len(" ".join(words + tail)) > limit:
        words = words[:words.index("+")]
        if "모듬" in words:
            words = words[:words.index("모듬")+1]
    while words and len(" ".join(words + tail)) > limit:
        if len(words) == 1:
            break
        popped = words.pop()
        if not tail and _HL_SIZE.fullmatch(popped) and popped not in {"1개", "1개입"}:
            tail.insert(0, popped)
    while len(words) > 1 and words[-1] in {"x", "X", "×", "*", "+", "-", "/", "·", "줄인", "없는", "있는", "위한", "무첨가", "전용", "디지털", "더", "및", "와", "과", "의"}:
        words.pop()
    result = " ".join(words + tail)
    if len(result) > limit:
        suffix = " " + " ".join(tail) if tail else ""
        if len(suffix) < limit - 1:
            return result[:limit-len(suffix)-1] + "…" + suffix
        return result[:limit-1] + "…"
    return result


def hashtag(batch):
    tags = set()
    for item in batch:
        name = str(item.get("clean_title") or "")
        tag = next((t for t, regex in _TAGS.items() if re.search(regex, name)), "")
        if not tag:
            return ""
        tags.add(tag)
    return "#" + tags.pop() if len(tags) == 1 else ""


def guide(item, condition, compact=False):
    price = int(item.get("sale_price") or 0)
    steps = []
    if "쿠폰" in condition:
        login = "와우 회원 로그인 → " if "와우" in condition else ""
        steps.append(f"{login}상품 페이지 [쿠폰받기] → 결제창에서 {price:,}원 확인")
    elif "와우" in condition:
        steps.append("와우 회원가입니다. 비회원 가격은 다를 수 있어요.")
    if "로켓프레시" in str(item.get("shipping_label") or "") and "15,000" in item["shipping_label"]:
        steps.append("프레시 상품은 할인 후 합계 15,000원 이상 주문 가능")
    if compact:
        return ""
    return "\n".join("💡 " + s for s in steps)


def checked_line(batch):
    stamp = batch[0].get("observed_at" if len(batch) == 1 else "batch_at") if batch else None
    if not isinstance(stamp, (int, float)) or stamp <= 0:
        return ""
    dt = datetime.fromtimestamp(stamp, KST)
    return f"확인 시각: {dt:%Y-%m-%d %H:%M} KST (가격이 바뀌거나 품절될 수 있습니다)"


def proof(item):
    count = int(item.get("review_count") or 0)
    stars = float(item.get("rating_value") or 0)
    lines = []
    if count >= 10 and 0 < stars <= 5:
        lines.append(f"⭐{stars:.1f} · 리뷰 {count:,}건")
    stock = item.get("verified_stock")
    if type(stock) is int and 0 < stock < 100:
        lines.append(f"재고 {stock}개")
    if item.get("verified_end_day") == datetime.now(KST).date().isoformat():
        lines.append("오늘 마감")
    return " · ".join(lines)


def priority(item):
    count = max(1, int(item.get("review_count") or 0))
    rating = float(item.get("rating_value") or 0)
    return (int(item.get("discount_rate") or 0) + 20 * bool(item.get("history_badge"))
            + (math.log10(count) * 5 if count >= 10 else 0)
            + 5 * (count >= 10 and 4.5 <= rating <= 5))


def unit_offer(item):
    """단일 포장 규격·맛·배송 조건은 보존하고 맨 끝의 묶음 수만 제거한다."""
    raw = str(item.get("clean_title") or "")
    total = int(item.get("sale_price") or 0) + int(item.get("shipping_fee") or 0)
    if total < 1000 or not raw or re.search(r"혼합|랜덤|택일|택\s*1|증정|\+", raw):
        return None
    metrics = compute_effective_unit_metrics(raw, total)
    count = metrics.get("unit_count") or 1
    sig = str(metrics.get("config_sig") or "")
    words = _name(raw).lower().split()
    if not sig or not words or not _COUNT.fullmatch(words[-1]):
        return None
    if int(re.match(r"\d+", words[-1])[0]) != count:
        return None
    words.pop()
    core = re.sub(r"[\s,]+", "", " ".join(words))
    if len(re.sub(r"[\d.]+(?:kg|ml|g|l)", "", core)) < 4:
        return None
    key = "|".join([core, re.sub(r":n\d+$", "", sig), str(item.get("shipping_type") or ""),
                    str(item.get("shipping_label") or ""), str(item.get("price_condition") or "")])
    return key, total / count, int(item.get("discount_rate") or 0)


def duplicate(item, history, now):
    offer = unit_offer(item)
    if not offer:
        return False
    key, unit, pct = offer
    prior = [(price, disc) for name, price, disc, stamp in history
             if key == name and 0 <= now - stamp < 72 * 3600]
    return bool(prior and unit * 100 > min(v for v, _ in prior) * 97
                and not (pct >= 50 and max(d for _, d in prior) < 50))


def best_packs(items):
    best = {}
    for item in items:
        offer = unit_offer(item)
        if offer:
            key, unit, _ = offer
            rank = (unit, int(item["sale_price"]))
            if key not in best or rank < best[key][0]:
                best[key] = (rank, item)
    return [i for i in items if not (o := unit_offer(i)) or best[o[0]][1] is i]


def enrich(item, db, now):
    """동일 조건의 자체 실측으로만 배지를 부여한다."""
    from datetime import date, timedelta
    from price_history import _filter_anomalous_price_days, is_comparable_option_key
    prior = item.get("observed_low_label") or ""
    item.update(guide_v2=True, history_badge="", history_proof="", history_observed_days=0,
                history_span_days=0, is_30d_low=False,
                observed_low_label=prior if "최저" not in prior else "")
    for key in ("evidence_note", "evidence_badge"):
        if "최저" in str(item.get(key) or ""):
            item[key] = ""
    key = item.get("option_key") or ""
    ship = item.get("obs_ship_type") or item.get("shipping_type")
    cond = item.get("price_condition") or ""
    if not db or not is_comparable_option_key(key) or ship not in ("free", "paid", "wow_free"):
        return
    total = int(item.get("sale_price") or 0) + int(item.get("shipping_fee") or 0)
    today = now.astimezone(KST).date()
    if total < 1000:
        return
    with db._connect() as conn:
        samples = {d: (int(p), int(n)) for d, p, n in conn.execute("""
            SELECT obs_date,low,samples FROM verified_samples
            WHERE option_key=? AND shipping_type=? AND condition=? AND obs_date<=?
        """, (key, ship, cond, today.isoformat()))}
        for d, p, n in conn.execute("""
            SELECT obs_date,low,samples FROM peer_verified_samples
            WHERE option_key=? AND shipping_type=? AND condition=? AND obs_date<=?
        """, (key, ship, cond, today.isoformat())):
            old_p, old_n = samples.get(d, (int(p), 0))
            samples[d] = (min(old_p, int(p)), max(old_n, int(n)))
        # 과거 기록에서 회원·쿠폰 여부가 불분명한 커뮤니티 가격은 섞지 않는다.
        if not cond:
            for day, p in conn.execute("""
                SELECT obs_date, MIN(total_price) FROM comparison_prices
                WHERE option_key=? AND shipping_type=? AND obs_date<=?
                AND source IN ('catbest_shadow','it_seed_shadow','direct_tracker','rank_surge',
                               'goldbox_auto','unit_anomaly','goldbox','category_best')
                GROUP BY obs_date
            """, (key, ship, today.isoformat())):
                old, n = samples.get(day, (p, 1))
                samples[day] = min(p, old), n
    rows = _filter_anomalous_price_days(sorted((d, p, True) for d, (p, _) in samples.items()))
    if not rows or today.isoformat() in samples and not any(d == today.isoformat() for d, _ in rows):
        return
    recent = [(d, p) for d, p in rows if d >= (today - timedelta(days=29)).isoformat()]
    if not recent:
        return
    span = (date.fromisoformat(rows[-1][0]) - date.fromisoformat(rows[0][0])).days + 1
    period = (date.fromisoformat(recent[-1][0]) - date.fromisoformat(recent[0][0])).days + 1
    count = sum(samples[d][1] for d, _ in recent)
    total_count = sum(samples[d][1] for d, _ in rows)
    is_low = period >= 7 and len(recent) >= 7 and count >= 10 and total <= min(p for _, p in recent)
    record = span >= 30 and len(rows) >= 7 and total_count >= 10 and total <= min(p for _, p in rows)
    if record or is_low:
        selected = rows if record else recent
        obs_days = len(selected)
        sel_span = span if record else period
        item["history_observed_days"] = obs_days
        item["history_span_days"] = sel_span
        item["is_30d_low"] = is_low
        if record:
            item["history_badge"] = f"🏆 자체 관측 역대가 ({obs_days}일)"
        else:
            item["history_badge"] = "⚡ 30일 관측 최저가" if obs_days >= 30 else f"⚡ {obs_days}일 관측 최저가"
        item["history_proof"] = f"관측 최고 {max(p for _, p in selected):,}원 · {obs_days}일 관측"


def history_from_posts(rows, now):
    result = []
    for row in rows:
        try:
            stamp = datetime.fromisoformat(row["posted_at"].replace("Z", "+00:00")).timestamp()
            if 0 <= now - stamp < 72 * 3600 and (offer := unit_offer(row)):
                result.append((*offer, stamp))
        except (AttributeError, TypeError, KeyError, ValueError):
            continue
    return result

