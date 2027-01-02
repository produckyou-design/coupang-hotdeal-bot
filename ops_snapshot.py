"""변경 전후 운영 지표 스냅샷 수집·비교 모듈(로컬 JSONL 보관, Git 미추적).

사용법:
  py ops_snapshot.py record --tag pre_example --note "변경 전 기준선"
  py ops_snapshot.py list --limit 10
  py ops_snapshot.py compare --before pre_example --after post_example
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from typing import Any, Dict, List, Optional, Tuple

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
KST = timezone(timedelta(hours=9))

_DEFAULT_STORE_DIR = os.path.join(
    os.getenv("LOCALAPPDATA") or tempfile.gettempdir(),
    "coupang_local_runner",
)
DEFAULT_SNAPSHOT_FILE = os.getenv("OPS_SNAPSHOT_FILE") or os.path.join(
    _DEFAULT_STORE_DIR, "ops_snapshots.jsonl"
)
DEFAULT_PRICE_DB_FILE = os.path.join(_DEFAULT_STORE_DIR, "price_history.db")

_TOSS_RATING_RE = re.compile(r"⭐\s*([\d.]+)\s*·\s*리뷰\s*([\d,]+)\s*건")


def _safe_tag(tag: str) -> str:
    cleaned = re.sub(r"[^0-9A-Za-z가-힣_-]+", "_", str(tag or "manual").strip()).strip("_")
    return cleaned[:48] or "manual"


def _git_head_short() -> str:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=BASE_DIR,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        return out.decode("utf-8", errors="ignore").strip()
    except Exception:
        return ""


def _parse_iso_dt(raw: Any) -> Optional[datetime]:
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        return dt.astimezone(KST) if dt.tzinfo else dt.replace(tzinfo=KST)
    except Exception:
        return None


def _read_local_vbs_toss_enabled() -> Optional[bool]:
    vbs_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "run_local_kr_pusher.vbs")
    if not os.path.isfile(vbs_path):
        return None
    try:
        with open(vbs_path, "r", encoding="utf-8", errors="ignore") as f:
            txt = f.read()
        m = re.search(r'ENABLE_TOSS_DEALS["\']?\)?\s*[=:]\s*["\']?([01]|true|false)', txt, re.IGNORECASE)
        if m:
            return m.group(1).lower() in ("1", "true")
    except Exception:
        return None
    return None


def _collect_config() -> Dict[str, Any]:
    cfg: Dict[str, Any] = {}
    try:
        import push_deals  # type: ignore

        toss_proc_on = bool(getattr(push_deals, "ENABLE_TOSS_DEALS", False))
        toss_vbs_on = _read_local_vbs_toss_enabled() if not os.getenv("ENABLE_TOSS_DEALS") else None
        cfg.update(
            {
                "ENABLE_TOSS_DEALS": toss_proc_on if toss_vbs_on is None else bool(toss_vbs_on),
                "ENABLE_TOSS_DEALS_PROCESS": toss_proc_on,
                "DAILY_MAX_TOSS_DEALS": int(getattr(push_deals, "DAILY_MAX_TOSS_DEALS", 0) or 0),
                "NIGHT_MAX_TOSS_DEALS": int(getattr(push_deals, "NIGHT_MAX_TOSS_DEALS", 0) or 0),
                "TOSS_MAX_PER_RUN": int(getattr(push_deals, "TOSS_MAX_PER_RUN", 0) or 0),
                "TOSS_MIN_INTERVAL_MINUTES": int(getattr(push_deals, "TOSS_MIN_INTERVAL_MINUTES", 0) or 0),
                "GOLDBOX_NEAR_LOW_PCT": int(getattr(push_deals, "GOLDBOX_NEAR_LOW_PCT", 0) or 0),
                "DEALBAGO_MIN_DISCOUNT_RATE": int(getattr(push_deals, "DEALBAGO_MIN_DISCOUNT_RATE", 0) or 0),
                "ENABLE_RARITY_CAPTION_LINE": bool(getattr(push_deals, "ENABLE_RARITY_CAPTION_LINE", False)),
            }
        )
    except Exception:
        pass
    try:
        import toss_sharelink  # type: ignore

        tiers = getattr(toss_sharelink, "TOSS_RATING_TIERS", None)
        if tiers:
            cfg["TOSS_RATING_TIERS"] = ",".join(f"{int(r)}:{float(s):.1f}" for r, s in tiers)
        else:
            cfg["TOSS_RATING_TIERS"] = "flat_4.0_rev10"
        cfg["TOSS_MIN_REVIEWS_TRUSTED"] = int(getattr(toss_sharelink, "TOSS_MIN_REVIEWS_TRUSTED", 0) or 0)
        cfg["TOSS_MIN_REVIEWS_GENERAL"] = int(getattr(toss_sharelink, "TOSS_MIN_REVIEWS_GENERAL", 0) or 0)
    except Exception:
        cfg.setdefault("TOSS_RATING_TIERS", "unknown")
    return cfg


def _summarize_posts(posts: List[Dict[str, Any]]) -> Dict[str, Any]:
    total = 0
    coupang = 0
    toss = 0
    closed = 0
    by_category: Dict[str, int] = {}
    toss_scores: List[float] = []
    toss_reviews: List[int] = []
    below_43 = 0

    for post in posts or []:
        if not isinstance(post, dict):
            continue
        total += 1
        cap = str(post.get("caption") or "")
        items_raw = post.get("items")
        if items_raw is None and post.get("items_json"):
            try:
                items_raw = json.loads(str(post.get("items_json")))
            except Exception:
                items_raw = []
        items = items_raw if isinstance(items_raw, list) else []
        is_toss = ("[토스]" in cap) or any(
            isinstance(it, dict) and str(it.get("mall") or "").lower() == "toss"
            for it in items
        )
        if is_toss:
            toss += 1
            score = 0.0
            rev = 0
            m = _TOSS_RATING_RE.search(cap)
            if m:
                try:
                    score = float(m.group(1))
                    rev = int(m.group(2).replace(",", ""))
                except Exception:
                    score, rev = 0.0, 0
            elif items and isinstance(items[0], dict):
                try:
                    score = float(items[0].get("review_score") or 0.0)
                    rev = int(items[0].get("review_count") or 0)
                except Exception:
                    score, rev = 0.0, 0
            if score > 0:
                toss_scores.append(score)
                toss_reviews.append(rev)
                if score < 4.3:
                    below_43 += 1
        else:
            coupang += 1

        if post.get("closed") or "[마감]" in cap or (items and all(isinstance(it, dict) and it.get("closed") for it in items)):
            closed += 1

        cats = set()
        for it in items:
            if isinstance(it, dict):
                c = str(it.get("category") or "").strip().lower()
                if c:
                    cats.add(c)
        if not cats:
            cats.add("unknown")
        for c in cats:
            by_category[c] = by_category.get(c, 0) + 1

    toss_rating_stats = {
        "rated_count": len(toss_scores),
        "avg_score": round(sum(toss_scores) / len(toss_scores), 3) if toss_scores else 0.0,
        "min_score": round(min(toss_scores), 2) if toss_scores else 0.0,
        "avg_reviews": round(sum(toss_reviews) / len(toss_reviews), 1) if toss_reviews else 0.0,
        "below_43_count": below_43,
    }
    return {
        "total": total,
        "coupang": coupang,
        "toss": toss,
        "closed": closed,
        "by_category": dict(sorted(by_category.items())),
        "toss_rating_stats": toss_rating_stats,
    }


def _collect_posts(cur_dt: datetime) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    try:
        import click_tracker  # type: ignore

        posts = click_tracker.fetch_active_posted_messages(hours=168, limit=200) or []
    except Exception:
        posts = []
    cutoff_24h = cur_dt - timedelta(hours=24)
    posts_24h: List[Dict[str, Any]] = []
    for p in posts:
        dt = _parse_iso_dt(p.get("posted_at") or p.get("created_at"))
        if dt is not None and dt >= cutoff_24h:
            posts_24h.append(p)
    return _summarize_posts(posts_24h), _summarize_posts(posts)


def _compact_funnel(raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        return {"runs": 0, "sources": {}}
    src_out: Dict[str, Any] = {}
    for src, vals in (raw.get("sources") or {}).items():
        if not isinstance(vals, dict):
            continue
        src_out[str(src)] = {
            "found": int(vals.get("found", 0) or 0),
            "new": int(vals.get("new", 0) or 0),
            "price_ok": int(vals.get("price_ok", 0) or 0),
            "passed": int(vals.get("passed", 0) or 0),
            "blocked": int(vals.get("blocked", 0) or 0),
            "reasons": {
                str(k): int(v or 0)
                for k, v in (vals.get("reasons") or {}).items()
                if int(v or 0) > 0
            },
        }
    return {"runs": int(raw.get("runs", 0) or 0), "sources": src_out}


def _collect_coupang_window(api: Any, start_str: str, end_str: str) -> Dict[str, int]:
    out = {
        "clicks": 0,
        "orders": 0,
        "cancels": 0,
        "gmv": 0,
        "commission": 0,
        "direct_gmv": 0,
        "basket_gmv": 0,
    }
    try:
        comm_res = api.get_commission_report(start_str, end_str)
        rows = (comm_res or {}).get("data") or []
        if isinstance(rows, list):
            for r in rows:
                if not isinstance(r, dict):
                    continue
                out["clicks"] += int(r.get("click", 0) or 0)
                out["orders"] += int(r.get("order", 0) or 0)
                out["cancels"] += int(r.get("cancel", 0) or 0)
                out["gmv"] += int(round(float(r.get("gmv", 0) or 0)))
                out["commission"] += int(round(float(r.get("commission", 0) or 0)))
    except Exception:
        pass
    try:
        ord_res = api.get_order_report(start_str, end_str)
        ord_rows = (ord_res or {}).get("data") or []
        if isinstance(ord_rows, list):
            for r in ord_rows:
                if not isinstance(r, dict):
                    continue
                gmv = int(round(float(r.get("gmv", 0) or 0)))
                ctag = str(r.get("ctag") or "").strip()
                pid = str(r.get("productId") or "").strip()
                if ctag and pid and ctag == pid:
                    out["direct_gmv"] += gmv
                else:
                    out["basket_gmv"] += gmv
    except Exception:
        pass
    return out


def _collect_coupang_metrics(cur_dt: datetime) -> Tuple[Dict[str, int], Dict[str, int]]:
    empty = {
        "clicks": 0,
        "orders": 0,
        "cancels": 0,
        "gmv": 0,
        "commission": 0,
        "direct_gmv": 0,
        "basket_gmv": 0,
    }
    try:
        import coupang_api  # type: ignore

        api = coupang_api.CoupangPartnersAPI()
    except Exception:
        return dict(empty), dict(empty)
    end_str = cur_dt.strftime("%Y%m%d")
    start_7d = (cur_dt - timedelta(days=6)).strftime("%Y%m%d")
    start_mtd = cur_dt.replace(day=1).strftime("%Y%m%d")
    return (
        _collect_coupang_window(api, start_7d, end_str),
        _collect_coupang_window(api, start_mtd, end_str),
    )


def _collect_toss_window(start_iso: str, end_iso: str) -> Dict[str, int]:
    out = {"clicks": 0, "orders": 0, "gmv": 0, "expected_commission": 0}
    try:
        import toss_sharelink  # type: ignore

        if not toss_sharelink.is_configured():
            return out
        perf = toss_sharelink.fetch_toss_performance(start_iso, end_iso) or {}
        s = perf.get("summary") or {}
        out["clicks"] = int(s.get("click_count") or 0)
        out["orders"] = int(s.get("sold_quantity") or 0)
        out["gmv"] = int(s.get("net_payment_amount") or 0)
        out["expected_commission"] = int(s.get("expected_commission") or 0)
    except Exception:
        pass
    return out


def _collect_toss_metrics(cur_dt: datetime) -> Tuple[Dict[str, int], Dict[str, int]]:
    end_iso = cur_dt.strftime("%Y-%m-%d")
    start_7d = (cur_dt - timedelta(days=6)).strftime("%Y-%m-%d")
    start_mtd = cur_dt.replace(day=1).strftime("%Y-%m-%d")
    return (
        _collect_toss_window(start_7d, end_iso),
        _collect_toss_window(start_mtd, end_iso),
    )


def _collect_published_counts_from_db(
    cur_dt: datetime,
    price_db_path: Optional[str] = None,
) -> Tuple[Dict[str, int], Dict[str, int]]:
    empty = {"total": 0, "coupang": 0, "toss": 0}
    path = price_db_path or DEFAULT_PRICE_DB_FILE
    if not path or not os.path.exists(path):
        return dict(empty), dict(empty)
    cutoff_24h = cur_dt - timedelta(hours=24)
    cutoff_7d = cur_dt - timedelta(days=7)
    out_24h = dict(empty)
    out_7d = dict(empty)
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5.0)
        try:
            cur = conn.cursor()
            cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='publication_history'")
            if not cur.fetchone():
                return out_24h, out_7d
            rows = cur.execute(
                "SELECT option_key, published_at FROM publication_history WHERE COALESCE(track, '') != 'D1'"
            ).fetchall()
            for opt_key, pub_at in rows:
                dt = _parse_iso_dt(pub_at)
                if dt is None or dt < cutoff_7d:
                    continue
                is_toss = str(opt_key or "").startswith("toss:")
                key = "toss" if is_toss else "coupang"
                out_7d["total"] += 1
                out_7d[key] += 1
                if dt >= cutoff_24h:
                    out_24h["total"] += 1
                    out_24h[key] += 1
        finally:
            conn.close()
    except Exception:
        pass
    return out_24h, out_7d


def _collect_price_db_stats(
    price_db_path: Optional[str] = None,
    *,
    now_dt: Optional[datetime] = None,
) -> Dict[str, Any]:
    path = price_db_path or DEFAULT_PRICE_DB_FILE
    cur_dt = now_dt if isinstance(now_dt, datetime) else datetime.now(KST)
    cur_dt = cur_dt.astimezone(KST) if cur_dt.tzinfo else cur_dt.replace(tzinfo=KST)
    since_date = (cur_dt - timedelta(days=30)).strftime("%Y-%m-%d")
    today_str = cur_dt.strftime("%Y-%m-%d")
    empty_tbl = {"total_rows": 0, "ge_3d": 0, "ge_5d": 0}
    baseline_summary: Dict[str, Any] = {
        "window_days": 30,
        "price_observations": dict(empty_tbl),
        "peer_prices": dict(empty_tbl),
        "comparison_prices": dict(empty_tbl),
    }
    out: Dict[str, Any] = {
        "total_rows": 0,
        "coupang_products": 0,
        "toss_rows": 0,
        "toss_products": 0,
        "baseline_summary": baseline_summary,
    }
    if not path or not os.path.exists(path):
        return out
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5.0)
        try:
            cur = conn.cursor()
            cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='price_observations'")
            if not cur.fetchone():
                return out
            row = cur.execute(
                """
                SELECT
                    COUNT(*),
                    COUNT(DISTINCT CASE WHEN option_key NOT LIKE 'toss:%' THEN option_key END),
                    SUM(CASE WHEN option_key LIKE 'toss:%' THEN 1 ELSE 0 END),
                    COUNT(DISTINCT CASE WHEN option_key LIKE 'toss:%' THEN option_key END)
                FROM price_observations
                """
            ).fetchone()
            if row:
                out["total_rows"] = int(row[0] or 0)
                out["coupang_products"] = int(row[1] or 0)
                out["toss_rows"] = int(row[2] or 0)
                out["toss_products"] = int(row[3] or 0)

            existing = {
                str(r[0])
                for r in cur.execute(
                    "SELECT name FROM sqlite_master WHERE type IN ('table', 'view')"
                ).fetchall()
            }
            for table in ("price_observations", "peer_prices", "comparison_prices"):
                if table not in existing:
                    continue
                total_rows = int(
                    cur.execute(
                        f"SELECT COUNT(*) FROM {table} WHERE obs_date BETWEEN ? AND ? AND total_price >= 1000",
                        (since_date, today_str),
                    ).fetchone()[0]
                    or 0
                )
                agg = cur.execute(
                    f"""
                    SELECT
                        SUM(CASE WHEN d_cnt >= 3 THEN 1 ELSE 0 END),
                        SUM(CASE WHEN d_cnt >= 5 THEN 1 ELSE 0 END)
                    FROM (
                        SELECT option_key, COUNT(DISTINCT obs_date) AS d_cnt
                        FROM {table}
                        WHERE obs_date BETWEEN ? AND ?
                          AND total_price >= 1000
                          AND shipping_type IN ('free', 'wow_free', 'paid')
                        GROUP BY option_key
                    )
                    """,
                    (since_date, today_str),
                ).fetchone()
                baseline_summary[table] = {
                    "total_rows": total_rows,
                    "ge_3d": int((agg[0] if agg else 0) or 0),
                    "ge_5d": int((agg[1] if agg else 0) or 0),
                }
        finally:
            conn.close()
    except Exception:
        pass
    out["baseline_summary"] = baseline_summary
    return out


def _collect_enuri_health() -> Dict[str, Any]:
    try:
        import enuri_market  # type: ignore

        data = enuri_market.get_run_health()
        return dict(data) if isinstance(data, dict) else {}
    except Exception:
        return {}


def _collect_channel_and_users() -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    channel = {"subscribers": 0, "delta_24h": 0, "delta_7d": 0}
    users_dm = {
        "total_users": 0,
        "category_users": 0,
        "keyword_users": 0,
        "dm_sent_7d": 0,
        "dm_blocked_7d": 0,
    }
    search_budget = {"used_60m": 0, "cap": 9, "by_purpose": {}, "cooling_down": False}
    try:
        import click_tracker  # type: ignore

        mem = click_tracker.fetch_channel_member_stats() or {}
        if isinstance(mem, dict):
            cur_cnt = int(mem.get("current_count") or mem.get("count") or mem.get("subscribers") or 0)
            d24 = mem.get("delta_24h")
            if d24 is None:
                d24 = mem.get("change_24h")
            if d24 is None:
                d24 = mem.get("today_net")
            d7 = mem.get("delta_7d")
            if d7 is None:
                d7 = mem.get("change_7d")
            if d7 is None and isinstance(mem.get("history"), list) and mem["history"]:
                rows = [r for r in mem["history"] if isinstance(r, dict) and r.get("kst_date")]
                if rows:
                    oldest = min(rows, key=lambda r: str(r.get("kst_date")))
                    base = int(oldest.get("start_count") or oldest.get("latest_count") or cur_cnt)
                    d7 = cur_cnt - base
            channel = {
                "subscribers": cur_cnt,
                "delta_24h": int(d24 or 0),
                "delta_7d": int(d7 or 0),
            }
        ust = click_tracker.fetch_admin_user_stats() or {}
        if isinstance(ust, dict):
            ov = ust.get("overview") if isinstance(ust.get("overview"), dict) else ust
            dm = ust.get("dm_7d") if isinstance(ust.get("dm_7d"), dict) else ust
            users_dm = {
                "total_users": int(
                    ov.get("total_users")
                    or ov.get("unique_users")
                    or ov.get("bot_users")
                    or ov.get("alert_users_total")
                    or 0
                ),
                "category_users": int(ov.get("category_users") or ov.get("cat_users") or 0),
                "keyword_users": int(ov.get("keyword_users") or ov.get("kw_users") or 0),
                "dm_sent_7d": int(dm.get("sent_7d") or dm.get("sent") or ov.get("dm_sent_7d") or 0),
                "dm_blocked_7d": int(dm.get("blocked_7d") or dm.get("blocked") or ov.get("dm_blocked_7d") or 0),
            }
            p24_meta = ust.get("posts_24h")
            if isinstance(p24_meta, dict) and ("coupang_posts" in p24_meta or "toss_posts" in p24_meta):
                users_dm["_posts_24h_meta"] = dict(p24_meta)
            p7_meta = ust.get("posts_7d")
            if isinstance(p7_meta, dict) and (
                int(p7_meta.get("posts") or 0) > 0
                or "coupang_posts" in p7_meta
                or "toss_posts" in p7_meta
            ):
                users_dm["_posts_7d_meta"] = dict(p7_meta)
        sb = click_tracker.fetch_search_budget_status() or {}
        if isinstance(sb, dict) and sb.get("ok"):
            search_budget = {
                "used_60m": int(sb.get("used_60m") or 0),
                "cap": int(sb.get("cap") or 9),
                "by_purpose": {
                    str(k): int(v or 0) for k, v in (sb.get("by_purpose") or {}).items()
                },
                "cooling_down": bool(sb.get("cooling_down")),
            }
    except Exception:
        pass
    return channel, users_dm, search_budget


def _post_summary_from_meta(meta: Dict[str, Any]) -> Dict[str, Any]:
    coupang = int(meta.get("coupang_posts") or 0)
    toss = int(meta.get("toss_posts") or 0)
    total = int(meta.get("posts") or (coupang + toss))
    if coupang + toss != total:
        total = coupang + toss
    raw_rs = meta.get("toss_rating_stats")
    rs = raw_rs if isinstance(raw_rs, dict) else {}
    raw_cats = meta.get("by_category")
    cats = (
        {str(k): int(v or 0) for k, v in sorted(raw_cats.items())}
        if isinstance(raw_cats, dict)
        else {}
    )
    return {
        "total": total,
        "coupang": coupang,
        "toss": toss,
        "closed": int(meta.get("closed_posts") or 0),
        "by_category": cats,
        "toss_rating_stats": {
            "rated_count": int(rs.get("rated_count") or 0),
            "avg_score": float(rs.get("avg_score") or 0.0),
            "min_score": float(rs.get("min_score") or 0.0),
            "avg_reviews": float(rs.get("avg_reviews") or 0.0),
            "below_43_count": int(rs.get("below_43_count") or 0),
        },
    }


def collect_snapshot(
    tag: str = "manual",
    note: str = "",
    *,
    price_db_path: Optional[str] = None,
    now_dt: Optional[datetime] = None,
) -> Dict[str, Any]:
    cur_dt = now_dt if isinstance(now_dt, datetime) else datetime.now(KST)
    cur_dt = cur_dt.astimezone(KST) if cur_dt.tzinfo else cur_dt.replace(tzinfo=KST)
    safe_t = _safe_tag(tag)
    snap_id = f"{cur_dt.strftime('%Y%m%d_%H%M%S')}_{safe_t}"

    channel, users_dm, search_budget = _collect_channel_and_users()
    p24_meta = users_dm.pop("_posts_24h_meta", None) if isinstance(users_dm, dict) else None
    p7_meta = users_dm.pop("_posts_7d_meta", None) if isinstance(users_dm, dict) else None
    if isinstance(p7_meta, dict) and ("coupang_posts" in p7_meta or "toss_posts" in p7_meta):
        posts_7d = _post_summary_from_meta(p7_meta)
        posts_24h = (
            _post_summary_from_meta(p24_meta)
            if isinstance(p24_meta, dict)
            else _collect_posts(cur_dt)[0]
        )
    else:
        posts_24h, posts_7d = _collect_posts(cur_dt)
        if isinstance(p7_meta, dict) and int(p7_meta.get("posts") or 0) > int(posts_7d.get("total") or 0):
            posts_7d["total"] = int(p7_meta["posts"])
            posts_7d["closed"] = int(p7_meta.get("closed_posts") or 0)
    try:
        import click_tracker  # type: ignore

        funnel_1d = _compact_funnel(click_tracker.fetch_source_funnel(days=1))
        funnel_7d = _compact_funnel(click_tracker.fetch_source_funnel(days=7))
    except Exception:
        funnel_1d = {"runs": 0, "sources": {}}
        funnel_7d = {"runs": 0, "sources": {}}

    coupang_7d, coupang_mtd = _collect_coupang_metrics(cur_dt)
    toss_7d, toss_mtd = _collect_toss_metrics(cur_dt)
    price_db = _collect_price_db_stats(price_db_path, now_dt=cur_dt)
    published_24h, published_7d = _collect_published_counts_from_db(cur_dt, price_db_path)
    enuri_health = _collect_enuri_health()

    return {
        "meta": {
            "id": snap_id,
            "ts_kst": cur_dt.isoformat(),
            "date_kst": cur_dt.strftime("%Y-%m-%d"),
            "tag": safe_t,
            "note": str(note or "").strip(),
            "git_head": _git_head_short(),
        },
        "config": _collect_config(),
        "channel": channel,
        "users_dm": users_dm,
        "posts_24h": posts_24h,
        "posts_7d": posts_7d,
        "published_24h": published_24h,
        "published_7d": published_7d,
        "funnel_1d": funnel_1d,
        "funnel_7d": funnel_7d,
        "search_budget": search_budget,
        "coupang_7d": coupang_7d,
        "coupang_mtd": coupang_mtd,
        "toss_7d": toss_7d,
        "toss_mtd": toss_mtd,
        "price_db": price_db,
        "enuri_health": enuri_health,
    }


def load_snapshots(snapshot_file: Optional[str] = None) -> List[Dict[str, Any]]:
    path = snapshot_file or DEFAULT_SNAPSHOT_FILE
    if not path or not os.path.exists(path):
        return []
    out: List[Dict[str, Any]] = []
    try:
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                    if isinstance(obj, dict):
                        out.append(obj)
                except Exception:
                    continue
    except Exception:
        return []
    return out


def record_snapshot(
    tag: str = "manual",
    note: str = "",
    *,
    snapshot_file: Optional[str] = None,
    price_db_path: Optional[str] = None,
    now_dt: Optional[datetime] = None,
) -> Dict[str, Any]:
    path = snapshot_file or DEFAULT_SNAPSHOT_FILE
    snap = collect_snapshot(tag=tag, note=note, price_db_path=price_db_path, now_dt=now_dt)
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(snap, ensure_ascii=False) + "\n")
    return snap


def record_daily_snapshot_if_due(
    *,
    now_dt: Optional[datetime] = None,
    snapshot_file: Optional[str] = None,
    price_db_path: Optional[str] = None,
    force: bool = False,
) -> bool:
    cur_dt = now_dt if isinstance(now_dt, datetime) else datetime.now(KST)
    cur_dt = cur_dt.astimezone(KST) if cur_dt.tzinfo else cur_dt.replace(tzinfo=KST)
    if not force and cur_dt.hour < 23:
        return False
    today_iso = cur_dt.strftime("%Y-%m-%d")
    for snap in load_snapshots(snapshot_file=snapshot_file):
        meta = snap.get("meta") or {}
        if meta.get("tag") == "daily" and meta.get("date_kst") == today_iso:
            return False
    record_snapshot(
        tag="daily",
        note="일일 자동 스냅샷",
        snapshot_file=snapshot_file,
        price_db_path=price_db_path,
        now_dt=cur_dt,
    )
    return True


def _get_nested(d: Dict[str, Any], path: Tuple[str, ...], default: float = 0.0) -> float:
    cur: Any = d
    for k in path:
        if not isinstance(cur, dict):
            return default
        cur = cur.get(k)
    try:
        return float(cur if cur is not None else default)
    except Exception:
        return default


def compare_snapshots(before: Dict[str, Any], after: Dict[str, Any]) -> Dict[str, Any]:
    metric_specs: List[Tuple[str, Tuple[str, ...]]] = [
        ("subscribers", ("channel", "subscribers")),
        ("dm_sent_7d", ("users_dm", "dm_sent_7d")),
        ("dm_blocked_7d", ("users_dm", "dm_blocked_7d")),
        ("posts_24h_total", ("posts_24h", "total")),
        ("posts_24h_coupang", ("posts_24h", "coupang")),
        ("posts_24h_toss", ("posts_24h", "toss")),
        ("posts_7d_total", ("posts_7d", "total")),
        ("posts_7d_coupang", ("posts_7d", "coupang")),
        ("posts_7d_toss", ("posts_7d", "toss")),
        ("published_24h_coupang", ("published_24h", "coupang")),
        ("published_24h_toss", ("published_24h", "toss")),
        ("published_7d_coupang", ("published_7d", "coupang")),
        ("published_7d_toss", ("published_7d", "toss")),
        ("toss_24h_avg_score", ("posts_24h", "toss_rating_stats", "avg_score")),
        ("toss_24h_min_score", ("posts_24h", "toss_rating_stats", "min_score")),
        ("toss_24h_below_43", ("posts_24h", "toss_rating_stats", "below_43_count")),
        ("toss_7d_avg_score", ("posts_7d", "toss_rating_stats", "avg_score")),
        ("toss_funnel_1d_found", ("funnel_1d", "sources", "toss", "found")),
        ("toss_funnel_1d_passed", ("funnel_1d", "sources", "toss", "passed")),
        ("toss_funnel_1d_low_rating", ("funnel_1d", "sources", "toss", "reasons", "low_rating")),
        ("coupang_7d_clicks", ("coupang_7d", "clicks")),
        ("coupang_7d_orders", ("coupang_7d", "orders")),
        ("coupang_7d_gmv", ("coupang_7d", "gmv")),
        ("coupang_7d_commission", ("coupang_7d", "commission")),
        ("coupang_mtd_clicks", ("coupang_mtd", "clicks")),
        ("coupang_mtd_orders", ("coupang_mtd", "orders")),
        ("coupang_mtd_gmv", ("coupang_mtd", "gmv")),
        ("coupang_mtd_commission", ("coupang_mtd", "commission")),
        ("toss_7d_clicks", ("toss_7d", "clicks")),
        ("toss_7d_orders", ("toss_7d", "orders")),
        ("toss_7d_gmv", ("toss_7d", "gmv")),
        ("toss_7d_commission", ("toss_7d", "expected_commission")),
        ("toss_mtd_clicks", ("toss_mtd", "clicks")),
        ("toss_mtd_orders", ("toss_mtd", "orders")),
        ("toss_mtd_commission", ("toss_mtd", "expected_commission")),
        ("price_db_toss_products", ("price_db", "toss_products")),
    ]
    metrics: Dict[str, Dict[str, Any]] = {}
    for key, path in metric_specs:
        b = _get_nested(before, path)
        a = _get_nested(after, path)
        delta = round(a - b, 3)
        metrics[key] = {"before": b, "after": a, "delta": delta}

    b_cfg = before.get("config") or {}
    a_cfg = after.get("config") or {}
    config_diffs: Dict[str, Dict[str, Any]] = {}
    for k in sorted(set(b_cfg.keys()) | set(a_cfg.keys())):
        if b_cfg.get(k) != a_cfg.get(k):
            config_diffs[k] = {"before": b_cfg.get(k), "after": a_cfg.get(k)}

    return {
        "before_meta": before.get("meta") or {},
        "after_meta": after.get("meta") or {},
        "metrics": metrics,
        "config_diffs": config_diffs,
    }


def _fmt_num(val: float) -> str:
    if abs(val - round(val)) < 1e-6:
        return f"{int(round(val)):,}"
    return f"{val:.2f}"


def format_comparison_text(before: Dict[str, Any], after: Dict[str, Any]) -> str:
    diff = compare_snapshots(before, after)
    bm = diff["before_meta"]
    am = diff["after_meta"]
    lines = [
        f"비교: [{bm.get('tag', '?')}] {bm.get('ts_kst', '')[:16]} -> [{am.get('tag', '?')}] {am.get('ts_kst', '')[:16]}",
    ]
    if diff["config_diffs"]:
        lines.append("설정 변화:")
        for k, v in diff["config_diffs"].items():
            lines.append(f"  - {k}: {v['before']} -> {v['after']}")
    else:
        lines.append("설정 변화: 없음")

    labels = [
        ("subscribers", "구독자"),
        ("posts_24h_total", "24시간 전체 글"),
        ("posts_24h_coupang", "24시간 쿠팡 글"),
        ("posts_24h_toss", "24시간 토스 글"),
        ("published_24h_coupang", "실발행 24h 쿠팡"),
        ("published_24h_toss", "실발행 24h 토스"),
        ("toss_24h_avg_score", "토스 24h 평균 평점"),
        ("toss_24h_min_score", "토스 24h 최저 평점"),
        ("toss_24h_below_43", "토스 24h 4.3 미만 건수"),
        ("toss_funnel_1d_found", "토스 퍼널 발견"),
        ("toss_funnel_1d_passed", "토스 퍼널 발행"),
        ("toss_funnel_1d_low_rating", "토스 퍼널 평점미달"),
        ("coupang_7d_clicks", "쿠팡 7일 클릭"),
        ("coupang_7d_orders", "쿠팡 7일 주문"),
        ("coupang_7d_gmv", "쿠팡 7일 매출"),
        ("coupang_7d_commission", "쿠팡 7일 수익"),
        ("toss_7d_clicks", "토스 7일 클릭"),
        ("toss_7d_orders", "토스 7일 주문"),
        ("toss_7d_commission", "토스 7일 예상수익"),
        ("dm_sent_7d", "7일 DM 발송"),
        ("dm_blocked_7d", "7일 DM 차단"),
        ("price_db_toss_products", "토스 가격DB 상품수"),
    ]
    lines.append("지표 변화:")
    for key, label in labels:
        m = diff["metrics"][key]
        sign = "+" if m["delta"] > 0 else ""
        lines.append(
            f"  - {label}: {_fmt_num(m['before'])} -> {_fmt_num(m['after'])} ({sign}{_fmt_num(m['delta'])})"
        )
    return "\n".join(lines)


def _find_snapshot(snaps: List[Dict[str, Any]], key: str) -> Optional[Dict[str, Any]]:
    for s in reversed(snaps):
        meta = s.get("meta") or {}
        if meta.get("id") == key or meta.get("tag") == key:
            return s
    return None


def main(argv: Optional[List[str]] = None) -> int:
    try:
        from dotenv import load_dotenv

        load_dotenv(os.path.join(BASE_DIR, ".env"), override=False)
    except Exception:
        pass

    parser = argparse.ArgumentParser(description="핫딜 운영 지표 전후 스냅샷 도구")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_rec = sub.add_parser("record", help="현재 운영 지표 스냅샷 저장")
    p_rec.add_argument("--tag", default="manual")
    p_rec.add_argument("--note", default="")

    p_list = sub.add_parser("list", help="저장된 스냅샷 목록")
    p_list.add_argument("--limit", type=int, default=15)

    p_cmp = sub.add_parser("compare", help="두 스냅샷 비교")
    p_cmp.add_argument("--before", default="")
    p_cmp.add_argument("--after", default="")

    args = parser.parse_args(argv)
    if args.cmd == "record":
        snap = record_snapshot(tag=args.tag, note=args.note)
        print(json.dumps(snap, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "list":
        snaps = load_snapshots()
        for s in snaps[-max(1, args.limit) :]:
            m = s.get("meta") or {}
            print(f"{m.get('id')} | {m.get('ts_kst','')[:16]} | head={m.get('git_head','')} | {m.get('note','')}")
        return 0
    if args.cmd == "compare":
        snaps = load_snapshots()
        if len(snaps) < 2 and not (args.before and args.after):
            print("비교할 스냅샷이 2개 미만입니다.", file=sys.stderr)
            return 1
        before = _find_snapshot(snaps, args.before) if args.before else snaps[-2]
        after = _find_snapshot(snaps, args.after) if args.after else snaps[-1]
        if before is None or after is None:
            print("지정한 스냅샷을 찾지 못했습니다.", file=sys.stderr)
            return 1
        print(format_comparison_text(before, after))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
