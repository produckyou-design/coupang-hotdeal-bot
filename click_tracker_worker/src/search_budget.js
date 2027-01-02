export const SEARCH_BUDGET_WINDOW_MS = 60 * 60 * 1000;
export const SEARCH_BUDGET_HARD_CAP = 9;
export const SEARCH_CACHE_TTL_MS = 45 * 60 * 1000;
export const SEARCH_429_COOLDOWN_MS = 60 * 60 * 1000;

export const SEARCH_PURPOSE_SOFT_CAPS = {
  direct_tracker: 3,
  discovery: 4,
  verify: 5,
};

function normalizeKeyword(keyword) {
  return String(keyword || "").trim().toLowerCase().replace(/\s+/g, " ");
}

export async function hashKeyword(keyword) {
  const norm = normalizeKeyword(keyword);
  const data = new TextEncoder().encode(norm);
  const digest = await crypto.subtle.digest("SHA-256", data);
  return Array.from(new Uint8Array(digest))
    .slice(0, 12)
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
}

export async function buildSearchCacheKey(keyword, limit = 10) {
  const safeLimit = Math.max(1, Math.min(50, Number.parseInt(String(limit ?? 10), 10) || 10));
  const kh = await hashKeyword(keyword);
  return { keywordHash: kh, cacheKey: `${kh}:${safeLimit}` };
}

function clampPurpose(raw) {
  const p = String(raw || "verify").trim().toLowerCase();
  if (p === "direct_tracker" || p === "discovery" || p === "verify" || p === "image" || p === "studio") {
    return p;
  }
  return "verify";
}

export async function readSearchBudgetStatus(env, nowMs = Date.now()) {
  const windowStart = nowMs - SEARCH_BUDGET_WINDOW_MS;
  const [countRes, byPurposeRes, coolRow] = await Promise.all([
    env.DB.prepare("SELECT COUNT(*) AS cnt FROM search_api_ledger WHERE ts_ms >= ?")
      .bind(windowStart)
      .first(),
    env.DB.prepare(
      "SELECT purpose, COUNT(*) AS cnt FROM search_api_ledger WHERE ts_ms >= ? GROUP BY purpose"
    )
      .bind(windowStart)
      .all(),
    env.DB.prepare("SELECT value FROM channel_meta WHERE key = 'search_api_cooldown_until_ms' LIMIT 1")
      .first(),
  ]);
  const used60m = Number(countRes?.cnt || 0);
  const byPurpose = {};
  for (const row of byPurposeRes?.results || []) {
    byPurpose[String(row?.purpose || "verify")] = Number(row?.cnt || 0);
  }
  const cooldownUntilMs = Number.parseInt(String(coolRow?.value || "0"), 10) || 0;
  return {
    ok: true,
    used_60m: used60m,
    cap: SEARCH_BUDGET_HARD_CAP,
    remaining: Math.max(0, SEARCH_BUDGET_HARD_CAP - used60m),
    by_purpose: byPurpose,
    cooldown_until_ms: cooldownUntilMs > nowMs ? cooldownUntilMs : 0,
    cooling_down: cooldownUntilMs > nowMs,
  };
}

