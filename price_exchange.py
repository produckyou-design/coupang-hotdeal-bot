"""양쪽 수집기의 실측 가격만 교환한다. 원본·송출·사용자 정보는 전송하지 않는다."""
import gzip
import hashlib
import io
import json
import math
import re
from datetime import date, datetime, timedelta

from history_archive import Archive, ArchiveError
from price_history import (
    KST,
    correct_historical_prices,
    is_sane_unit_metric,
    is_valid_unit_bucket_value,
)

MAX_BYTES = 64 * 1024 * 1024
OPTION = re.compile(r"(?:pid:(\d+):(?:vid|iid):[1-9]\d*|toss:([1-9]\d*):cfg:sku)")
SOURCE = re.compile(r"[a-z][a-z0-9_]{0,47}")


def _option_product_id(key):
    m = OPTION.fullmatch(key) if isinstance(key, str) else None
    return (m.group(1) or m.group(2) or "") if m else ""


def _valid_metric_fields(price, mt, mv, ub):
    if not isinstance(mt, str) or len(mt) > 32 or not isinstance(ub, str) or len(ub) > 48:
        return False
    if mv is None:
        return mt == "" and ub == ""
    if isinstance(mv, bool) or not isinstance(mv, (int, float)):
        return False
    mv_f = float(mv)
    if not math.isfinite(mv_f) or mv_f <= 0 or not mt:
        return False
    if not is_sane_unit_metric(mt, mv_f, price):
        return False
    if ub and not is_valid_unit_bucket_value(ub, mt, mv_f):
        return False
    return True


def _valid(row, start, end):
    if not isinstance(row, (list, tuple)) or len(row) not in (5, 8):
        return False
    key, shipping, day, price, source = row[:5]
    core_ok = (
        isinstance(key, str)
        and OPTION.fullmatch(key)
        and shipping in ("free", "wow_free", "paid")
        and isinstance(day, str)
        and start <= day <= end
        and date.fromisoformat(day).isoformat() == day
        and type(price) is int
        and price >= 1000
        and isinstance(source, str)
        and SOURCE.fullmatch(source)
        and source not in ("chart_seed", "d1_sync")
    )
    if not core_ok:
        return False
    if len(row) == 8:
        return _valid_metric_fields(price, row[5], row[6], row[7])
    return True


def _valid_sample_row(row, start, end):
    if not isinstance(row, (list, tuple)) or len(row) != 6:
        return False
    key, shipping, condition, day, low, samples = row
    return (
        isinstance(key, str)
        and bool(OPTION.fullmatch(key))
        and shipping in ("free", "wow_free", "paid")
        and isinstance(condition, str)
        and len(condition) <= 64
        and isinstance(day, str)
        and start <= day <= end
        and date.fromisoformat(day).isoformat() == day
        and type(low) is int
        and low >= 1000
        and type(samples) is int
        and 1 <= samples <= 500
    )


def _window(today):
    return (today - timedelta(days=30)).isoformat(), today.isoformat()


def export_prices(db, runner, today):
    start, end = _window(today)
    with db._connect() as conn:
        rows = conn.execute("""
            SELECT option_key, shipping_type, obs_date, total_price, source, product_id,
                   metric_type, metric_value, unit_bucket
            FROM price_observations
            WHERE obs_date BETWEEN ? AND ? AND total_price = sale_price + shipping_fee
              AND shipping_fee >= 0 AND sale_price > 0 AND source NOT IN ('chart_seed','d1_sync','')
            ORDER BY option_key, shipping_type, obs_date
        """, (start, end))
        values = []
        for r in rows:
            core = list(r[:5])
            if not _valid(core, start, end) or _option_product_id(r[0]) != str(r[5]):
                continue
            mt = str(r[6] or "").strip()
            mv = r[7]
            ub = str(r[8] or "").strip()
            if mt and mv is not None and not isinstance(mv, bool):
                mv_f = float(mv)
                if math.isfinite(mv_f) and mv_f > 0 and is_sane_unit_metric(mt, mv_f, core[3]):
                    if ub and not is_valid_unit_bucket_value(ub, mt, mv_f):
                        ub = ""
                    values.append(core + [mt, mv_f, ub])
                    continue
            values.append(core)
        sample_rows = []
        vs_cur = conn.execute("""
            SELECT option_key, shipping_type, condition, obs_date, low, samples
            FROM verified_samples
            WHERE obs_date BETWEEN ? AND ? AND low >= 1000 AND samples >= 1
            ORDER BY option_key, shipping_type, condition, obs_date
        """, (start, end))
        for sr in vs_cur:
            cand = [sr[0], sr[1], str(sr[2] or "")[:64], sr[3], int(sr[4]), min(500, int(sr[5]))]
            if _valid_sample_row(cand, start, end):
                sample_rows.append(cand)
    if not values:
        return None
    envelope = [1, runner, values, sample_rows] if sample_rows else [1, runner, values]
    payload = json.dumps(envelope, separators=(",", ":")).encode()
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
    parsed = json.loads(raw)
    if not isinstance(parsed, list) or len(parsed) not in (3, 4):
        raise ArchiveError("공유 가격 출처 확인 필요")
    schema, sender, rows = parsed[0], parsed[1], parsed[2]
    sample_rows_raw = parsed[3] if len(parsed) == 4 else []
    if schema != 1 or sender != runner or not rows or not isinstance(sample_rows_raw, list):
        raise ArchiveError("공유 가격 출처 확인 필요")
    start, end = _window(today)
    recent = [r for r in rows if isinstance(r, (list, tuple)) and len(r) in (5, 8) and isinstance(r[2], str) and r[2] >= start]
    if not recent or not all(_valid(row, start, end) for row in recent):
        raise ArchiveError("공유 가격 형식 오류")
    recent_samples = [
        sr for sr in sample_rows_raw
        if isinstance(sr, (list, tuple)) and len(sr) == 6 and isinstance(sr[3], str) and sr[3] >= start
    ]
    if recent_samples and not all(_valid_sample_row(sr, start, end) for sr in recent_samples):
        raise ArchiveError("공유 가격 표본 형식 오류")
    normalized = [
        (r[0], r[1], r[2], r[3], r[4], r[5], float(r[6]) if r[6] is not None else None, r[7])
        if len(r) == 8
        else (r[0], r[1], r[2], r[3], r[4], "", None, "")
        for r in recent
    ]
    with db._connect() as conn:
        # 상대 실행기의 이전 실측도 전체 관측 최저가 비교에 보존한다.
        conn.execute("DELETE FROM peer_prices WHERE obs_date >= ?", (start,))
        conn.executemany(
            """INSERT INTO peer_prices (
                option_key, shipping_type, obs_date, total_price, source,
                metric_type, metric_value, unit_bucket
            ) VALUES (?,?,?,?,?,?,?,?)""",
            normalized,
        )
        conn.execute("DELETE FROM peer_verified_samples WHERE obs_date >= ?", (start,))
        if recent_samples:
            conn.executemany(
                """INSERT OR REPLACE INTO peer_verified_samples (
                    option_key, shipping_type, condition, obs_date, low, samples
                ) VALUES (?,?,?,?,?,?)""",
                recent_samples,
            )
        correct_historical_prices(conn, peer_only=True)
        conn.execute("INSERT OR REPLACE INTO peer_sync VALUES (?,?)", (runner, digest))
    return len(normalized)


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
