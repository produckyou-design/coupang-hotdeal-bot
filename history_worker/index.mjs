// 외부 라우트 없이 인증된 백엔드 서비스 바인딩으로만 호출한다.
export default {
  async fetch(request, env) {
    const match = /^\/(cloud|pc)\/(latest|seed|daily|prices)$/.exec(new URL(request.url).pathname);
    const deny = (status) => new Response(null, {status});
    if (!match) return deny(404);
    const [, runner, slot] = match;
    if (new URL(request.url).hostname !== "history.internal") return deny(403);
    const bucket = env.HISTORY;
    const today = new Date(Date.now() + 9 * 3600000).toISOString().slice(0, 10);
    const daily = `daily/${runner}/${today}.gz`;
    const key = slot === "daily" ? daily : `${slot}/${runner}.gz`;
    if (request.method === "HEAD" || request.method === "GET") {
      const obj = request.method === "HEAD" ? await bucket.head(key) : await bucket.get(key);
      if (!obj) return deny(404);
      return new Response(obj.body ?? null, {headers: {
        "Cache-Control": "private, no-store", "Content-Type": "application/octet-stream",
        "X-History": obj.customMetadata.stats, "X-Digest": obj.customMetadata.digest,
        "ETag": obj.httpEtag,
      }});
    }
    if (request.method !== "PUT" || !["latest", "prices"].includes(slot)) return deny(405);
    const stats = request.headers.get("X-History") || "";
    const digest = request.headers.get("X-Digest") || "";
    if (!/^[1-9]\d{0,11},\d{1,12},\d{1,12}$/.test(stats) || !/^[a-f0-9]{64}$/.test(digest)) return deny(400);
    const old = await bucket.head(key);
    if ((old?.httpEtag ?? "empty") !== request.headers.get("X-Previous")) return deny(412);
    const counts = stats.split(",").map(Number);
    if (slot === "prices" && old?.customMetadata.digest === digest) return deny(204);
    if (slot === "latest" && old && old.customMetadata.stats.split(",").some((n,i) => Number(n) > counts[i])) return deny(409);
    const options = {customMetadata: {stats, digest}, sha256: digest};
    const once = {etagDoesNotMatch: "*"};
    // R2에서 스트리밍으로 복제해 워커 메모리에 전체 DB를 올리지 않는다.
    const written = await bucket.put(key, request.body, {
      ...options, onlyIf: old ? {etagMatches: old.etag} : once,
    });
    if (!written) return deny(412);
    if (slot === "prices") return deny(204);
    for (const copy of ["seed/" + runner + ".gz", daily]) {
      if (await bucket.head(copy)) continue;
      const source = await bucket.get(key);
      await bucket.put(copy, source.body, {
        customMetadata: source.customMetadata, sha256: source.customMetadata.digest, onlyIf: once,
      });
    }
    return deny(204);
  },
};
