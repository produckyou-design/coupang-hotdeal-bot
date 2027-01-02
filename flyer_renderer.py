import datetime
import html
import io
import logging
import os
import pathlib
import re
import statistics
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urlsplit

import numpy as np
import requests
from PIL import Image, ImageDraw, ImageFont
import deal_quality as quality

try:
    from price_history import (
        ROCKET_FRESH_MIN_ORDER_LABEL,
        compute_effective_unit_metrics,
        strip_purchase_limit_phrases,
    )
except Exception:
    ROCKET_FRESH_MIN_ORDER_LABEL = "로켓프레시 · 와우 15,000원 이상 무료배송"

    def strip_purchase_limit_phrases(text: str) -> str:
        return text or ""

    def compute_effective_unit_metrics(*_args: Any, **_kwargs: Any) -> Dict[str, Any]:
        return {}

logger = logging.getLogger(__name__)

def _draw_channel_credit(draw, title_right, badge_left, height, font_path):
    address = "t.me/HOTpang911"
    space = badge_left - title_right - 64
    font = _fit_font(draw, address, font_path, 40, max(space, 1), min_size=30)
    if _text_size(draw, address, font)[0] <= space:
        draw.text((badge_left - 36, height // 2), address, font=font,
                  fill=(226, 232, 240), anchor="rm")

BASE_DIR = pathlib.Path(__file__).resolve().parent
FONT_SEARCH_DIRS = [
    BASE_DIR / "assets" / "fonts",
    pathlib.Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "Windows" / "Fonts",
    pathlib.Path(r"C:\Windows\Fonts"),
    pathlib.Path("/usr/share/fonts/truetype/nanum"),
    pathlib.Path("/usr/share/fonts"),
]

HV_CANDIDATES = (
    "NanumSquareNeo-eHv.ttf",
    "NanumSquareNeo-dEb.ttf",
    "NanumGothicExtraBold.ttf",
    "NanumBarunGothicBold.ttf",
    "malgunbd.ttf",
)
EB_CANDIDATES = (
    "NanumSquareNeo-dEb.ttf",
    "NanumSquareNeo-cBd.ttf",
    "NanumGothicBold.ttf",
    "NanumBarunGothic.ttf",
    "malgunbd.ttf",
)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124.0.0.0 Safari/537.36"
}

NUM_ICONS = ["1️⃣", "2️⃣", "3️⃣", "4️⃣"]

OFFICIAL_PARTNERS_DISCLOSURE = (
    "이 포스팅은 쿠팡 파트너스 활동의 일환으로, 이에 따른 일정액의 수수료를 제공받습니다."
)
TOP_DISCLOSURE_HTML = (
    f"<blockquote><b>📢 {OFFICIAL_PARTNERS_DISCLOSURE}</b></blockquote>"
)


def _draw_disclosure_top_bar(
    canvas: Image.Image,
    draw: ImageDraw.ImageDraw,
    w: int,
    bar_h: int,
    hv_font: Optional[str],
    *,
    start_sz: int = 40,
    border_col: Tuple[int, int, int] = (245, 158, 11),
) -> None:
    """전단지 이미지 최상단에 공정위·쿠팡 가이드 준수 1줄 고지 바를 그린다."""
    draw.rectangle([0, 0, w, bar_h], fill=(254, 243, 199))
    draw.rectangle([0, bar_h - 4, w, bar_h], fill=border_col)
    font = _fit_font(draw, OFFICIAL_PARTNERS_DISCLOSURE, hv_font, start_sz, max(200, w - 44), min_size=22)
    tb = draw.textbbox((0, 0), OFFICIAL_PARTNERS_DISCLOSURE, font=font)
    tx = (w - (tb[2] - tb[0])) // 2 - tb[0]
    ty = ((bar_h - 4) - (tb[3] - tb[1])) // 2 - tb[1]
    draw.text((tx, ty), OFFICIAL_PARTNERS_DISCLOSURE, font=font, fill=(15, 23, 42))


