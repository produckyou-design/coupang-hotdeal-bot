"""이미 발행한 가격 사례로 PC에만 공유 자료를 만든다. 외부 송신 기능은 없다."""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urljoin

import requests
from PIL import Image, ImageDraw, ImageFont

from flyer_renderer import format_price_condition_tag, resolve_fonts
from price_history import build_option_key

KST = timezone(timedelta(hours=9))
OUTPUT = Path(__file__).resolve().parent / "data" / "hotpang-studio"
DISCLOSURE = "쿠팡 파트너스 활동으로 일정액의 수수료를 제공받습니다."
BASES = {"3주 평균", "30일 평균", "30일 관측 중앙값", "30일 중앙값"}


def update_progress(fetch_stats, now, root=OUTPUT):
    """가입자 정보를 수집하지 않고 일별 채널 인원만 시간당 한 번 로컬에 갱신한다."""
    root.mkdir(parents=True, exist_ok=True)
    path = root / "members.json"
    state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if 0 <= now.timestamp() - state.get("checked", 0) < 3600:
        return
    days = state.setdefault("days", {})
    today = now.astimezone(KST).date()
    data = fetch_stats() or {}
    for row in data.get("history") or []:
        key = row.get("kst_date", "")
        if date.fromisoformat(key) <= today and int(row["latest_count"]) > 0:
            days[key] = int(row["latest_count"])
    if today.isoformat() not in days or days[today.isoformat()] != int(data.get("count") or 0):
        return
    start = date.fromisoformat(state.setdefault("started", today.isoformat()))
    baseline = state.setdefault("initial", days[today.isoformat()])
    now_count = days[today.isoformat()]
    last = start + timedelta(days=13)
    goal = baseline + 56
    final = days.get(last.isoformat()) if today > last else None
    result = (("목표 달성" if final >= goal else "목표 미달") + f" · {final:,}명 ({final-baseline:+,}명)"
              if final is not None else "진행 중" if today <= last else "마지막 날 기록 없음")
    lines = ["# 핫팡 구독자 변화", "", f"한국 시간 {now.astimezone(KST):%Y-%m-%d %H시 %M분} 기준",
             "", f"- 현재 {now_count:,}명 · 시작 대비 {now_count-baseline:+,}명",
             f"- 첫 14일 목표 {start} ~ {last} · {baseline:,}명 → {goal:,}명",
             f"- 첫 14일 결과　{result}", f"- 장기 목표 {baseline*100:,}명", "",
             "채널 전체 인원 변화다. 개별 게시물이나 홍보가 가져온 가입 수는 구분할 수 없다.",
             "오늘 수치는 집계 중이며 전날 기록이 없으면 순증을 비워 둔다.", "",
             "| 한국 날짜 | 구독자 | 전날 대비 |", "|---|---:|---:|"]
    for key in sorted(days, reverse=True)[:30]:
        prev = days.get((date.fromisoformat(key) - timedelta(days=1)).isoformat())
        delta = f"{days[key]-prev:+,}" if prev is not None else ""
        lines.append(f"| {key} | {days[key]:,} | {delta} |")
    state["checked"] = now.timestamp()
    for dest, value in ((root / "progress.md", "\n".join(lines) + "\n"), (path, json.dumps(state))):
        tmp = dest.with_suffix(".tmp")
        tmp.write_text(value, encoding="utf-8")
        os.replace(tmp, dest)


