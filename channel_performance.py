"""PC 전용 게시물 성과 분석. 공개 글 조회 수와 주문 상품 번호의 일치 여부만 저장."""
import json
import os
import re
from datetime import datetime, timedelta
from pathlib import Path

import requests
from bs4 import BeautifulSoup

from price_history import KST

OUTPUT = Path(__file__).resolve().parent / "data" / "hotpang-studio"


def read_views(page):
    soup = BeautifulSoup(page, "html.parser")
    result = {}
    for node in soup.select(".tgme_widget_message[data-post]"):
        match = re.fullmatch(r"HOTpang911/(\d+)", node["data-post"], re.I)
        view = node.select_one(".tgme_widget_message_views")
        if match and view:
            raw = view.get_text(strip=True).upper().replace(",", "")
            if re.fullmatch(r"\d+(?:\.\d+)?[KM]?", raw):
                result[int(match[1])] = round(float(raw.rstrip("KM")) * {"K":1000, "M":1000000}.get(raw[-1], 1))
    return result


def views_for(ids, pages=3):
    missing = set(ids)
    result = {}
    for _ in range(pages):
        if not missing:
            break
        resp = requests.get("https://t.me/s/HOTpang911", params={"before":max(missing)+1}, timeout=(3, 5))
        resp.raise_for_status()
        batch = read_views(resp.content)
        if not batch:
            break
        result.update(batch)
        # 삭제된 글이 페이지 경계에 있어도 더 오래된 글까지 계속 읽는다.
        missing = {mid for mid in missing if mid < min(batch)}
    return result


def update(posts, fetch_orders, now, root=OUTPUT, fetch_views=views_for, *, force=False):
    """게시 후 첫 24~26시간 표본만 비교하고 누락은 다음 회차에 재시도한다."""
    root.mkdir(parents=True, exist_ok=True)
    cache = root / "post-views.json"
    old = json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else {}
    if not force and now.timestamp() - old.get("checked", 0) < 3600:
        return
    feed = {}
    for post in posts:
        when = datetime.fromisoformat(post["posted_at"].replace("Z", "+00:00")).astimezone(KST)
        if not timedelta(hours=24) <= now - when < timedelta(days=8):
            continue
        mid = int(post["message_id"])
        record = feed.setdefault(mid, {"when":when, "products":set()})
        pid = str(post.get("product_id") or "")
        if pid.isdigit():
            record["products"].add(pid)
    if not feed:
        return
    snapshots = {str(mid):old["views"][str(mid)] for mid in feed if str(mid) in old.get("views", {})}
    pending = [mid for mid in feed if str(mid) not in snapshots]
    views = fetch_views(pending) if pending else {}
    for mid in pending:
        if mid in views:
            snapshots[str(mid)] = [views[mid], int((now-feed[mid]["when"]).total_seconds()//60)]
    if not snapshots:
        return
    counts = {}
    members = root / "members.json"
    if members.exists():
        counts = json.loads(members.read_text(encoding="utf-8")).get("days", {})
    try:
        orders, cancels = fetch_orders(now)
        cancelled = {(str(o.get("orderId")), str(o.get("productId"))) for o in cancels}
        ordered = {(str(o["date"]).replace("-", ""), str(o["productId"])) for o in orders
                   if (str(o.get("orderId")), str(o["productId"])) not in cancelled}
    except Exception:
        ordered = None
    rows = []
    near, rates = [], []
    for mid, entry in sorted(feed.items(), reverse=True):
        if str(mid) not in snapshots:
            continue
        views, minutes = snapshots[str(mid)]
        day = entry["when"].date()
        members_then = counts.get(day.isoformat())
        if 1440 <= minutes < 1560:
            near.append(views)
            if members_then:
                rates.append(views * 100 / members_then)
        rate = f"{views*100/members_then:.1f}%" if members_then else "—"
        match = "집계 대기"
        if ordered is not None and day + timedelta(days=1) < now.date():
            overlap = any(((day+timedelta(days=d)).strftime("%Y%m%d"), pid) in ordered
                          for pid in entry["products"] for d in (0,1))
            match = "일치" if overlap else "없음"
        rows.append(f"| [#{mid}](https://t.me/HOTpang911/{mid}) | {day} | {minutes/60:.1f}시간 | {views} | {rate} | {match} |")
    mean = f"{sum(near)/len(near):.1f}회" if near else "집계 대기"
    reach = f"{sum(rates)/len(rates):.1f}%" if rates else "집계 대기"
    lines = ["# 핫팡 게시물 성과", "", f"{now:%Y-%m-%d %H시 %M분} 한국 시간 기준",
             f"게시 후 24~26시간에 확인한 {len(near)}개 글의 평균 조회 {mean} · 평균 조회율 {reach}",
             "", "조회율은 공개 조회 수를 게시일 채널 인원으로 나눈 값이다. 전달본도 집계된다.",
             "주문 일치는 게시일과 다음 날 계정 주문에 같은 상품 번호가 있다는 뜻이다. 옵션 및 유입 경로는 확인되지 않는다.",
             "누락된 조회는 0으로 세지 않으며 뒤늦게 수집한 과거 글은 24시간 평균에서 제외한다.", "",
             "| 글 | 게시일 | 조회 시점 | 조회 | 조회율 | 주문 상품 |", "|---|---|---:|---:|---:|---|", *rows]
    for path, text in ((root / "performance.md", "\n".join(lines)+"\n"),
                       (cache, json.dumps({"checked":now.timestamp(), "views":snapshots}))):
        tmp = path.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
