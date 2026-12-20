"""양쪽 수집기의 실측 가격만 교환한다. 원본·송출·사용자 정보는 전송하지 않는다."""
import gzip
import hashlib
import io
import json
import re
from datetime import date, datetime, timedelta

from history_archive import Archive, ArchiveError
from price_history import KST, correct_historical_prices

MAX_BYTES = 64 * 1024 * 1024
OPTION = re.compile(r"pid:(\d+):(?:vid|iid):[1-9]\d*")
SOURCE = re.compile(r"[a-z][a-z0-9_]{0,47}")


def _valid(row, start, end):
    key, shipping, day, price, source = row
    return (OPTION.fullmatch(key) and shipping in ("free", "wow_free", "paid")
            and start <= day <= end and date.fromisoformat(day).isoformat() == day
            and type(price) is int and price >= 1000 and SOURCE.fullmatch(source)
            and source not in ("chart_seed", "d1_sync"))


def _window(today):
    return (today - timedelta(days=30)).isoformat(), today.isoformat()


def export_prices(db, runner, today):
    start, end = _window(today)
    with db._connect() as conn:
        rows = conn.execute("""
            SELECT option_key, shipping_type, obs_date, total_price, source, product_id
            FROM price_observations
            WHERE obs_date BETWEEN ? AND ? AND total_price = sale_price + shipping_fee
              AND shipping_fee >= 0 AND sale_price > 0 AND source NOT IN ('chart_seed','d1_sync','')
            ORDER BY option_key, shipping_type, obs_date
        """, (start, end))
        values = [r[:5] for r in rows if _valid(r[:5], start, end)
                  and OPTION.fullmatch(r[0]).group(1) == r[5]]
    if not values:
        return None
    payload = json.dumps([1, runner, values], separators=(",", ":")).encode()
    if len(payload) > MAX_BYTES:
        raise ArchiveError("공유 가격 크기 확인 필요")
    return gzip.compress(payload, compresslevel=3, mtime=0), len(values)


def import_prices(db, runner, today, data, digest):
    if hashlib.sha256(data).hexdigest() != digest:
        raise ArchiveError("공유 가격 체크섬 불일치")
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as z:
        raw = z.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ArchiveError("공유 가격 크기 초과")
    schema, sender, rows = json.loads(raw)
    if schema != 1 or sender != runner or not rows:
        raise ArchiveError("공유 가격 출처 확인 필요")
    start, end = _window(today)
    recent = [r for r in rows if r[2] >= start]
    if not recent or not all(_valid(row, start, end) for row in recent):
        raise ArchiveError("공유 가격 형식 오류")
    with db._connect() as conn:
        # 상대 실행기의 이전 실측도 전체 관측 최저가 비교에 보존한다.
        conn.execute("DELETE FROM peer_prices WHERE obs_date >= ?", (start,))
        conn.executemany("INSERT INTO peer_prices VALUES (?,?,?,?,?)", recent)
        correct_historical_prices(conn, peer_only=True)
        conn.execute("INSERT OR REPLACE INTO peer_sync VALUES (?,?)", (runner, digest))
    return len(recent)


def pull(db, runner):
    other = "pc" if runner == "cloud" else "cloud"
    archive = Archive(db.db_path, other)
    head = archive._request("HEAD", "prices")
    if head is None:
        return "waiting"
    with db._connect() as conn:
        if conn.execute("SELECT 1 FROM peer_sync WHERE runner=? AND digest=?",
                        (other, head.headers["X-Digest"])).fetchone():
            return "current"
    response = archive._request("GET", "prices")
    import_prices(db, other, datetime.now(KST).date(), response.content, response.headers["X-Digest"])
    return "updated"


def publish(db, runner):
    exported = export_prices(db, runner, datetime.now(KST).date())
    if exported is None:
        return "empty"
    data, count = exported
    digest = hashlib.sha256(data).hexdigest()
    archive = Archive(db.db_path, runner)
    head = archive._request("HEAD", "prices")
    if head is not None and head.headers["X-Digest"] == digest:
        return "current"
    archive._request("PUT", "prices", data=data, headers={
        "X-Digest": digest, "X-History": f"{count},0,0",
        "X-Previous": head.headers["ETag"] if head is not None else "empty",
    })
    return "updated"