def candidate(post, channel, now):
    """비교 기준·옵션·배송·구매 조건이 발행 원문과 맞는 단독 딜만 사용한다."""
    if not channel or str(post.get("chat_id")) != str(channel) or post.get("all_closed"):
        return None
    items = post.get("items") or []
    if len(items) != 1 or items[0].get("closed"):
        return None
    x = items[0]
    try:
        when = datetime.fromisoformat(post["posted_at"].replace("Z", "+00:00"))
        sale, base = int(x["sale_price"]), int(x["orig_price"])
        rate = int(x["discount_rate"])
        number = int(post["message_id"])
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    if (not when.tzinfo or not timedelta(0) <= now - when <= timedelta(hours=72)
            or number <= 0 or not 1000 <= sale < 20000 or base <= sale
            or not 20 <= rate < 100 or abs(rate - 100 * (base - sale) / base) > 1
            or x.get("category") not in {"food", "living"}
            or x.get("comparison_label") not in BASES
            or x.get("shipping_fee") != 0 or x.get("shipping_type") not in {"wow_free", "free", "conditional"}):
        return None
    title = str(x.get("clean_title") or "").strip()
    shipping = str(x.get("shipping_label") or "")
    tag = format_price_condition_tag(x)
    if (not title or len(title) > 54 or "무료배송" not in shipping or len(shipping) > 32
            or (x["shipping_type"] != "free" and "와우" not in shipping)
            or re.search(r"지역별|일부지역|선착순|카드|첫구매|https?://|[\r\n@]", title + shipping)
            or x.get("price_condition") not in ("", "wow", "coupon", "wow_coupon", "coupon_wow")):
        return None
    opt = str(x.get("option_key") or "")
    if not re.fullmatch(r"pid:\d+:(?:vid|iid):\d+", opt) or opt.split(":")[1] != str(x.get("product_id")):
        return None
    link = str(x.get("deeplink") or "")
    caption = str(post.get("caption") or "")
    if (not re.fullmatch(r"https://link\.coupang\.com/a/[A-Za-z0-9_-]+", link)
            or not any(b.get("url") == link for row in post.get("inline_kb", []) for b in row)
            or not all(k in caption for k in (x["comparison_label"], tag, shipping, f"{rate}%"))
            or ("쿠폰" in caption and "쿠폰" not in tag)
            or ("와우전용가" in caption and "와우" not in tag)
            or not all(re.search(rf"(?<![\d,]){v:,}원", caption) for v in (base, sale))):
        return None
    return dict(title=title, price=sale, base=base, rate=rate, source=number,
                basis=x["comparison_label"], shipping=shipping, tag=tag or "할인가",
                when=when.astimezone(KST).strftime("%Y.%m.%d %H시 %M분"))


def product_photo(item, search=None):
    """발행 상품의 쿠팡 사진을 우선 사용하고, 대체 사진은 동일 옵션만 허용한다."""
    def download(url, remaining=2):
        if not re.fullmatch(r"https://(?:(?:[a-z0-9-]+\.)*coupangcdn\.com|ads-partners\.coupang\.com)/[^\s]+", url):
            return None
        with requests.get(url, stream=True, timeout=(3, 5), allow_redirects=False) as response:
            if response.is_redirect and remaining:
                return download(urljoin(url, response.headers["Location"]), remaining - 1)
            if response.status_code != 200:
                return None
            raw = response.raw.read(10_000_001, decode_content=True)
        if len(raw) > 10_000_000:
            return None
        with Image.open(io.BytesIO(raw)) as im:
            if im.width * im.height > 26_000_000 or min(im.size) < 100:
                return None
            im.draft("RGB", (900, 900))
            im.thumbnail((1000, 1000), Image.Resampling.LANCZOS)
            return im.convert("RGBA")

    picture = download(str(item.get("img_url") or ""))
    if picture is not None or not search:
        return picture
    keyword = " ".join(item["clean_title"].replace(",", " ").split()[:4])
    data = search(keyword=keyword, limit=10).get("data") or {}
    for hit in data.get("productData") or []:
        key = build_option_key(str(hit.get("productId") or ""), url=hit.get("productUrl") or "")
        if key == item["option_key"]:
            return download(str(hit.get("productImage") or ""))
    return None


