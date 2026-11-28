"""공개 RSS에서 쿠팡 행사와 조건이 명시된 할인 제보를 읽는다."""

import calendar
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree

from bs4 import BeautifulSoup


PROMOTION_FEEDS = {
    "newsroom": "https://news.coupang.com/feed/",
    "newsroom_coupon": "https://news.coupang.com/feed/?s=쿠폰",
    "ppomppu_coupon": "https://www.ppomppu.co.kr/rss.php?id=coupon",
    "ppomppu_deal": "https://www.ppomppu.co.kr/rss.php?id=ppomppu",
}
PROMO = re.compile(r"기획전|블랙프라이데이|할인전|특가|페스타|세일|프로모션|위크|할인 행사")
EXCLUDED = re.compile(r"봉사|헌혈|쿠팡\s*(?:플레이|이츠)|업무협약|채용|나눔|퀴즈|출석체크|종료된|[\[(](?:종료|마감)[\])]")
BENEFIT = re.compile(r"쿠폰|즉시\s*할인|카드\s*할인|카드.{0,12}청구\s*할인|와우\s*할인")
AMOUNT = re.compile(r"\d[\d,.]*\s*(?:%|퍼센트|(?:천|만)?\s*원)")
END = re.compile(r"(?:(\d{4})년\s*)?(?:(\d{1,2})월\s*)?(\d{1,2})일\s*까지")


@dataclass(frozen=True)
class Promotion:
    title: str
    url: str
    official: bool
    benefits: tuple[str, ...]
    ends_on: date | None


def _source_url(raw: str, source: str) -> str:
    try:
        url = urlsplit(raw.strip())
    except ValueError:
        return ""
    if url.scheme not in ("http", "https"):
        return ""
    if source.startswith("newsroom"):
        if url.netloc == "news.coupang.com" and re.fullmatch(r"/archives/\d+/?", url.path):
            return f"https://news.coupang.com{url.path.rstrip('/')}/"
    else:
        board = "coupon" if source == "ppomppu_coupon" else "ppomppu"
        params = parse_qs(url.query)
        number = params.get("no", [""])[0]
        if (url.netloc == "www.ppomppu.co.kr" and url.path == "/zboard/view.php"
                and params.get("id") == [board] and re.fullmatch(r"[0-9]+", number)):
            return f"https://www.ppomppu.co.kr/zboard/view.php?id={board}&no={number}"
    return ""


def _sentences(markup: str) -> list[str]:
    soup = BeautifulSoup(markup, "html.parser")
    for tag in soup(["script", "style", "figure"]):
        tag.decompose()
    for tag in soup.find_all(["p", "li", "br", "div"]):
        tag.append("\n")
    lines = re.split(r"[\r\n]+|(?<=[다요][.!?])\s+", soup.get_text().replace("\u200b", ""))
    return [clean for line in lines if (clean := " ".join(line.split()))]


def _event_end(lead: str, published: date) -> date | None:
    match = END.search(lead)
    if not match:
        return None
    year, month, day = match.groups()
    y, m, d = int(year or published.year), int(month or published.month), int(day)
    if not year and month and m == 1 and published.month == 12:
        y += 1
    # 월이 생략된 '오는 2일까지'는 발행일 이후 가장 가까운 2일이다.
    prefix = lead[:match.start()]
    if not month and (re.search(r"다음\s*달\s*$", prefix) or
                      (d < published.day and re.search(r"오는\s*$", prefix))):
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    if 1 <= y <= 9999 and 1 <= m <= 12 and 1 <= d <= calendar.monthrange(y, m)[1]:
        return date(y, m, d)
    return None


def read_promotions(source: str, xml: bytes | str, now: datetime) -> list[Promotion]:
    official = source.startswith("newsroom")
    root = ElementTree.fromstring(xml)
    channel = root.find("channel")
    if channel is None:
        raise ValueError("RSS 채널을 찾을 수 없음")
    offers = []
    for item in channel.findall("item")[:30]:
        url = _source_url(item.findtext("link", ""), source)
        title = " ".join(BeautifulSoup(item.findtext("title", ""), "html.parser").get_text().split())
        if not url or not title or EXCLUDED.search(title):
            continue
        try:
            published = parsedate_to_datetime(item.findtext("pubDate", ""))
        except (TypeError, ValueError, OverflowError):
            continue
        if published.tzinfo is None or not timedelta(0) <= now - published <= timedelta(days=7 if official else 2):
            continue
        if not official and not re.search(r"쿠팡|coupang", title, re.I):
            continue
        markup = item.findtext("{http://purl.org/rss/1.0/modules/content/}encoded") or item.findtext("description", "")
        lines = _sentences(markup)
        benefits = tuple(dict.fromkeys(s for s in [*lines, title] if BENEFIT.search(s) and AMOUNT.search(s)))[:3]
        if official:
            if not (PROMO.search(title) or BENEFIT.search(title) or ("쿠팡" in title and benefits)):
                continue
            if source == "newsroom_coupon" and not benefits:
                continue
        elif not benefits:
            continue
        # 공식 행사 첫 안내문에 명시된 마감만 행사 전체의 종료일로 사용한다.
        lead = next((s for s in lines[:6] if END.search(s) and re.search(r"기획전|행사|진행|개최|연다|실시", s)), "")
        ends_on = _event_end(lead, published.astimezone(now.tzinfo).date()) if official else None
        if ends_on and ends_on < now.date():
            continue
        offers.append(Promotion(title, url, official, benefits, ends_on))
    return offers
