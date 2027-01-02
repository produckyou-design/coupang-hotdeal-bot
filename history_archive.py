"""가격·송출 SQLite의 일관된 스냅샷을 비공개 R2와 동기화한다."""
import gzip
import hashlib
import os
import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

import requests


class ArchiveError(RuntimeError):
    pass


def readonly(path):
    return closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=15))


def inspect_db(path):
    with readonly(path) as db:
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ArchiveError("SQLite 무결성 오류")
        db.execute("SELECT option_key,obs_date,shipping_type,total_price FROM price_observations LIMIT 0")
        db.execute("SELECT option_key,published_at,sale_price FROM published_prices LIMIT 0")
        events = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='publication_history'").fetchone()
        tables = ["price_observations", "published_prices"]
        if events:
            tables.append("publication_history")
        counts = [db.execute("SELECT count(*) FROM " + table).fetchone()[0] for table in tables]
        if not counts[0]:
            raise ArchiveError("빈 관측 DB")
        return tuple(counts if events else counts + [0])


def _digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _snapshot(source, folder):
    copy = folder / "snapshot.db"
    with readonly(source) as src, closing(sqlite3.connect(copy)) as dst:
        src.backup(dst)
        dst.execute("PRAGMA journal_mode=DELETE")
    counts = inspect_db(copy)
    archive = folder / "snapshot.gz"
    with copy.open("rb") as f, gzip.open(archive, "wb", compresslevel=3) as out:
        shutil.copyfileobj(f, out)
    return archive, counts


def _counts(response):
    counts = tuple(map(int, response.headers["X-History"].split(",")))
    if len(counts) != 3 or counts[0] <= 0 or min(counts) < 0:
        raise ArchiveError("잘못된 보존본 정보")
    return counts