def artwork(deal, photo, stage=0):
    """공유용 4:5 카드, 영상용 9:16 질문·가격·채널 안내 화면."""
    hv, eb = resolve_fonts()
    ink, green, lime, cream = "#102F2B", "#137363", "#DCFF79", "#F5F6EC"
    h = 1920 if stage else 1350
    canvas = Image.new("RGB", (1080, h), cream)
    draw = ImageDraw.Draw(canvas)
    offset = 175 if stage else 0

    def text(x, y, value, size, color=ink, width=920, bold=True, anchor="mm"):
        while size > 20:
            font = ImageFont.truetype(hv if bold else eb, size)
            if draw.textlength(value, font=font) <= width:
                break
            size -= 2
        draw.text((x, y + offset), value, font=font, fill=color, anchor=anchor)

    def box(coords, fill, radius=30):
        x, y, x2, y2 = coords
        draw.rounded_rectangle((x, y + offset, x2, y2 + offset), radius, fill)

    box((60, 50, 269, 120), ink, 35)
    text(165, 84, "핫팡  /  장보기", 26, lime)
    text(1015, 85, deal["when"] + " 게시가", 29, green, anchor="rm")
    title = deal["title"]
    if len(title) > 23:
        split = min((m.start() for m in re.finditer(r" ", title)), key=lambda n: abs(n - len(title)/2), default=len(title)//2)
        text(540, 192, title[:split], 56)
        text(540, 262, title[split:].strip(), 54)
    else:
        text(540, 219, title, 66)
    box((60, 324, 1020, 815), "#FFFFFF", 48)
    img = photo.convert("RGBA")
    img.thumbnail((820, 438), Image.Resampling.LANCZOS)
    canvas.paste(img, (540-img.width//2, offset+570-img.height//2), img)
    base, price = deal["base"], deal["price"]
    box((62, 851, 1018, 1115), ink, 44)
    text(540, 924, f"{deal['basis']}   {base:,}원", 40, "#DBECE5")
    if stage == 1:
        text(540, 1024, "얼마까지 내려갔을까?", 67, lime)
    else:
        text(540, 1022, f"{deal['rate']}%↓   {price:,}원", 90, lime)
    text(540, 1170, f"{deal['tag']}   ·   {deal['shipping']}", 37, green)
    if stage:
        lines = {
            1: ("같은 구성의 가격 비교", "게시 당시 가격이며 현재 가격은 달라질 수 있어요."),
            2: (f"평소보다 {base-price:,}원 저렴", "다음 특가도 놓치지 않으려면"),
            3: ("다음 특가는 핫팡에서", "텔레그램에서 @HOTpang911 검색"),
        }
        title, sub = lines[stage]
        text(540, 1300, title, 56)
        text(540, 1384, sub, 38, green)
        text(540, 1500, DISCLOSURE, 28, ink, bold=False)
        for i in range(3):
            box((386+i*108, 1554, 477+i*108, 1566), green if i < stage else "#CBD9D1", 6)
    else:
        text(540, 1247, "텔레그램  @HOTpang911   ·   게시 당시 가격", 32)
        text(540, 1301, DISCLOSURE, 25, green, bold=False)
    return canvas


def make_video(deal, photo, folder, executable):
    """무음 재생용 세로 영상. 영상 도구가 없는 PC에서도 이미지와 문구는 남긴다."""
    cmd = [executable, "-nostdin", "-hide_banner", "-loglevel", "error"]
    for i in (1, 2, 3):
        frame = folder / f"scene-{i}.png"
        artwork(deal, photo, i).save(frame)
        cmd.extend(["-loop", "1", "-framerate", "24", "-t", "3.5", "-i", str(frame)])
    cmd.extend(["-filter_complex_threads", "1", "-filter_complex",
                "[0:v][1:v]xfade=transition=fade:duration=0.25:offset=3.25[a];"
                "[a][2:v]xfade=transition=fade:duration=0.25:offset=6.5,format=yuv420p[v]",
                "-map", "[v]", "-an", "-threads", "2", "-c:v", "libx264", "-preset", "veryfast",
                "-crf", "19", "-movflags", "+faststart", str(folder / "short.mp4")])
    subprocess.run(cmd, capture_output=True, check=True, timeout=65,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def export(deal, photo, dest):
    dest.mkdir(parents=True, exist_ok=True)
    source = f"https://t.me/HOTpang911/{deal['source']}"
    copy = (f"{deal['title']}\n{deal['when']} 게시 당시 {deal['price']:,}원"
            f" · {deal['tag']} · {deal['shipping']}\n"
            f"{deal['basis']} {deal['base']:,}원 대비 {deal['rate']}% 저렴\n"
            f"현재 가격과 재고는 달라질 수 있어요.\n다음 특가도 핫팡에서 확인하세요.\n{source}\n{DISCLOSURE}\n")
    with tempfile.TemporaryDirectory(dir=dest) as temp:
        tmp = Path(temp)
        artwork(deal, photo).save(tmp / "card.png")
        (tmp / "share.txt").write_text(copy, encoding="utf-8")
        exe = shutil.which("ffmpeg")
        if exe:
            try:
                make_video(deal, photo, tmp, exe)
            except (OSError, subprocess.SubprocessError):
                (tmp / "short.mp4").unlink(missing_ok=True)
        # 각 요일 폴더는 완성된 한 상품만 노출한다. 지난주 영상과 혼합하지 않는다.
        video = (tmp / "short.mp4").is_file()
        for name in ("card.png", "share.txt", "short.mp4"):
            if (tmp / name).exists():
                os.replace(tmp / name, dest / name)
            elif name == "short.mp4":
                (dest / name).unlink(missing_ok=True)
        return video


def prepare_next(posts, channel, now, search=None, root=OUTPUT):
    """발행일당 최대 3건, 요일별 7개 폴더로 순환한다. PC 실행기 잠금 안에서 호출."""
    choices = []
    for post in posts:
        try:
            deal = candidate(post, channel, now)
        except (AttributeError, ValueError, TypeError, KeyError):
            continue
        if not deal:
            continue
        stamp = datetime.fromisoformat(post["posted_at"].replace("Z", "+00:00")).astimezone(KST)
        if now - stamp > timedelta(hours=24):
            continue
        rank = (deal["price"] < 5000, deal["rate"], deal["source"])
        choices.append((rank, stamp, deal, post["items"][0]))
    if not choices:
        return "대상 없음"
    root.mkdir(parents=True, exist_ok=True)
    state_file = root / "state.json"
    state = json.loads(state_file.read_text(encoding="utf-8")) if state_file.exists() else {}

    def save():
        tmp = state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, state_file)

    for _, stamp, deal, item in sorted(choices, key=lambda r: r[0], reverse=True):
        day = "월화수목금토일"[stamp.weekday()]
        date = stamp.date().isoformat()
        if state.get(day, {}).get("date") != date:
            state[day] = dict(date=date, done=[], attempts={})
        bucket = state[day]
        key = str(deal["source"])
        tries = bucket["attempts"].get(key, 0)
        if key in bucket["done"] or len(bucket["done"]) >= 3 or tries >= 2:
            continue
        # 일반 송출 검색을 우선한다. 사진용 추가 조회는 전체 PC에서 최대 1시간에 한 번.
        deferred = False

        def limited_search(**params):
            nonlocal deferred
            if not search or now.timestamp() - state.get("searched", 0) < 3600:
                deferred = True
                return {}
            result = search(**params)
            if result is None:
                deferred = True
                return {}
            state["searched"] = now.timestamp()
            save()
            return result

        bucket["attempts"][key] = tries + 1
        save()
        photo = product_photo(item, limited_search)
        if deferred:
            bucket["attempts"][key] = tries
            save()
            continue
        if photo is None:
            continue
        dest = root / f"{day}-{len(bucket['done']) + 1}"
        video = export(deal, photo, dest)
        bucket["done"].append(key)
        save()
        return f"#{key} · {dest.name} · " + ("카드·영상·문구" if video else "카드·문구")
    return "신규 자료 없음"