export async function acquireSearchBudget(
  env,
  { caller = "unknown", purpose = "verify", runner = "unknown", keyword = "", limit = 10, nowMs = Date.now(), ctx = null } = {}
) {
  if (!env?.DB) {
    return { ok: false, allowed: false, reason: "d1_unavailable", used_60m: 0, cap: SEARCH_BUDGET_HARD_CAP };
  }
  const safeCaller = String(caller || "unknown").trim().slice(0, 64);
  const safePurpose = clampPurpose(purpose);
  const safeRunner = String(runner || "unknown").trim().slice(0, 24);
  const windowStart = nowMs - SEARCH_BUDGET_WINDOW_MS;

  try {
    const { keywordHash, cacheKey } = await buildSearchCacheKey(keyword, limit);

    // 1) 중복 검색 결과 캐시 재사용 (호출 차감 0)
    const cachedRow = await env.DB.prepare(
      "SELECT response_json FROM search_api_cache WHERE cache_key = ? AND expires_at_ms > ? LIMIT 1"
    )
      .bind(cacheKey, nowMs)
      .first();
    if (cachedRow?.response_json) {
      let parsed = null;
      try {
        parsed = JSON.parse(String(cachedRow.response_json));
      } catch {
        parsed = null;
      }
      if (parsed && typeof parsed === "object") {
        const st = await readSearchBudgetStatus(env, nowMs).catch(() => ({ used_60m: 0 }));
        return {
          ok: true,
          allowed: true,
          cached: true,
          response: parsed,
          used_60m: st.used_60m,
          cap: SEARCH_BUDGET_HARD_CAP,
        };
      }
    }

    // 2) 현재 60분 사용량·429 쿨다운 확인
    const status = await readSearchBudgetStatus(env, nowMs);
    if (status.cooling_down) {
      return {
        ok: true,
        allowed: false,
        cached: false,
        reason: "cooldown_429",
        cooldown_until_ms: status.cooldown_until_ms,
        used_60m: status.used_60m,
        cap: SEARCH_BUDGET_HARD_CAP,
      };
    }
    if (status.used_60m >= SEARCH_BUDGET_HARD_CAP) {
      return {
        ok: true,
        allowed: false,
        cached: false,
        reason: "hourly_cap",
        used_60m: status.used_60m,
        cap: SEARCH_BUDGET_HARD_CAP,
      };
    }

    // 3) 보조 용도(image/studio) 및 혼잡 구간(6회+) 용도별 소프트 배분 보호
    if ((safePurpose === "image" || safePurpose === "studio") && status.used_60m >= 5) {
      return {
        ok: true,
        allowed: false,
        cached: false,
        reason: "purpose_cap",
        used_60m: status.used_60m,
        cap: SEARCH_BUDGET_HARD_CAP,
      };
    }
    const softCap = SEARCH_PURPOSE_SOFT_CAPS[safePurpose];
    const usedForPurpose = Number(status.by_purpose?.[safePurpose] || 0);
    if (safePurpose === "direct_tracker" && (usedForPurpose >= softCap || status.used_60m >= 7)) {
      return {
        ok: true,
        allowed: false,
        cached: false,
        reason: "purpose_cap",
        used_60m: status.used_60m,
        cap: SEARCH_BUDGET_HARD_CAP,
      };
    }
    const softThreshold = safePurpose === "discovery" ? 5 : 6;
    if (safePurpose !== "direct_tracker" && softCap && status.used_60m >= softThreshold && usedForPurpose >= softCap) {
      return {
        ok: true,
        allowed: false,
        cached: false,
        reason: "purpose_cap",
        used_60m: status.used_60m,
        cap: SEARCH_BUDGET_HARD_CAP,
      };
    }

    // 4) 단일 SQL 원자적 차감 (동시 요청 레이스 컨디션 차단)
    const ins = await env.DB.prepare(
      `INSERT INTO search_api_ledger (ts_ms, caller, purpose, runner, keyword_hash, http_status)
       SELECT ?, ?, ?, ?, ?, 0
       WHERE NOT EXISTS (
         SELECT 1 FROM channel_meta
         WHERE key = 'search_api_cooldown_until_ms' AND CAST(value AS INTEGER) > ?
       )
       AND (SELECT COUNT(*) FROM search_api_ledger WHERE ts_ms >= ?) < ?`
    )
      .bind(nowMs, safeCaller, safePurpose, safeRunner, keywordHash, nowMs, windowStart, SEARCH_BUDGET_HARD_CAP)
      .run();

    const changes = Number(ins?.meta?.changes || 0);
    if (changes !== 1) {
      const latest = await readSearchBudgetStatus(env, nowMs).catch(() => status);
      return {
        ok: true,
        allowed: false,
        cached: false,
        reason: latest.cooling_down ? "cooldown_429" : "hourly_cap",
        cooldown_until_ms: latest.cooldown_until_ms || 0,
        used_60m: latest.used_60m,
        cap: SEARCH_BUDGET_HARD_CAP,
      };
    }

    // 만료 행 정리 (워커 응답 종료 전 waitUntil로 확실히 완료 보장)
    const staleLedgerCutoff = nowMs - 2 * SEARCH_BUDGET_WINDOW_MS;
    const pruneJob = env.DB.batch([
      env.DB.prepare("DELETE FROM search_api_ledger WHERE ts_ms < ?").bind(staleLedgerCutoff),
      env.DB.prepare("DELETE FROM search_api_cache WHERE expires_at_ms <= ?").bind(nowMs),
    ]).catch(() => {});
    if (ctx && typeof ctx.waitUntil === "function") {
      ctx.waitUntil(pruneJob);
    } else {
      await pruneJob;
    }

    return {
      ok: true,
      allowed: true,
      cached: false,
      ledger_id: Number(ins?.meta?.last_row_id || 0),
      used_60m: status.used_60m + 1,
      cap: SEARCH_BUDGET_HARD_CAP,
    };
  } catch (err) {
    console.error(JSON.stringify({ event: "search_budget_acquire_error", message: String(err) }));
    return { ok: false, allowed: false, cached: false, reason: "d1_error", used_60m: 0, cap: SEARCH_BUDGET_HARD_CAP };
  }
}

export async function completeSearchBudget(
  env,
  { ledgerId = 0, keyword = "", limit = 10, httpStatus = 0, responseData = null, nowMs = Date.now() } = {}
) {
  if (!env?.DB) return { ok: false };
  const safeId = Number.parseInt(String(ledgerId || 0), 10) || 0;
  const safeStatus = Number.parseInt(String(httpStatus || 0), 10) || 0;
  try {
    const stmts = [];
    if (safeId > 0) {
      stmts.push(
        env.DB.prepare("UPDATE search_api_ledger SET http_status = ? WHERE id = ?").bind(safeStatus, safeId)
      );
    }
    if (safeStatus === 429) {
      const untilMs = nowMs + SEARCH_429_COOLDOWN_MS;
      stmts.push(
        env.DB.prepare(
          `INSERT INTO channel_meta (key, value, updated_at)
           VALUES ('search_api_cooldown_until_ms', ?, ?)
           ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at`
        ).bind(String(untilMs), new Date(nowMs).toISOString())
      );
    } else if (
      safeStatus === 200 &&
      responseData &&
      typeof responseData === "object" &&
      String(responseData.rCode) === "0" &&
      String(keyword || "").trim()
    ) {
      const { cacheKey } = await buildSearchCacheKey(keyword, limit);
      const encoded = JSON.stringify(responseData);
      if (encoded.length <= 120_000) {
        stmts.push(
          env.DB.prepare(
            `INSERT INTO search_api_cache (cache_key, response_json, expires_at_ms, created_at_ms)
             VALUES (?, ?, ?, ?)
             ON CONFLICT(cache_key) DO UPDATE SET
               response_json = excluded.response_json,
               expires_at_ms = excluded.expires_at_ms,
               created_at_ms = excluded.created_at_ms`
          ).bind(cacheKey, encoded, nowMs + SEARCH_CACHE_TTL_MS, nowMs)
        );
      }
    }
    if (stmts.length > 0) {
      await env.DB.batch(stmts);
    }
    return { ok: true, cooldown_triggered: safeStatus === 429 };
  } catch (err) {
    console.error(JSON.stringify({ event: "search_budget_complete_error", message: String(err) }));
    return { ok: false };
  }
}