def _draw_bottom_channel_bar(
    canvas: Image.Image,
    draw: ImageDraw.ImageDraw,
    y1: int,
    w: int,
    bar_h: int,
    grad_top: Tuple[int, int, int],
    grad_bot: Tuple[int, int, int],
    title: str,
    badge_txt: str,
    hb_bg: Tuple[int, int, int],
    hb_fg: Tuple[int, int, int],
    hb_bd: Optional[Tuple[int, int, int]],
    hv_font: Optional[str],
    *,
    title_sz: int = 58,
    addr_sz: int = 38,
) -> None:
    """기존 대형 채널 브랜딩 바(제목·주소·할인 배지)를 전단지 최하단에 배치한다."""
    _draw_vertical_gradient(canvas, (0, y1, w, y1 + bar_h), grad_top, grad_bot)
    f_badge = _load_font(hv_font, 40)
    btw, bth = _text_size(draw, badge_txt, f_badge)
    badge_left = w - 44 - (btw + 60)
    pill_y = y1 + (bar_h - (bth + 32)) // 2

    address = "t.me/HOTpang911"
    f_addr = _load_font(hv_font, addr_sz)
    ab = draw.textbbox((0, 0), address, font=f_addr)
    addr_w = ab[2] - ab[0]
    max_title_w = max(300, badge_left - 44 - addr_w - 68)
    f_title = _fit_font(draw, title, hv_font, title_sz, max_title_w, min_size=38)
    tb = draw.textbbox((0, 0), title, font=f_title)
    draw.text((44, y1 + (bar_h - (tb[3] - tb[1])) // 2 - tb[1]), title, font=f_title, fill=(255, 255, 255))

    if 44 + (tb[2] - tb[0]) + 34 + addr_w <= badge_left - 24:
        draw.text(
            (badge_left - 34 - addr_w - ab[0], y1 + (bar_h - (ab[3] - ab[1])) // 2 - ab[1]),
            address,
            font=f_addr,
            fill=(254, 240, 138),
        )
    _draw_pill(
        draw, badge_left, pill_y, badge_txt, f_badge,
        bg=hb_bg, fg=hb_fg, pad_x=30, pad_y=16, outline=hb_bd, outline_width=3,
    )

SOURCE_LABEL_MAP = {
    "jirum": "지름알림",
    "dealbago": "딜바고",
    "arca": "아카라이브",
    "ppomppu": "뽐뿌",
    "ruliweb": "루리웹",
    "dealbada": "딜바다",
    "fmkorea": "에펨코리아",
    "coolenjoy": "쿨엔조이",
    "clien": "클리앙",
}


def format_source_label(source: str) -> str:
    """출처 코드를 한국어 커뮤니티 이름으로 변환"""
    return SOURCE_LABEL_MAP.get(str(source or "").strip().lower(), "")


def _find_font_file(candidates: Tuple[str, ...]) -> Optional[str]:
    for d in FONT_SEARCH_DIRS:
        if not d or not d.exists():
            continue
        for name in candidates:
            p = d / name
            if p.is_file():
                return str(p)
    return None


def resolve_fonts() -> Tuple[Optional[str], Optional[str]]:
    """크로스 플랫폼(Windows/Linux) 한글 굵은 폰트 경로 반환 (hv, eb)"""
    hv = _find_font_file(HV_CANDIDATES)
    eb = _find_font_file(EB_CANDIDATES) or hv
    return hv, eb


def _load_font(path: Optional[str], size: int) -> ImageFont.FreeTypeFont:
    if path:
        try:
            return ImageFont.truetype(path, size=size)
        except Exception:
            pass
    return ImageFont.load_default()


def _text_size(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont) -> Tuple[int, int]:
    bbox = draw.textbbox((0, 0), text, font=font)
    return bbox[2] - bbox[0], bbox[3] - bbox[1]


def _fit_font(
    draw: ImageDraw.ImageDraw,
    text: str,
    font_path: Optional[str],
    start_size: int,
    max_w: int,
    min_size: int = 24,
) -> ImageFont.FreeTypeFont:
    sz = start_size
    f = _load_font(font_path, sz)
    while _text_size(draw, text, f)[0] > max_w and sz > min_size:
        sz -= 2
        f = _load_font(font_path, sz)
    return f


def _wrap_title_lines(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    max_w: int,
    max_lines: int = 2,
) -> List[str]:
    """단어/글자 경계를 지켜 최대 max_lines줄로 줄바꿈 (초과 시 말줄임표)"""
    cleaned = re.sub(r"\s+", " ", (text or "")).strip()
    if not cleaned:
        return [""]
    words = cleaned.split(" ")
    lines: List[str] = []
    cur = ""
    idx = 0
    while idx < len(words):
        w = words[idx]
        cand = f"{cur} {w}".strip() if cur else w
        if _text_size(draw, cand, font)[0] <= max_w:
            cur = cand
            idx += 1
        elif cur:
            lines.append(cur)
            cur = ""
            if len(lines) == max_lines:
                break
        else:
            part = ""
            for ch in w:
                if _text_size(draw, part + ch, font)[0] <= max_w:
                    part += ch
                else:
                    break
            if not part:
                part = w[:1]
            lines.append(part)
            words[idx] = w[len(part):]
            if not words[idx]:
                idx += 1
            if len(lines) == max_lines:
                break

    if len(lines) < max_lines and cur:
        lines.append(cur)

    # 잘린 후속 단어가 남아 있으면 마지막 줄 끝에 말줄임표
    if idx < len(words):
        last = lines[-1] if lines else ""
        while last and _text_size(draw, last + "…", font)[0] > max_w:
            last = last[:-1]
        if lines:
            lines[-1] = last.rstrip(" ,.-/") + "…"
        else:
            lines = [last + "…"]

    return lines[:max_lines]


def _draw_pill(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    text: str,
    font: ImageFont.FreeTypeFont,
    bg: Tuple[int, int, int],
    fg: Tuple[int, int, int],
    pad_x: int = 22,
    pad_y: int = 10,
    radius: int = 999,
    outline: Optional[Tuple[int, int, int]] = None,
    outline_width: int = 2,
) -> Tuple[int, int]:
    tw, _ = _text_size(draw, text, font)
    if hasattr(font, "getmetrics"):
        ascent, descent = font.getmetrics()
        th = ascent + descent
    else:
        _, th = _text_size(draw, text, font)
    w = tw + pad_x * 2
    h = th + pad_y * 2
    r = min(radius, h // 2)
    draw.rounded_rectangle([x, y, x + w, y + h], radius=r, fill=bg, outline=outline, width=outline_width if outline else 0)
    bbox = draw.textbbox((0, 0), text, font=font)
    bx = x + (w - (bbox[2] - bbox[0])) // 2 - bbox[0]
    by = y + (h - (bbox[3] - bbox[1])) // 2 - bbox[1]
    draw.text((bx, by), text, font=font, fill=fg)
    return w, h


def _trim_white_margin(img: Image.Image, threshold: int = 246, pad: int = 8) -> Image.Image:
    arr = np.asarray(img.convert("RGB"))
    mask = np.any(arr < threshold, axis=2)
    coords = np.argwhere(mask)
    if coords.size == 0:
        return img
    y0, x0 = coords.min(axis=0)
    y1, x1 = coords.max(axis=0) + 1
    h, w = arr.shape[:2]
    if (x1 - x0) < w * 0.15 or (y1 - y0) < h * 0.15:
        return img
    return img.crop((
        int(max(0, x0 - pad)),
        int(max(0, y0 - pad)),
        int(min(w, x1 + pad)),
        int(min(h, y1 + pad)),
    ))


def _download_clean_image(url: str) -> Optional[Image.Image]:
    if not url or not url.startswith("http"):
        return None
    try:
        resp = requests.get(url, headers=HEADERS, timeout=8)
        if resp.status_code != 200:
            return None
        img = Image.open(io.BytesIO(resp.content))
        if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
            rgba = img.convert("RGBA")
            bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            bg.paste(rgba, mask=rgba.split()[3])
            rgb = bg.convert("RGB")
        else:
            rgb = img.convert("RGB")
        return _trim_white_margin(rgb)
    except Exception:
        return None


def _make_placeholder_image(label: str, hv_font: Optional[str]) -> Image.Image:
    img = Image.new("RGB", (400, 400), (248, 250, 252))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([20, 20, 380, 380], radius=36, fill=(241, 245, 249), outline=(203, 213, 225), width=4)
    f = _fit_font(draw, label[:10] or "쿠팡 핫딜", hv_font, 42, 300, min_size=24)
    txt = label[:10] or "쿠팡 핫딜"
    tw, th = _text_size(draw, txt, f)
    bbox = draw.textbbox((0, 0), txt, font=f)
    draw.text(((400 - tw) // 2 - bbox[0], (400 - th) // 2 - bbox[1]), txt, font=f, fill=(71, 85, 105))
    return img


_STORAGE_CAP_RE = re.compile(
    r"(?<![a-z0-9])(\d+)\s*(gb|tb)(?!\s*(?:ps|/s|b/s))(?![a-z0-9])",
    re.IGNORECASE,
)
_COMPACT_STORAGE_PART_RE = re.compile(
    r"(?<=[-_/])0*(\d{2,4})g(?=[-_/]|$)",
    re.IGNORECASE,
)
_VALID_COMPACT_STORAGE_GB = frozenset({8, 16, 32, 64, 128, 256, 512, 1024})
_NON_MODEL_ALNUM_RE = re.compile(
    r"^(?:\d+(?:gb|tb|mb|kb|g|kg|mg|ml|l|w|v|a|hz|khz|mhz|ghz|mah|wh|mm|cm|m|inch|ea|p|pk|pcs|pack|set|box|k|x|fps|rpm|db|lm|nm|mp|gbps|mbps|kbps|mbs|gbs|인용|단계|세대|종|개|입|봉|팩|병|캔|롤|매|정|포|알|구|포트|핀|채널|ch)|"
    r"usb\d+(?:\.\d+)?|gen\d+(?:x\d+)?|ddr\d+|pcie\d+|hdmi\d+|wifi\d+|bt\d+|ip\d{2}|cat\d+[a-z]?|pd\d+w?|qc\d+|typec|c타입|a타입)$",
    re.IGNORECASE,
)


def _extract_storage_capacities(text: str) -> Set[str]:
    """상품명/파트넘버에서 저장용량(예: 64gb, 1tb)만 추출하고 전송속도(MB/s, Gbps)와 식품 중량은 제외한다."""
    caps: Set[str] = set()
    if not text:
        return caps
    for num, unit in _STORAGE_CAP_RE.findall(text):
        caps.add(f"{int(num)}{unit.lower()}")
    for num in _COMPACT_STORAGE_PART_RE.findall(text):
        gb = int(num)
        if gb in _VALID_COMPACT_STORAGE_GB:
            caps.add(f"{gb}gb")
    return caps


def _is_valid_model_code(tok: str) -> bool:
    low = tok.lower()
    if len(low) < 3 or _NON_MODEL_ALNUM_RE.match(low):
        return False
    return bool(re.search(r"[a-z]", low) and re.search(r"[0-9]", low))


def _extract_model_codes(text: str) -> List[str]:
    """상품명에서 영문+숫자 조합 모델코드(예: cz410, wh1000xm5, sdcz410)를 추출한다."""
    if not text:
        return []
    codes: List[str] = []
    seen_codes: Set[str] = set()

    def _add(cand: str) -> None:
        low = cand.lower()
        if low not in seen_codes and _is_valid_model_code(low):
            seen_codes.add(low)
            codes.append(low)

    for raw in re.split(r"[\s,/()\[\]{}|+·•~]+", text):
        tok = re.sub(r"[^\w-]", "", raw).strip("-_")
        if not tok:
            continue
        if "-" in tok:
            parts = [p for p in tok.split("-") if p]
            sub_parts = [re.sub(r"[^a-zA-Z0-9]", "", p) for p in parts]
            sub_parts = [p for p in sub_parts if p]
            if (
                len(sub_parts) == 2
                and not _NON_MODEL_ALNUM_RE.match(sub_parts[0].lower())
                and not _NON_MODEL_ALNUM_RE.match(sub_parts[1].lower())
            ):
                _add("".join(sub_parts))
            for sp in sub_parts:
                _add(sp)
        else:
            clean_tok = re.sub(r"[^a-zA-Z0-9]", "", tok)
            if clean_tok:
                _add(clean_tok)
    return codes


def _tokenize_meaningful_words(text: str) -> List[str]:
    parts = [re.sub(r"[^\w가-힣-]", "", t).strip("-") for t in re.split(r"[\s,/()\[\]~]+", text or "")]
    return [t for t in parts if len(t) >= 2 and not t.isdigit()]


def _build_image_search_keywords(clean_title: str) -> List[str]:
    """모델코드·저장용량이 뒤쪽에 있어도 검색어에서 탈락하지 않도록 이미지 검색 쿼리 후보(최대 2개)를 만든다."""
    tokens = _tokenize_meaningful_words(clean_title)
    if not tokens:
        fallback = (clean_title or "")[:24].strip()
        return [fallback] if fallback else []

    lead = tokens[0]
    model_tokens: List[str] = []
    cap_tokens: List[str] = []
    for tok in tokens:
        if _extract_model_codes(tok) and tok not in model_tokens:
            model_tokens.append(tok)
        elif _STORAGE_CAP_RE.fullmatch(tok) and tok not in cap_tokens:
            cap_tokens.append(tok)

    queries: List[str] = []

    def _add_query(toks: List[str]) -> None:
        dedup: List[str] = []
        for tk in toks:
            if tk and tk not in dedup:
                dedup.append(tk)
        q = " ".join(dedup).strip()
        if q and q not in queries:
            queries.append(q)

    if model_tokens:
        dedup_q1: List[str] = []
        for tk in [lead] + model_tokens[:2] + cap_tokens[:1]:
            if tk and tk not in dedup_q1:
                dedup_q1.append(tk)
        if len(dedup_q1) < 2:
            for tk in tokens:
                if tk not in dedup_q1:
                    dedup_q1.append(tk)
                if len(dedup_q1) >= 3:
                    break
        _add_query(dedup_q1)
        _add_query([lead] + model_tokens[:1])
        if len(queries) < 2:
            _add_query(tokens[:4])
    else:
        q1 = list(tokens[:4])
        if cap_tokens and cap_tokens[0] not in q1 and len(q1) < 5:
            q1.append(cap_tokens[0])
        _add_query(q1)

    return queries[:2]


def _score_product_image_candidate(
    clean_title: str,
    cand_name: str,
    sale_price: int,
    cand_price: int,
) -> Optional[int]:
    """후보 상품명·가격·모델코드·저장용량 일치도를 검증해 부적합 시 None, 적합 시 점수를 반환한다."""
    if not cand_name:
        return None
    if sale_price >= 1000 and cand_price >= 1000:
        if not (0.40 * sale_price <= cand_price <= 2.6 * sale_price):
            return None

    cand_low = cand_name.lower()
    cand_compact = re.sub(r"[^a-z0-9가-힣]", "", cand_low)

    title_tokens = _tokenize_meaningful_words(clean_title)
    if title_tokens:
        anchor = title_tokens[0].lower()
        anchor_compact = re.sub(r"[^a-z0-9가-힣]", "", anchor)
        if anchor not in cand_low and (not anchor_compact or anchor_compact not in cand_compact):
            return None

    title_caps = _extract_storage_capacities(clean_title)
    cand_caps = _extract_storage_capacities(cand_name)
    cap_matched = False
    if title_caps and cand_caps:
        if title_caps.isdisjoint(cand_caps):
            return None
        cap_matched = True

    title_models = _extract_model_codes(clean_title)
    cand_models = _extract_model_codes(cand_name)
    model_matched = False
    if title_models:
        if not any(tm in cand_compact for tm in title_models):
            return None
        for tm in title_models:
            tm_pref_m = re.match(r"([a-z]+)", tm)
            tm_pref = tm_pref_m.group(1) if tm_pref_m else ""
            if not tm_pref:
                continue
            for cm in cand_models:
                cm_pref_m = re.match(r"([a-z]+)", cm)
                cm_pref = cm_pref_m.group(1) if cm_pref_m else ""
                if cm_pref == tm_pref and tm not in cm and cm not in tm:
                    return None
        model_matched = True

    overlap = 0
    for tk in title_tokens:
        tk_low = tk.lower()
        tk_compact = re.sub(r"[^a-z0-9가-힣]", "", tk_low)
        if tk_low in cand_low or (tk_compact and tk_compact in cand_compact):
            overlap += 1

    if len(title_tokens) >= 2 and overlap < 2 and not model_matched:
        return None

    score = overlap * 10
    if model_matched:
        score += 30
    if cap_matched:
        score += 20
    if sale_price >= 1000 and cand_price >= 1000:
        if 0.70 * sale_price <= cand_price <= 1.50 * sale_price:
            score += 5
    return score


def _is_trusted_direct_image_url(url: Optional[str]) -> bool:
    """쿠팡 공식 이미지 또는 딜바고 /coupang/ 깨끗한 상품 썸네일이면 API 검색 없이 직접 재사용한다."""
    s = str(url or "").strip()
    if not s:
        return False
    if "coupangcdn.com" in s.lower():
        return True
    parsed = urlsplit(s)
    return (
        parsed.scheme == "https"
        and (parsed.hostname or "").lower() == "cdn.dealbago.com"
        and (parsed.path or "").startswith("/coupang/")
    )


def resolve_clean_product_image(
    coupang_api: Any,
    product_id: str,
    clean_title: str,
    sale_price: int,
    fallback_img_url: Optional[str],
    hv_font: Optional[str] = None,
) -> Image.Image:
    """쿠팡 공식·딜바고 상품 이미지 우선 재사용 후, 부재 시 통합 D1 검색 예산 내에서 1회만 스튜디오 이미지 보완 검색."""
    if _is_trusted_direct_image_url(fallback_img_url):
        pil_fb = _download_clean_image(fallback_img_url)
        if pil_fb is not None:
            return pil_fb
    if coupang_api is not None:
        queries = _build_image_search_keywords(clean_title)[:1]
        scored_candidates: List[Tuple[int, int, str]] = []
        seen_urls: Set[str] = set()
        for q_idx, kw in enumerate(queries):
            try:
                try:
                    res = coupang_api.search_products(keyword=kw, limit=10, caller="image", purpose="image")
                except TypeError:
                    res = coupang_api.search_products(keyword=kw, limit=10)
                if not isinstance(res, dict) or res.get("rCode") not in (None, "0", 0):
                    continue
                pdata = (res.get("data") or {}).get("productData") or []

                if product_id:
                    for it in pdata:
                        if str(it.get("productId") or "") == str(product_id) and it.get("productImage"):
                            pil = _download_clean_image(it["productImage"])
                            if pil is not None:
                                return pil

                for idx, it in enumerate(pdata):
                    img_u = str(it.get("productImage") or "").strip()
                    if not img_u or img_u in seen_urls:
                        continue
                    pname = str(it.get("productName") or "")
                    p_val = int(round(float(it.get("productPrice", 0) or 0)))
                    sc = _score_product_image_candidate(clean_title, pname, sale_price, p_val)
                    if sc is not None:
                        seen_urls.add(img_u)
                        scored_candidates.append((sc, -(q_idx * 20 + idx), img_u))

                if not product_id and any(c[0] >= 50 for c in scored_candidates):
                    break
            except Exception as e:
                logger.debug(f"공식 상품 이미지 검색 실패 ({kw}): {e}")

        scored_candidates.sort(reverse=True)
        for _, _, img_u in scored_candidates:
            pil = _download_clean_image(img_u)
            if pil is not None:
                return pil

    if fallback_img_url:
        pil = _download_clean_image(fallback_img_url)
        if pil is not None:
            return pil

    return _make_placeholder_image(shorten_card_title(clean_title), hv_font)


_SHORT_HYPE_LEAD_RE = re.compile(
    r"^(?:역대가|역대\s*최저(?:가)?|역대급|최저가|초특가|대박\s*특가|대박딜|미친\s*특가"
    r"|반값\s*특가|한정\s*특가|깜짝\s*특가|타임\s*특가|타임\s*세일|오늘의\s*특가|선착순\s*특가"
    r"|와우\s*특가|쿠팡\s*특가|로켓\s*특가|꿀딜|핫딜|끌올|재입고|가격\s*인하|가격\s*급락|긴급|속보|특가)"
    r"(?:[?!？！~:\-/·|,\)\s]+|$)",
    re.IGNORECASE,
)


def shorten_card_title(clean_title: str, max_len: int = 16) -> str:
    """버튼/요약용 핵심 상품명 축약"""
    t = quality.strip_prefix(clean_title or "")
    t = re.sub(r"\([^\)]*\)", "", t)
    t = re.sub(r"\[[^\]]*\]", "", t)
    t = re.sub(r"\s+", " ", t).strip(" ,.-/")
    for _ in range(3):
        cand = _SHORT_HYPE_LEAD_RE.sub("", t).strip(" ,.-/")
        if cand != t and len(cand) >= 2:
            t = cand
        else:
            break
    if len(t) <= max_len:
        return t or clean_title[:max_len]
    cut = t[:max_len].rstrip()
    if " " in cut and len(cut.rsplit(" ", 1)[0]) >= 8:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" ,.-/")


def format_intuitive_unit_label(
    clean_title: str,
    sale_price: Optional[int],
    unit_info: str = "",
    shipping_fee: int = 0,
) -> str:
    """모바일 체감용 묶음 단가 우선('병당 914원', '매당 49원'), 미확인 시 100g/100ml 단가 폴백."""
    # 발송 경로가 가격 미확인(0)을 명시한 경우 캐시된 예전 단가를 쓰지 않는다.
    # 가격 인자가 없는 레거시 문자열 포맷은 그대로 둔다.
    if sale_price is not None:
        if int(sale_price or 0) < 1000:
            return ""
        eff_total = int(sale_price) + max(0, int(shipping_fee or 0))
        metrics = compute_effective_unit_metrics(clean_title or "", eff_total)
        if not metrics:
            return ""
        if metrics.get("prefer_volume") or metrics.get("prefer_weight"):
            result = str(metrics.get("display_unit") or "")
        else:
            pack_disp = str(metrics.get("per_pack_display") or "").strip()
            result = pack_disp or str(metrics.get("display_unit") or "")
        if not result:
            return ""
        m_dup_u = re.fullmatch(r"(?:1L|1kg|100g|100ml|1개|1병|1팩|1봉|1캔|1롤|1포|1장|1매)당\s+([\d,]+)원(?:\s*\(배송포함\))?", result)
        if m_dup_u and int(m_dup_u.group(1).replace(",", "")) == eff_total and int(metrics.get("unit_count") or 1) <= 1:
            return ""
        from price_history import verify_displayed_unit_price
        return result if verify_displayed_unit_price(result, clean_title or "", eff_total) else ""
    clean_unit = re.sub(r"<[^>]+>", "", unit_info or "").strip()
    if not clean_unit:
        return ""
    m_first = re.match(r"^([^\(]+)", clean_unit)
    return (m_first.group(1) if m_first else clean_unit).replace("약 ", "").strip()


def extract_unit_part(
    clean_title: str,
    unit_info: str = "",
    sale_price: Optional[int] = None,
    shipping_fee: int = 0,
) -> str:
    """단가정보에서 핵심 단가 + 수량 추출 (없으면 빈 문자열)"""
    part = format_intuitive_unit_label(clean_title, sale_price, unit_info=unit_info, shipping_fee=shipping_fee)
    if not part:
        return ""
    if int(sale_price or 0) >= 1000:
        eff_total = int(sale_price) + max(0, int(shipping_fee or 0))
        metrics = compute_effective_unit_metrics(clean_title or "", eff_total)
        u_cnt = int(metrics.get("unit_count") or 0)
        if u_cnt >= 2:
            u_sfx = "장" if part.startswith("100장당") else str(metrics.get("pack_unit_label") or "")
            cand = f"{part} · {u_cnt:,}{u_sfx}"
            return cand if u_sfx and len(cand) <= 20 else part
        return part
    clean_for_cnt = strip_purchase_limit_phrases(clean_title or "")
    counts = re.findall(
        r"(?<!\d)(?<!\d,)(\d{1,3}(?:,\d{3})+|\d+)\s*(개입|매입|개|봉지|봉|팩|캔|병|포|박스|상자|묶음|롤|통|입|매|장|세트|정|캡슐|페트|알)(?![a-zA-Z])",
        clean_for_cnt,
    )
    if counts:
        c_val, c_u = counts[-1]
        cand = f"{part} · {c_val}{c_u}"
        return cand if len(cand) <= 18 else part
    return part


def resolve_shipping_label(deal: Dict[str, Any]) -> str:
    """원문 근거가 확인된 배송 라벨 반환 (근거 없는 기존 큐/미확인 항목은 빈 문자열)"""
    lbl = str(deal.get("shipping_label") or "").strip()
    if lbl:
        return lbl
    fee = int(deal.get("shipping_fee", 0) or 0)
    cond = str(deal.get("shipping_condition") or "").strip()
    if fee > 0 and cond:
        return f"배송비 {fee:,}원 ({cond.replace('무료배송', '무료')})"
    if cond:
        return cond
    if fee > 0:
        return f"배송비 {fee:,}원"
    return ""


def _compact_shipping_pill_label(label: str) -> str:
    s = str(label or "").strip()
    if s == ROCKET_FRESH_MIN_ORDER_LABEL or ("로켓프레시" in s and "15,000원" in s):
        return "로켓프레시 · 와우 15,000원↑ 무료배송"
    return s


_CONDITIONAL_SHIP_TOKENS = ("이상", "와우", "회원", "최소주문", "만", "전용", "한정", "제외", "일부")
_NON_FREE_SHIP_TOKENS = ("배송비", "착불", "별도") + _CONDITIONAL_SHIP_TOKENS


def _shipping_pill_colors(label: str) -> Tuple[Tuple[int, int, int], Tuple[int, int, int]]:
    if any(k in label for k in ("배송비", "착불", "별도")):
        return (254, 243, 199), (180, 83, 9)
    if any(k in label for k in _CONDITIONAL_SHIP_TOKENS):
        return (238, 242, 255), (67, 56, 202)
    return (219, 234, 254), (29, 78, 216)


def format_price_condition_tag(deal: Dict[str, Any]) -> str:
    """가격 적용 조건(쿠폰/와우)을 짧은 배지 문구로 정규화한다."""
    raw = str(deal.get("price_condition") or "").strip().lower()
    if not raw:
        return ""
    has_wow = ("wow" in raw) or ("와우" in raw)
    has_coupon = ("coupon" in raw) or ("쿠폰" in raw)
    if has_wow and has_coupon:
        return "와우·쿠폰가"
    if has_coupon:
        return "쿠폰적용가"
    if has_wow:
        return "와우전용가"
    return ""


def _normalize_price_history_points(deal: Dict[str, Any]) -> List[Tuple[str, int]]:
    """미니 30일 가격 그래프용 실관측 일자별 시계열 반환(최소 7일 + 가격 변동 있을 때만)."""
    raw = deal.get("price_history_points")
    if not isinstance(raw, (list, tuple)) or len(raw) < 7:
        return []
    by_date: Dict[str, int] = {}
    for entry in raw:
        if isinstance(entry, (list, tuple)) and len(entry) >= 2:
            d_str = str(entry[0] or "").strip()
            try:
                p_val = int(entry[1] or 0)
            except (TypeError, ValueError):
                p_val = 0
            if len(d_str) >= 10 and p_val >= 1000:
                by_date[d_str[:10]] = p_val
    pts = [(d, by_date[d]) for d in sorted(by_date)[-30:]]
    if len(pts) < 7:
        return []
    prices = [p for _, p in pts]
    return pts if max(prices) > min(prices) else []


def _normalize_price_range_summary(deal: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """일별 선 차트가 없을 때 로우차트 실측 최고·평균·최저가 요약 검증 후 반환."""
    raw = deal.get("price_range_summary")
    if not isinstance(raw, dict):
        return None
    try:
        sale_p = int(deal.get("sale_price", 0) or 0)
        highest = int(raw.get("highest") or 0)
        mean_p = int(raw.get("mean") or 0)
        lowest = int(raw.get("lowest") or 0)
    except (TypeError, ValueError):
        return None
    if not (highest >= mean_p > sale_p >= 1000 and highest > sale_p):
        return None
    if (mean_p - sale_p) * 100 < mean_p * 5:
        return None
    return {
        "highest": highest,
        "mean": mean_p,
        "lowest": lowest,
        "is_lowest": bool(raw.get("is_lowest")) or (lowest >= 1000 and sale_p <= lowest),
    }


def _draw_row_badges(
    draw: ImageDraw.ImageDraw,
    x1: int,
    y: int,
    max_x2: int,
    ship_label: str,
    extra_chip: str,
    extra_bg: Tuple[int, int, int],
    extra_fg: Tuple[int, int, int],
    hv_font: Optional[str],
    base_sz: int = 30,
    pad_x: int = 18,
    pad_y: int = 10,
    radius: int = 12,
    cond_chip: str = "",
) -> bool:
    """배송 배지·가격조건 배지·단가/절약 배지를 겹침 없이 한 줄에 배치"""
    cur_x = x1
    avail = max(80, max_x2 - cur_x)
    if ship_label:
        pill_ship = _compact_shipping_pill_label(ship_label)
        s_bg, s_fg = _shipping_pill_colors(ship_label)
        f_ship = _fit_font(draw, pill_ship, hv_font, base_sz, avail - pad_x * 2, min_size=20)
        pw_ship, _ = _draw_pill(draw, cur_x, y, pill_ship, f_ship, bg=s_bg, fg=s_fg, pad_x=pad_x, pad_y=pad_y, radius=radius)
        cur_x += pw_ship + 12

    if cond_chip:
        rem_cond = (max_x2 - cur_x) - pad_x * 2
        if rem_cond >= 80:
            f_cond = _load_font(hv_font, base_sz)
            if _text_size(draw, cond_chip, f_cond)[0] <= rem_cond:
                pw_cond, _ = _draw_pill(
                    draw, cur_x, y, cond_chip, f_cond,
                    bg=(254, 243, 199), fg=(146, 64, 14),
                    pad_x=pad_x, pad_y=pad_y, radius=radius,
                )
                cur_x += pw_cond + 12

    if extra_chip:
        rem = (max_x2 - cur_x) - pad_x * 2
        if rem >= 80:
            f_ex = _load_font(hv_font, base_sz)
            if cur_x == x1:
                f_ex = _fit_font(draw, extra_chip, hv_font, base_sz, rem, min_size=22)
                _draw_pill(draw, cur_x, y, extra_chip, f_ex, bg=extra_bg, fg=extra_fg, pad_x=pad_x, pad_y=pad_y, radius=radius)
                return True
            if _text_size(draw, extra_chip, f_ex)[0] <= rem:
                _draw_pill(draw, cur_x, y, extra_chip, f_ex, bg=extra_bg, fg=extra_fg, pad_x=pad_x, pad_y=pad_y, radius=radius)
            elif rem >= 120:
                f_ex_fit = _fit_font(draw, extra_chip, hv_font, base_sz - 2, rem, min_size=20)
                if _text_size(draw, extra_chip, f_ex_fit)[0] <= rem:
                    _draw_pill(draw, cur_x, y, extra_chip, f_ex_fit, bg=extra_bg, fg=extra_fg, pad_x=pad_x, pad_y=pad_y, radius=radius)
    return cur_x > x1 or bool(cond_chip) or bool(extra_chip)


def build_card_chip(
    clean_title: str,
    orig_price: int,
    sale_price: int,
    unit_info: str = "",
    shipping_label: str = "",
    shipping_fee: int = 0,
) -> str:
    """전단지 카드용 굵은 보조 칩 문구 (체감 묶음 단가 우선, 배송 정보는 원문 근거가 있을 때만 표시)"""
    unit_part = extract_unit_part(clean_title, unit_info, sale_price=sale_price, shipping_fee=shipping_fee)
    ship = _compact_shipping_pill_label(shipping_label)
    is_paid_or_cond = bool(ship) and any(k in ship for k in _NON_FREE_SHIP_TOKENS)
    if unit_part and is_paid_or_cond:
        return f"{unit_part} · {ship}"
    if unit_part:
        return unit_part
    save_amt = max(0, orig_price - sale_price)
    if save_amt >= 1000 and ship:
        return f"{save_amt:,}원 절약 · {ship}"
    if save_amt >= 1000:
        return f"{save_amt:,}원 절약"
    return ship


def _tier_badge(rate: int) -> Tuple[str, Tuple[int, int, int]]:
    if rate >= 70:
        return f"{rate}% 대폭할인", (185, 28, 28)
    if rate >= 60:
        return f"{rate}% 반값이상", (220, 38, 38)
    if rate >= 50:
        return f"{rate}% 반값할인", (220, 38, 38)
    if rate >= 30:
        return f"{rate}%↓", (220, 38, 38)
    return f"{rate}%↓", (37, 99, 235)


def _tier_emoji(rate: int) -> str:
    if rate >= 60:
        return "🚨"
    if rate >= 50:
        return "💥"
    if rate >= 40:
        return "⚡"
    if rate >= 30:
        return "🔥"
    return "🏷️"


OBSERVED_MEDIAN_MIN_DAYS = 7
OBSERVED_MEDIAN_MIN_SAMPLES = 10
_OBS_DAYS_LABEL_RE = re.compile(r"^(?:최근\s*)?(\d+)일\s*(?:관측\s*(?:중앙값|평균)|평균)$")
_OBS_TOSS_DAYS_LABEL_RE = re.compile(r"^자체\s+(\d+)일\s+관측(?:\s+중앙값)?$")
_OBS_PAREN_30D_RE = re.compile(r"30일\s*(?:관측\s*)?(?:중앙값|평균)\s*\(\s*\d+\s*일\s*\)")
_OBS_PCT_RE = re.compile(
    r"(?:관측\s*(?:중앙값|평균)|중앙값|자체\s*(?:\d+일|3주)\s*관측(?:\s*중앙값)?|3주\s*평균|30일\s*평균|최근\s*\d+일\s*관측\s*평균|\d+일\s*평균)[^·\n]{0,30}?(?:\d+%\s*(?:저렴|↓)|대비\s*\d+%)"
)
_OBS_BASIS_WITH_WON_RE = re.compile(
    r"(?:관측\s*(?:중앙값|평균)|중앙값|자체\s*(?:\d+일|3주)\s*관측(?:\s*중앙값)?|3주\s*평균|30일\s*평균|최근\s*\d+일\s*관측\s*평균|\d+일\s*평균)\s*(?:\(\s*\d+일\s*\)\s*)?\(?\s*\d[\d,]*원\s*\)?"
)
_OBS_30D_CONTEXT_RE = re.compile(r"30일\s*(?:관측|평균|중앙값|최저|시세|기준|중\s*\d+일)")
_CLAIM_WEEK_RE = re.compile(
    r"(?:^|[\s\[·(])(?:자체\s+|최근\s+)?(\d+)\s*주\s*(?:\(\s*\d+\s*일\s*\)\s*)?(?:관측(?:\s*(?:중앙값|평균|최저가))?|평균|중앙값|최저가)"
)
_CLAIM_RECENT_IN_RE = re.compile(r"최근\s*(\d+)\s*일\s*중\s*\d+\s*일\s*(?:최저|중)")
_CLAIM_DAYS_CTX_RE = re.compile(r"(\d+)\s*일\s*(?:관측\s*)?(평균|중앙값|최저가|최저|시세|기준)")
_CLAIM_SELF_RECENT_OBS_RE = re.compile(r"(?:자체|최근)\s*(\d+)\s*일\s*관측(?:\s*(중앙값|평균|최저가|중))?")
_DUP_OBS_AND_LIST_TAG_RE = re.compile(
    r"📉<b>\[[^\]]*?(\d+)%\s*(?:저렴|↓)[^\]]*\]</b>\s*(?=🏷️<b>정가대비\s*\1%↓</b>)"
)


def _deal_explicit_obs_days(deal: Dict[str, Any]) -> int:
    for k in ("observed_days", "distinct_days", "own_obs_days", "history_observed_days"):
        v = deal.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and int(v) > 0:
            return int(v)
    return 0


def format_observed_median_label(observed_days: int, sample_count: Optional[int] = None) -> str:
    """관측 기간·횟수 하한(7일 이상, sample_count 제공 시 10회 이상)을 만족하는 중앙값 라벨을 반환한다."""
    days = int(observed_days or 0)
    if days < OBSERVED_MEDIAN_MIN_DAYS:
        return ""
    if sample_count is not None and int(sample_count or 0) < OBSERVED_MEDIAN_MIN_SAMPLES:
        return ""
    if days >= 30:
        return "30일 관측 중앙값"
    return f"최근 {days}일 관측 중앙값"


def format_observed_average_label(observed_days: Optional[int]) -> str:
    """실제 관측 일수를 반영한 평균 라벨을 반환한다 (일수 미상→관측 평균, 7일 미만→빈 문자열)."""
    if observed_days is None or isinstance(observed_days, bool):
        return "관측 평균"
    days = int(observed_days or 0)
    if days <= 0:
        return "관측 평균"
    if days < OBSERVED_MEDIAN_MIN_DAYS:
        return ""
    if days >= 30:
        return "30일 평균"
    return f"{days}일 평균"


def _extract_label_claimed_days(label: str) -> int:
    """배지/비교 라벨에 적힌 기간 숫자(일 단위, 3주→21일)를 추출한다. 기간 주장이 없으면 0."""
    txt = str(label or "").strip()
    if not txt:
        return 0
    best = 0
    for m in _CLAIM_WEEK_RE.finditer(txt):
        best = max(best, int(m.group(1)) * 7)
    for m in _CLAIM_RECENT_IN_RE.finditer(txt):
        best = max(best, int(m.group(1)))
    for m in _CLAIM_DAYS_CTX_RE.finditer(txt):
        best = max(best, int(m.group(1)))
    for m in _CLAIM_SELF_RECENT_OBS_RE.finditer(txt):
        best = max(best, int(m.group(1)))
    return best


def _extract_caption_period_claims(plain_text: str) -> List[Tuple[int, str]]:
    """캡션 평문에서 관측 기간 주장 (일수, 'comp'|'low') 목록을 추출한다 (상품명 '30일분' 제외)."""
    txt = str(plain_text or "")
    if not txt:
        return []
    claims: List[Tuple[int, str]] = []
    for m in _CLAIM_WEEK_RE.finditer(txt):
        full = m.group(0)
        claims.append((int(m.group(1)) * 7, "low" if "최저" in full else "comp"))
    for m in _CLAIM_RECENT_IN_RE.finditer(txt):
        claims.append((int(m.group(1)), "low"))
    for m in _CLAIM_DAYS_CTX_RE.finditer(txt):
        claims.append((int(m.group(1)), "low" if "최저" in m.group(2) else "comp"))
    for m in _CLAIM_SELF_RECENT_OBS_RE.finditer(txt):
        tail = m.group(2) or ""
        claims.append((int(m.group(1)), "low" if tail == "최저가" else "comp"))
    return claims


def format_comparison_summary(
    *,
    sale_price: int,
    observed_days: int = 0,
    sample_count: Optional[int] = None,
    median_price: int = 0,
    average_price: int = 0,
    list_price: int = 0,
    external_label: str = "",
) -> str:
    """관측 기간·기준 금액·정가 중복 제거 규칙을 적용한 할인 비교 문구 생성."""
    sale_p = int(sale_price or 0)
    avg_p = int(average_price or 0)
    med_p = int(median_price or 0)
    list_p = int(list_price or 0)
    list_disc = (list_p - sale_p) * 100 // list_p if (list_p > sale_p >= 1000) else 0

    ext_lbl = str(external_label or "").strip()
    obs_d = int(observed_days or 0)
    if avg_p > 0 or "평균" in ext_lbl:
        base_p = avg_p or med_p
        base_disc = (base_p - sale_p) * 100 // base_p if (base_p > sale_p >= 1000) else 0
        if ext_lbl == "3주 평균" and obs_d >= 21:
            obs_label = "3주 평균"
        else:
            obs_label = format_observed_average_label(obs_d)
        if obs_label and base_disc > 0:
            if list_p > sale_p and list_p == base_p:
                return f"정가대비 {list_disc}%↓"
            obs_part = f"{obs_label} {base_p:,}원보다 {base_disc}% 저렴"
            if list_p > sale_p and list_p != base_p and list_disc > 0:
                return f"{obs_part} · 정가대비 {list_disc}%↓"
            return obs_part
        if list_p > sale_p and list_disc > 0:
            return f"정가대비 {list_disc}%↓"
        return ""

    med_disc = (med_p - sale_p) * 100 // med_p if (med_p > sale_p >= 1000) else 0
    if ext_lbl and _is_valid_comparison_label(ext_lbl, obs_d):
        obs_label = ext_lbl
    else:
        obs_label = format_observed_median_label(obs_d, sample_count)

    if obs_label and med_disc > 0:
        if list_p > sale_p and list_p == med_p:
            return f"정가대비 {list_disc}%↓"
        obs_part = f"{obs_label} {med_p:,}원보다 {med_disc}% 저렴"
        if list_p > sale_p and list_p != med_p and list_disc > 0:
            return f"{obs_part} · 정가대비 {list_disc}%↓"
        return obs_part
    if list_p > sale_p and list_disc > 0:
        return f"정가대비 {list_disc}%↓"
    return ""


def _is_valid_comparison_label(label: str, obs_days: int = 0) -> bool:
    lbl = str(label or "").strip()
    if not lbl or "(" in lbl or ")" in lbl:
        return False
    days = int(obs_days or 0)
    if lbl == "관측 평균":
        return days == 0 or days >= OBSERVED_MEDIAN_MIN_DAYS
    if lbl in {"3주 평균", "자체 3주 관측", "자체 3주 관측 중앙값"}:
        return days >= 21
    if lbl in {"30일 평균", "30일 중앙값", "30일 관측 중앙값"}:
        return days >= 30
    m = _OBS_DAYS_LABEL_RE.fullmatch(lbl)
    if m:
        claimed = int(m.group(1))
        return claimed >= OBSERVED_MEDIAN_MIN_DAYS and days >= claimed
    m_toss = _OBS_TOSS_DAYS_LABEL_RE.fullmatch(lbl)
    if m_toss:
        claimed = int(m_toss.group(1))
        return claimed >= OBSERVED_MEDIAN_MIN_DAYS and days >= claimed
    return False


def resolve_verified_comparison_label(deal: Dict[str, Any]) -> str:
    """실제 관측 일수에 맞는 검증된 비교 라벨을 반환한다 (기간 과장→실제 일수, 일수 미상→관측 평균, 7일 미만→빈 문자열)."""
    raw = str(deal.get("comparison_label") or "").strip()
    if not raw or raw == "동종 평균단가" or "(" in raw or ")" in raw:
        return ""
    obs_days = _deal_explicit_obs_days(deal)
    if raw == "관측 평균":
        return "" if (0 < obs_days < OBSERVED_MEDIAN_MIN_DAYS) else "관측 평균"
    if _is_valid_comparison_label(raw, obs_days):
        return raw
    if 0 < obs_days < OBSERVED_MEDIAN_MIN_DAYS:
        return ""
    if "평균" in raw:
        if obs_days <= 0:
            return "관측 평균"
        if obs_days >= OBSERVED_MEDIAN_MIN_DAYS:
            return format_observed_average_label(obs_days)
    if "중앙값" in raw and obs_days >= OBSERVED_MEDIAN_MIN_DAYS:
        return format_observed_median_label(obs_days, deal.get("sample_count"))
    return ""


def has_verified_market_baseline(deal: Dict[str, Any]) -> bool:
    """실측 시세 비교 라벨(3주 평균·30일 평균·N일 평균·관측 평균·최근 N일/30일 관측 중앙값 등) 보유 여부 반환."""
    return bool(resolve_verified_comparison_label(deal))


def _check_period_claims_against_item(claims: List[Tuple[int, str]], it: Dict[str, Any]) -> str:
    comp_obs = _deal_explicit_obs_days(it)
    hist_v = it.get("history_observed_days")
    hist_obs = int(hist_v) if (isinstance(hist_v, (int, float)) and not isinstance(hist_v, bool) and int(hist_v) > 0) else 0
    low_obs = hist_obs or comp_obs
    for claimed_days, kind in claims:
        actual = low_obs if kind == "low" else comp_obs
        if actual <= 0:
            return "obs_period_missing_days"
        if actual < OBSERVED_MEDIAN_MIN_DAYS:
            return "obs_30d_under_7d" if claimed_days == 30 else "obs_period_under_7d"
        if claimed_days > actual:
            return "obs_period_exceeds_days"
    return ""


def validate_and_sanitize_caption_before_publish(
    caption: str,
    batch: List[Dict[str, Any]],
) -> Tuple[bool, str, List[str]]:
    """게시 전 캡션의 관측 기간·기준 금액·정가 중복 표기를 검사하고 보정 가능 항목(c)은 제거한다."""
    text = str(caption or "")
    notes: List[str] = []

    # (c) 같은 기준값(또는 동일 %)의 관측 표기와 정가대비 표기가 공존하면 관측 표기를 제거한다.
    def _strip_dup_tag(m: re.Match) -> str:
        notes.append("sanitized_duplicate_obs_list_basis")
        return ""

    text = _DUP_OBS_AND_LIST_TAG_RE.sub(_strip_dup_tag, text)
    batch_list = list(batch or [])
    if len(batch_list) == 1:
        it0 = batch_list[0]
        list_p = int(it0.get("list_price") or 0)
        sale_p = int(it0.get("sale_price") or 0)
        base_p = int(it0.get("baseline_price") or it0.get("orig_price") or 0)
        if list_p > sale_p >= 1000 and base_p == list_p:
            new_text = re.sub(r"📉<b>\[[^\]]*(?:관측\s*중앙값|관측가)[^\]]*\]</b>\s*", "", text)
            if new_text != text:
                text = new_text
                if "sanitized_duplicate_obs_list_basis" not in notes:
                    notes.append("sanitized_duplicate_obs_list_basis")
    elif len(batch_list) > 1:
        sec_pat = re.compile(r"(?=<b>\s*(?:1️⃣|2️⃣|3️⃣|4️⃣|[1-4]\.)\s*)")
        parts = sec_pat.split(text)
        if len(parts) > 1:
            updated = False
            for idx, it in enumerate(batch_list):
                sec_i = idx + 1
                if sec_i >= len(parts):
                    break
                list_p = int(it.get("list_price") or 0)
                sale_p = int(it.get("sale_price") or 0)
                base_p = int(it.get("baseline_price") or it.get("orig_price") or 0)
                if list_p > sale_p >= 1000 and base_p == list_p:
                    new_sec = re.sub(r"📉<b>\[[^\]]*(?:관측\s*중앙값|관측가)[^\]]*\]</b>\s*", "", parts[sec_i])
                    if new_sec != parts[sec_i]:
                        parts[sec_i] = new_sec
                        updated = True
            if updated:
                text = "".join(parts)
                if "sanitized_duplicate_obs_list_basis" not in notes:
                    notes.append("sanitized_duplicate_obs_list_basis")

    plain_lines = [html.unescape(re.sub(r"<[^>]+>", "", ln)) for ln in text.splitlines()]
    plain_full = "\n".join(plain_lines)

    # (a) 배지·문구의 기간 주장(30일·N일·3주 등)과 실제 관측 일수 일치 검사 (상품명 '30일분' 제외)
    if _OBS_PAREN_30D_RE.search(plain_full):
        return False, text, ["obs_30d_under_7d"]
    if _OBS_30D_CONTEXT_RE.search(plain_full):
        for ln in plain_lines:
            if _OBS_30D_CONTEXT_RE.search(ln):
                for m_d in re.finditer(r"\(\s*(\d+)\s*일\s*\)", ln):
                    if int(m_d.group(1)) < OBSERVED_MEDIAN_MIN_DAYS:
                        return False, text, ["obs_30d_under_7d"]

    if len(batch_list) <= 1:
        err_period = _check_period_claims_against_item(
            _extract_caption_period_claims(plain_full),
            batch_list[0] if batch_list else {},
        )
        if err_period:
            return False, text, [err_period]
    else:
        plain_sec_pat = re.compile(r"(?=^(?:1️⃣|2️⃣|3️⃣|4️⃣|[1-4]\.)\s*)", re.M)
        plain_secs = plain_sec_pat.split(plain_full)
        hdr_claims = _extract_caption_period_claims(plain_secs[0])
        for claimed_days, kind in hdr_claims:
            actuals = []
            for it in batch_list:
                comp_d = _deal_explicit_obs_days(it)
                hv = it.get("history_observed_days")
                hist_d = int(hv) if (isinstance(hv, (int, float)) and not isinstance(hv, bool) and int(hv) > 0) else 0
                actuals.append((hist_d or comp_d) if kind == "low" else comp_d)
            max_actual = max(actuals) if actuals else 0
            if max_actual <= 0:
                return False, text, ["obs_period_missing_days"]
            if max_actual < OBSERVED_MEDIAN_MIN_DAYS:
                return False, text, ["obs_30d_under_7d" if claimed_days == 30 else "obs_period_under_7d"]
            if max_actual < claimed_days:
                return False, text, ["obs_period_exceeds_days"]
        for idx, it in enumerate(batch_list):
            sec_i = idx + 1
            if sec_i >= len(plain_secs):
                break
            err_period = _check_period_claims_against_item(
                _extract_caption_period_claims(plain_secs[sec_i]),
                it,
            )
            if err_period:
                return False, text, [err_period]

    # (b) 관측 대비 % 표기에 기준값(원) 금액이 없으면 차단
    body_has_basis_won = any(_OBS_BASIS_WITH_WON_RE.search(ln) for ln in plain_lines[1:])
    for idx, pline in enumerate(plain_lines):
        if not _OBS_PCT_RE.search(pline):
            continue
        if _OBS_BASIS_WITH_WON_RE.search(pline):
            continue
        if idx == 0 and len(plain_lines) >= 2 and body_has_basis_won:
            continue
        return False, text, ["obs_pct_missing_baseline_amount"]

    return True, text, notes


def _display_deal(deal: Dict[str, Any]) -> Dict[str, Any]:
    """출처 이름이나 배지만으로 실측 근거를 추정하지 않는다."""
    label = str(deal.get("comparison_label") or "").strip()
    if label == "동종 평균단가":
        return deal
    resolved = resolve_verified_comparison_label(deal)
    if resolved:
        return {**deal, "comparison_label": resolved} if resolved != label else deal
    if label and (
        any(tok in label for tok in ("관측", "중앙값", "평균", "시세"))
        or re.search(r"\(\s*\d+\s*일\s*\)", label)
    ):
        return {**deal, "comparison_label": "", "_invalid_obs_label": True}
    return {**deal, "comparison_label": ""}


def is_half_off_mega(deal: Dict[str, Any]) -> bool:
    """50% 이상 고할인율 여부 (실측 시세 검증 시에만 — 동종 단가 추정·표기정가 단독 제외)"""
    if not has_verified_market_baseline(deal):
        return False
    orig_p = int(deal.get("orig_price", 0) or 0)
    sale_p = int(deal.get("sale_price", 0) or 0)
    return orig_p > sale_p >= 1000 and int(deal.get("discount_rate", 0) or 0) >= 50


def is_high_ticket_mega(deal: Dict[str, Any]) -> bool:
    """30만원 이상(3만원↓·8%↓) 또는 100만원 이상(7만원↓·7%↓) 고액 할인 딜 여부"""
    orig_p = int(deal.get("orig_price", 0) or 0)
    sale_p = int(deal.get("sale_price", 0) or 0)
    disc_r = int(deal.get("discount_rate", 0) or 0)
    if not (orig_p > sale_p >= 1000):
        return False
    saved = orig_p - sale_p
    if orig_p >= 1_000_000 and saved >= 70_000 and disc_r >= 7:
        return True
    return orig_p >= 300_000 and saved >= 30_000 and disc_r >= 8


def is_low_price_solo_bait(deal: Dict[str, Any]) -> bool:
    """1만 원 이하 + 35%↑ + 무료/와우배송 초저가 미끼 상품 단독 즉시 송출 판별"""
    orig_p = int(deal.get("orig_price", 0) or 0)
    sale_p = int(deal.get("sale_price", 0) or 0)
    disc_r = int(deal.get("discount_rate", 0) or 0)
    ship_fee = int(deal.get("shipping_fee", 0) or 0)
    ship_type = str(deal.get("shipping_type") or "").strip().lower()
    ship_lbl = resolve_shipping_label(deal)
    is_free_like = (
        ship_fee == 0
        and (
            ship_type in ("free", "wow_free")
            or (not ship_type and bool(ship_lbl) and not any(k in ship_lbl for k in ("배송비", "착불", "별도")))
        )
    )
    return orig_p > sale_p and 1000 <= sale_p <= 10_000 and disc_r >= 35 and is_free_like


def _deal_theme(deal: Dict[str, Any]) -> str:
    if is_half_off_mega(deal):
        return "half"
    if is_high_ticket_mega(deal):
        return "vip"
    return "normal"


def _format_save_kor(save_p: int) -> str:
    if save_p >= 10000:
        man = save_p // 10000
        rem_k = (save_p % 10000) // 1000
        return f"{man}만원" if rem_k == 0 else f"{man}.{rem_k}만원"
    return f"{save_p:,}원"


def _deal_badge_style(
    deal: Dict[str, Any],
) -> Tuple[str, Tuple[int, int, int], Tuple[int, int, int], Optional[Tuple[int, int, int]]]:
    """카드 배지 문구, 배경색, 글자색, 외곽선 색 반환"""
    disc_r = int(deal.get("discount_rate", 0) or 0)
    orig_p = int(deal.get("orig_price", 0) or 0)
    sale_p = int(deal.get("sale_price", 0) or 0)
    ship_fee = max(0, int(deal.get("shipping_fee", 0) or 0))
    eff_sale = sale_p + ship_fee if (sale_p >= 1000 and ship_fee > 0) else sale_p
    save_p = max(0, orig_p - eff_sale)
    raw_cl = str(deal.get("comparison_label") or "").strip()
    comp_label = "동종 평균단가" if raw_cl == "동종 평균단가" else resolve_verified_comparison_label(deal)
    invalid_obs_no_list = bool(deal.get("_invalid_obs_label")) and int(deal.get("list_price") or 0) <= eff_sale
    if invalid_obs_no_list or (ship_fee > 0 and orig_p <= eff_sale):
        return "핫딜", (5, 150, 105), (255, 255, 255), None
    if comp_label and disc_r > 0 and (disc_r < 50 or has_verified_market_baseline(deal)):
        return f"{comp_label} {disc_r}%↓", (30, 64, 175), (255, 255, 255), None
    theme = _deal_theme(deal)
    if theme == "half":
        if disc_r >= 70:
            return "대폭 할인 · 품절 주의", (185, 28, 28), (254, 240, 138), (254, 240, 138)
        if disc_r >= 60:
            return "반값 이상 · 품절 주의", (185, 28, 28), (254, 240, 138), (254, 240, 138)
        return "반값 할인", (225, 29, 72), (255, 255, 255), None
    if theme == "vip":
        save_str = _format_save_kor(save_p) if save_p >= 10000 else f"{disc_r}%"
        return f"고가 할인 · {save_str}↓", (15, 23, 42), (253, 224, 71), (245, 158, 11)
    if not has_verified_market_baseline(deal) and disc_r >= 50:
        return "동종 평균단가" if comp_label == "동종 평균단가" else "표기정가 특가", (37, 99, 235), (255, 255, 255), None
    if not comp_label and disc_r >= 12:
        return f"정가대비 {disc_r}%↓", (37, 99, 235), (255, 255, 255), None
    if disc_r >= 12:
        lbl, col = _tier_badge(disc_r)
        return lbl, col, (255, 255, 255), None
    if disc_r > 0:
        return f"{disc_r}% 할인", (5, 150, 105), (255, 255, 255), None
    if str(deal.get("source") or "").strip().lower() == "goldbox_auto":
        return "오늘의 골드박스", (217, 119, 6), (255, 255, 255), None
    return "핫딜", (5, 150, 105), (255, 255, 255), None


def _draw_vertical_gradient(
    canvas: Image.Image,
    box: Tuple[int, int, int, int],
    top_rgb: Tuple[int, int, int],
    bot_rgb: Tuple[int, int, int],
) -> None:
    x1, y1, x2, y2 = box
    h = y2 - y1
    arr = np.zeros((h, x2 - x1, 3), dtype=np.uint8)
    for c in range(3):
        arr[:, :, c] = np.linspace(top_rgb[c], bot_rgb[c], h)[:, None].astype(np.uint8)
    canvas.paste(Image.fromarray(arr, mode="RGB"), (x1, y1))


def _draw_right_arrow(draw: ImageDraw.ImageDraw, x1: int, cy: int, length: int, color: Tuple[int, int, int]) -> None:
    x2 = x1 + length
    draw.line([(x1, cy), (x2 - 12, cy)], fill=color, width=6)
    draw.polygon([(x2 - 15, cy - 12), (x2, cy), (x2 - 15, cy + 12)], fill=color)


def _paste_fit_center(canvas: Image.Image, img: Image.Image, box: Tuple[int, int, int, int]) -> None:
    x1, y1, x2, y2 = box
    bw, bh = max(1, x2 - x1), max(1, y2 - y1)
    iw, ih = img.size
    scale = min(bw / iw, bh / ih)
    nw, nh = max(1, int(iw * scale)), max(1, int(ih * scale))
    resized = img.resize((nw, nh), Image.Resampling.LANCZOS)
    canvas.paste(resized, (x1 + (bw - nw) // 2, y1 + (bh - nh) // 2))


_INTERNAL_NOTE_TOKENS = (
    "실시간 커뮤니티",
    "추천",
    "댓글",
    "아카라이브",
    "뽐뿌",
    "루리웹",
    "딜바다",
    "클리앙",
    "관측",
    "자정 마감",
)


def _clean_buyer_subnote(evidence_note: str) -> str:
    txt = str(evidence_note or "").strip()
    if not txt:
        return ""
    if any(tok in txt for tok in _INTERNAL_NOTE_TOKENS):
        return ""
    return txt


def _draw_price_box(
    draw: ImageDraw.ImageDraw,
    box: Tuple[int, int, int, int],
    orig_p: int,
    sale_p: int,
    disc_r: int,
    hv_font: Optional[str],
    eb_font: Optional[str],
    orig_prefix: str = "",
    theme: str = "normal",
    evidence_note: str = "",
    zero_rate_label: str = "",
) -> None:
    box_x1, box_y1, box_x2, box_y2 = box
    if theme == "half":
        box_bg = (190, 18, 60)
        box_bd = (254, 240, 138)
        bd_w = 4
        orig_col = (254, 205, 211)
        arr_col = (254, 240, 138)
        save_col = (254, 240, 138)
        rate_col = (254, 240, 138)
        price_col = (255, 255, 255)
    elif theme == "vip":
        box_bg = (15, 23, 42)
        box_bd = (245, 158, 11)
        bd_w = 4
        orig_col = (148, 163, 184)
        arr_col = (251, 191, 36)
        save_col = (253, 224, 71)
        rate_col = (253, 224, 71)
        price_col = (255, 255, 255)
    else:
        is_hot = disc_r >= 40
        box_bg = (255, 241, 242) if is_hot else (248, 250, 252)
        box_bd = (254, 205, 211) if is_hot else (203, 213, 225)
        bd_w = 3
        orig_col = (100, 116, 139)
        arr_col = (225, 29, 72)
        save_col = (225, 29, 72)
        rate_col = (225, 29, 72)
        price_col = (15, 23, 42)

    draw.rounded_rectangle([box_x1, box_y1, box_x2, box_y2], radius=20, fill=box_bg, outline=box_bd, width=bd_w)

    avail_box_w = (box_x2 - box_x1) - 44
    l1_x = box_x1 + 22
    l1_y = box_y1 + 20
    p_str = f"{sale_p:,}원" if sale_p >= 1000 else "가격 확인"

    if orig_p > sale_p >= 1000:
        save_p = orig_p - sale_p
        price_only = f"{orig_p:,}원"
        orig_txt = f"{orig_prefix}{price_only}"
        save_txt = f"{save_p:,}원 절약" if (box_x2 - box_x1) >= 820 else f"{_format_save_kor(save_p)}↓"

        r1_sz = 38
        while r1_sz > 20:
            f_o = _load_font(eb_font, r1_sz)
            f_s = _load_font(hv_font, r1_sz)
            if _text_size(draw, orig_txt, f_o)[0] + 52 + _text_size(draw, save_txt, f_s)[0] <= avail_box_w:
                break
            r1_sz -= 2
        f_o = _load_font(eb_font, r1_sz)
        f_s = _load_font(hv_font, r1_sz)

        ob = draw.textbbox((0, 0), orig_txt, font=f_o)
        ow, oh = ob[2] - ob[0], ob[3] - ob[1]
        draw.text((l1_x - ob[0], l1_y - ob[1]), orig_txt, font=f_o, fill=orig_col)
        pref_w = _text_size(draw, orig_prefix, f_o)[0] if orig_prefix else 0
        mid_y = l1_y + oh // 2
        draw.line([(l1_x + pref_w - 3, mid_y), (l1_x + ow + 3, mid_y)], fill=orig_col, width=4)

        arr_x = l1_x + ow + 14
        _draw_right_arrow(draw, arr_x, mid_y, 32, arr_col)

        sb = draw.textbbox((0, 0), save_txt, font=f_s)
        draw.text((arr_x + 44 - sb[0], l1_y - sb[1]), save_txt, font=f_s, fill=save_col)
    else:
        ev_txt = _clean_buyer_subnote(evidence_note)
        if not ev_txt and not zero_rate_label and disc_r <= 0:
            f_p = _fit_font(draw, p_str, hv_font, 88, avail_box_w, min_size=40)
            pb = draw.textbbox((0, 0), p_str, font=f_p)
            pw, ph = pb[2] - pb[0], pb[3] - pb[1]
            cx = box_x1 + ((box_x2 - box_x1) - pw) // 2 - pb[0]
            cy = box_y1 + ((box_y2 - box_y1) - ph) // 2 - pb[1]
            draw.text((cx, cy), p_str, font=f_p, fill=price_col)
            return
        if ev_txt:
            f_sub = _fit_font(draw, ev_txt, eb_font, 32, avail_box_w, min_size=20)
            sb = draw.textbbox((0, 0), ev_txt, font=f_sub)
            draw.text((l1_x - sb[0], l1_y - sb[1]), ev_txt, font=f_sub, fill=orig_col)

    l2_y = box_y1 + 80
    r_str = f"{disc_r}%" if disc_r > 0 else zero_rate_label
    if r_str:
        r2_sz = 84
        while r2_sz > 34:
            f_r2 = _load_font(hv_font, r2_sz)
            if _text_size(draw, r_str, f_r2)[0] + 24 + _text_size(draw, p_str, f_r2)[0] <= avail_box_w:
                break
            r2_sz -= 2
        f_r2 = _load_font(hv_font, r2_sz)

        rb = draw.textbbox((0, 0), r_str, font=f_r2)
        rh = rb[3] - rb[1]
        draw.text((l1_x - rb[0], l2_y - rb[1]), r_str, font=f_r2, fill=rate_col)

        pb = draw.textbbox((0, 0), p_str, font=f_r2)
        pw = pb[2] - pb[0]
        px_right = (box_x2 - 22) - pw - pb[0]
        draw.text((px_right, l2_y + rh - (pb[3] - pb[1]) - pb[1]), p_str, font=f_r2, fill=price_col)
    else:
        f_p = _fit_font(draw, p_str, hv_font, 84, avail_box_w, min_size=36)
        pb = draw.textbbox((0, 0), p_str, font=f_p)
        pw = pb[2] - pb[0]
        px_mid = box_x1 + ((box_x2 - box_x1) - pw) // 2 - pb[0]
        draw.text((px_mid, l2_y - pb[1]), p_str, font=f_p, fill=price_col)


def _compute_chart_y_bounds(prices: List[int], ref_p: int) -> Tuple[float, float]:
    """최소 약 48% 스팬 가드로 소폭 할인의 과장·대폭 할인의 밋밋함을 함께 방지하는 Y축 범위 계산"""
    all_vals = list(prices) + ([ref_p] if ref_p >= 1000 else [])
    v_min, v_max = float(min(all_vals)), float(max(all_vals))
    ref_base = float(ref_p if ref_p >= 1000 else v_max)
    raw_span = max(0.0, v_max - v_min)
    hi = v_max + max(ref_base * 0.06, raw_span * 0.18)
    lo = max(
        0.0,
        min(
            v_min - max(ref_base * 0.06, raw_span * 0.15),
            v_max - ref_base * 0.48,
        ),
    )
    if hi <= lo:
        hi = lo + max(1.0, ref_base * 0.10)
    return lo, hi


def _chart_span_days(pts: List[Tuple[str, int]]) -> int:
    """관측 시작일~종료일 기준 경과 일수 계산 (최대 30일)"""
    if len(pts) >= 2:
        try:
            d0 = datetime.date.fromisoformat(str(pts[0][0])[:10])
            d1 = datetime.date.fromisoformat(str(pts[-1][0])[:10])
            return max(len(pts), min(30, (d1 - d0).days + 1))
        except ValueError:
            pass
    return len(pts)


def _short_inline_ref_label(comp_label: str) -> str:
    """점선 위/아래 인라인 표기용 기준가 라벨 축약"""
    txt = (comp_label or "").strip()
    for prefix in ("30일 ", "최근 ", "실측 "):
        if txt.startswith(prefix):
            txt = txt[len(prefix):].strip()
    return txt or "평균"


def _boxes_overlap(a: Tuple[int, int, int, int], b: Tuple[int, int, int, int], pad: int = 4) -> bool:
    return (
        a[0] < b[2] + pad
        and a[2] + pad > b[0]
        and a[1] < b[3] + pad
        and a[3] + pad > b[1]
    )


def _curve_overlaps_box(coords: List[Tuple[int, int]], box: Tuple[int, int, int, int]) -> bool:
    """가격 선분(두 점 사이 보간 포함)이 텍스트 박스 영역을 지나가는지 확인"""
    bx1, by1, bx2, by2 = box
    for i in range(len(coords) - 1):
        ax, ay = coords[i]
        bx, by = coords[i + 1]
        if max(ax, bx) < bx1 or min(ax, bx) > bx2:
            continue
        if ax == bx:
            seg_y1, seg_y2 = min(ay, by), max(ay, by)
        else:
            ox1 = max(min(ax, bx), bx1)
            ox2 = min(max(ax, bx), bx2)
            t1 = (ox1 - ax) / (bx - ax)
            t2 = (ox2 - ax) / (bx - ax)
            ya = ay + (by - ay) * t1
            yb = ay + (by - ay) * t2
            seg_y1, seg_y2 = min(ya, yb), max(ya, yb)
        if seg_y2 + 3 >= by1 and seg_y1 - 3 <= by2:
            return True
    return False


def _verified_low_badge_text(deal: Dict[str, Any], *, fallback_days: int = 0) -> str:
    """실제 검증된 관측 일수를 반영한 최저가 배지 문구를 반환한다."""
    obs_days = int(deal.get("history_observed_days") or 0) or _deal_explicit_obs_days(deal) or int(fallback_days or 0)
    if obs_days >= 30:
        return "30일 관측 최저가"
    if obs_days >= OBSERVED_MEDIAN_MIN_DAYS:
        return f"{obs_days}일 관측 최저가"
    if 0 < obs_days < OBSERVED_MEDIAN_MIN_DAYS:
        return ""
    obs_lbl = str(deal.get("observed_low_label") or "").strip()
    if obs_lbl and _extract_label_claimed_days(obs_lbl) == 0 and not _OBS_PAREN_30D_RE.search(obs_lbl):
        return obs_lbl
    return "관측 최저가" if deal.get("is_30d_low") else ""


def _draw_price_history_chart(
    canvas: Image.Image,
    draw: ImageDraw.ImageDraw,
    box: Tuple[int, int, int, int],
    pts: List[Tuple[str, int]],
    sale_p: int,
    orig_p: int,
    comp_label: str,
    hv_font: Optional[str],
    eb_font: Optional[str],
    *,
    mode: str = "single",
    is_30d_low: bool = False,
    observed_days: int = 0,
) -> None:
    """실관측 최근 30일 미니 가격 추이 차트를 최소 스팬 가드(약 48%) 비율로 그린다."""
    gx1, gy1, gx2, gy2 = box
    gw, gh = gx2 - gx1, gy2 - gy1
    if len(pts) < 7 or gw < 300 or gh < 130:
        return

    prices = [p for _, p in pts]
    min_p, max_p = min(prices), max(prices)
    if max_p <= min_p:
        return

    own_med_p = int(round(statistics.median(prices)))
    use_orig_ref = orig_p > sale_p >= 1000 and "동종" not in (comp_label or "")
    ref_p = orig_p if use_orig_ref else own_med_p
    eff_comp_label = comp_label if use_orig_ref else "중앙값"
    span_days = _chart_span_days(pts)
    has_sparse_span = span_days >= 20 and len(pts) < span_days - 2
    disp_days = span_days if has_sparse_span else len(pts)

    if mode == "wide":
        ref_lbl = eff_comp_label or "평균"
        hdr_txt = f"최근 {disp_days}일 가격 추이"
        hdr_sz, leg_sz, lbl_sz, pill_sz = 22, 20, 18, 20
        top_pad = 40
        bot_pad = 26
        pad_x = 18
        leg_txt = f"{ref_lbl} {ref_p:,}원"
    elif mode == "grid":
        ref_lbl = "평균" if not eff_comp_label or len(eff_comp_label) > 6 else eff_comp_label
        hdr_txt = f"최근 {disp_days}일"
        hdr_sz, leg_sz, lbl_sz, pill_sz = 24, 22, 20, 22
        top_pad = 72
        bot_pad = 40
        pad_x = 18
        leg_txt = f"{ref_lbl} {ref_p:,}원"
    else:
        ref_lbl = eff_comp_label or "평균"
        hdr_txt = f"최근 {span_days}일 가격 추이 ({len(pts)}일 관측)" if has_sparse_span else f"최근 {len(pts)}일 가격 추이"
        hdr_sz, leg_sz, lbl_sz, pill_sz = 24, 22, 20, 22
        top_pad = 68
        bot_pad = 38
        pad_x = 22
        leg_txt = f"{ref_lbl} {ref_p:,}원"

    draw.rounded_rectangle([gx1, gy1, gx2, gy2], radius=16 if mode != "single" else 18, fill=(248, 250, 252), outline=(226, 232, 240), width=2)

    f_leg = _load_font(eb_font, leg_sz)
    f_lbl = _load_font(eb_font, lbl_sz)
    f_pill = _load_font(hv_font, pill_sz)

    hdr_y = gy1 + (10 if mode == "wide" else 14)

    right_reserve = 0
    obs_n = int(observed_days or len(pts))
    low_badge_txt = "30일 관측 최저가" if obs_n >= 30 else f"{obs_n}일 관측 최저가"
    f_low_badge = _load_font(hv_font, 20)
    if mode == "single" and is_30d_low and obs_n >= OBSERVED_MEDIAN_MIN_DAYS:
        lbw, _ = _text_size(draw, low_badge_txt, f_low_badge)
        right_reserve = lbw + 28 + 16
        _draw_pill(
            draw,
            gx2 - pad_x - (lbw + 28),
            hdr_y - 4,
            low_badge_txt,
            f_low_badge,
            bg=(255, 228, 230),
            fg=(190, 18, 60),
            pad_x=14,
            pad_y=6,
            radius=10,
            outline=(254, 205, 211),
            outline_width=2,
        )
    elif mode != "single":
        lw, _ = _text_size(draw, leg_txt, f_leg)
        right_reserve = lw + 34

    max_hdr_w = max(180, (gx2 - pad_x) - (gx1 + pad_x) - right_reserve)
    f_hdr = _fit_font(draw, hdr_txt, hv_font, hdr_sz, max_hdr_w, min_size=18)
    hb = draw.textbbox((0, 0), hdr_txt, font=f_hdr)
    draw.text((gx1 + pad_x - hb[0], hdr_y - hb[1]), hdr_txt, font=f_hdr, fill=(30, 41, 59))

    dash_x2 = gx2 - pad_x
    if mode != "single":
        lw, _ = _text_size(draw, leg_txt, f_leg)
        lb = draw.textbbox((0, 0), leg_txt, font=f_leg)
        draw.text((gx2 - pad_x - lw - lb[0], hdr_y + 1 - lb[1]), leg_txt, font=f_leg, fill=(71, 85, 105))
        dash_x2 = gx2 - pad_x - lw - 8
        dash_y = hdr_y + (hb[3] - hb[1]) // 2 + 1
        draw.line([(dash_x2 - 20, dash_y), (dash_x2, dash_y)], fill=(148, 163, 184), width=3)

    px1, py1 = gx1 + pad_x + 4, gy1 + top_pad
    px2, py2 = gx2 - pad_x - 10, gy2 - bot_pad
    if px2 <= px1 + 80 or py2 <= py1 + 36:
        return

    lo, hi = _compute_chart_y_bounds(prices, ref_p)

    def _to_xy(idx: int, val: float) -> Tuple[int, int]:
        x = int(round(px1 + (px2 - px1) * (idx / max(1, len(pts) - 1))))
        frac = (val - lo) / max(1.0, hi - lo)
        y = int(round(py2 - (py2 - py1) * max(0.0, min(1.0, frac))))
        return x, y

    coords = [_to_xy(i, float(p)) for i, (_, p) in enumerate(pts)]

    # Translucent area fill down to chart baseline
    poly_pts = [(coords[0][0] - px1, py2 - py1)] + [(x - px1, y - py1) for x, y in coords] + [(coords[-1][0] - px1, py2 - py1)]
    sub = canvas.crop((px1, py1, px2 + 1, py2 + 1)).convert("RGBA")
    overlay = Image.new("RGBA", sub.size, (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    odraw.polygon(poly_pts, fill=(59, 130, 246, 26))
    canvas.paste(Image.alpha_composite(sub, overlay).convert("RGB"), (px1, py1))

    # Faint midpoint guide line & baseline
    _, half_y = _to_xy(0, lo + (hi - lo) * 0.5)
    if py1 + 8 < half_y < py2 - 12:
        draw.line([(px1, half_y), (px2, half_y)], fill=(226, 232, 240), width=1)
    draw.line([(px1, py2), (px2, py2)], fill=(203, 213, 225), width=2)

    # Horizontal dashed reference line
    ref_y: Optional[int] = None
    if ref_p >= 1000:
        _, ry = _to_xy(0, float(ref_p))
        ref_y = max(py1 + 2, min(py2 - 2, ry))
        dx = px1
        while dx < px2:
            draw.line([(dx, ref_y), (min(px2, dx + 10), ref_y)], fill=(148, 163, 184), width=2)
            dx += 18

    # Price curve polyline
    draw.line(coords, fill=(37, 99, 235), width=5 if mode == "single" else 4, joint="curve")

    # Today endpoint dot + Coca-Cola soft-pink callout pill to the left of the dot
    end_x, end_y = coords[-1]
    end_p = sale_p if sale_p >= 1000 else prices[-1]
    today_txt = f"오늘 {end_p:,}원"
    ptw, pth = _text_size(draw, today_txt, f_pill)
    pill_px = 14 if mode == "single" else 12
    pill_py = 6 if mode == "single" else (5 if mode == "wide" else 6)
    pill_w = ptw + pill_px * 2
    pill_h = pth + pill_py * 2

    dot_r_out = 13 if mode == "single" else 10
    dot_r_in = 8 if mode == "single" else 6

    pill_x = max(px1 + 4, end_x - pill_w - (dot_r_out + 8))
    pill_y = max(py1 + 4, min(py2 - pill_h - 4, end_y - pill_h // 2))
    pill_box = (pill_x, pill_y, pill_x + pill_w, pill_y + pill_h)
    _draw_pill(
        draw,
        pill_x,
        pill_y,
        today_txt,
        f_pill,
        bg=(255, 228, 230),
        fg=(190, 18, 60),
        pad_x=pill_px,
        pad_y=pill_py,
        radius=10 if mode != "single" else 12,
        outline=(254, 205, 211),
        outline_width=2,
    )

    draw.ellipse([end_x - dot_r_out, end_y - dot_r_out, end_x + dot_r_out, end_y + dot_r_out], fill=(255, 255, 255))
    draw.ellipse([end_x - dot_r_in, end_y - dot_r_in, end_x + dot_r_in, end_y + dot_r_in], fill=(225, 29, 72))

    # Peak price annotation
    max_idx = max(range(len(prices)), key=lambda i: prices[i])
    pk_txt = f"최고 {max_p:,}원"
    pk_box: Optional[Tuple[int, int, int, int]] = None
    if mode != "wide":
        pk_x, pk_y = coords[max_idx]
        pkw, pkh = _text_size(draw, pk_txt, f_lbl)
        pk_tx = max(px1 + 2, min(px2 - pkw - 2, pk_x - pkw // 2))
        pk_ty = max(gy1 + 45, pk_y - pkh - 8)
        cand_pk = (pk_tx, pk_ty, pk_tx + pkw, pk_ty + pkh)
        if not _boxes_overlap(cand_pk, pill_box, pad=6):
            pb = draw.textbbox((0, 0), pk_txt, font=f_lbl)
            draw.text((pk_tx - pb[0], pk_ty - pb[1]), pk_txt, font=f_lbl, fill=(100, 116, 139))
            pk_box = cand_pk
    else:
        pk_prefix = f"{pk_txt}  ·  "
        pkw_hdr, _ = _text_size(draw, pk_prefix, f_leg)
        pk_hx = dash_x2 - 20 - 14 - pkw_hdr
        if pk_hx > gx1 + pad_x + _text_size(draw, hdr_txt, f_hdr)[0] + 40:
            pb = draw.textbbox((0, 0), pk_prefix, font=f_leg)
            draw.text((pk_hx - pb[0], hdr_y + 1 - pb[1]), pk_prefix, font=f_leg, fill=(100, 116, 139))

    # Inline reference label directly along the dashed line (single card) with legend fallback
    inline_ref_drawn = False
    if mode == "single" and ref_p >= 1000 and ref_y is not None:
        inline_ref_txt = f"{_short_inline_ref_label(comp_label)} {ref_p:,}원"
        irw, irh = _text_size(draw, inline_ref_txt, f_lbl)
        ir_x = px1 + 4
        cand_ys: List[int] = []
        if ref_y + 6 + irh <= py2 - 4:
            cand_ys.append(ref_y + 6)
        if ref_y - irh - 6 >= py1 + 2:
            cand_ys.append(ref_y - irh - 6)
        chosen_y: Optional[int] = None
        for cy_cand in cand_ys:
            cand_box = (ir_x - 4, cy_cand - 2, ir_x + irw + 4, cy_cand + irh + 2)
            if _boxes_overlap(cand_box, pill_box, pad=6):
                continue
            if pk_box and _boxes_overlap(cand_box, pk_box, pad=6):
                continue
            chosen_y = cy_cand
            break
        if chosen_y is not None:
            pad_box = (
                max(px1, ir_x - 4),
                max(py1, chosen_y - 2),
                min(px2, ir_x + irw + 5),
                min(py2 - 2, chosen_y + irh + 3),
            )
            if _curve_overlaps_box(coords, pad_box):
                bg_sub = canvas.crop((pad_box[0], pad_box[1], pad_box[2] + 1, pad_box[3] + 1)).convert("RGBA")
                bg_over = Image.new("RGBA", bg_sub.size, (248, 250, 252, 220))
                canvas.paste(Image.alpha_composite(bg_sub, bg_over).convert("RGB"), (pad_box[0], pad_box[1]))
            ib = draw.textbbox((0, 0), inline_ref_txt, font=f_lbl)
            draw.text((ir_x - ib[0], chosen_y - ib[1]), inline_ref_txt, font=f_lbl, fill=(71, 85, 105))
            inline_ref_drawn = True

    if mode == "single" and not is_30d_low and not inline_ref_drawn and ref_p >= 1000:
        lw, _ = _text_size(draw, leg_txt, f_leg)
        lb = draw.textbbox((0, 0), leg_txt, font=f_leg)
        draw.text((gx2 - pad_x - lw - lb[0], hdr_y + 1 - lb[1]), leg_txt, font=f_leg, fill=(71, 85, 105))
        fb_dash_x2 = gx2 - pad_x - lw - 8
        fb_dash_y = hdr_y + (hb[3] - hb[1]) // 2 + 1
        draw.line([(fb_dash_x2 - 20, fb_dash_y), (fb_dash_x2, fb_dash_y)], fill=(148, 163, 184), width=3)

    # Bottom axis ticks
    tick_l = f"{disp_days}일 전"
    tick_r = "오늘"
    tick_y = gy2 - (22 if mode == "wide" else 28)
    lb_l = draw.textbbox((0, 0), tick_l, font=f_lbl)
    draw.text((px1 - lb_l[0], tick_y - lb_l[1]), tick_l, font=f_lbl, fill=(100, 116, 139))

    if mode == "single" and disp_days >= 14:
        tick_m = f"{disp_days // 2}일 전"
        mw_t, _ = _text_size(draw, tick_m, f_lbl)
        lb_m = draw.textbbox((0, 0), tick_m, font=f_lbl)
        mid_x = (px1 + px2) // 2 - mw_t // 2
        lw_t, _ = _text_size(draw, tick_l, f_lbl)
        if mid_x > px1 + lw_t + 20:
            draw.text((mid_x - lb_m[0], tick_y - lb_m[1]), tick_m, font=f_lbl, fill=(100, 116, 139))

    rw_t, _ = _text_size(draw, tick_r, f_lbl)
    lb_r = draw.textbbox((0, 0), tick_r, font=f_lbl)
    tick_r_col = (190, 18, 60) if mode == "single" else (100, 116, 139)
    draw.text((px2 - rw_t - lb_r[0], tick_y - lb_r[1]), tick_r, font=f_lbl, fill=tick_r_col)


def _draw_price_range_bar_chart(
    _canvas: Image.Image,
    draw: ImageDraw.ImageDraw,
    box: Tuple[int, int, int, int],
    summary: Dict[str, Any],
    sale_p: int,
    hv_font: Optional[str],
    eb_font: Optional[str],
    *,
    mode: str = "single",
) -> None:
    """일별 꺾은선 이력이 없을 때 로우차트 실측 최고·평균·오늘가 수평 비교 바 차트를 그린다."""
    gx1, gy1, gx2, gy2 = box
    gw, gh = gx2 - gx1, gy2 - gy1
    if gw < 280 or gh < 120:
        return

    highest = int(summary["highest"])
    mean_p = int(summary["mean"])
    is_lowest = bool(summary.get("is_lowest"))
    drop_pct = max(1, int(round((mean_p - sale_p) * 100 / mean_p)))
    max_scale = float(max(highest, mean_p, sale_p, 1))

    draw.rounded_rectangle(
        [gx1, gy1, gx2, gy2],
        radius=16 if mode != "single" else 18,
        fill=(248, 250, 252),
        outline=(226, 232, 240),
        width=2,
    )

    if mode == "grid":
        pad_x = 16
        hdr_y = gy1 + 12
        f_hdr = _load_font(hv_font, 22)
        hdr_txt = "시세 비교"
        hb = draw.textbbox((0, 0), hdr_txt, font=f_hdr)
        draw.text((gx1 + pad_x - hb[0], hdr_y - hb[1]), hdr_txt, font=f_hdr, fill=(30, 41, 59))

        badge_txt = "최저가" if is_lowest else f"평균 -{drop_pct}%"
        f_bd = _load_font(hv_font, 18)
        bw, _ = _text_size(draw, badge_txt, f_bd)
        _draw_pill(
            draw,
            gx2 - pad_x - (bw + 20),
            hdr_y - 3,
            badge_txt,
            f_bd,
            bg=(255, 228, 230),
            fg=(190, 18, 60),
            pad_x=10,
            pad_y=4,
            radius=8,
            outline=(254, 205, 211),
            outline_width=2,
        )

        rows = [
            ("최고가", highest, f"{highest:,}원", (148, 163, 184), (100, 116, 139), False),
            ("평균가", mean_p, f"{mean_p:,}원", (96, 165, 250), (51, 65, 85), False),
            ("오늘가", sale_p, f"{sale_p:,}원 (-{drop_pct}%)", (225, 29, 72), (190, 18, 60), True),
        ]
        f_lbl = _load_font(eb_font, 18)
        f_lbl_b = _load_font(hv_font, 19)
        by1 = gy1 + 52
        by2 = gy2 - 10
        row_h = (by2 - by1) / 3.0
        track_w = max(80, gw - pad_x * 2)
        bar_h = max(10, min(14, int(row_h * 0.24)))

        for idx, (lbl, val, val_txt, bar_col, txt_col, is_bold) in enumerate(rows):
            row_top = int(round(by1 + row_h * idx))
            fl = f_lbl_b if is_bold else f_lbl
            lw, lh = _text_size(draw, lbl, fl)
            max_vw = max(120, track_w - lw - 10)
            fv = _fit_font(draw, val_txt, hv_font if is_bold else eb_font, 19 if is_bold else 18, max_vw, min_size=14)
            lb = draw.textbbox((0, 0), lbl, font=fl)
            draw.text((gx1 + pad_x - lb[0], row_top - lb[1]), lbl, font=fl, fill=txt_col if is_bold else (71, 85, 105))

            vb = draw.textbbox((0, 0), val_txt, font=fv)
            vw = vb[2] - vb[0]
            draw.text((gx2 - pad_x - vw - vb[0], row_top - vb[1]), val_txt, font=fv, fill=txt_col)

            ty1 = row_top + max(lh, 16) + 6
            ty2 = ty1 + bar_h
            draw.rounded_rectangle([gx1 + pad_x, ty1, gx2 - pad_x, ty2], radius=bar_h // 2, fill=(226, 232, 240))
            fill_w = max(bar_h, int(round(track_w * max(0.0, min(1.0, float(val) / max_scale)))))
            draw.rounded_rectangle([gx1 + pad_x, ty1, gx1 + pad_x + fill_w, ty2], radius=bar_h // 2, fill=bar_col)
        return

    is_wide = mode == "wide"
    pad_x = 18 if is_wide else 22
    hdr_y = gy1 + (10 if is_wide else 14)
    f_hdr = _load_font(hv_font, 20 if is_wide else 24)
    hdr_txt = "쿠팡 실측 시세 비교"
    hb = draw.textbbox((0, 0), hdr_txt, font=f_hdr)
    draw.text((gx1 + pad_x - hb[0], hdr_y - hb[1]), hdr_txt, font=f_hdr, fill=(30, 41, 59))

    badge_txt = "관측 최저가" if is_lowest else f"평균 -{drop_pct}%"
    f_bd = _load_font(hv_font, 18 if is_wide else 20)
    bw, _ = _text_size(draw, badge_txt, f_bd)
    bd_px = 12 if is_wide else 14
    _draw_pill(
        draw,
        gx2 - pad_x - (bw + bd_px * 2),
        hdr_y - 4,
        badge_txt,
        f_bd,
        bg=(255, 228, 230),
        fg=(190, 18, 60),
        pad_x=bd_px,
        pad_y=4 if is_wide else 6,
        radius=10,
        outline=(254, 205, 211),
        outline_width=2,
    )

    today_val_txt = f"{sale_p:,}원 (-{drop_pct}%)" if is_wide else f"{sale_p:,}원 (평균 -{drop_pct}%)"
    rows = [
        ("최고가", highest, f"{highest:,}원", (148, 163, 184), (100, 116, 139), False),
        ("평균가", mean_p, f"{mean_p:,}원", (96, 165, 250), (51, 65, 85), False),
        ("오늘가", sale_p, today_val_txt, (225, 29, 72), (190, 18, 60), True),
    ]
    f_lbl = _load_font(eb_font, 18 if is_wide else 21)
    f_lbl_b = _load_font(hv_font, 19 if is_wide else 22)
    f_val = _load_font(eb_font, 19 if is_wide else 22)
    f_val_b = _load_font(hv_font, 20 if is_wide else 23)

    max_lbl_w = max(_text_size(draw, r[0], f_lbl_b if r[5] else f_lbl)[0] for r in rows)
    max_val_w = max(_text_size(draw, r[2], f_val_b if r[5] else f_val)[0] for r in rows)

    track_x1 = gx1 + pad_x + max_lbl_w + 16
    track_x2 = gx2 - pad_x - max_val_w - 16
    track_w = max(120, track_x2 - track_x1)

    by1 = gy1 + (46 if is_wide else 66)
    by2 = gy2 - (10 if is_wide else 14)
    row_h = (by2 - by1) / 3.0
    bar_h = min(18 if is_wide else 22, max(12, int(row_h * 0.44)))

    for idx, (lbl, val, val_txt, bar_col, txt_col, is_bold) in enumerate(rows):
        cy = int(round(by1 + row_h * (idx + 0.5)))
        fl = f_lbl_b if is_bold else f_lbl
        fv = f_val_b if is_bold else f_val
        lb = draw.textbbox((0, 0), lbl, font=fl)
        draw.text((gx1 + pad_x - lb[0], cy - (lb[3] - lb[1]) // 2 - lb[1]), lbl, font=fl, fill=txt_col if is_bold else (71, 85, 105))

        ty1 = cy - bar_h // 2
        ty2 = ty1 + bar_h
        draw.rounded_rectangle([track_x1, ty1, track_x2, ty2], radius=bar_h // 2, fill=(226, 232, 240))
        fill_w = max(bar_h, int(round(track_w * max(0.0, min(1.0, float(val) / max_scale)))))
        draw.rounded_rectangle([track_x1, ty1, track_x1 + fill_w, ty2], radius=bar_h // 2, fill=bar_col)

        vb = draw.textbbox((0, 0), val_txt, font=fv)
        vw = vb[2] - vb[0]
        draw.text((gx2 - pad_x - vw - vb[0], cy - (vb[3] - vb[1]) // 2 - vb[1]), val_txt, font=fv, fill=txt_col)


def _draw_single_rich_card(
    canvas: Image.Image,
    deal: Dict[str, Any],
    prod_img: Image.Image,
    hv_font: Optional[str],
    eb_font: Optional[str],
    *,
    batch_mode: str = "",
) -> bytes:
    """1건 전용 가로형 리치 카드 (1560x1052 2배 -> 780x526): 상단 1줄 고지 + 하단 대형 채널 바"""
    W, H = 1560, 1052
    top_bar_h = 92
    footer_h = 132
    disc_r = int(deal.get("discount_rate", 0) or 0)
    orig_p = int(deal.get("orig_price", 0) or 0)
    sale_p = int(deal.get("sale_price", 0) or 0)
    save_p = max(0, orig_p - sale_p)
    is_high_disc_solo = batch_mode == "high_discount_solo" and has_verified_market_baseline(deal)
    is_high_it_solo = is_high_disc_solo and orig_p >= 200_000 and save_p >= 30_000
    theme = "vip" if is_high_it_solo else _deal_theme(deal)

    bg_canvas = (255, 241, 242) if theme == "half" else ((226, 232, 240) if theme == "vip" else (241, 245, 249))
    canvas = Image.new("RGB", (W, H), bg_canvas)

    if is_high_it_solo:
        grad_top, grad_bot = (10, 15, 28), (30, 41, 59)
        hdr_title = "초특가 단독 · 고가 시세 급락"
        hdr_badge_txt = f"{_format_save_kor(save_p)}↓"
        hb_bg, hb_fg, hb_bd = (245, 158, 11), (15, 23, 42), None
        card_bd, card_bd_w = (245, 158, 11), 6
    elif is_high_disc_solo:
        grad_top, grad_bot = (127, 29, 29), (190, 18, 60)
        comp_lbl = str(deal.get("comparison_label") or "")
        hdr_title = "초특가 단독 · 30일 시세 검증" if "30일" in comp_lbl else "초특가 단독 · 실측 시세 검증"
        hdr_badge_txt = f"{disc_r}%↓" if disc_r > 0 else "초특가"
        hb_bg, hb_fg, hb_bd = (15, 23, 42), (254, 240, 138), (254, 240, 138)
        card_bd, card_bd_w = ((225, 29, 72), 6) if theme == "half" else ((226, 232, 240), 3)
    elif theme == "half":
        grad_top, grad_bot = (127, 29, 29), (190, 18, 60)
        hdr_title = "70%+ 대폭 할인" if disc_r >= 70 else ("60%+ 반값 이상 할인" if disc_r >= 60 else "50%+ 반값 할인")
        hdr_badge_txt = f"{disc_r}%↓"
        hb_bg, hb_fg, hb_bd = (15, 23, 42), (254, 240, 138), (254, 240, 138)
        card_bd, card_bd_w = (225, 29, 72), 6
    elif theme == "vip":
        grad_top, grad_bot = (10, 15, 28), (30, 41, 59)
        hdr_title = "100만원대 프리미엄 할인" if orig_p >= 1_000_000 else "고가 프리미엄 할인"
        hdr_badge_txt = f"{_format_save_kor(save_p)}↓"
        hb_bg, hb_fg, hb_bd = (245, 158, 11), (15, 23, 42), None
        card_bd, card_bd_w = (245, 158, 11), 6
    else:
        grad_top, grad_bot = (11, 18, 33), (30, 41, 59)
        hdr_title = "쿠팡 실시간 핫딜"
        if disc_r > 0 and not (not has_verified_market_baseline(deal) and disc_r >= 50):
            hdr_badge_txt = f"{disc_r}%↓"
            hb_bg = (225, 29, 72)
        elif not has_verified_market_baseline(deal) and disc_r >= 50:
            hdr_badge_txt = "특가"
            hb_bg = (37, 99, 235)
        else:
            hdr_badge_txt = "핫딜"
            hb_bg = (225, 29, 72)
        hb_fg, hb_bd = (255, 255, 255), None
        card_bd, card_bd_w = (226, 232, 240), 3

    draw = ImageDraw.Draw(canvas)
    top_border = (225, 29, 72) if (theme == "half" or is_high_disc_solo) else (245, 158, 11)
    _draw_disclosure_top_bar(canvas, draw, W, top_bar_h, hv_font, start_sz=40, border_col=top_border)

    # Outer main card
    cx1, cy1, cx2, cy2 = 34, top_bar_h + 24, W - 34, H - footer_h - 24
    shadow_col = (244, 182, 194) if theme == "half" else ((180, 190, 206) if theme == "vip" else (216, 224, 236))
    draw.rounded_rectangle([cx1 + 4, cy1 + 8, cx2 + 4, cy2 + 8], radius=30, fill=shadow_col)
    draw.rounded_rectangle([cx1, cy1, cx2, cy2], radius=30, fill=(255, 255, 255), outline=card_bd, width=card_bd_w)

    # Left: large product photo + FOMO/VIP tier badge
    stage_x1, stage_y1 = cx1 + 28, cy1 + 28
    stage_x2, stage_y2 = cx1 + 560, cy2 - 28
    draw.rounded_rectangle([stage_x1, stage_y1, stage_x2, stage_y2], radius=22, fill=(255, 255, 255), outline=(241, 245, 249), width=3)

    t_lbl, t_bg, t_fg, t_bd = _deal_badge_style(deal)
    f_tag = _load_font(hv_font, 36)
    _draw_pill(draw, stage_x1 + 16, stage_y1 + 16, t_lbl, f_tag, bg=t_bg, fg=t_fg, pad_x=22, pad_y=11, radius=16, outline=t_bd, outline_width=2)

    _paste_fit_center(canvas, prod_img, (stage_x1 + 24, stage_y1 + 96, stage_x2 - 24, stage_y2 - 24))

    # Right: full rich info column
    rx1 = stage_x2 + 34
    rx2 = cx2 - 30
    rw = rx2 - rx1
    cur_y = cy1 + 32

    # 1) Delivery (only when verified) + Unit/Savings pills
    ship_label = resolve_shipping_label(deal)
    cond_tag = format_price_condition_tag(deal)
    unit_part = extract_unit_part(str(deal.get("clean_title") or ""), str(deal.get("unit_info") or ""),
                                  sale_price=sale_p, shipping_fee=int(deal.get("shipping_fee") or 0))
    if theme == "vip" and save_p >= 10000:
        extra_chip = f"{_format_save_kor(save_p)} 할인"
        ex_bg, ex_fg = (254, 243, 199), (146, 64, 14)
    elif theme == "half":
        extra_chip = unit_part or (f"{orig_p - sale_p:,}원 절약" if orig_p > sale_p >= 1000 else "고할인율")
        ex_bg, ex_fg = (255, 228, 230), (190, 18, 60)
    else:
        extra_chip = unit_part or (f"{orig_p - sale_p:,}원 절약" if orig_p > sale_p >= 1000 else "")
        ex_bg, ex_fg = (220, 252, 231), (4, 120, 87)

    if _draw_row_badges(draw, rx1, cur_y, rx2, ship_label, extra_chip, ex_bg, ex_fg, hv_font, base_sz=32, pad_x=22, pad_y=11, radius=14, cond_chip=cond_tag):
        cur_y += 82

    # 2) Full product title (up to 3 lines cleanly wrapped, zero harsh truncation)
    full_title = str(deal.get("clean_title") or "쿠팡 핫딜").strip()
    f_title = _load_font(hv_font, 46)
    t_lines = _wrap_title_lines(draw, full_title, f_title, rw, max_lines=3)
    for ln in t_lines:
        tb = draw.textbbox((0, 0), ln, font=f_title)
        draw.text((rx1 - tb[0], cur_y - tb[1]), ln, font=f_title, fill=(15, 23, 42))
        cur_y += 60

    # 3) Real 30-day mini price trend graph (>= 7 observed days), Lowchart price-range comparison bar fallback, or pill
    box_y1 = cy2 - 224
    chart_pts = _normalize_price_history_points(deal)
    range_summary = None if chart_pts else _normalize_price_range_summary(deal)
    chart_avail_h = (box_y1 - 14) - (cur_y + 12)
    raw_cl = str(deal.get("comparison_label") or "").strip()
    comp_label = "동종 평균단가" if raw_cl == "동종 평균단가" else resolve_verified_comparison_label(deal)
    if chart_pts and chart_avail_h >= 185:
        chart_h = min(248, chart_avail_h)
        chart_y1 = cur_y + 12 + (chart_avail_h - chart_h) // 2
        _draw_price_history_chart(
            canvas,
            draw,
            (rx1, chart_y1, rx2, chart_y1 + chart_h),
            chart_pts,
            sale_p,
            orig_p,
            comp_label,
            hv_font,
            eb_font,
            mode="single",
            is_30d_low=bool(deal.get("is_30d_low")),
            observed_days=int(deal.get("history_observed_days") or 0) or _deal_explicit_obs_days(deal),
        )
    elif range_summary and chart_avail_h >= 185:
        chart_h = min(248, chart_avail_h)
        chart_y1 = cur_y + 12 + (chart_avail_h - chart_h) // 2
        _draw_price_range_bar_chart(
            canvas,
            draw,
            (rx1, chart_y1, rx2, chart_y1 + chart_h),
            range_summary,
            sale_p,
            hv_font,
            eb_font,
            mode="single",
        )
    elif (chart_avail_h >= 165 and orig_p > sale_p > 0
          and has_verified_market_baseline(deal)):
        # 일자별 관측이 부족하면 확인된 두 금액의 비율만 비교한다.
        mid = cur_y + 12 + chart_avail_h // 2
        label_font = _load_font(eb_font, 31)
        bar_x = rx1 + 260
        bar_w = rx2 - bar_x - 215
        for label, amount, y, color in (
            (comp_label, orig_p, mid - 38, (100, 116, 139)),
            (cond_tag or "할인가", sale_p, mid + 38, (225, 29, 72)),
        ):
            draw.text((rx1, y), label, font=label_font, fill=color, anchor="lm")
            draw.rounded_rectangle((bar_x, y - 14, bar_x + bar_w, y + 14), 14, fill=(241, 245, 249))
            draw.rounded_rectangle((bar_x, y - 14, bar_x + max(1, round(bar_w * amount / orig_p)), y + 14),
                                   14, fill=color)
            draw.text((rx2, y), f"{amount:,}원", font=label_font, fill=color, anchor="rm")
    elif (cur_y + 72) <= box_y1:
        if theme == "half":
            f_react = _load_font(hv_font, 28)
            _draw_pill(draw, rx1, cur_y + 10, "조기 품절·가격 변동 가능", f_react, bg=(255, 241, 242), fg=(190, 18, 60), pad_x=18, pad_y=10, radius=12)
        elif theme == "vip":
            f_react = _load_font(hv_font, 28)
            vip_note = f"고가 상품 할인 · {ship_label}" if ship_label else "고가 상품 할인"
            _draw_pill(draw, rx1, cur_y + 10, vip_note, f_react, bg=(254, 249, 195), fg=(113, 63, 18), pad_x=18, pad_y=10, radius=12)

    # 4) Rich Price Story Box
    ship_fee_png = max(0, int(deal.get("shipping_fee", 0) or 0))
    eff_sale_png = sale_p + ship_fee_png if (sale_p >= 1000 and ship_fee_png > 0) else sale_p
    invalid_obs_no_list = bool(deal.get("_invalid_obs_label")) and int(deal.get("list_price") or 0) <= eff_sale_png
    if invalid_obs_no_list:
        _draw_price_box(
            draw, (rx1, box_y1, rx2, cy2 - 26), 0, eff_sale_png,
            0, hv_font, eb_font,
            orig_prefix="", theme=theme, evidence_note=str(deal.get("evidence_note") or ""),
            zero_rate_label="",
        )
    else:
        orig_prefix = f"{comp_label} " if comp_label else "표기정가 "
        hide_unverified_rate = (not has_verified_market_baseline(deal) and disc_r >= 50) or (ship_fee_png > 0 and orig_p <= eff_sale_png)
        _draw_price_box(
            draw, (rx1, box_y1, rx2, cy2 - 26), orig_p, eff_sale_png,
            0 if hide_unverified_rate else disc_r, hv_font, eb_font,
            orig_prefix=orig_prefix, theme=theme, evidence_note=str(deal.get("evidence_note") or ""),
            zero_rate_label="특가" if hide_unverified_rate else "",
        )

    _draw_bottom_channel_bar(
        canvas, draw, H - footer_h, W, footer_h, grad_top, grad_bot,
        hdr_title, hdr_badge_txt, hb_bg, hb_fg, hb_bd, hv_font,
        title_sz=56 if is_high_disc_solo else 58, addr_sz=38,
    )
    final = canvas.resize((780, 526), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    final.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _draw_grid_card_item(
    canvas: Image.Image,
    draw: ImageDraw.ImageDraw,
    cx1: int,
    cy1: int,
    cx2: int,
    cy2: int,
    idx_num: int,
    deal: Dict[str, Any],
    prod_img: Image.Image,
    hv_font: Optional[str],
    eb_font: Optional[str],
    rich_mode: bool = False,
) -> None:
    card_w = cx2 - cx1
    theme = _deal_theme(deal)
    card_bd = (225, 29, 72) if theme == "half" else ((245, 158, 11) if theme == "vip" else (226, 232, 240))
    card_bd_w = 6 if theme in ("half", "vip") else 3

    draw.rounded_rectangle([cx1 + 4, cy1 + 8, cx2 + 4, cy2 + 8], radius=28, fill=(216, 224, 236))
    draw.rounded_rectangle([cx1, cy1, cx2, cy2], radius=28, fill=(255, 255, 255), outline=card_bd, width=card_bd_w)

    f_num = _load_font(hv_font, 44)
    f_tag = _load_font(hv_font, 36)
    num_bg = (190, 18, 60) if theme == "half" else (15, 23, 42)
    num_fg = (254, 240, 138) if theme == "half" else ((253, 224, 71) if theme == "vip" else (255, 255, 255))
    _draw_pill(draw, cx1 + 20, cy1 + 18, f"{idx_num}", f_num, bg=num_bg, fg=num_fg, pad_x=22, pad_y=10, radius=16)

    disc_r = int(deal.get("discount_rate", 0) or 0)
    t_lbl, t_bg, t_fg, t_bd = _deal_badge_style(deal)
    ttw, _ = _text_size(draw, t_lbl, f_tag)
    _draw_pill(draw, cx2 - 20 - (ttw + 44), cy1 + 18, t_lbl, f_tag, bg=t_bg, fg=t_fg, pad_x=22, pad_y=10, radius=16, outline=t_bd, outline_width=2)

    box_h = 200
    box_x1, box_y1 = cx1 + 20, cy2 - 18 - box_h
    box_x2, box_y2 = cx2 - 20, cy2 - 18

    chip_y = box_y1 - 66
    title_font_sz = 40 if rich_mode else 38
    line_step = 48
    title_y = chip_y - (line_step * 2 + 12)

    orig_p = int(deal.get("orig_price", 0) or 0)
    sale_p = int(deal.get("sale_price", 0) or 0)
    raw_cl = str(deal.get("comparison_label") or "").strip()
    comp_label = "동종 평균단가" if raw_cl == "동종 평균단가" else resolve_verified_comparison_label(deal)

    py_top = cy1 + 98
    py_bot = title_y - 14
    chart_pts = _normalize_price_history_points(deal)
    range_summary = None if chart_pts else _normalize_price_range_summary(deal)
    if chart_pts:
        _paste_fit_center(canvas, prod_img, (cx1 + 24, py_top + 6, cx1 + 334, py_bot - 6))
        chart_h = min(320, py_bot - py_top - 24)
        chart_y1 = py_top + ((py_bot - py_top) - chart_h) // 2
        _draw_price_history_chart(
            canvas,
            draw,
            (cx1 + 348, chart_y1, cx2 - 22, chart_y1 + chart_h),
            chart_pts,
            sale_p,
            orig_p,
            comp_label,
            hv_font,
            eb_font,
            mode="grid",
            is_30d_low=bool(deal.get("is_30d_low")),
            observed_days=int(deal.get("history_observed_days") or 0) or _deal_explicit_obs_days(deal),
        )
    elif range_summary:
        _paste_fit_center(canvas, prod_img, (cx1 + 24, py_top + 6, cx1 + 334, py_bot - 6))
        chart_h = min(320, py_bot - py_top - 24)
        chart_y1 = py_top + ((py_bot - py_top) - chart_h) // 2
        _draw_price_range_bar_chart(
            canvas,
            draw,
            (cx1 + 348, chart_y1, cx2 - 22, chart_y1 + chart_h),
            range_summary,
            sale_p,
            hv_font,
            eb_font,
            mode="grid",
        )
    else:
        img_box = (cx1 + 36, py_top, cx2 - 36, py_bot)
        _paste_fit_center(canvas, prod_img, img_box)

    # Full 2-line wrapped title inside card
    full_title = str(deal.get("clean_title") or "").strip()
    avail_title_w = card_w - 44
    f_title = _load_font(hv_font, title_font_sz)
    t_lines = _wrap_title_lines(draw, full_title, f_title, avail_title_w, max_lines=2)
    cur_ty = title_y if len(t_lines) == 2 else title_y + 24
    for ln in t_lines:
        tb = draw.textbbox((0, 0), ln, font=f_title)
        draw.text((cx1 + 22 - tb[0], cur_ty - tb[1]), ln, font=f_title, fill=(15, 23, 42))
        cur_ty += line_step

    unit_part = extract_unit_part(full_title, str(deal.get("unit_info") or ""),
                                  sale_price=sale_p, shipping_fee=int(deal.get("shipping_fee") or 0))
    ship_label = resolve_shipping_label(deal)
    cond_tag = format_price_condition_tag(deal)

    if rich_mode:
        # 2건·하단 2열 모드: 근거가 확인된 배송 배지 + 조건 배지 + [단가/절약] 배지 노출
        extra_chip = unit_part or (f"{orig_p - sale_p:,}원 절약" if orig_p > sale_p >= 1000 else "")
        _draw_row_badges(draw, cx1 + 22, chip_y, cx2 - 22, ship_label, extra_chip, (220, 252, 231), (4, 120, 87), hv_font, base_sz=30, pad_x=18, pad_y=10, radius=12, cond_chip=cond_tag)
    else:
        chip_txt = build_card_chip(full_title, orig_p, sale_p, str(deal.get("unit_info") or ""),
                                   shipping_label=ship_label, shipping_fee=int(deal.get("shipping_fee") or 0))
        if cond_tag and cond_tag not in chip_txt:
            chip_txt = f"{cond_tag} · {chip_txt}" if chip_txt else cond_tag
        if chip_txt:
            f_chip = _fit_font(draw, chip_txt, hv_font, 34, avail_title_w - 40, min_size=22)
            has_paid_or_cond = bool(cond_tag) or any(k in chip_txt for k in _NON_FREE_SHIP_TOKENS)
            chip_bg = (254, 243, 199) if (theme == "vip" or (theme == "normal" and has_paid_or_cond)) else ((255, 228, 230) if theme == "half" else (220, 252, 231))
            chip_fg = (146, 64, 14) if (theme == "vip" or (theme == "normal" and has_paid_or_cond)) else ((190, 18, 60) if theme == "half" else (4, 120, 87))
            _draw_pill(draw, cx1 + 22, chip_y, chip_txt, f_chip, bg=chip_bg, fg=chip_fg, pad_x=20, pad_y=10, radius=12)

    raw_cl = str(deal.get("comparison_label") or "").strip()
    comp_label = "동종 평균단가" if raw_cl == "동종 평균단가" else resolve_verified_comparison_label(deal)
    ship_fee_png = max(0, int(deal.get("shipping_fee", 0) or 0))
    eff_sale_png = sale_p + ship_fee_png if (sale_p >= 1000 and ship_fee_png > 0) else sale_p
    invalid_obs_no_list = bool(deal.get("_invalid_obs_label")) and int(deal.get("list_price") or 0) <= eff_sale_png
    if invalid_obs_no_list:
        _draw_price_box(
            draw, (box_x1, box_y1, box_x2, box_y2), 0, eff_sale_png,
            0, hv_font, eb_font,
            orig_prefix="", theme=theme, evidence_note=str(deal.get("evidence_note") or ""),
            zero_rate_label="",
        )
    else:
        hide_unverified_rate = (not has_verified_market_baseline(deal) and disc_r >= 50) or (ship_fee_png > 0 and orig_p <= eff_sale_png)
        _draw_price_box(
            draw, (box_x1, box_y1, box_x2, box_y2), orig_p, eff_sale_png,
            0 if hide_unverified_rate else disc_r, hv_font, eb_font,
            orig_prefix=f"{comp_label} " if comp_label else "표기정가 ",
            theme=theme, evidence_note=str(deal.get("evidence_note") or ""),
            zero_rate_label="특가" if hide_unverified_rate else "",
        )


def _draw_wide_card_item(
    canvas: Image.Image,
    draw: ImageDraw.ImageDraw,
    cx1: int,
    cy1: int,
    cx2: int,
    cy2: int,
    idx_num: int,
    deal: Dict[str, Any],
    prod_img: Image.Image,
    hv_font: Optional[str],
    eb_font: Optional[str],
) -> None:
    """3건 1+2 벤토 레이아웃 상단 가로 와이드 카드"""
    theme = _deal_theme(deal)
    disc_r = int(deal.get("discount_rate", 0) or 0)
    orig_p = int(deal.get("orig_price", 0) or 0)
    sale_p = int(deal.get("sale_price", 0) or 0)
    save_p = max(0, orig_p - sale_p)

    card_bd = (225, 29, 72) if theme == "half" else ((245, 158, 11) if theme == "vip" else (226, 232, 240))
    card_bd_w = 6 if theme in ("half", "vip") else 3

    draw.rounded_rectangle([cx1 + 4, cy1 + 8, cx2 + 4, cy2 + 8], radius=28, fill=(216, 224, 236))
    draw.rounded_rectangle([cx1, cy1, cx2, cy2], radius=28, fill=(255, 255, 255), outline=card_bd, width=card_bd_w)

    # Left: photo stage + index pill
    stage_x1, stage_y1 = cx1 + 22, cy1 + 20
    stage_x2, stage_y2 = cx1 + 540, cy2 - 20
    draw.rounded_rectangle([stage_x1, stage_y1, stage_x2, stage_y2], radius=20, fill=(255, 255, 255), outline=(241, 245, 249), width=3)

    f_num = _load_font(hv_font, 42)
    num_bg = (190, 18, 60) if theme == "half" else (15, 23, 42)
    num_fg = (254, 240, 138) if theme == "half" else ((253, 224, 71) if theme == "vip" else (255, 255, 255))
    _draw_pill(draw, stage_x1 + 14, stage_y1 + 14, f"{idx_num}", f_num, bg=num_bg, fg=num_fg, pad_x=22, pad_y=10, radius=16)

    _paste_fit_center(canvas, prod_img, (stage_x1 + 22, stage_y1 + 88, stage_x2 - 22, stage_y2 - 20))

    # Right column
    rx1 = stage_x2 + 30
    rx2 = cx2 - 26
    rw = rx2 - rx1

    # Top row: left delivery/extra pills + right tier badge
    t_lbl, t_bg, t_fg, t_bd = _deal_badge_style(deal)
    f_tag = _load_font(hv_font, 34)
    badge_w = _text_size(draw, t_lbl, f_tag)[0] + 40
    badge_x = rx2 - badge_w
    _draw_pill(draw, badge_x, cy1 + 24, t_lbl, f_tag, bg=t_bg, fg=t_fg, pad_x=20, pad_y=10, radius=16, outline=t_bd, outline_width=2)

    ship_label = resolve_shipping_label(deal)
    cond_tag = format_price_condition_tag(deal)
    full_title = str(deal.get("clean_title") or "").strip()
    unit_part = extract_unit_part(full_title, str(deal.get("unit_info") or ""),
                                  sale_price=sale_p, shipping_fee=int(deal.get("shipping_fee") or 0))
    if theme == "vip" and save_p >= 10000:
        extra_chip = f"{_format_save_kor(save_p)} 할인"
        ex_bg, ex_fg = (254, 243, 199), (146, 64, 14)
    elif theme == "half":
        extra_chip = unit_part or (f"{orig_p - sale_p:,}원 절약" if orig_p > sale_p >= 1000 else "고할인율")
        ex_bg, ex_fg = (255, 228, 230), (190, 18, 60)
    else:
        extra_chip = unit_part or (f"{orig_p - sale_p:,}원 절약" if orig_p > sale_p >= 1000 else "")
        ex_bg, ex_fg = (220, 252, 231), (4, 120, 87)

    _draw_row_badges(draw, rx1, cy1 + 26, badge_x - 16, ship_label, extra_chip, ex_bg, ex_fg, hv_font, base_sz=30, pad_x=18, pad_y=10, radius=12, cond_chip=cond_tag)

    # Wrapped 2-line title
    cur_y = cy1 + 98
    f_title = _load_font(hv_font, 44)
    t_lines = _wrap_title_lines(draw, full_title, f_title, rw, max_lines=2)
    for ln in t_lines:
        tb = draw.textbbox((0, 0), ln, font=f_title)
        draw.text((rx1 - tb[0], cur_y - tb[1]), ln, font=f_title, fill=(15, 23, 42))
        cur_y += 54

    # Bottom price box
    box_h = 204
    box_y1 = cy2 - 22 - box_h
    box_y2 = cy2 - 22

    raw_cl = str(deal.get("comparison_label") or "").strip()
    comp_label = "동종 평균단가" if raw_cl == "동종 평균단가" else resolve_verified_comparison_label(deal)
    chart_pts = _normalize_price_history_points(deal)
    range_summary = None if chart_pts else _normalize_price_range_summary(deal)
    avail_h = (box_y1 - 10) - (cur_y + 4)
    if chart_pts and avail_h >= 135:
        chart_h = min(190, avail_h)
        chart_y1 = cur_y + 4 + (avail_h - chart_h) // 2
        _draw_price_history_chart(
            canvas,
            draw,
            (rx1, chart_y1, rx2, chart_y1 + chart_h),
            chart_pts,
            sale_p,
            orig_p,
            comp_label,
            hv_font,
            eb_font,
            mode="wide",
            is_30d_low=bool(deal.get("is_30d_low")),
            observed_days=int(deal.get("history_observed_days") or 0) or _deal_explicit_obs_days(deal),
        )
    elif range_summary and avail_h >= 135:
        chart_h = min(190, avail_h)
        chart_y1 = cur_y + 4 + (avail_h - chart_h) // 2
        _draw_price_range_bar_chart(
            canvas,
            draw,
            (rx1, chart_y1, rx2, chart_y1 + chart_h),
            range_summary,
            sale_p,
            hv_font,
            eb_font,
            mode="wide",
        )

    ship_fee_png = max(0, int(deal.get("shipping_fee", 0) or 0))
    eff_sale_png = sale_p + ship_fee_png if (sale_p >= 1000 and ship_fee_png > 0) else sale_p
    invalid_obs_no_list = bool(deal.get("_invalid_obs_label")) and int(deal.get("list_price") or 0) <= eff_sale_png
    if invalid_obs_no_list:
        _draw_price_box(
            draw, (rx1, box_y1, rx2, box_y2), 0, eff_sale_png,
            0, hv_font, eb_font,
            orig_prefix="", theme=theme, evidence_note=str(deal.get("evidence_note") or ""),
            zero_rate_label="",
        )
    else:
        orig_prefix = f"{comp_label} " if comp_label else "표기정가 "
        hide_unverified_rate = (not has_verified_market_baseline(deal) and disc_r >= 50) or (ship_fee_png > 0 and orig_p <= eff_sale_png)
        _draw_price_box(
            draw, (rx1, box_y1, rx2, box_y2), orig_p, eff_sale_png,
            0 if hide_unverified_rate else disc_r, hv_font, eb_font,
            orig_prefix=orig_prefix, theme=theme, evidence_note=str(deal.get("evidence_note") or ""),
            zero_rate_label="특가" if hide_unverified_rate else "",
        )


def render_hotdeal_flyer(deals: List[Dict[str, Any]], coupang_api: Any = None, *, batch_mode: str = "") -> bytes:
    """1~4건 커뮤니티 핫딜 목록을 빅타이포 전단지 PNG 바이트로 렌더링 (세로 슬림 비율 + 3건 1+2 벤토 레이아웃)"""
    batch = [_display_deal(d) for d in deals[:4]]
    if not batch:
        raise ValueError("deals must not be empty")

    hv_font, eb_font = resolve_fonts()
    n = len(batch)

    prod_imgs = [
        resolve_clean_product_image(
            coupang_api,
            str(d.get("product_id") or ""),
            str(d.get("clean_title") or ""),
            int(d.get("sale_price", 0) or 0),
            d.get("img_url"),
            hv_font=hv_font,
        )
        for d in batch
    ]

    if n == 1:
        canvas = Image.new("RGB", (1560, 980), (241, 245, 249))
        return _draw_single_rich_card(canvas, batch[0], prod_imgs[0], hv_font, eb_font, batch_mode=batch_mode)

    has_half = any(is_half_off_mega(d) for d in batch)
    has_vip = any(is_high_ticket_mega(d) for d in batch)
    is_goldbox_batch = (batch_mode == "goldbox_daily") or (
        bool(batch) and all(str(d.get("source") or "").strip().lower() in ("goldbox_auto", "goldbox") for d in batch)
    )
    max_rate = max(
        (int(d.get("discount_rate", 0) or 0) for d in batch if has_verified_market_baseline(d)),
        default=0,
    )

    if is_goldbox_batch and n >= 2:
        gb_title = "반값 이상 포함 · 오늘의 골드박스" if has_half else "쿠팡 오늘의 골드박스"
        if n >= 4:
            W, H = 1800, 2052
            out_size = (900, 1026)
        elif n == 3:
            W, H = 1800, 1772
            out_size = (900, 886)
        else:
            W, H = 1800, 1152
            out_size = (900, 576)
        hdr_title = gb_title
    elif n >= 4:
        W, H = 1800, 2052
        out_size = (900, 1026)
        hdr_title = "70%+ 대폭 할인 포함 · 쿠팡 핫딜" if max_rate >= 70 else ("반값 이상 포함 · 쿠팡 핫딜" if has_half else ("고가 할인 포함 · 쿠팡 핫딜" if has_vip else "쿠팡 실시간 핫딜"))
    elif n == 3:
        W, H = 1800, 1772
        out_size = (900, 886)
        hdr_title = "70%+ 대폭 할인 포함 · 쿠팡 핫딜" if max_rate >= 70 else ("반값 이상 포함 · 쿠팡 핫딜" if has_half else ("고가 할인 포함 · 쿠팡 핫딜" if has_vip else "쿠팡 실시간 핫딜"))
    else:
        W, H = 1800, 1152
        out_size = (900, 576)
        hdr_title = "70%+ 대폭 할인 포함 · 쿠팡 핫딜" if max_rate >= 70 else ("반값 이상 포함 · 쿠팡 핫딜" if has_half else ("고가 할인 포함 · 추천 핫딜" if has_vip else "쿠팡 추천 핫딜"))

    top_bar_h = 92
    footer_h = 132
    canvas = Image.new("RGB", (W, H), (241, 245, 249))
    draw = ImageDraw.Draw(canvas)
    _draw_disclosure_top_bar(
        canvas, draw, W, top_bar_h, hv_font, start_sz=44,
        border_col=(225, 29, 72) if has_half else (245, 158, 11),
    )

    if has_half:
        grad_top, grad_bot = (127, 29, 29), (190, 18, 60)
    else:
        grad_top, grad_bot = (11, 18, 33), (30, 41, 59)

    if max_rate > 0:
        badge_txt = f"최대 {max_rate}%↓"
        b_bg, b_fg = ((15, 23, 42), (254, 240, 138)) if has_half else ((225, 29, 72), (255, 255, 255))
    elif is_goldbox_batch:
        badge_txt = "오늘 마감"
        b_bg, b_fg = (217, 119, 6), (255, 255, 255)
    else:
        badge_txt = "실시간 핫딜"
        b_bg, b_fg = (225, 29, 72), (255, 255, 255)
    b_bd = (254, 240, 138) if (has_half and max_rate > 0) else None

    margin_x = 34
    margin_top = top_bar_h + 26
    margin_bot = footer_h + 26
    gap = 30

    if n == 3:
        top_h = 600
        _draw_wide_card_item(
            canvas, draw, margin_x, margin_top, W - margin_x, margin_top + top_h,
            1, batch[0], prod_imgs[0], hv_font, eb_font,
        )
        bot_y1 = margin_top + top_h + gap
        bot_y2 = H - margin_bot
        card_w = (W - margin_x * 2 - gap) // 2
        for col_idx, deal_idx in enumerate((1, 2)):
            cx1 = margin_x + col_idx * (card_w + gap)
            _draw_grid_card_item(
                canvas, draw, cx1, bot_y1, cx1 + card_w, bot_y2,
                deal_idx + 1, batch[deal_idx], prod_imgs[deal_idx],
                hv_font, eb_font, rich_mode=True,
            )
    else:
        cols = 2
        rows = 2 if n >= 4 else 1
        card_w = (W - margin_x * 2 - gap * (cols - 1)) // cols
        card_h = (H - margin_top - margin_bot - gap * (rows - 1)) // rows
        for idx in range(min(n, cols * rows)):
            row, col = divmod(idx, cols)
            cx1 = margin_x + col * (card_w + gap)
            cy1 = margin_top + row * (card_h + gap)
            _draw_grid_card_item(
                canvas, draw, cx1, cy1, cx1 + card_w, cy1 + card_h,
                idx + 1, batch[idx], prod_imgs[idx],
                hv_font, eb_font, rich_mode=(n == 2),
            )

    _draw_bottom_channel_bar(
        canvas, draw, H - footer_h, W, footer_h, grad_top, grad_bot,
        hdr_title, badge_txt, b_bg, b_fg, b_bd, hv_font,
        title_sz=60, addr_sz=40,
    )
    final = canvas.resize(out_size, Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    final.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def build_breaking_reason_text(
    d: Dict[str, Any],
    *,
    min_votes: int = 20,
    min_comments: int = 30,
    high_ticket_orig: int = 300_000,
    high_ticket_save: int = 100_000,
    high_ticket_min_disc: int = 20,
    high_ticket_low_min_disc: int = 15,
    relaxed_vip_solo: bool = True,
) -> str:
    """대란 속보 단독 송출 근거 문자열을 생성하며, 커뮤니티 실반응 폭발 근거가 없으면 빈 문자열을 반환한다."""
    src = str(d.get("source") or "").strip().lower()
    if src in ("lowchart", "dealbago", "direct_tracker", "goldbox", "goldbox_auto", "rank_surge", "unit_anomaly"):
        return ""

    votes = int(d.get("votes", 0) or 0)
    comments = int(d.get("comments", 0) or 0)
    downvotes = int(d.get("downvotes", 0) or 0)
    orig_p = int(d.get("orig_price", 0) or 0)
    sale_p = int(d.get("sale_price", 0) or 0)
    disc_r = int(d.get("discount_rate", 0) or 0)
    save_amt = max(0, orig_p - sale_p)
    comp_lbl = str(d.get("comparison_label") or "").strip()
    track = str(d.get("track") or "").strip()
    is_30d_low = bool(d.get("is_30d_low"))

    trap_hits = int(d.get("trap_hits", 0) or 0)
    cross_cnt = int(d.get("cross_source_count", 0) or 0)
    comb_votes = int(d.get("combined_votes", 0) or 0)
    comb_comments = int(d.get("combined_comments", comments) or 0)
    comb_downvotes = int(d.get("combined_downvotes", downvotes) or 0)
    is_surge = bool(d.get("is_fast_surge"))

    if trap_hits >= 1 or downvotes >= 3 or (downvotes > 0 and votes < downvotes * 4):
        return ""

    parts: List[str] = []
    is_comm_explosion = (
        (votes >= min_votes and comments >= 10)
        or (votes >= 15 and comments >= min_comments)
        or (votes >= max(30, min_votes + 10))
    )
    if is_comm_explosion:
        stat_bits: List[str] = []
        if votes > 0:
            stat_bits.append(f"추천 {votes}")
        if comments > 0:
            stat_bits.append(f"댓글 {comments}")
        stat_str = " · ".join(stat_bits)
        parts.append(f"커뮤니티 반응 폭발 ({stat_str})" if stat_str else "커뮤니티 반응 폭발")
        if cross_cnt >= 2:
            parts.append(f"커뮤니티 {cross_cnt}곳 동시 화제")
    elif (
        cross_cnt >= 2
        and comb_downvotes < 3
        and (
            (comb_votes >= 20 and comb_comments >= 15)
            or (cross_cnt >= 3 and comb_votes >= 15 and comb_comments >= 10)
        )
    ):
        parts.append(f"커뮤니티 {cross_cnt}곳 동시 화제 (합산 추천 {comb_votes} · 댓글 {comb_comments})")
    elif is_surge and votes >= 15 and comments >= 12 and downvotes < 2:
        parts.append(f"단시간 반응 급폭발 (추천 {votes} · 댓글 {comments})")

    if not parts:
        return ""

    has_verified_price_history = bool(comp_lbl) or track == "B1" or is_30d_low
    if relaxed_vip_solo:
        is_verified_high_plunge = (
            has_verified_price_history
            and orig_p >= high_ticket_orig
            and save_amt >= high_ticket_save
            and (disc_r >= high_ticket_min_disc or (is_30d_low and disc_r >= high_ticket_low_min_disc))
        )
    else:
        is_verified_high_plunge = (
            has_verified_price_history
            and orig_p > sale_p >= 1000
            and (orig_p >= 1_000_000 or sale_p >= 1_000_000)
            and disc_r >= 20
        )

    if is_verified_high_plunge:
        obs_d_brk = _deal_explicit_obs_days(d)
        lbl = resolve_verified_comparison_label(d) or (
            format_observed_median_label(obs_d_brk) if (track == "B1" and obs_d_brk >= OBSERVED_MEDIAN_MIN_DAYS) else ""
        )
        if lbl:
            prefix = lbl if (lbl.startswith("최근") or lbl == "관측 평균") else f"최근 {lbl}"
            save_kor = f"{save_amt // 10_000}만원" if save_amt >= 10_000 else f"{save_amt:,}원"
            parts.append(f"{prefix}({orig_p:,}원) 대비 {save_kor} 급락")
        if is_30d_low:
            low_txt = _verified_low_badge_text(d)
            if low_txt:
                parts.append(low_txt)
    elif is_comm_explosion and is_30d_low:
        low_txt = _verified_low_badge_text(d)
        if low_txt:
            parts.append(low_txt)

    return " · ".join(parts)


def build_high_discount_solo_reason(d: Dict[str, Any]) -> str:
    """실측 시세 검증 고할인율 단독 발송(⚡ 초특가 단독) 근거 문자열 생성."""
    orig_p = int(d.get("orig_price", 0) or 0)
    sale_p = int(d.get("sale_price", 0) or 0)
    disc_r = int(d.get("discount_rate", 0) or 0)
    comp_lbl = resolve_verified_comparison_label(d)
    if orig_p <= sale_p or sale_p < 1000 or not comp_lbl or "동종" in comp_lbl:
        return ""
    save_amt = orig_p - sale_p
    low_suffix = (_verified_low_badge_text(d) if d.get("is_30d_low") else "") or "최근 최저가 수준"
    if orig_p >= 200_000 and disc_r >= 20 and save_amt >= 30_000:
        return f"{comp_lbl}({orig_p:,}원) 대비 {_format_save_kor(save_amt)}↓ ({disc_r}%↓) · {low_suffix}"
    if disc_r >= 40 and save_amt >= 3_000:
        return f"{comp_lbl}({orig_p:,}원) 대비 {disc_r}%↓ · {low_suffix}"
    return ""


def _build_community_line(d: Dict[str, Any], quote_cap: int = 38, batch_mode: str = "") -> str:
    """일반 전단지는 출처/커뮤니티 통계를 노출하지 않고, top_clicks·breaking_solo·high_discount_solo일 때만 근거를 표기한다."""
    if batch_mode == "top_clicks":
        clicks_n = int(d.get("clicks", 0) or 0)
        return f"👆 오늘 {clicks_n:,}회 클릭" if clicks_n > 0 else ""
    if batch_mode == "breaking_solo":
        reason = str(d.get("breaking_reason") or "").strip() or build_breaking_reason_text(d)
        if reason:
            orig_p = int(d.get("orig_price", 0) or 0)
            sale_p = int(d.get("sale_price", 0) or 0)
            if orig_p > sale_p >= 1000 and "원" not in reason:
                reason = re.sub(
                    r"(3주\s*평균|30일\s*평균|30일\s*중앙값|(?:최근\s*\d+일|30일)\s*관측\s*중앙값)(?!\s*\(?\d)",
                    rf"\1({orig_p:,}원)",
                    reason,
                    count=1,
                )
            return f"📌 <b>속보 근거</b>: {html.escape(reason, quote=False)}"
    if batch_mode == "high_discount_solo":
        reason = str(d.get("high_discount_reason") or "").strip() or build_high_discount_solo_reason(d)
        if reason:
            return f"📌 <b>특가 근거</b>: {html.escape(reason, quote=False)}"
    return ""


def _effective_header_basis(deal: Dict[str, Any]) -> str:
    """본문에서도 실제 관측 기준이 표시될 수 있을 때만 헤더용 기준 라벨을 반환한다."""
    resolved = resolve_verified_comparison_label(deal)
    if not resolved:
        return ""
    sale_p = int(deal.get("sale_price", 0) or 0)
    ship_fee = max(0, int(deal.get("shipping_fee", 0) or 0))
    eff_p = sale_p + ship_fee if (sale_p >= 1000 and ship_fee > 0) else sale_p
    orig_p = int(deal.get("orig_price", 0) or 0)
    list_p = int(deal.get("list_price") or 0)
    disc_r = int(deal.get("discount_rate", 0) or 0)
    if (list_p > eff_p and list_p == orig_p) or orig_p <= eff_p or disc_r < 3:
        return ""
    return resolved


def _caption_visible_len(html_text: str) -> int:
    return len(html.unescape(re.sub(r"<[^>]+>", "", html_text or "")))


def _lead_snippet(deal: Dict[str, Any], max_len: int = 14) -> Tuple[str, str, int]:
    clean_t = str(deal.get("clean_title") or "쿠팡 핫딜").strip()
    short_t = html.escape(quality.headline(clean_t) if deal.get("guide_v2") else shorten_card_title(clean_t, max_len), quote=False)
    sale_p = int(deal.get("sale_price", 0) or 0)
    ship_fee = max(0, int(deal.get("shipping_fee", 0) or 0))
    disc_r = int(deal.get("discount_rate", 0) or 0)
    if sale_p >= 1000 and ship_fee > 0:
        price_s = f"총 {sale_p + ship_fee:,}원"
    else:
        price_s = f"{sale_p:,}원" if sale_p >= 1000 else ""
    return short_t, price_s, disc_r if _effective_header_basis(deal) else 0


def _build_caption_with_limit(
    batch: List[Dict[str, Any]],
    max_title_len: int,
    max_quote_len: int = 38,
    batch_mode: str = "",
    include_title_links: bool = True,
    overflow_count: int = 0,
) -> str:
    n = len(batch)
    has_half = any(is_half_off_mega(d) for d in batch)
    has_vip = any(is_high_ticket_mega(d) for d in batch)

    def _basis_str(deal: Dict[str, Any]) -> str:
        eff_b = _effective_header_basis(deal)
        return html.escape(eff_b, quote=False) if eff_b else ""

    def _basis_rate_paren(deal: Dict[str, Any], rate: int) -> str:
        b = _basis_str(deal)
        return f" ({b} 대비 {rate}%↓)" if (rate > 0 and b) else ""

    if batch_mode == "top_clicks":
        header = f"🏆 <b>[오늘 가장 많이 클릭한 쿠팡 핫딜 TOP {n}]</b>"
    elif batch_mode == "evening_best":
        header = f"🌙 <b>[로켓배송 마감 전 · 오늘의 베스트 핫딜 TOP {n}]</b>"
    elif batch_mode == "food_digest":
        header = f"🍽️ <b>[식료품 핫딜 {n}건 모아보기]</b>"
    elif batch_mode == "goldbox_daily":
        if n == 1:
            d0 = batch[0]
            lead_t, lead_p, disc0 = _lead_snippet(d0, max_len=14)
            b0 = _basis_str(d0)
            price_part = f" · {lead_p}" if lead_p else ""
            if b0 and disc0 > 0:
                header = f"🌟 <b>[오늘의 골드박스 · {b0}보다 {disc0}% 저렴] {lead_t}{price_part} (오늘 마감)</b>"
            else:
                header = f"🌟 <b>[오늘의 골드박스] {lead_t}{price_part} (오늘 마감)</b>"
        else:
            lead = max(
                batch,
                key=lambda d: (
                    int(d.get("discount_rate", 0) or 0) if has_verified_market_baseline(d) else 0,
                    -int(d.get("sale_price", 0) or 9_999_999),
                ),
            )
            lead_t, lead_p, lead_r = _lead_snippet(lead, max_len=14)
            rate_str = _basis_rate_paren(lead, lead_r)
            header = f"🌟 <b>[오늘의 골드박스] {lead_t} {lead_p}{rate_str} 외 {n - 1}건 (오늘 마감)</b>"
    elif (m_slot := re.fullmatch(r"slot_([123])_(food|living)", str(batch_mode or ""))):
        slot_num, slot_cat = m_slot.group(1), m_slot.group(2)
        slot_emo, slot_txt = {
            "1": ("🌅", "1차 아침"),
            "2": ("☀️", "2차 점심"),
            "3": ("🌙", "3차 저녁"),
        }[slot_num]
        cat_txt = "식품 핫딜" if slot_cat == "food" else "생활·잡화 핫딜"
        if n == 1:
            d0 = batch[0]
            lead_t, lead_p, disc0 = _lead_snippet(d0, max_len=14)
            rate_part = _basis_rate_paren(d0, disc0)
            price_part = f" · {lead_p}" if lead_p else ""
            header = f"{slot_emo} <b>[{slot_txt} · {cat_txt}] {lead_t}{price_part}{rate_part}</b>"
        else:
            lead = max(
                batch,
                key=lambda d: (int(d.get("discount_rate", 0) or 0), -int(d.get("sale_price", 0) or 9_999_999)),
            )
            lead_t, lead_p, lead_r = _lead_snippet(lead, max_len=14)
            rate_str = _basis_rate_paren(lead, lead_r)
            header = f"{slot_emo} <b>[{slot_txt} · {cat_txt}] {lead_t} {lead_p}{rate_str} 외 {n - 1}건</b>"
    elif batch_mode == "it_solo" and n == 1:
        d0 = batch[0]
        lead_t, lead_p, disc0 = _lead_snippet(d0, max_len=14)
        save0 = max(0, int(d0.get("orig_price", 0) or 0) - int(d0.get("sale_price", 0) or 0))
        b0 = _basis_str(d0)
        price_part = f" · {lead_p}" if lead_p else ""
        rate_part = _basis_rate_paren(d0, disc0)
        if b0 and disc0 > 0:
            header = f"💻 <b>[IT · {b0}보다 {disc0}% 저렴] {lead_t}{price_part}</b>"
        elif save0 >= 10_000:
            header = f"💻 <b>[IT · {_format_save_kor(save0)}↓] {lead_t}{price_part}{rate_part}</b>"
        elif b0 and disc0 > 0:
            header = f"💻 <b>[IT · {b0} 대비 {disc0}%↓] {lead_t}{price_part}</b>"
        else:
            header = f"💻 <b>[IT] {lead_t}{price_part}</b>"
    elif batch_mode == "breaking_solo" and n == 1:
        d0 = batch[0]
        lead_t, lead_p, disc0 = _lead_snippet(d0, max_len=14)
        orig0 = int(d0.get("orig_price", 0) or 0)
        sale0 = int(d0.get("sale_price", 0) or 0)
        save0 = max(0, orig0 - sale0)
        b0 = _basis_str(d0)
        unit0 = format_intuitive_unit_label(
            str(d0.get("clean_title") or ""),
            sale0,
            unit_info=str(d0.get("unit_info") or ""),
            shipping_fee=int(d0.get("shipping_fee", 0) or 0),
        )
        unit_html = html.escape(unit0, quote=False) if unit0 else ""
        price_part = f" · {lead_p}" if lead_p else ""
        rate_part = _basis_rate_paren(d0, disc0)
        val_part = f" · {unit_html}" if unit_html else price_part
        if orig0 >= 300_000 and save0 >= 50_000:
            header = f"🚨 <b>[대란 속보 · {_format_save_kor(save0)}↓] {lead_t}{price_part}{rate_part}</b>"
        elif b0 and disc0 > 0:
            header = f"🚨 <b>[대란 속보 · {b0} 대비 {disc0}%↓] {lead_t}{val_part}</b>"
        else:
            header = f"🚨 <b>[대란 속보] {lead_t}{val_part}</b>"
    elif batch_mode == "high_discount_solo" and n == 1:
        d0 = batch[0]
        lead_t, lead_p, disc0 = _lead_snippet(d0, max_len=16)
        orig0 = int(d0.get("orig_price", 0) or 0)
        sale0 = int(d0.get("sale_price", 0) or 0)
        save0 = max(0, orig0 - sale0)
        b0 = _basis_str(d0)
        price_part = f" · {lead_p}" if lead_p else ""
        rate_part = _basis_rate_paren(d0, disc0)
        if orig0 >= 200_000 and save0 >= 30_000:
            header = f"⚡ <b>[초특가 단독 · {_format_save_kor(save0)}↓] {lead_t}{price_part}{rate_part}</b>"
        elif b0 and disc0 > 0:
            header = f"⚡ <b>[초특가 단독 · {b0} 대비 {disc0}%↓] {lead_t}{price_part}</b>"
        else:
            header = f"⚡ <b>[초특가 단독] {lead_t}{price_part}</b>"
    elif n == 1:
        d0 = batch[0]
        lead_t, lead_p, disc0 = _lead_snippet(d0, max_len=14)
        save0 = max(0, int(d0.get("orig_price", 0) or 0) - int(d0.get("sale_price", 0) or 0))
        b0 = _basis_str(d0)
        tail = f" {lead_t} {lead_p}".rstrip()
        if d0.get("source") in ("lowchart", "dealbago", "jirum", "goldbox_auto", "rank_surge", "unit_anomaly") and disc0 > 0 and b0:
            header = f"📉 <b>[{b0}보다 {disc0}% 저렴]{tail}</b>"
        elif str(d0.get("source") or "").strip().lower() == "goldbox_auto" and disc0 <= 0:
            lead_p_part = f" · {lead_p}" if lead_p else ""
            header = f"🌟 <b>[오늘의 골드박스] {lead_t}{lead_p_part}</b>"
        elif is_half_off_mega(d0) and disc0 >= 70:
            header = f"🚨 <b>[{b0}보다 {disc0}% 저렴 · 대폭 할인]{tail}</b>"
        elif is_half_off_mega(d0) and disc0 >= 60:
            header = f"🚨 <b>[{b0}보다 {disc0}% 저렴 · 반값 이상]{tail}</b>"
        elif is_half_off_mega(d0):
            header = f"🚨 <b>[{b0}보다 {disc0}% 저렴 · 반값]{tail}</b>"
        elif is_high_ticket_mega(d0):
            header = f"💎 <b>[고가 할인 · {_format_save_kor(save0)}↓]{tail}</b>"
        elif is_low_price_solo_bait(d0) and has_verified_market_baseline(d0):
            header = f"🪙 <b>[{b0}보다 {disc0}% 저렴]{tail}</b>"
        elif str(d0.get("source") or "").strip().lower() == "direct_tracker" and disc0 > 0 and b0:
            header = f"📉 <b>[{b0} 대비 {disc0}%↓]{tail}</b>"
        else:
            sale0 = int(d0.get("sale_price", 0) or 0)
            cat0 = str(d0.get("category") or "").strip().lower()
            votes0 = int(d0.get("votes", 0) or 0)
            comments0 = int(d0.get("comments", 0) or 0)
            has_base0 = has_verified_market_baseline(d0)
            unit0 = format_intuitive_unit_label(
                str(d0.get("clean_title") or ""),
                sale0,
                unit_info=str(d0.get("unit_info") or ""),
                shipping_fee=int(d0.get("shipping_fee", 0) or 0),
            )
            rate_part = _basis_rate_paren(d0, disc0)
            price_part = f" · {lead_p}" if lead_p else ""
            if has_base0 and 40 <= disc0 < 50:
                if unit0:
                    header = f"🔥 <b>[거의 반값 · {b0} 대비 {disc0}%↓] {lead_t} · {html.escape(unit0, quote=False)}</b>"
                else:
                    header = f"🔥 <b>[거의 반값 · {b0} 대비 {disc0}%↓] {lead_t}{price_part}</b>"
            elif cat0 == "it" and has_base0 and disc0 >= 10:
                if save0 >= 10_000:
                    header = f"💻 <b>[IT · {_format_save_kor(save0)}↓] {lead_t}{price_part}{rate_part}</b>"
                else:
                    header = f"💻 <b>[IT · {b0} 대비 {disc0}%↓] {lead_t}{price_part}</b>"
            elif 1000 <= sale0 < 5000:
                k_tag = f"{sale0 // 1000}천원대 줍줍"
                header = f"🪙 <b>[{k_tag}] {lead_t}{price_part}{rate_part}</b>"
            elif votes0 >= 8 or comments0 >= 15:
                header = f"🔥 <b>[지금 인기] {lead_t}{price_part}{rate_part}</b>"
            elif unit0:
                header = f"🔥 <b>{lead_t} · {html.escape(unit0, quote=False)}{rate_part}</b>"
            elif has_base0 and save0 >= 5_000:
                header = f"🔥 <b>{lead_t}{price_part} ({_format_save_kor(save0)}↓)</b>"
            else:
                header = f"🔥 <b>{lead_t}{price_part}{rate_part}</b>"
    else:
        lead = max(
            batch,
            key=lambda d: (
                int(d.get("discount_rate", 0) or 0) if has_verified_market_baseline(d) else 0,
                -int(d.get("sale_price", 0) or 9_999_999),
            ),
        )
        lead_t, lead_p, lead_r = _lead_snippet(lead, max_len=14)
        lead_has_base = has_verified_market_baseline(lead)
        lead_b = _basis_str(lead)
        rate_str = _basis_rate_paren(lead, lead_r)
        if all(str(d.get("source") or "").strip().lower() == "direct_tracker" for d in batch) and lead_r > 0 and lead_b:
            header = f"📉 <b>[{lead_b} 대비 {lead_r}%↓] {lead_t} {lead_p} 외 {n - 1}건</b>"
        elif not has_half and not has_vip and lead_has_base and 40 <= lead_r < 50:
            header = f"🔥 <b>[{lead_b}보다 {lead_r}% 저렴] {lead_t} {lead_p} 외 {n - 1}건</b>"
        elif not has_half and not has_vip and lead_has_base and str(lead.get("category") or "").strip().lower() == "it" and lead_r >= 10:
            header = f"💻 <b>[IT · {lead_b} 대비 {lead_r}%↓] {lead_t} {lead_p} 외 {n - 1}건</b>"
        else:
            emo = "🚨" if has_half else ("💎" if has_vip else "🔥")
            header = f"{emo} <b>{lead_t} {lead_p}{rate_str} 외 {n - 1}건</b>"
    enhanced = bool(batch and batch[0].get("guide_v2"))
    compact = max_title_len <= 28
    lines = [header, TOP_DISCLOSURE_HTML, ""]

    for i, d in enumerate(batch):
        raw_full_t = str(d.get("clean_title") or "쿠팡 핫딜").strip()
        full_t = quality.display_title(raw_full_t) if enhanced else raw_full_t
        if len(full_t) > max_title_len:
            full_t = full_t[: max_title_len - 1].rstrip() + "…"
        url = str(d.get("deeplink") or "").strip()
        orig_p = int(d.get("orig_price", 0) or 0)
        sale_p = int(d.get("sale_price", 0) or 0)
        disc_r = int(d.get("discount_rate", 0) or 0)
        save_amt = max(0, orig_p - sale_p)
        unit_raw = re.sub(r"<[^>]+>", "", str(d.get("unit_info") or "")).strip()
        intuitive_u = format_intuitive_unit_label(
            raw_full_t,
            sale_p,
            unit_info=unit_raw,
            shipping_fee=int(d.get("shipping_fee", 0) or 0),
        )

        icon = NUM_ICONS[i] if i < len(NUM_ICONS) else f"{i + 1}."
        if url and include_title_links:
            lines.append(f'<b>{icon} <a href="{html.escape(url, quote=True)}">{html.escape(full_t, quote=False)}</a></b>')
        else:
            lines.append(f"<b>{icon} {html.escape(full_t, quote=False)}</b>")

        raw_comp_label = str(d.get("comparison_label") or "").strip()
        obs_days_item = _deal_explicit_obs_days(d)
        comp_label = resolve_verified_comparison_label(d)
        had_invalid_obs_label = bool(d.get("_invalid_obs_label")) or bool(
            raw_comp_label and raw_comp_label != "동종 평균단가" and not comp_label
        )
        list_p_val = int(d.get("list_price") or 0)
        ship_fee_val = max(0, int(d.get("shipping_fee", 0) or 0))
        eff_price_val = sale_p + ship_fee_val if (sale_p >= 1000 and ship_fee_val > 0) else sale_p
        same_list_basis = bool(comp_label and list_p_val > eff_price_val and list_p_val == orig_p)
        diff_list_basis = bool(comp_label and list_p_val > eff_price_val and list_p_val != orig_p)
        tags: List[str] = []
        obs_low_label = str(d.get("observed_low_label") or "").strip()
        if obs_low_label and raw_comp_label and comp_label and raw_comp_label != comp_label and raw_comp_label in obs_low_label:
            obs_low_label = obs_low_label.replace(raw_comp_label, comp_label)
            obs_low_label = obs_low_label.replace("최근 관측 평균", "관측 평균").replace("최근 최근 ", "최근 ")
        if obs_low_label and (
            _OBS_PAREN_30D_RE.search(obs_low_label)
            or ("30일" in obs_low_label and 0 < obs_days_item < OBSERVED_MEDIAN_MIN_DAYS)
        ):
            obs_low_label = ""
        if obs_low_label:
            claimed_low = _extract_label_claimed_days(obs_low_label)
            low_obs_item = int(d.get("history_observed_days") or 0) or obs_days_item
            if claimed_low > 0 and (
                low_obs_item <= 0 or low_obs_item < OBSERVED_MEDIAN_MIN_DAYS or claimed_low > low_obs_item
            ):
                obs_low_label = ""
        if same_list_basis and obs_low_label and any(k in obs_low_label for k in ("관측", "중앙값")):
            obs_low_label = ""
        if obs_low_label and comp_label and orig_p > eff_price_val and f"{comp_label}보다" in obs_low_label and "원" not in obs_low_label:
            obs_low_label = obs_low_label.replace(f"{comp_label}보다", f"{comp_label} {orig_p:,}원보다", 1)
        rarity_line_on = os.getenv("ENABLE_RARITY_CAPTION_LINE", "1").strip().lower() in ("1", "true", "yes")
        rarity_label = str(d.get("rarity_label") or "").strip()
        is_valid_30d_low = bool(d.get("is_30d_low")) and not (0 < obs_days_item < OBSERVED_MEDIAN_MIN_DAYS)
        if enhanced and d.get("history_badge"):
            tags.append(f"<b>{html.escape(d['history_badge'])}</b>")
        elif rarity_line_on and rarity_label:
            tags.append(f"🏆<b>[{html.escape(rarity_label, quote=False)}]</b>")
        elif is_valid_30d_low:
            badge_txt = obs_low_label or _verified_low_badge_text(d)
            if badge_txt:
                tags.append(f"🏆<b>[{html.escape(badge_txt, quote=False)}]</b>")
        elif obs_low_label and not diff_list_basis:
            tags.append(f"📉<b>[{html.escape(obs_low_label, quote=False)}]</b>")
        if (
            batch_mode not in ("breaking_solo", "high_discount_solo", "evening_best")
            and not comp_label
            and not had_invalid_obs_label
            and is_half_off_mega(d)
        ):
            if disc_r >= 70:
                tags.append("🚨<b>[대폭 할인]</b>")
            elif disc_r >= 60:
                tags.append("🚨<b>[반값 이상]</b>")
            else:
                tags.append("🚨<b>[반값 할인]</b>")
        if batch_mode != "high_discount_solo" and is_high_ticket_mega(d):
            tags.append(f"💎<b>[{_format_save_kor(save_amt)} 할인]</b>")
        tag_prefix = (" ".join(tags) + " ") if tags else ""

        ev_badge = str(d.get("evidence_badge") or "").strip()
        if disc_r >= 20:
            emo = _tier_emoji(disc_r)
        elif disc_r >= 12:
            emo = "🏷️"
        elif ev_badge and "30일 관측가" not in ev_badge:
            emo = "🔥"
        else:
            emo = "💡"

        if sale_p >= 1000 and ship_fee_val > 0:
            price_str = f"<b>총 {eff_price_val:,}원</b> (상품 {sale_p:,}원 + 배송비 {ship_fee_val:,}원)"
        else:
            price_str = f"<b>{sale_p:,}원</b>" if sale_p >= 1000 else "<b>가격 확인</b>"
        if same_list_basis and sale_p >= 1000 and disc_r >= 3:
            orig_part = f"<s>{orig_p:,}원</s> → "
            rate_part = f"{tag_prefix}🏷️<b>정가대비 {disc_r}%↓</b> "
            if intuitive_u:
                extra = f" · {html.escape(intuitive_u, quote=False)}"
            else:
                extra = f" ({save_amt:,}원 절약)"
        elif diff_list_basis and sale_p >= 1000:
            list_disc_val = (list_p_val - eff_price_val) * 100 // list_p_val
            orig_part = f"<s>{list_p_val:,}원</s> → "
            rate_part = (
                f"{tag_prefix}📉<b>[{html.escape(comp_label, quote=False)} {orig_p:,}원보다 {disc_r}% 저렴 "
                f"· 정가대비 {list_disc_val}%↓]</b> "
            )
            extra = f" · {html.escape(intuitive_u, quote=False)}" if intuitive_u else ""
        elif orig_p > eff_price_val and sale_p >= 1000 and disc_r >= 3:
            if comp_label:
                if obs_low_label and comp_label in obs_low_label and f"{orig_p:,}원" in obs_low_label:
                    orig_part = f"<s>{orig_p:,}원</s> → "
                    rate_part = f"{tag_prefix}"
                else:
                    orig_part = f"{html.escape(comp_label, quote=False)} <s>{orig_p:,}원</s> → "
                    rate_part = f"{tag_prefix}{emo}<b>{disc_r}%↓</b> " if disc_r < 50 or has_verified_market_baseline(d) else tag_prefix
            elif had_invalid_obs_label and list_p_val <= eff_price_val:
                # 검증 하한 미달인 관측 라벨(#1499 유형)은 정가대비로 오표기하지 않는다.
                orig_part = ""
                rate_part = f"{tag_prefix}{emo} "
            elif disc_r >= 50:
                orig_part = f"<s>{orig_p:,}원</s> → "
                rate_part = f"{tag_prefix}🏷️<b>표기정가 대비</b> "
            else:
                orig_part = f"<s>{orig_p:,}원</s> → "
                rate_part = f"{tag_prefix}🏷️<b>정가대비 {disc_r}%↓</b> "
            if intuitive_u:
                extra = f" · {html.escape(intuitive_u, quote=False)}"
            elif (comp_label or (not had_invalid_obs_label and disc_r < 50) or (had_invalid_obs_label and list_p_val > eff_price_val)):
                extra = f" ({save_amt:,}원 절약)"
            else:
                extra = ""
        else:
            orig_part = ""
            if str(d.get("source") or "").strip().lower() == "goldbox_auto":
                rate_part = f"{tag_prefix}🌟<b>쿠팡 오늘의 골드박스</b> "
            else:
                rate_part = f"{tag_prefix}{emo} "
            extra = f" · {html.escape(intuitive_u, quote=False)}" if intuitive_u else ""

        ship_label = resolve_shipping_label(d)
        ship_part = (
            ""
            if (sale_p >= 1000 and ship_fee_val > 0)
            else (f" · {html.escape(ship_label, quote=False)}" if ship_label else "")
        )
        cond_tag = format_price_condition_tag(d)
        cond_part = f" · {html.escape(cond_tag, quote=False)}" if cond_tag else ""
        comm_line = _build_community_line(d, quote_cap=max_quote_len, batch_mode=batch_mode)
        lines.append(f"   {rate_part}{orig_part}{price_str}{cond_part}{extra}{ship_part}")
        if enhanced and not compact:
            for detail in (d.get("history_proof"), quality.proof(d), quality.guide(d, cond_tag)):
                if detail:
                    lines.append(html.escape(detail, quote=False))
        if comm_line:
            lines.append(f"   {comm_line}")
        lines.append("")

    if overflow_count > 0:
        lines.append(f"<i>외 {int(overflow_count)}건은 @HOTpang911 채널에서 확인하세요.</i>")
    if not overflow_count:
        lines.append("🍯 실시간 쿠팡 특가 @HOTpang911")
    if enhanced:
        tag = quality.hashtag(batch)
        if tag:
            if overflow_count:
                lines.append(tag)
            else:
                lines[-1] += " · " + tag
        checked = quality.checked_line(batch)
        if checked:
            lines.append(checked)
            return "\n".join(lines)
    lines.append("<i>※ 가격·재고는 수시로 변동될 수 있습니다.</i>")
    return "\n".join(lines)


def format_flyer_caption_and_buttons(
    deals: List[Dict[str, Any]],
    *,
    include_bot_footer: bool = False,
    batch_mode: str = "",
    overflow_count: int = 0,
) -> Tuple[str, List[List[Dict[str, Any]]]]:
    """텔레그램 sendPhoto용 1,024자 안전 캡션과 번호별 초록(success) CTA 버튼 생성"""
    batch = [_display_deal(d) for d in deals[:4]]
    caption = ""
    caps_list = ((60, 38), (50, 32), (42, 26), (34, 22), (28, 18), (24, 0), (16, 0), (12, 0))
    for include_links in (True, False):
        for title_cap, quote_cap in caps_list:
            caption = _build_caption_with_limit(
                batch,
                title_cap,
                max_quote_len=quote_cap,
                batch_mode=batch_mode,
                include_title_links=include_links,
                overflow_count=overflow_count,
            )
            if len(caption) <= 980 and _caption_visible_len(caption) <= 980:
                break
        else:
            continue
        break
    if len(caption) > 1020 or _caption_visible_len(caption) > 1020:
        caption = _build_caption_with_limit(
            batch,
            10,
            max_quote_len=0,
            batch_mode=batch_mode,
            include_title_links=False,
            overflow_count=overflow_count,
        )
    if len(caption) > 1020 or _caption_visible_len(caption) > 1020:
        disc_line = f"{TOP_DISCLOSURE_HTML}\n"
        raw_lines = caption.splitlines()
        head_plain = html.unescape(re.sub(r"<[^>]+>", "", raw_lines[0] if raw_lines else "")).strip()[:90]
        head_html = html.escape(head_plain, quote=False)
        body_raw = (
            "\n".join(raw_lines[2:])
            if len(raw_lines) >= 2 and raw_lines[1] == TOP_DISCLOSURE_HTML
            else "\n".join(raw_lines[1:])
        )
        prefix = f"{head_html}\n{disc_line}" if head_html else disc_line
        max_vis = max(0, 1016 - _caption_visible_len(prefix))
        plain = html.unescape(re.sub(r"<[^>]+>", "", body_raw))[:max_vis].rstrip()
        while plain and (
            len(prefix) + len(html.escape(plain + "…", quote=False)) > 1020
            or _caption_visible_len(prefix + html.escape(plain + "…", quote=False)) > 1020
        ):
            plain = plain[:-8].rstrip()
        caption = prefix + html.escape((plain + "…") if plain else "…", quote=False)

    n = len(batch)
    inline_keyboard: List[List[Dict[str, Any]]] = []
    for i, d in enumerate(batch):
        icon = NUM_ICONS[i] if i < len(NUM_ICONS) else f"{i + 1}."
        raw_full_btn_t = str(d.get("clean_title") or "")
        is_plus_btn = quality.is_quantified_plus_bundle(raw_full_btn_t)
        raw_short = str(d.get("short_title") or "").strip()
        if is_plus_btn:
            short_t = quality.headline(raw_full_btn_t, limit=18)
        elif raw_short:
            cleaned_short = quality.strip_prefix(raw_short)
            short_t = cleaned_short if cleaned_short == raw_short else shorten_card_title(raw_full_btn_t, 13)
        else:
            short_t = shorten_card_title(raw_full_btn_t, 13)
        btn_title_cap = 20 if is_plus_btn else 13
        if len(short_t) > btn_title_cap:
            short_t = short_t[: btn_title_cap - 1].rstrip() + "…"
        disc_r = int(d.get("discount_rate", 0) or 0)
        sale_p = int(d.get("sale_price", 0) or 0)
        ship_fee_btn = max(0, int(d.get("shipping_fee", 0) or 0))
        eff_p_btn = sale_p + ship_fee_btn if (sale_p >= 1000 and ship_fee_btn > 0) else sale_p
        comp_label = resolve_verified_comparison_label(d)
        if sale_p >= 1000:
            price_part = f"총 {eff_p_btn:,}원" if ship_fee_btn > 0 else f"{sale_p:,}원"
        else:
            price_part = "확인"
        urgent_emo = (
            ""
            if comp_label
            else (
                "🚨"
                if is_half_off_mega(d)
                else ("💎" if is_high_ticket_mega(d) else ("🪙" if (is_low_price_solo_bait(d) and has_verified_market_baseline(d)) else ""))
            )
        )
        if n == 1 and urgent_emo:
            head = f"{urgent_emo} {short_t}"
        elif urgent_emo:
            head = f"{icon} {urgent_emo}{short_t}"
        else:
            head = f"{icon} {short_t}"

        intuitive_u = format_intuitive_unit_label(
            raw_full_btn_t,
            sale_p,
            unit_info=str(d.get("unit_info") or ""),
            shipping_fee=ship_fee_btn,
        )
        has_meas_btn = has_verified_market_baseline(d)
        orig_p_btn = int(d.get("orig_price", 0) or 0)
        valid_disc_btn = disc_r > 0 and (ship_fee_btn == 0 or orig_p_btn > eff_p_btn)
        if valid_disc_btn and has_meas_btn:
            short_basis = "3주평균" if comp_label == "3주 평균" else comp_label
            btn_text = f"{head} · {short_basis} {disc_r}%↓ {price_part} ↗"
        elif valid_disc_btn and (not comp_label) and orig_p_btn > eff_p_btn and sale_p >= 1000 and disc_r < 50:
            cand_btn = f"{head} · 정가대비 {disc_r}%↓ {price_part} ↗"
            btn_text = cand_btn if len(cand_btn) <= 38 else f"{head} · {price_part} ↗"
        elif intuitive_u:
            cand_full = f"{head} · {intuitive_u} ({price_part}) ↗"
            if len(cand_full) <= (46 if (ship_fee_btn > 0 or is_plus_btn) else 34):
                btn_text = cand_full
            elif ship_fee_btn > 0:
                btn_text = f"{head} · {price_part} ↗"
            else:
                btn_text = f"{head} · {intuitive_u} ↗"
        else:
            btn_text = f"{head} · {price_part} ↗"

        url = str(d.get("deeplink") or "").strip()
        if url:
            inline_keyboard.append([{"text": btn_text, "url": url, "style": "success"}])

    if batch and batch_mode == "food_digest":
        inline_keyboard.append([
            {"text": "🔔 세부 품목만 받기", "callback_data": "categories:menu:food"},
            {"text": "📢 채널 보기", "url": "https://t.me/HOTpang911"},
        ])
    elif batch and include_bot_footer:
        inline_keyboard.append([{"text": "🔔 원하는 품목만 알림 받기", "url": "https://t.me/coupang_deal_hub_bot?start=categories"}])
    return caption, inline_keyboard