class Archive:
    def __init__(self, path, runner):
        if runner not in ("pc", "cloud"):
            raise ValueError("실행기 확인 필요")
        self.path = Path(path).resolve()
        base = os.environ["CLICK_TRACKER_BASE_URL"].rstrip("/")
        if not base.startswith("https://") or not os.environ.get("CLICK_TRACKER_API_KEY"):
            raise ArchiveError("백업 인증 설정 누락")
        self.url = base + "/api/history/" + runner + "/"
        self.previous = None

    def _receipt(self):
        with readonly(self.path) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='archive_receipt'").fetchone():
                row = db.execute("SELECT etag FROM archive_receipt WHERE id=1").fetchone()
                return row[0] if row else None
        return None

    def _remember(self, etag):
        with closing(sqlite3.connect(self.path, timeout=15)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS archive_receipt(id INTEGER PRIMARY KEY, etag TEXT)")
            db.execute("INSERT OR REPLACE INTO archive_receipt VALUES(1, ?)", (etag,))

    def _request(self, method, slot="latest", **kwargs):
        headers = kwargs.pop("headers", {})
        headers["Authorization"] = "Bearer " + os.environ["CLICK_TRACKER_API_KEY"]
        response = requests.request(method, self.url + slot, headers=headers, timeout=(5, 45),
                                    allow_redirects=False, **kwargs)
        if response.status_code == 404 and method == "HEAD":
            return None
        if response.status_code not in (200, 204):
            raise ArchiveError(f"저장소 응답 오류 {response.status_code}")
        return response

    def prepare(self):
        """DB 생성 전에 호출한다. 정상 DB는 네트워크 장애 중에도 계속 수집한다."""
        current = None
        if self.path.is_file() and self.path.stat().st_size:
            try:
                current = inspect_db(self.path)
            except sqlite3.DatabaseError as exc:
                if getattr(exc, "sqlite_errorcode", None) not in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
                    raise
            except ArchiveError:
                pass
        remote = self._request("HEAD")
        if remote is None:
            if current is None:
                raise ArchiveError("원본과 누적 보존본이 모두 없음")
            self.previous = "empty"
            return "initial"
        counts = _counts(remote)
        etag = remote.headers["ETag"]
        stale = current is not None and self._receipt() not in (None, etag)
        if current is None or stale or any(a < b for a, b in zip(current, counts)):
            self.restore(expected=etag, current=current)
            self._remember(etag)
            status = "restored"
        else:
            status = "ready"
        self.previous = etag
        return status

    def restore(self, slot="latest", *, expected=None, current=None):
        """검증을 마친 사본만 원자 교체한다. 기존 파일은 덮어쓰기 전에 별도 보존한다."""
        with tempfile.TemporaryDirectory(dir=self.path.parent) as directory:
            folder = Path(directory)
            archive = folder / "restore.gz"
            copy = folder / "restore.db"
            with self._request("GET", slot, stream=True) as response:
                if expected and response.headers["ETag"] != expected:
                    raise ArchiveError("복구 중 버전 변경")
                with archive.open("wb") as out:
                    for chunk in response.iter_content(262144):
                        out.write(chunk)
                if _digest(archive) != response.headers["X-Digest"]:
                    raise ArchiveError("백업 체크섬 불일치")
                with gzip.open(archive, "rb") as f, copy.open("wb") as out:
                    shutil.copyfileobj(f, out)
                counts = inspect_db(copy)
                if counts != _counts(response):
                    raise ArchiveError("복구 행 수 불일치")
            if self.path.exists():
                if current is not None:
                    _check_subset(self.path, copy)
                # 손상본도 원인 분석·수동 복원을 위해 보존하되 최신 3개만 유지한다.
                saved = Path(tempfile.mkdtemp(prefix=".history-recovery-", dir=self.path.parent))
                shutil.copy2(self.path, saved / self.path.name)
                for suffix in ("-wal", "-shm", "-journal"):
                    sidecar = Path(str(self.path) + suffix)
                    if sidecar.exists():
                        sidecar.replace(saved / sidecar.name)
                recoveries = sorted(
                    (p for p in self.path.parent.glob(".history-recovery-*") if p.is_dir()),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
                for old_rec in recoveries[3:]:
                    shutil.rmtree(old_rec, ignore_errors=True)
            elif any(Path(str(self.path) + s).exists() for s in ("-wal", "-shm", "-journal")):
                raise ArchiveError("분리된 SQLite 저널 확인 필요")
            copy.replace(self.path)
            return counts

    def backup(self):
        if not self.previous:
            raise ArchiveError("복구 상태 확인 필요")
        with tempfile.TemporaryDirectory() as directory:
            archive, counts = _snapshot(self.path, Path(directory))
            digest = _digest(archive)
            headers = {"X-Previous": self.previous, "X-History": ",".join(map(str, counts)),
                       "X-Digest": digest, "Content-Type": "application/octet-stream"}
            with archive.open("rb") as data:
                self._request("PUT", headers=headers, data=data)
            remote = self._request("HEAD")
            if remote is None or _counts(remote) != counts or remote.headers["X-Digest"] != digest:
                raise ArchiveError("저장 후 검증 실패")
            self.previous = remote.headers["ETag"]
            self._remember(self.previous)
            return counts


def _check_subset(old, new):
    """캐시가 뒤처져도 로컬에만 있는 가격·송출 이력은 버리지 않는다."""
    with readonly(old) as db:
        db.execute("ATTACH DATABASE ? AS dest", (new.as_uri() + "?mode=ro",))
        verified = ""
        if db.execute("SELECT 1 FROM dest.sqlite_master WHERE name='price_corrections'").fetchone():
            verified = """AND NOT EXISTS (
                SELECT 1 FROM dest.price_corrections x WHERE x.observation_id=n.id
                  AND x.old_price=p.total_price AND x.confirmed_price=n.total_price
                  AND p.source=n.source AND p.shipping_fee=n.shipping_fee
            )"""
        if db.execute(f"""
            SELECT 1 FROM main.price_observations p
            LEFT JOIN dest.price_observations n USING(option_key,obs_date,shipping_type)
            WHERE n.total_price IS NULL OR
                  (p.source NOT IN ('chart_seed','d1_sync') AND
                   ((n.total_price > p.total_price {verified}) OR n.source IN ('chart_seed','d1_sync'))) LIMIT 1
        """).fetchone():
            raise ArchiveError("별도 가격 이력 발견")
        for table in ("published_prices", "publication_history"):
            if db.execute("SELECT 1 FROM main.sqlite_master WHERE name=?", (table,)).fetchone():
                if db.execute(f"""
                    SELECT option_key, published_at, sale_price, total_price FROM main.{table}
                    EXCEPT SELECT option_key, published_at, sale_price, total_price FROM dest.publication_history
                    LIMIT 1
                """).fetchone():
                    raise ArchiveError("별도 송출 이력 발견")


def begin(path, runner):
    archive = Archive(path, runner)
    try:
        status = archive.prepare()
    except (requests.RequestException, ArchiveError) as error:
        # 저장소 장애 중에도 정상 원본은 계속 사용한다. 빈 DB를 새로 만들지 않는다.
        if isinstance(error, ArchiveError) and not str(error).startswith("저장소 응답 오류"):
            raise
        inspect_db(archive.path)
        return None
    if status == "initial":
        archive.backup()
    return archive


def cloud_step(action):
    path = Path("price_history.db")
    marker = Path(os.environ["RUNNER_TEMP"]) / "history-before"
    if action == "prepare":
        archive = begin(path, "cloud")
        marker.write_text(archive.previous if archive else "", encoding="ascii")
        print("기존 이력 확인 완료" if archive else "::warning::백업 연결 지연, 검증된 캐시 사용")
    elif action == "backup":
        archive = Archive(path, "cloud")
        archive.previous = marker.read_text(encoding="ascii")
        archive.backup()
        print("누적 이력 업로드 및 무결성 검증 완료")
    else:
        raise ValueError("단계 확인 필요")


if __name__ == "__main__":
    import sys
    try:
        cloud_step(sys.argv[1])
    except Exception as exc:
        print(f"::error::가격 이력 보호 단계 실패 ({type(exc).__name__})")
        sys.exit(1)
